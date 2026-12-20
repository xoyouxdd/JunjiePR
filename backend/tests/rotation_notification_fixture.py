"""Isolated 13:30/30-person HTTP workload; never accesses 8011 data."""
from copy import deepcopy
from datetime import datetime as RealDateTime, date
import os
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if os.environ.get('FZ_ROTATION_BASELINE_SOURCE'):
    import app.rotation
    app.rotation.__path__[:] = [os.environ['FZ_ROTATION_BASELINE_SOURCE']]
from test_rotation_formal import seed, seed_today, app
import pytest
from rotation_test_clock import install_rotation_test_clock

patch = pytest.MonkeyPatch()
install_rotation_test_clock(patch)
setup = seed.__wrapped__(formal_daytime_runtime=patch)
next(setup)
aid = seed_today()
from app.rotation import service as S
from app.rotation.namespace import FORMAL_TABLES
from app.database.connection import SessionLocal
from app.v2_models import Employee, UserAccount, Role, EmployeeRoleAssignment

# Independent browser contexts use different real fixture identities, not a
# single employee's shared projection cache. Reuse only the fixture password hash.
with SessionLocal() as db:
    cm = db.query(Role).filter_by(code='CM').one()
    original = db.query(Employee).filter_by(employee_no='9710000').one()
    password_hash = db.query(UserAccount).filter_by(employee_id=original.id).one().password_hash
    for i in range(1, 30 if os.environ.get('FZ_ROTATION_REFRESH_LOAD') else 15):
        pid = f'9721{i:04}'
        employee = Employee(employee_no=pid, name=f'批量员工{i}', attraction_id=aid,
                            is_active=True, hired_on='2026-01-01')
        db.add(employee)
        db.flush()
        db.add(UserAccount(employee_id=employee.id, login_account=pid, password_hash=password_hash,
                           enabled=True, must_change_password=False, credential_initialized=True))
        db.add(EmployeeRoleAssignment(employee_id=employee.id, role_id=cm.id,
                                      starts_on='2026-01-01', status='active', assignment_type='permanent'))
    db.commit()


class Clock(RealDateTime):
    minute = 806.95

    @classmethod
    def now(cls, tz=None):
        seconds = round(cls.minute * 60)
        return RealDateTime.now(tz).replace(hour=seconds // 3600, minute=seconds // 60 % 60,
                                           second=seconds % 60, microsecond=0)


S.datetime = Clock


@app.post('/__fixture/prepare-batch')
def prepare():
    Clock.minute = 806.95
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        with S.transaction(db):
            row = S.day_row(db, aid, date.today().isoformat())
            state = S.day_state(row)
            prototype = deepcopy(state['persons']['9710000'])
            persons, lines = {}, []
            for n, count in enumerate((5, 5, 5, 5, 5, 5, 3, 4)):
                lid = ('A1', 'A2', 'B1', 'B2', 'C1', 'C2', 'D1', 'D2')[n]
                posts = []
                for i in range(count):
                    pid = f'worker{n}{i}'
                    persons[pid] = dict(deepcopy(prototype), pid=pid, name=pid, state='onpost',
                                        start=435, end=1200, line=lid, lineStart=435, continuousStart=435,
                                        readyAt=None, assign=None, flags=[], absences=[],
                                        visited=[lid], forecastOrder=pid)
                    posts.append(dict(key=f'{lid}#{i}', name=f'岗位{i+1}', occ=pid,
                                      open=True, opened=True, manual=False, since=435))
                lines.append(dict(id=lid, group=lid[0], standby=False, active=True, posts=posts, sortAt=435))
            for i in range(30):
                pid = '9710000' if i == 0 else f'9721{i:04}'
                persons[pid] = dict(deepcopy(prototype), pid=pid, name='批量测试员工' if i == 0 else pid,
                                    state='notyet', start=810, end=1335, line=None, lineStart=None,
                                    continuousStart=None, readyAt=None, assign=None, flags=[], absences=[],
                                    visited=[], forecastOrder=f'{i:03}', batchCheckedInFor=810)
                for key in ('batchResult', 'batchOnPost', 'push7Completion', 'timeoutAt', 'directShiftEntry'):
                    persons[pid].pop(key, None)
            state.update(persons=persons, lines=lines, lastTick=Clock.minute,
                         completedShiftBatches={}, confirmations={}, mode101Active=False,
                         plan=dict(crew={}, seven={}, push7=[], lost=[]))
            cfg = S.load_config(db, aid)
            eng, _ = S.engine_for(db, cfg, row, state)
            from app.rotation import forecast as F
            F.initialize(eng)
            S.sync_notices(db, aid, state, eng, Clock.minute)
            S.save_day(db, row, state)
    return {'ready': True}


