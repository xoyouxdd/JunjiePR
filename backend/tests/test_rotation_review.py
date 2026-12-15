"""Manager replay and durable observations, using an isolated rotation database."""
from copy import deepcopy
import json

import pytest

from app.rotation import daily, forecast, observations, review, service as S
from app.rotation.namespace import tables_for
from test_rotation_forecast import fixture
from test_rotation_forecast_api import act, board, current, person
from test_rotation_transaction_boundaries import rotation, formal_rotation, DAY


def test_review_uses_only_saved_changes_and_tracks_post_across_lines(formal_rotation):
    r = formal_rotation
    eng = fixture((3, 2))
    eng.d['date'] = DAY
    eng.d['exceptionReports'] = [{'reason': 'private reason not part of review'}]
    eng.d['persons']['A0']['end'] = 1500
    with r.factory() as db, S.transaction(db):
        tables = tables_for(db)
        def capture(at):
            daily.capture_snapshot(db, r.attraction_id, eng.d, eng.S, at)
        capture(1438)
        post = eng.d['lines'][0]['posts'].pop(0)
        post['name'] = '改名后的入口'
        eng.d['lines'][1]['posts'].append(post)
        capture(1441.5)
        post['occ'] = None
        capture(1441.5)
        post['open'] = False
        capture(1442)
        db.flush()
        corrupted = tables.RotationSnapshot(attraction_id=r.attraction_id, work_date=DAY,
                                            minute=1443, fingerprint='bad', payload='bad')
        db.add(corrupted)
        db.flush()
        post.update(occ='A0', open=True)
        capture(1444)
        hooks = S.DbHooks(db, r.attraction_id, DAY)
        hooks.now = 1441.5
        hooks.log('manual_forecast_complete', 'system', 'A0', 'B', None,
                  {'moves': [{'pid': 'A0', 'from': 'A0', 'to': None}], 'reason':'private reason'})
    with r.factory() as db:
        result = review.payload(db, r.attraction_id, DAY)
        assert not (db.new or db.dirty or db.deleted)
        assert not db.query(tables.RotationDay).count()
        frames = result['frames']
        assert [f['at'] for f in frames] == [86280,86490,86490,86520,86580,86640]
        assert frames[0]['lines']['A'][0]['pid'] == 'A0'
        assert frames[1]['lines']['B'][-1]['key'] == 'A0'
        assert frames[1]['lines']['B'][-1]['name'] == '改名后的入口'
        assert frames[2]['lines']['B'][-1]['status'] == 'empty'
        assert frames[3]['lines']['B'][-1]['status'] == 'closed'
        assert frames[4]['missing'] and result['warnings']
        assert frames[5]['order'] == ['A','B'] and frames[5]['people']['A0'] == 'onpost'
        assert result['events'][0]['keys'] == ['A0']
        assert 'private reason' not in json.dumps(result)
        assert review.payload(db, r.attraction_id+1, DAY)['frames'] == []
        assert review.payload(db, r.attraction_id, '2026-09-01')['events'] == []
    with rotation_scope(r) as db:
        assert not review.payload(db, r.attraction_id, DAY)['frames']


def rotation_scope(r):
    db = r.factory()
    db.info['rotation_formal'] = False
    return db


def test_plans_missing_people_and_closed_posts_are_never_counted_as_open_gaps():
    eng = fixture()
    a=eng.d['lines'][0]['posts']
    eng.P['A0']['state']='notyet'
    a[1]['occ']='unrecorded'
    a[2]['open']=False
    assert [p['status'] for p in review.positions(eng.d, 600)['A']]==['planned','unknown','closed']
    eng.P['A0']['state']='onpost'
    eng.P['A0']['lineStart']=603
    scheduled = review.positions(eng.d, 600)['A'][0]
    assert scheduled['status']=='planned' and scheduled['effectiveAt']==603*60
    assert review.positions(eng.d, 603)['A'][0]['status']=='occupied'


