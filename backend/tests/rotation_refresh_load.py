"""Measure 30 authenticated refreshers and real rotation writes on isolated fixtures."""
import argparse
import asyncio
from collections import Counter, defaultdict
import json
from math import ceil
import os
from pathlib import Path
import socket
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

HERE = Path(__file__).resolve().parent
BOARD = '/api/rotation-board'
TOTAL_TODO = '/api/action-center'
RECOVERY = '/api/deduction-upgrades/recovery'


def describe(samples):
    ordered = sorted(samples)
    return {'n': len(samples), 'p50_ms': round(median(ordered), 1),
            'p95_ms': round(ordered[ceil(len(ordered) * .95) - 1], 1),
            'max_ms': round(ordered[-1], 1)}


async def scenario(base, scoped, browser_reload, stagger):
    clients = [httpx.AsyncClient(base_url=base, timeout=12, trust_env=False,
                                 limits=httpx.Limits(keepalive_expiry=2)) for _ in range(31)]
    staff, operator = clients[:-1], clients[-1]
    requests = Counter()
    failures = Counter()
    times = defaultdict(list)
    events = Counter()
    streams = []
    watchers = []
    mounted = [asyncio.Event() for _ in staff]
    changed = [asyncio.Event() for _ in staff]
    measuring = False

    async def call(client, method, path, label=None, *, tolerate=False, **kwargs):
        started = perf_counter()
        key = method + ' ' + path
        if measuring:
            requests[key] += 1
        try:
            response = await client.request(method, path, **kwargs)
        except httpx.RequestError as exc:
            if not tolerate:
                raise
            failures[key + ' ' + type(exc).__name__] += 1
            return None
        if tolerate and not response.is_success:
            failures[key + ' HTTP ' + str(response.status_code)] += 1
            return None
        assert response.is_success, (method, path, response.status_code, response.text[:400])
        if measuring and label:
            times[label].append((perf_counter() - started) * 1000)
        return response.json()

    async def read_employee(client, *, full):
        if full:
            parts = await asyncio.gather(call(client, 'GET', TOTAL_TODO, tolerate=True),
                                         call(client, 'GET', RECOVERY, tolerate=True))
            if any(part is None for part in parts):
                return None
        return await call(client, 'GET', BOARD + '/me', tolerate=True)

    async def stream(i, client):
        path = BOARD + ('/stream?personal=1' if scoped else '/stream')
        await asyncio.sleep(.05 * i)
        async with httpx.AsyncClient(base_url=base, cookies=client.cookies, trust_env=False) as listener:
            while True:
                try:
                    async with listener.stream('GET', path, timeout=None) as response:
                        response.raise_for_status()
                        async for line in response.aiter_lines():
                            if not line.startswith('data:'):
                                continue
                            if not mounted[i].is_set():
                                mounted[i].set()
                            elif measuring:
                                events[i] += 1
                                changed[i].set()
                except httpx.HTTPError as exc:
                    if measuring:
                        failures['stream ' + type(exc).__name__] += 1
                await asyncio.sleep(.4)

    async def on_update(i, client):
        while True:
            await changed[i].wait()
            changed[i].clear()
            await read_employee(client, full=not scoped)

    async def manual_refresh(i, client):
        await asyncio.sleep(stagger * i / (len(staff) - 1))
        for _ in range(4):
            started = perf_counter()
            initialized = True
            if browser_reload:
                me = await call(client, 'GET', '/api/me', tolerate=True)
                initialized = me is not None and await call(client, 'GET', '/api/options', tolerate=True) is not None
            view = await read_employee(client, full=browser_reload or not scoped) if initialized else None
            times['refresh' if view is not None else 'refresh_failed'].append((perf_counter() - started) * 1000)
            await asyncio.sleep(.12)

    async def confirm(client, view=None):
        if view is None:
            view = await call(client, 'GET', BOARD + '/me', tolerate=True)
        if view is None:
            failures['confirm skipped: personal read failed'] += 1
            return
        p = view['person']
        task = p['task']
        assert task and p['confirmationTokens'].get('depart'), (p['state'], p.get('assign'), view['clock'])
        body = {'action': 'depart', 'pid': p['pid'],
                'confirmation_token': p['confirmationTokens']['depart'], 'attraction_id': view['attraction_id']}
        for _ in range(3):
            body.update(expected_line=task['line'], expected_route=task['routeSignature'],
                        expected_opening=task.get('openingRoute'), expected_push7=task.get('push7Route'),
                        expected_kind=task['kind'])
            result = await call(client, 'POST', BOARD + '/me/act', 'confirm_attempt', tolerate=True, json=body)
            if result is None:
                return
            if result.get('executed'):
                times['confirm_executed'].append(times['confirm_attempt'][-1])
                return
            assert result.get('line_changed'), result
            task = result['task']
        raise AssertionError('Route did not stabilize')

    async def manage():
        # Wait for the refresh wave to enter the application before queuing writes.
        await asyncio.sleep(.15)
        await confirm(staff[0], before_first_click)
        view = await call(operator, 'GET', BOARD + '/board', tolerate=True)
        if view:
            await call(operator, 'POST', BOARD + '/act', 'add', tolerate=True, json={
                'action': 'post_create', 'line': 'A1', 'i': 0, 'name': '隔离压测加岗',
                'expected_snapshot': view['day']['forecastSnapshot']})
        else:
            failures['add skipped: board read failed'] += 1
        view = await call(operator, 'GET', BOARD + '/board', tolerate=True)
        if view:
            board = view['day']
            post = next(line for line in board['lines'] if line['id'] == 'B1')['posts'][0]
            await call(operator, 'POST', BOARD + '/act', 'withdraw', tolerate=True, json={
                'action': 'post', 'line': 'B1', 'i': 0, 'post_key': post['key'], 'open': False,
                'close_mode': 'rest', 'expected_snapshot': board['forecastSnapshot']})
        else:
            failures['withdraw skipped: board read failed'] += 1
        await confirm(staff[1])

    try:
        login_ids = ['9710000', *(f'9721{i:04}' for i in range(1, 30)), '9710040']
        for client, pid in zip(clients, login_ids):
            await call(client, 'POST', '/api/login', json={'employee_no': pid, 'password': 'formal-fixture-2026'})
        assert (await call(operator, 'POST', '/__fixture/prepare-refresh-load'))['ready']
        before_first_click = await call(staff[0], 'GET', BOARD + '/me')
        streams = [asyncio.create_task(stream(i, c)) for i, c in enumerate(staff)]
        try:
            await asyncio.wait_for(asyncio.gather(*(evt.wait() for evt in mounted)), timeout=35)
        except TimeoutError:
            for task in streams:
                if task.done():
                    task.result()
            raise
        watchers = [asyncio.create_task(on_update(i, c)) for i, c in enumerate(staff)]
        measuring = True
        await asyncio.gather(manage(), *(manual_refresh(i, c) for i, c in enumerate(staff)))
        # Let the final committed event cross the one-second SSE inspection boundary.
        await asyncio.sleep(1.5)
        for task in watchers + streams:
            if task.done():
                task.result()
        return {'scoped': scoped, 'browser_reload': browser_reload, 'clients': len(staff),
                'streams_notified': len(events), 'notifications': sum(events.values()),
                'requests': dict(requests), 'failures': dict(failures), 'times': dict(times)}
    finally:
        for task in streams + watchers:
            task.cancel()
        await asyncio.gather(*(streams + watchers), return_exceptions=True)
        await asyncio.gather(*(c.aclose() for c in clients))


