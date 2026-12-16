"""Run with python tests/clearance_rotation_benchmark.py in backend. Local disposable DB only."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import multiprocessing as mp
import os
from pathlib import Path
from statistics import mean
import tempfile
from time import perf_counter
from uuid import uuid4

import httpx
from rotation_confirmation_benchmark import BOARD, confirm
from rotation_refresh_load import describe

API = '/api/activities/'
BIDDERS = 100


def serve(root, channel, stopped):
    os.environ.update(RECOGNITION_ENVIRONMENT='test', FZ_ROTATION_REFRESH_LOAD='1',
                      TEMP=root, TMP=root)
    os.environ.pop('FZ_ROTATION_BASELINE_SOURCE', None)
    tempfile.tempdir = root
    import uvicorn
    import rotation_notification_fixture as f
    from app.activity_points_models import ActivityPointsEntry
    from app.database.connection import DB_PATH
    from app.activities_models import ActivityLot
    from app.services.activities import now

    assert DB_PATH.resolve().is_relative_to(Path(root).resolve())
    with f.SessionLocal() as db:
        role_id = db.query(f.Role.id).filter_by(code="CM").scalar()
        for i in range(BIDDERS):
            no = f'LOAD{i:03}'
            employee = f.Employee(employee_no=no, name=f'竞拍演练{i}', attraction_id=f.aid,
                                  is_active=True, hired_on='2026-01-01')
            db.add(employee)
            db.flush()
            db.add(f.UserAccount(employee_id=employee.id, login_account=no, password_hash=f.password_hash,
                                 enabled=True, must_change_password=False, credential_initialized=True))
            db.add(f.EmployeeRoleAssignment(employee_id=employee.id, role_id=role_id, starts_on='2026-01-01',
                                             assignment_type='permanent', status='active'))
            db.add(ActivityPointsEntry(employee_id=employee.id, revision=1, delta=100, kind='recognition',
                                       origin='test', business_date=now().date().isoformat(), detail_json='{}'))
        db.commit()

    @f.app.post('/__fixture/expire/{eid}')
    def expire(eid: int):
        with f.SessionLocal() as db:
            count = db.query(ActivityLot).filter_by(activity_id=eid).update(
                {ActivityLot.ends_at: now() - timedelta(seconds=1)})
            db.commit()
            return count

    class LocalServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            channel.send(self.servers[0].sockets[0].getsockname()[1])

        async def on_tick(self, counter):
            return stopped.is_set() or await super().on_tick(counter)

    measured = f.confirmation_metrics(f.app)
    active = 0
    concurrent = []

    @f.app.get('/__fixture/overlap')
    def overlap():
        return concurrent[-6:]

    async def observe(scope, receive, send):
        nonlocal active
        path = scope.get('path', '')
        if path == BOARD + '/me/act':
            concurrent.append(active)
        if not path.startswith(API):
            return await measured(scope, receive, send)
        active += 1
        try:
            return await measured(scope, receive, send)
        finally:
            active -= 1

    LocalServer(uvicorn.Config(observe, host='127.0.0.1', port=0,
                               timeout_keep_alive=180, log_level='warning')).run()


async def request(client, path, **body):
    if body:
        body.setdefault('request_key', uuid4().hex)
        response = await client.post(API + path, json=body)
    else:
        response = await client.get(API + path)
    assert response.is_success, (path, response.status_code, response.text[:400])
    return response.json()


async def login(base, employee):
    client = httpx.AsyncClient(base_url=base, timeout=60, trust_env=False,
                               limits=httpx.Limits(keepalive_expiry=180))
    response = await client.post('/api/login', json={'employee_no': employee, 'password': 'formal-fixture-2026'})
    response.raise_for_status()
    return client


async def auction(base, channel):
    owner = await login(base, '9710040')
    people = []
    for start in range(0, BIDDERS, 4):
        people.extend(await asyncio.gather(*(login(base, f'LOAD{i:03}') for i in range(start, start + 4))))
    t = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
    ends = [(t + timedelta(minutes=n)).isoformat() for n in range(15, 19)]
    draft = await request(owner, 'clearance', title='并发演练', starts_at=(t-timedelta(seconds=5)).isoformat(),
                          deadlines=ends, ends_at=ends[-1], claim_until=(t+timedelta(days=1)).isoformat(),
                          location='演练台', groups=[dict(name=f'款{i}', zone=i % 4, quantity=10, price=1)
                                                   for i in range(14)])
    eid = str(draft['id'])
    await request(owner, eid + '/publish', revision=(await request(owner, eid))['draft_revision'])
    lots = (await request(owner, eid))['lots']
    assert len(lots) == 140
    channel.send('ready')
    price = 0
    while (mode := channel.recv()) != 'stop':
        if mode == 'bid':
            tasks = [request(person, f"lots/{lot['id']}/bid", amount=price+1, expected_price=price,
                             accepted_default_terms=True) for person, lot in zip(people, lots)]
            tasks.extend(request(p, 'auction-live?event_id=' + eid) for p in people)
            price += 1
        elif mode == 'settle':
            response = await owner.post('/__fixture/expire/' + eid)
            assert response.json() == 140
            tasks = [request(owner, eid) for _ in range(4)]
        else:
            awards = [a for lot in info['lots'] for a in lot['awards']]
            assert len({a['employee_id'] for a in awards}) == BIDDERS
            tasks = [request(owner, eid + '/clearance/issue', employee_id=a['employee_id'],
                             award_ids=[a['id']]) for a in awards]
        started = perf_counter()
        channel.send('started')
        results = await asyncio.gather(*tasks)
        end = perf_counter()
        info = await request(owner, eid)
        summary = info['summary']
        assert summary['participants'] == BIDDERS
        if mode == 'bid':
            assert all(r['events'] for r in results[BIDDERS:])
            assert summary['frozen'] == price * BIDDERS
        else:
            assert summary['records'] == BIDDERS and summary['frozen'] == 0
            assert summary['net_used'] == price * BIDDERS
            if mode == 'issue':
                assert summary['counts'] == {'issued': BIDDERS}, summary
        channel.send(dict(mode=mode, requests=len(tasks), started=started, end=end, summary=summary))
    await asyncio.gather(*(c.aclose() for c in [owner, *people]))


def drive(base, channel):
    asyncio.run(auction(base, channel))



async def measure(clients, channel, mode):
    ready = await clients[0].post('/__fixture/prepare-refresh-load?ready_count=6')
    assert ready.json()['ready']

    async def read(c):
        start = perf_counter()
        response = await c.get(BOARD + '/me')
        response.raise_for_status()
        return (perf_counter() - start) * 1000, response.json()

    views = [v for _, v in await asyncio.gather(*(read(c) for c in clients[:6]))]
    if mode != 'alone':
        channel.send(mode)
        assert channel.recv() == 'started'
        await asyncio.sleep(.35 if mode == 'bid' else .08)
    start = perf_counter()
    actions, reads = await asyncio.gather(
        asyncio.gather(*(confirm(c, v, True) for c, v in zip(reversed(clients[:6]), reversed(views)))),
        asyncio.gather(*(read(c) for c in clients[6:])))
    end = perf_counter()
    for action, c in zip(reversed(actions), clients):
        _, v = await read(c)
        receipts = [r for r in v['confirmations'] if r['action'] == 'depart' and r['status'] == 'executed']
        assert len(receipts) == 1 and receipts[0]['line'] == action['line'] and action['pid'] == v['person']['pid']
    load = channel.recv() if mode != 'alone' else None
    overlap = (await clients[0].get('/__fixture/overlap')).json()
    assert len(overlap) == 6 and all(bool(count) == bool(load) for count in overlap), overlap
    if load:
        assert load['started'] < start < load['end'], 'No overlapping load'
        load['overlap_ms'] = round(1000 * (min(end, load['end']) - start), 1)
    return dict(mode=mode, confirm=actions, reads=[ms for ms, _ in reads], load=load, active_at_confirm=overlap)


def stats(rows):
    actions = [a for row in rows for a in row['confirm']]
    return dict(confirm=describe([a['ms'] for a in actions]),
                reads=describe([ms for row in rows for ms in row['reads']]),
                queue=describe([a['queue_ms'] for a in actions]),
                sql_avg=round(mean(a['sql'] for a in actions), 2),
                plans_avg=round(mean(a['plans'] for a in actions), 2))


async def main(root):
    channel, child = mp.Pipe()
    stopped = mp.Event()
    server = mp.Process(target=serve, args=(root, child, stopped))
    server.start()
    child.close()
    worker = None
    try:
        base = f'http://127.0.0.1:{channel.recv()}'
        print(base, flush=True)
        channel.close()
        clients = [await login(base, '9710000' if i == 0 else f'9721{i:04}') for i in range(30)]
        channel, child = mp.Pipe()
        worker = mp.Process(target=drive, args=(base, child))
        worker.start()
        child.close()
        assert channel.recv() == 'ready'
        await measure(clients, channel, 'alone')
        rows = []
        for i in range(10):
            for mode in (['alone', 'bid'] if i % 2 == 0 else ['bid', 'alone']):
                rows.append(await measure(clients, channel, mode))
            print('pair', i+1, flush=True)
        for mode in ('settle', 'issue'):
            rows.append(await measure(clients, channel, mode))
        await asyncio.gather(*(c.aclose() for c in clients))
        summary = {m: stats([r for r in rows if r['mode'] == m]) for m in ('alone', 'bid', 'settle', 'issue')}
        print(json.dumps(summary, indent=2))
        target = Path(__file__).resolve().parents[2] / 'output' / 'clearance-100' / 'backend-selfcheck.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(dict(summary=summary, rounds=rows), ensure_ascii=False, indent=2), encoding='utf8')
    finally:
        if worker:
            try:
                channel.send('stop')
            except OSError:
                pass
            worker.join(5)
            if worker.is_alive():
                worker.terminate()
                worker.join()
        stopped.set()
        server.join(10)
        if server.is_alive():
            server.terminate()
            server.join()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='auction-rotation-') as folder:
        asyncio.run(main(folder))
