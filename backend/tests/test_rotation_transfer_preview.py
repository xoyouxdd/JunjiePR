from copy import deepcopy
import json

import pytest

from app.rotation import forecast as F
from app.rotation import service as S
from app.rotation.models import RotationEvent, RotationSegment, RotationSnapshot
from app.rotation.transfer_preview import preview, payload, reference_positions, project
from test_rotation_forecast import fixture
from test_rotation_forecast_api import DAY, current, rotation, board, act, person


def setup():
    eng = fixture((5, 3))
    eng.line('A')['sortAt'] = 540
    eng.line('B')['sortAt'] = 545
    for p in eng.P.values():
        if p['state'] == 'onpost': p['continuousStart'] = 570
    eng.P['A4']['continuousStart'] = 420
    return eng, dict(line='A', post_key='A4', target_line='B')


def test_old_tail_moved_to_head_reports_delay_and_recommends_tail():
    eng, body = setup()
    before = deepcopy(eng.d)
    result = preview(eng, {**body, 'target_i': 0}, 600)
    moved = next(r for r in result['impacts'] if r['pid'] == 'A4')
    assert (moved['minutes'], moved['beforePushes'], moved['afterPushes'], moved['delta']) == (180, 1, 4, 3)
    assert result['recommendedIndex'] == 3
    assert result['selectedIndex'] == 0  # Advice never overrides a manual choice.
    assert result['before']['rest'][0]['pid'] == 'A4'
    assert result['after']['rest'][0]['pid'] == 'A3'
    assert len(result['impacts']) == 8  # Both lines, not only the moved worker.
    assert eng.d == before and eng.h.events == []


def test_recommendation_also_accounts_for_receiving_line_and_young_head():
    eng, body = setup()
    eng.P['B0']['continuousStart'] = 300
    result = preview(eng, {**body, 'post_key': 'A0'}, 600)
    assert result['recommendedIndex'] == result['selectedIndex'] == 0
    assert not any(r['delta'] > 0 for r in result['impacts'])


def test_reference_pushes_include_vacancies_without_resetting_any_clock():
    eng, _ = setup()
    eng.line('A')['posts'][0]['occ'] = None
    rows = reference_positions(eng, {'A'}, 600)
    assert rows['A4']['pushes'] == 2
    assert rows['A1']['pushes'] == 5


def test_unknown_continuous_time_falls_back_or_displays_unverified():
    eng, body = setup()
    eng.P['A4'].pop('continuousStart')
    result = preview(eng, body, 600)
    assert next(r for r in result['impacts'] if r['pid'] == 'A4')['minutes'] == 165
    eng.P['A4'].pop('lineStart')
    result = preview(eng, body, 600)
    assert next(r for r in result['impacts'] if r['pid'] == 'A4')['minutes'] is None
    json.dumps(result, allow_nan=False)


def test_no_invented_arrivals_and_special_exit_is_not_reported_as_rest():
    eng, body = setup()
    for i in range(4): eng.P[f'new{i}']['manualPaused'] = True
    result = preview(eng, body, 600)
    assert result['before']['crewCount'] == 0 and result['after']['rest'] == []
    eng.P['new0']['manualPaused'] = False
    eng.P['A4']['end'] = 600
    result = preview(eng, {**body, 'target_i': 0}, 600)
    assert result['before']['departures'][0]['outcome'] == 'done'
    assert result['before']['rest'] == []


def test_projection_is_bounded_and_never_moves_backwards(monkeypatch):
    from app.rotation import transfer_preview as T
    eng, _ = setup()
    monkeypatch.setattr(T, 'SIMULATION_LIMIT', 2)
    result = project(eng, ['new0', 'new1', 'new2'], 600)
    assert result['crewCount'] == 2 and result['limited']
    assert len(result['departures']) == 2


def test_preview_for_inactive_target_keeps_source_impact_and_rechecks_worker_outcome():
    eng, body = setup()
    eng.line('B')['active'] = False
    eng.S['lateShiftsByDay'] = {eng.d['date']: []}
    worker = eng.P['A4']
    worker['end'] = 601
    boundary = next(now for now in range(500, 602) if F.finishes_on_exit(eng, worker, now))
    pending = preview(eng, body, boundary - 1 / 60)
    done = preview(eng, body, boundary)
    assert pending['snapshot'] == done['snapshot'] and pending['digest'] != done['digest']
    assert pending['recommendedIndex'] is None and pending['selectedIndex'] == 3
    assert pending['effect'] == {'targetActive': False, 'postStatus': 'wait_line', 'openAt': None,
                                 'workerName': 'A4', 'workerOutcome': 'pending'}
    assert done['effect']['workerOutcome'] == 'done'
    assert {r['pid']: r['delta'] for r in pending['impacts']} == {f'A{i}': -1 for i in range(4)}
    assert eng.P['A4']['state'] == 'onpost' and eng.h.events == []