def test_personal_departure_is_one_opportunity_even_on_retry(current):
    p=person(current)
    confirm={'action':'depart', 'pid':'5', 'expected_line':p['assign']['line'],
             'confirmation_token':p['confirmationTokens']['depart']}
    assert act(current,confirm)['executed']
    assert act(current,confirm)['duplicate']
    with current.factory() as db:
        events=tables_for(db).RotationEvent
        row=db.query(events).filter_by(event_type='depart',employee_no='5').order_by(events.id.desc()).first()
        detail=json.loads(row.detail_json)
        assert detail['observation']['outcome']=='confirmed'
        assert detail['observation']['eligibleAt']==600 and detail['observation']['deadlineAt']==601
        assert detail['observation']['participatingPosts']==2 and len(detail['moves'])==3
        assert db.query(events).filter_by(event_type='depart',employee_no='5',minute=600).count()==1


def test_timeout_evidence_and_recovery_are_distinct(current):
    with current.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db,current.attraction_id),DAY,601,paused=True)
    S.tick_attraction(current.attraction_id)
    act(current,{'action':'place','pid':'5','line':'A','i':0,'place_mode':'swap',
                 'expected_snapshot':board(current)['forecastSnapshot']},'主管')
    with current.factory() as db:
        events=tables_for(db).RotationEvent
        rows=db.query(events).filter(events.employee_no=='5', events.minute>=600).order_by(events.id).all()
        info=[json.loads(r.detail_json)['observation'] for r in rows
              if r.event_type in ('forecast_timeout','manual_forecast_complete')]
        assert [a['outcome'] for a in info]==['timeout','manual']
        assert info[0]['deadlineAt']==601 and info[0]['plannedLine']
        assert info[1]['eligibleAt'] is None


def test_capacity_is_transactional_and_skips_unobserved_buckets(formal_rotation):
    r=formal_rotation
    eng=fixture()
    eng.d['date']=DAY
    forecast.plan(eng,600)
    original=deepcopy(eng.d)
    with r.factory() as db:
        model=tables_for(db).RotationCapacitySample
        with pytest.raises(RuntimeError), S.transaction(db):
            observations.sample_capacity(db,r.attraction_id,eng,600)
            db.flush()
            raise RuntimeError('rollback')
        assert db.query(model).count()==0
        with S.transaction(db):
            observations.sample_capacity(db,r.attraction_id,eng,600.5)
            observations.sample_capacity(db,r.attraction_id,eng,604)
            observations.sample_capacity(db,r.attraction_id,eng,616)
        rows=db.query(model).order_by(model.minute).all()
        assert [x.minute for x in rows]==[600.5,616]
        info=json.loads(rows[0].detail_json)
        assert info['lines'][0]['staffed']==3 and info['lines'][0]['open']==3
        assert sorted(info['reserve'])==sorted(info['ready'])==['new0','new1','new2','new3']
        assert info['withRoute'] and info['settingsHash']
        assert eng.d==original
    with rotation_scope(r) as db:
        assert db.query(tables_for(db).RotationCapacitySample).count()==0


def test_capacity_collected_on_clock_crossing_without_user_activity(current):
    with current.factory() as db, S.transaction(db):
        cfg=S.load_config(db,current.attraction_id)
        S.set_sim_clock(cfg,DAY,605,paused=True)
    S.tick_attraction(current.attraction_id)
    observations.collect_capacity(current.factory, formal=False)
    S.tick_attraction(current.attraction_id)
    observations.collect_capacity(current.factory, formal=False)
    with current.factory() as db:
        T=tables_for(db)
        sample=db.query(T.RotationCapacitySample).filter_by(work_date=DAY,bucket=121).one()
        info=json.loads(sample.detail_json)
        assert sample.minute==605 and info['states']['exception']==1
        assert '5' not in info['reserve'] and not info['withRoute']