async def run(source, scoped, reload, stagger):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    # Windows can briefly retain a SQLite handle after the worker exits.
    with TemporaryDirectory(prefix='rotation-refresh-load-', ignore_cleanup_errors=os.name == 'nt') as temp:
        env = {**os.environ, 'FZ_ROTATION_REFRESH_LOAD': '1', 'TEMP': temp, 'TMP': temp, 'PYTHONUTF8': '1'}
        log_path = Path(temp) / 'server.log'
        with log_path.open('w+b') as log:
            worker = subprocess.Popen(
                [sys.executable, str(source / 'tests' / 'rotation_notification_fixture.py'), str(port)],
                cwd=source, env=env, stdout=log, stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            base = f'http://127.0.0.1:{port}'
            try:
                async with httpx.AsyncClient(timeout=2) as health:
                    for _ in range(180):
                        if worker.poll() is not None:
                            raise RuntimeError('Fixture exited during startup')
                        try:
                            if (await health.get(base + '/health')).is_success:
                                break
                        except httpx.RequestError:
                            pass
                        await asyncio.sleep(.25)
                    else:
                        raise TimeoutError('Fixture startup')
                return await scenario(base, scoped, reload, stagger)
            except Exception:
                print(log_path.read_text(encoding='utf-8', errors='replace')[-8000:], file=sys.stderr, flush=True)
                raise
            finally:
                if os.name == 'nt' and worker.poll() is None:
                    subprocess.run(['taskkill.exe', '/PID', str(worker.pid), '/T', '/F'], check=False,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
                elif worker.poll() is None:
                    worker.terminate()
                worker.wait(timeout=10)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--before', type=Path, required=True, help='Isolated baseline backend directory')
    parser.add_argument('--rounds', type=int, default=5)
    parser.add_argument('--mode', choices=['manual', 'reload', 'both'], default='manual')
    parser.add_argument('--arm', choices=['before', 'after', 'both'], default='both')
    parser.add_argument('--stagger', type=float, default=.6, help='Spread the first refresh wave over this many seconds')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    results = []
    modes = [False, True] if args.mode == 'both' else [args.mode == 'reload']
    arms = [False, True] if args.arm == 'both' else [args.arm == 'after']
    for mode in modes:
        for sample in range(args.rounds):
            for scoped in (arms if sample % 2 == 0 else reversed(arms)):
                result = await run(HERE.parent if scoped else args.before.resolve(), scoped, mode, args.stagger)
                results.append(result)
                args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
                print(json.dumps({**result, 'times': {k: describe(v) for k, v in result['times'].items()}}), flush=True)
        for scoped in arms:
            group = [r for r in results if r['scoped'] == scoped and r['browser_reload'] == mode]
            report = defaultdict(list)
            for result in group:
                for label, values in result['times'].items():
                    report[label].extend(values)
            print('SUMMARY', json.dumps(
                {'scoped': scoped, 'browser_reload': mode,
                 'total_todo_requests': sum(r['requests'].get('GET ' + TOTAL_TODO, 0) for r in group),
                 'failed_or_skipped': sum(sum(r['failures'].values()) for r in group),
                 'streams_notified_per_round': [r['streams_notified'] for r in group],
                 'times': {label: describe(values) for label, values in report.items()}}), flush=True)


if __name__ == '__main__':
    asyncio.run(main())