def test_preview_endpoint_builder_is_read_only_and_stale_snapshot_refused(current):
    initial = board(current)
    act(current, {'action': 'rename_post', 'post_key': initial['lines'][0]['posts'][0]['key'], 'name': 'A入口'})
    day = board(current)
    body = dict(line='A', post_key=day['lines'][0]['posts'][0]['key'], target_line='B', expected_snapshot=day['forecastSnapshot'])
    with current.factory() as db:
        def counts(): return [db.query(model).count() for model in (RotationEvent, RotationSegment, RotationSnapshot)]
        before = counts()
        result = payload(db, current.attraction_id, body)
        assert counts() == before and not db.dirty and not db.new
    assert board(current)['forecastSnapshot'] == day['forecastSnapshot']
    assert board(current)['lines'] == day['lines']
    # A preview token cannot authorize a different insertion position.
    with pytest.raises(S.ConfirmationConflict):
        act(current, {**body, 'action': 'post_transfer', 'target_i': (result['selectedIndex'] + 1) % 3, 'expected_preview': result['digest']})
    assert board(current)['lines'] == day['lines']
    with current.factory() as db:
        assert counts() == before
    act(current, {**body, 'action': 'post_transfer', 'target_i': result['selectedIndex'], 'expected_preview': result['digest']})
    with current.factory() as db, pytest.raises(S.ConfirmationConflict):
        payload(db, current.attraction_id, body)


def test_old_preview_stays_stale_after_an_inactive_post_returns_to_its_original_position(current):
    for line in ('A', 'B'):
        act(current, {'action': 'line', 'line': line, 'active': False})
    data = board(current)
    act(current, {'action': 'post_create', 'line': 'A', 'i': 2, 'name': '移岗版本验证',
                  'openAt': '10:30:00', 'expected_snapshot': data['forecastSnapshot']})
    old = board(current)
    key = old['lines'][0]['posts'][2]['key']

    def confirmed_body(source, target, data):
        body = dict(line=source, target_line=target, target_i=2, post_key=key,
                    expected_snapshot=data['forecastSnapshot'])
        with current.factory() as db:
            result = payload(db, current.attraction_id, body)
        return {**body, 'action': 'post_transfer', 'expected_preview': result['digest']}

    first = confirmed_body('A', 'B', old)
    act(current, first)
    act(current, confirmed_body('B', 'A', board(current)))
    restored = board(current)
    assert restored['lines'] == old['lines']
    assert restored['forecastSnapshot'] != old['forecastSnapshot']
    for body in (first, {**first, 'expected_snapshot': restored['forecastSnapshot']}):
        with pytest.raises(S.ConfirmationConflict):
            act(current, body)
    assert board(current)['forecastSnapshot'] == restored['forecastSnapshot']
    with current.factory() as db:
        assert db.query(RotationEvent).filter_by(event_type='post_transfer').count() == 2


def test_confirmation_rechecks_persons_pending_to_done_boundary_and_writes_one_source_segment(current):
    act(current, {'action': 'line', 'line': 'B', 'active': False})
    key = board(current)['lines'][0]['posts'][0]['key']
    act(current, {'action': 'rename_post', 'post_key': key, 'name': '下班边界移岗'})
    with current.factory() as db, S.transaction(db):
        cfg = S.load_config(db, current.attraction_id)
        cfg.settings_json = json.dumps({**S.settings_of(cfg), 'lateShiftsByDay': {DAY: []}})
        row = S.day_row(db, current.attraction_id, DAY)
        state = S.day_state(row)
        state['persons']['1']['end'] = 631
        for p in state['persons'].values():
            if p['state'] in {'rest', 'ready', 'meal'}:
                p['manualPaused'] = True
        eng, _ = S.engine_for(db, cfg, row, state)
        F.plan(eng, 600)
        S.save_day(db, row, state)

    data = board(current)
    body = dict(line='A', target_line='B', target_i=0, post_key=key, expected_snapshot=data['forecastSnapshot'])
    with current.factory() as db:
        pending = payload(db, current.attraction_id, body)
    assert pending['effect']['workerOutcome'] == 'pending'
    with current.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, current.attraction_id), DAY, 601, paused=True)
    with pytest.raises(S.ConfirmationConflict, match='移岗预览已变化'):
        act(current, {**body, 'action': 'post_transfer', 'expected_preview': pending['digest']})
    assert person(current, '1')['state'] == 'onpost'

    with current.factory() as db:
        done = payload(db, current.attraction_id, body)
    assert done['effect']['workerOutcome'] == 'done'
    confirmed = {**body, 'action': 'post_transfer', 'expected_preview': done['digest']}
    assert act(current, confirmed)['executed']
    with pytest.raises(S.ConfirmationConflict):
        act(current, confirmed)
    assert person(current, '1')['state'] == 'done'
    with current.factory() as db:
        segments = db.query(RotationSegment).filter_by(employee_no='1').all()
        assert [(s.line, s.start_min, s.end_min) for s in segments] == [('A', 435, 601)]
        assert db.query(RotationEvent).filter_by(event_type='post_transfer').count() == 1