@app.post('/__fixture/trigger-batch')
def trigger():
    started = perf_counter()
    Clock.minute = 809
    S.tick_attraction(aid, formal=True)
    with SessionLocal() as db:
        row = db.query(FORMAL_TABLES.RotationDay).filter_by(attraction_id=aid).one()
        state = S.day_state(row)
        assert state['persons']['9710000']['state'] == 'onpost'
    return {'commit_ms': (perf_counter() - started) * 1000}


@app.post('/__fixture/prepare-refresh-load')
def prepare_refresh_load(ready_count: int = 2):
    if not os.environ.get('FZ_ROTATION_REFRESH_LOAD'):
        return {'ready': False}
    prepare()
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        with S.transaction(db):
            row = S.day_row(db, aid, date.today().isoformat())
            state = S.day_state(row)
            eng, _ = S.engine_for(db, S.load_config(db, aid), row, state)
            from app.rotation import forecast as F
            for i in range(30):
                pid = '9710000' if i == 0 else f'9721{i:04}'
                p = eng.P[pid]
                p.pop('batchCheckedInFor', None)
                if i < max(6, ready_count):
                    p.update(start=435, role='rotation', manualPaused=False, exception=None)
                    F.pool(eng, pid, 'rest', Clock.minute, 'test', remaining=0 if i < ready_count else 2.55)
                else:
                    p.update(start=945)
            for line in state['lines'][:2]:
                post = line['posts'][-1]
                F.pool(eng, post['occ'], 'pending', Clock.minute, 'test')
            F.plan(eng, Clock.minute)
            assert all(eng.P[pid].get('assign') for pid in ('9710000', '97210001'))
            S.sync_notices(db, aid, state, eng, Clock.minute)
            S.save_day(db, row, state)
    return {'ready': True}


@app.post('/__fixture/push-to-rest')
def push_to_rest():
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        with S.transaction(db):
            row = S.day_row(db, aid, date.today().isoformat())
            state = S.day_state(row)
            eng, _ = S.engine_for(db, S.load_config(db, aid), row, state)
            from app.rotation import forecast as F
            for i in range(15):
                pid = '9710000' if i == 0 else f'9721{i:04}'
                line, index = eng.find_post(pid)
                extra = f'extra{i}'
                eng.P[extra] = dict(deepcopy(eng.P[pid]), pid=extra, name='接替员工', state='rest',
                                      line=None, lineStart=None, continuousStart=None, readyAt=809,
                                      batchResult=None, flags=[], visited=[])
                F.manual_place(eng, extra, line['id'], index, 'swap', 809, 'test')
                assert eng.P[pid]['state'] == 'pending'
            S.sync_notices(db, aid, state, eng, 809)
            S.save_day(db, row, state)
    return {'pending': True}


def confirmation_metrics(app):
    from contextvars import ContextVar
    from sqlalchemy import event
    from sqlalchemy.engine import Engine
    from app.rotation import forecast

    request_metrics = ContextVar('request_metrics', default=None)
    confirmation_plan = forecast.confirmation_plan

    @event.listens_for(Engine, 'before_cursor_execute')
    def count_sql(*_):
        if (metrics := request_metrics.get()) is not None:
            metrics['sql'] += 1

    def count_plans(*args, **kwargs):
        if (metrics := request_metrics.get()) is not None:
            metrics['plans'] += 1
        return confirmation_plan(*args, **kwargs)

    forecast.confirmation_plan = count_plans

    async def measured(scope, receive, send):
        if scope['type'] != 'http' or scope['path'] != '/api/rotation-board/me/act':
            return await app(scope, receive, send)
        metrics = {'sql': 0, 'plans': 0}
        token = request_metrics.set(metrics)

        async def add_headers(message):
            if message['type'] == 'http.response.start':
                _, queue_ms = scope.get('rotation_queue', ('confirm', 0))
                metrics['queue-ms'] = round(queue_ms, 3)
                message.setdefault('headers', []).extend(
                    (f'x-fixture-{name}'.encode(), str(value).encode()) for name, value in metrics.items())
            await send(message)

        try:
            await app(scope, receive, add_headers)
        finally:
            request_metrics.reset(token)

    return measured


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(confirmation_metrics(app) if os.environ.get('FZ_ROTATION_CONFIRM_BENCHMARK') else app,
                host='127.0.0.1', port=int(sys.argv[1]), log_level='warning')