def test_confirmation_rest_and_clock_advance_do_not_touch_reporting_tables(current):
    from sqlalchemy import event

    with current.factory() as db:
        engine = db.get_bind()
    statements = []

    def trace(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())

    event.listen(engine, 'before_cursor_execute', trace)
    try:
        p = person(current)
        confirm = {'action': 'depart', 'pid': '5', 'expected_line': p['assign']['line'],
                   'confirmation_token': p['confirmationTokens']['depart']}
        assert act(current, confirm)['executed']
        assert act(current, confirm)['duplicate']
        waiting = next(q for q in board(current)['persons'] if q['state'] == 'pending')
        rest = {'action': 'arrive', 'pid': waiting['pid'], 'meal_choice': 'rest',
                'confirmation_token': waiting['confirmationTokens']['arrive']}
        assert act(current, rest)['executed']
        assert act(current, rest)['duplicate']
        with current.factory() as db, S.transaction(db):
            S.set_sim_clock(S.load_config(db, current.attraction_id), DAY, 605, paused=True)
        S.tick_attraction(current.attraction_id)
    finally:
        event.remove(engine, 'before_cursor_execute', trace)
    assert any('insert into rotation_events' in sql for sql in statements)
    assert not any('rotation_capacity_samples' in sql or 'rotation_analysis_days' in sql
                   for sql in statements)


def test_background_sampler_reads_committed_formal_state_without_publishing_a_board_update(formal_rotation):
    r = formal_rotation
    eng = fixture()
    eng.d.update(date=DAY, lastTick=600)
    original = S._dumps(eng.d)
    with r.factory() as db:
        T = tables_for(db)
        db.add(T.RotationDay(attraction_id=r.attraction_id, work_date=DAY, status='live',
                             version=7, state_json=original))
        db.commit()
    version = r.runtime.version
    observations.collect_capacity(r.factory)
    with r.factory() as db:
        day = db.query(T.RotationDay).filter_by(work_date=DAY).one()
        assert day.state_json == original and day.version == 7 and r.runtime.version == version
        assert db.query(T.RotationCapacitySample).filter_by(work_date=DAY, bucket=120).count() == 1
    with rotation_scope(r) as db:
        assert not db.query(tables_for(db).RotationCapacitySample).count()


def test_sample_insert_failure_cannot_cancel_a_live_timeout(current, caplog):
    from sqlalchemy import text

    aid = current.attraction_id
    with current.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, aid), DAY, 605, paused=True)
        db.execute(text("CREATE TRIGGER reject_sample BEFORE INSERT ON rotation_capacity_samples "
                        "BEGIN SELECT RAISE(ABORT,'sample unavailable'); END"))
    S.tick_attraction(aid)
    observations.collect_capacity(current.factory, formal=False)
    with current.factory() as db:
        T = tables_for(db)
        saved = json.loads(S.day_row(db, aid, DAY).state_json)
        assert saved['lastTick'] == 605
        assert saved['persons']['5']['state'] == 'exception'
        assert db.query(T.RotationEvent).filter_by(event_type='forecast_timeout', employee_no='5').count() == 1
        assert db.query(T.RotationCapacitySample).filter_by(bucket=121).count() == 0
    assert 'capacity sample' in caplog.text


