"""Recorded personnel history acceptance, isolated SQLite and paused clock."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from copy import deepcopy
from datetime import date, timedelta
import pytest
from test_rotation_formal import seed, seed_today, app, SessionLocal, S
from test_rotation_person_insights import state
from rotation_test_clock import install_rotation_test_clock
from app.rotation.namespace import tables_for
from app.rotation.daily import capture_snapshot
from app.v2_models import Employee

patch = pytest.MonkeyPatch()
install_rotation_test_clock(patch)
setup = seed.__wrapped__(formal_daytime_runtime=patch)
next(setup)
aid = seed_today()
today = date.today().isoformat()
with SessionLocal() as db:
    db.info['rotation_formal'] = True
    with S.transaction(db):
        T = tables_for(db)
        cfg = S.load_config(db, aid)
        db.query(T.RotationSnapshot).filter_by(attraction_id=aid).delete()
        for offset in (7, 0):
            day = (date.today() - timedelta(days=offset)).isoformat()
            observations = [(400, state('notyet')), (420, state('onpost')),
                            (440, state('onpost', slot=1, start=440)), (460, state('onpost', slot=2, start=460)),
                            (480, state('pending')), (482, state('rest', start=482)), (497, state('ready', start=482)),
                            (498, state('exception')), (500, state('rest', start=500)),
                            (502, state('onpost', line='B', start=502, continuous=502)),
                            (532, state('onpost', line='B', slot=1, start=532, continuous=502)),
                            (552, state('pending')), (555, state('meal', start=555)),
                            (590, state('onpost', start=590, continuous=590))]
            if offset: observations.append((600, state('done')))
            for minute, sample in observations:
                sample['date'] = day
                p = deepcopy(sample['persons']['new0'])
                p.update(pid='9710000', name='接班测试员工', start=420, end=1320)
                sample['persons'] = {'9710000': p}
                for line in sample['lines']:
                    for post in line['posts']:
                        if post['occ'] == 'new0': post['occ'] = '9710000'
                sample['lastTick'] = minute
                sample['plan'] = {'crew': {}, 'seven': {}, 'push7': [], 'lost': []}
                capture_snapshot(db, aid, sample, S.settings_of(cfg), minute)
            sample['lastTick'] = 600
            sample['status'] = 'ended' if offset else 'live'
            row = S.day_row(db, aid, day)
            if row is None:
                row = T.RotationDay(attraction_id=aid, work_date=day, status=sample['status'], state_json=S._dumps(sample), version=1)
                db.add(row)
            else:
                row.state_json = S._dumps(sample); row.status = sample['status']
        # A historical overnight shift. Only the recorded snapshots exist.
        overnight = (date.today() - timedelta(days=1)).isoformat()
        sample = state('onpost', start=1430, continuous=1430)
        sample['date'] = overnight
        sample['persons'] = {'new0': dict(sample['persons']['new0'], name='夜班甲', end=1500)}
        post = sample['lines'][0]['posts'][0]
        post['name'] = '旧岗位'
        capture_snapshot(db, aid, sample, S.settings_of(cfg), 1430)
        post['name'] = '新岗位'
        sample['lines'][1]['posts'].append(sample['lines'][0]['posts'].pop(0))
        capture_snapshot(db, aid, sample, S.settings_of(cfg), 1442)
        hooks = S.DbHooks(db, aid, overnight)
        hooks.now = 1442
        hooks.log('post_transfer', 'system', 'new0', 'B', '新岗位',
                  {'postKey':post['key'], 'fromLine':'A', 'toLine':'B'})
        post['occ'] = None
        sample['persons']['new0']['state'] = 'pending'
        capture_snapshot(db, aid, sample, S.settings_of(cfg), 1446)
        post['open'] = False
        capture_snapshot(db, aid, sample, S.settings_of(cfg), 1450)
        from rotation_review_scenario import record_shift
        record_shift(db, aid, (date.today() - timedelta(days=2)).isoformat())
        operator = db.query(Employee).filter_by(employee_no='9710040').one()
        db.add(T.RotationEvent(attraction_id=aid, work_date=today, minute=498, actor_type='system',
                               actor_name='系统', event_type='forecast_timeout', employee_no='9710000', line='A',
                               detail_json=S._dumps({'at':498, 'deadlineAt':498})))
        db.add(T.RotationEvent(attraction_id=aid, work_date=today, minute=500, actor_type='employee',
                               actor_id=operator.id, actor_name=operator.name, event_type='pool_move',
                               employee_no='9710000', line='A', detail_json=S._dumps({
                                   'pool':'rest', 'endedException':{'at':498},
                               })))
        S.set_sim_clock(cfg, today, 600, paused=True)

import uvicorn
uvicorn.run(app, host='127.0.0.1', port=int(sys.argv[1]), log_level='warning')
