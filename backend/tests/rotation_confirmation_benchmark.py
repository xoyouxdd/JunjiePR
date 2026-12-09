"""Compare one-click departure with the existing retry on identical private HTTP fixtures."""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from rotation_refresh_load import describe


BOARD = '/api/rotation-board'
HERE = Path(__file__).resolve().parent


@asynccontextmanager
async def server(source):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    with TemporaryDirectory(prefix='rotation-confirm-bench-', ignore_cleanup_errors=True) as temp:
        env = {**os.environ, 'FZ_ROTATION_REFRESH_LOAD': '1', 'FZ_ROTATION_CONFIRM_BENCHMARK': '1',
               'PYTHONUTF8': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'TEMP': temp, 'TMP': temp}
        log_path = Path(temp) / 'fixture.log'
        with log_path.open('wb') as log:
            worker = subprocess.Popen([sys.executable, str(source / 'tests/rotation_notification_fixture.py'), str(port)],
                                      cwd=source, env=env, stdout=log, stderr=log,
                                      creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            base = f'http://127.0.0.1:{port}'
            try:
                async with httpx.AsyncClient(base_url=base, timeout=10, trust_env=False) as health:
                    for _ in range(160):
                        assert worker.poll() is None, 'Fixture exited during startup'
                        try:
                            if (await health.get('/health')).is_success:
                                break
                        except httpx.TransportError:
                            pass
                        await asyncio.sleep(.25)
                    else:
                        raise TimeoutError('Fixture startup')
                yield base
            except Exception:
                print(log_path.read_text(encoding='utf-8', errors='replace')[-6000:], file=sys.stderr)
                raise
            finally:
                if worker.poll() is None and os.name == 'nt':
                    subprocess.run(['taskkill.exe', '/PID', str(worker.pid), '/T', '/F'], check=False,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
                elif worker.poll() is None:
                    worker.terminate()
                worker.wait(timeout=10)


async def prepare(base, count):
    clients = [httpx.AsyncClient(base_url=base, timeout=20, trust_env=False) for _ in range(count)]
    for i, client in enumerate(clients):
        pid = '9710000' if i == 0 else f'9721{i:04}'
        response = await client.post('/api/login', json={'employee_no': pid, 'password': 'formal-fixture-2026'})
        response.raise_for_status()
    return clients


async def confirm(client, view, once):
    person = view['person']
    task = person['task']
    body = {'action': 'depart', 'pid': person['pid'], 'attraction_id': view['attraction_id'],
            'confirmation_token': person['confirmationTokens']['depart']}
    if once:
        body['accept_latest_route'] = True
    started = perf_counter()
    attempts = []
    while len(attempts) < 12:
        body.update(expected_line=task['line'], expected_kind=task['kind'], expected_route=task['routeSignature'],
                    expected_opening=task.get('openingRoute'), expected_push7=task.get('push7Route'))
        response = await client.post(BOARD + '/me/act', json=body)
        response.raise_for_status()
        attempts.append({'bytes': len(response.content), 'sql': int(response.headers['x-fixture-sql']),
                         'plans': int(response.headers['x-fixture-plans']),
                         'queue_ms': float(response.headers['x-fixture-queue-ms'])})
        result = response.json()
        if result.get('executed'):
            receipt = result['result']
            assert receipt['task']['routes'] and receipt['post'] and receipt['line'] == receipt['task']['line']
            return {'ms': (perf_counter() - started) * 1000, 'attempts': len(attempts),
                    **{key: sum(item[key] for item in attempts) for key in attempts[0]},
                    'line': receipt['line'], 'pid': receipt['pid'], 'post': receipt['post'],
                    'changed': bool(receipt.get('route_adjustment') or len(attempts) > 1)}
        assert not once and result.get('line_changed'), result
        task = result['task']
    raise AssertionError('Legacy route did not stabilize')


async def sample(clients, mode, once):
    count = len(clients) if mode == 'concurrent' else 2
    response = await clients[0].post('/__fixture/prepare-refresh-load', params={'ready_count': count})
    response.raise_for_status()
    views = []
    for client in clients[:count]:
        response = await client.get(BOARD + '/me')
        response.raise_for_status()
        view = response.json()
        assert view['person']['canDepart'], view['person']
        views.append(view)
    if mode == 'concurrent':
        started = perf_counter()
        # Later forecasts click first so this also exercises collisions during the wave.
        actions = await asyncio.gather(*(confirm(client, view, once) for client, view in zip(reversed(clients), reversed(views))))
        elapsed = (perf_counter() - started) * 1000
        actions.reverse()
    else:
        index = 0 if mode == 'normal' else 1
        actions = [await confirm(clients[index], views[index], once)]
        elapsed = actions[0]['ms']
        assert actions[0]['changed'] == (mode == 'reroute'), (mode, actions[0])
    for action, client in zip(actions, clients if mode != 'reroute' else clients[1:]):
        view = (await client.get(BOARD + '/me')).json()
        receipts = [r for r in view['confirmations'] if r['action'] == 'depart' and r['status'] == 'executed']
        assert len(receipts) == 1 and receipts[0]['line'] == action['line'], (view, action)
    return {'mode': mode, 'ms': elapsed, 'actions': actions}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--before', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--rounds', type=int, default=5)
    parser.add_argument('--samples', type=int, default=5)
    parser.add_argument('--clients', type=int, default=6)
    args = parser.parse_args()
    if args.rounds < 1 or args.samples < 1 or not 2 <= args.clients <= 30:
        parser.error('Use positive rounds and samples and between 2 and 30 concurrent employees')
    rows = []
    async with server(args.before.resolve()) as baseline, server(HERE.parent) as candidate:
        clients = [await prepare(base, args.clients) for base in (baseline, candidate)]
        try:
            for once in (False, True):
                for mode in ('normal', 'reroute', 'concurrent'):
                    rows.append({'once': once, 'warmup': True, **await sample(clients[once], mode, once)})
            for round_no in range(args.rounds):
                for once in ((False, True) if round_no % 2 == 0 else (True, False)):
                    for _ in range(args.samples):
                        for mode in ('normal', 'reroute', 'concurrent'):
                            rows.append({'once': once, 'round': round_no, **await sample(clients[once], mode, once)})
                print(f'Completed comparison round {round_no + 1}/{args.rounds}', flush=True)
        finally:
            await asyncio.gather(*(client.aclose() for group in clients for client in group))
    summary = {}
    for once in (False, True):
        for mode in ('normal', 'reroute', 'concurrent'):
            matching = [row for row in rows if row['once'] == once and row['mode'] == mode and not row.get('warmup')]
            actions = [action for row in matching for action in row['actions']]
            summary[f'{"after" if once else "before"}_{mode}'] = {
                'wave': describe([row['ms'] for row in matching]), 'per_person': describe([a['ms'] for a in actions]),
                'per_person_queue': describe([a['queue_ms'] for a in actions]),
                **{key: round(sum(a[key] for a in actions) / len(actions), 2)
                   for key in ('attempts', 'sql', 'plans', 'bytes')},
            }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({'summary': summary, 'samples': rows}, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == '__main__':
    asyncio.run(main())