def test_slow_capacity_worker_cannot_delay_confirmation_or_write_a_stale_sample(current, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    entered, release = Event(), Event()
    sample = observations.sample_capacity
    p = person(current)
    confirm = {'action': 'depart', 'pid': '5', 'expected_line': p['assign']['line'],
               'confirmation_token': p['confirmationTokens']['depart']}

    def blocked(*args):
        result = sample(*args)
        entered.set()
        assert release.wait(10)
        return result

    monkeypatch.setattr(observations, 'sample_capacity', blocked)
    with ThreadPoolExecutor(max_workers=2) as executor:
        background = executor.submit(observations.collect_capacity, current.factory, formal=False)
        try:
            assert entered.wait(5)
            assert executor.submit(act, current, confirm).result(timeout=5)['executed']
            assert act(current, confirm)['duplicate']
            assert person(current)['state'] == 'onpost'
            assert not background.done()
        finally:
            release.set()
        background.result(timeout=5)
    with current.factory() as db:
        T = tables_for(db)
        assert db.query(T.RotationCapacitySample).filter_by(bucket=120).count() == 0
        assert db.query(T.RotationEvent).filter_by(event_type='depart', employee_no='5').count() == 1
    observations.collect_capacity(current.factory, formal=False)
    with current.factory() as db:
        row = db.query(T.RotationCapacitySample).filter_by(bucket=120).one()
        assert '5' not in json.loads(row.detail_json)['ready']


@pytest.mark.parametrize('reader', ['review', 'analytics'])
def test_live_confirmation_finishes_while_history_is_still_reading(current, monkeypatch, reader):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.rotation import analysis_store, analytics

    # Use the same journal mode as the application, in the test database only.
    with current.factory() as db:
        assert db.connection().exec_driver_sql('PRAGMA journal_mode=WAL').scalar() == 'wal'
    entered, release = Event(), Event()
    module = review if reader == 'review' else analysis_store
    positions = module.positions

    def paused_read(*args):
        entered.set()
        assert release.wait(10)
        return positions(*args)

    def read():
        with current.factory() as db:
            if reader == 'review':
                result = review.payload(db, current.attraction_id, DAY)['frames']
            else:
                query = analytics.AnalysisRequest(period={'start': DAY, 'end': DAY})
                result = analytics.analyze(db, current.attraction_id, query)['coverage']
            assert result and not (db.new or db.dirty or db.deleted)

    p = person(current)
    confirm = {'action': 'depart', 'pid': '5', 'expected_line': p['assign']['line'],
               'confirmation_token': p['confirmationTokens']['depart']}
    monkeypatch.setattr(module, 'positions', paused_read)
    with ThreadPoolExecutor(max_workers=2) as executor:
        background = executor.submit(read)
        try:
            assert entered.wait(5)
            assert executor.submit(act, current, confirm).result(timeout=5)['executed']
            assert not background.done()
        finally:
            release.set()
        background.result(timeout=5)
    assert person(current)['state'] == 'onpost'
    assert act(current, confirm)['duplicate']


def test_failed_route_annotation_does_not_block_or_repeat_a_confirmation(current, monkeypatch, caplog):
    def unavailable(*args, **kwargs):
        raise ValueError('bad observation')

    p = person(current)
    confirm = {'action': 'depart', 'pid': '5', 'expected_line': p['assign']['line'],
               'confirmation_token': p['confirmationTokens']['depart']}
    monkeypatch.setattr(observations, 'route_context', unavailable)
    assert act(current, confirm)['executed']
    assert act(current, confirm)['duplicate']
    assert person(current)['state'] == 'onpost'
    with current.factory() as db:
        event = db.query(tables_for(db).RotationEvent).filter_by(event_type='depart', employee_no='5').one()
        detail = json.loads(event.detail_json)
        assert len(detail['moves']) == 3
        assert detail['observation']['outcome'] == 'confirmed'
        from app.rotation.analysis_store import reduce_day
        day = reduce_day(db, current.attraction_id, DAY, 'live')
        assert day['damaged'] and sum(r['kind'] == 'confirmed' for r in day['rows']) == 1
    assert 'route observation' in caplog.text


def test_break_evidence_keeps_confirmation_separate_from_adjustment(current):
    p=person(current)
    act(current, {'action':'depart', 'pid':'5','confirmation_token':p['confirmationTokens']['depart'],
                  'expected_line':p['assign']['line']})
    waiting=next(q for q in board(current)['persons'] if q['state']=='pending')
    pid=waiting['pid']
    act(current,{'action':'arrive','pid':pid,'confirmation_token':waiting['confirmationTokens']['arrive'],
                 'meal_choice':'rest'})
    with current.factory() as db:
        row=db.query(tables_for(db).RotationEvent).filter_by(event_type='pool_move',employee_no=pid,
                                                            minute=600).one()
        evidence=json.loads(row.detail_json)['observation']
        assert evidence['origin']=='confirmation' and evidence['downAt']==600
        assert evidence['readyAt']>600 and evidence['fromLine']==p['assign']['line']
        assert evidence['fromPost']
        item=next(e for e in review.payload(db, current.attraction_id, DAY)['events']
                  if e['type']=='pool_move' and e['pid']==pid and e['at']==36000)
        assert item['origin']=='confirmation' and item['post']==evidence['fromPost']
        assert item['lines']==[evidence['fromLine']]


@pytest.mark.parametrize('mode', ['swap', 'push'])
def test_cross_line_move_keeps_source_in_history_and_route_evidence(mode):
    eng=fixture((3, 3))
    forecast.manual_place(eng, 'A0', 'B', 1, mode, 601, '主管')
    complete=[event for event in eng.h.events if event[0]=='manual_forecast_complete']
    assert len(complete)==1
    detail=complete[0][-1]
    assert detail['moves'][0]=={'pid':'A0','from':'A0','to':'B1'}
    assert detail['fromLine']=='A' and detail['observation']['mode']==mode
    assert eng.line('B')['posts'][1]['occ']=='A0'
    if mode=='swap':
        assert detail['moves'][1]=={'pid':'B1','from':'B1','to':'A0'}
        assert eng.line('A')['posts'][0]['occ']=='B1'
    else:
        assert eng.line('A')['posts'][0]['occ'] is None
        assert detail['moves'][-1]['to'] is None


def test_samples_follow_review_when_clock_is_preserved_or_identity_is_uncertain(rotation):
    eng=fixture((3,3))
    eng.P['A0']['lineStart']=603
    eng.P['A1']['timingUnverified']=True
    eng.line('B')['posts'][0]['occ']='B1'
    with rotation.factory() as db, S.transaction(db):
        observations.sample_capacity(db,rotation.attraction_id,eng,600)
        db.flush()
        sample=json.loads(db.query(tables_for(db).RotationCapacitySample).one().detail_json)
        expected=review.positions(eng.d,600)
        assert [sum(p['status']=='occupied' for p in expected[lid]) for lid in ('A','B')]==[1,1]
        assert [line['staffed'] for line in sample['lines']]==[1,1]
        assert [line['unknown'] for line in sample['lines']]==[1,2]
        assert sample['lines'][0]['planned']==1


def test_capacity_has_no_duplicate_supply_during_unavailable_window(rotation):
    eng=fixture()
    forecast.plan(eng,600)
    eng.d['forecastPausedAt']=600
    with rotation.factory() as db, S.transaction(db):
        observations.sample_capacity(db,rotation.attraction_id,eng,600)
        db.flush()
        sample=json.loads(db.query(tables_for(db).RotationCapacitySample).one().detail_json)
        assert sample['paused'] and sample['ready'] and not sample['withRoute']


def test_operating_shift_raw_evidence_reconciles_with_manager_review(formal_rotation):
    from collections import Counter
    from rotation_review_scenario import record_shift

    r = formal_rotation
    with r.factory() as db, S.transaction(db):
        record_shift(db, r.attraction_id, DAY)
    with r.factory() as db:
        T = tables_for(db)
        events = db.query(T.RotationEvent).filter_by(work_date=DAY).order_by(T.RotationEvent.id).all()
        counts = Counter(json.loads(e.detail_json)['observation']['outcome'] for e in events
                         if e.event_type in ('depart', 'forecast_timeout', 'manual_forecast_complete'))
        assert counts == {'confirmed':5, 'timeout':1, 'manual':2}
        samples = db.query(T.RotationCapacitySample).filter_by(work_date=DAY).order_by(T.RotationCapacitySample.bucket).all()
        assert [s.minute for s in samples] == list(range(900, 936, 5))
        for sample in samples:
            observation = json.loads(sample.detail_json)
            assert len(observation['lines']) == 8
            assert sum(l['open'] for l in observation['lines']) == 39
            assert all(l['open'] == l['staffed'] + l['planned'] + l['unknown'] + l['empty']
                       for l in observation['lines'])
        # No five-minute sample intersects this short gap. The recorded transitions do.
        assert not any(l['empty'] for s in samples for l in json.loads(s.detail_json)['lines'])
        data = review.payload(db, r.attraction_id, DAY)
        history = [(f['at'], post['status']) for f in data['frames']
                   for post in f['lines'].get('D1', []) if post['key'] == 'D1-2']
        gap = history.index((923*60, 'empty'))
        assert history[gap+1] == (925*60, 'occupied')
        assert len([e for e in events if e.minute == 931]) == 2
        exchange, = [e for e in data['events'] if e['at'] == 931*60]
        assert exchange['type'] == 'review_exchange'
        assert set(exchange['lines']) == {'D1', 'B1'} and len(exchange['people']) == 2
        assert db.query(T.RotationEvent).filter_by(work_date=DAY).count() == len(events)
