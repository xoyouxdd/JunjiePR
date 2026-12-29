"""Morning relief prefers the exact short shift within the existing eligible pool."""
import json
from types import SimpleNamespace

import pytest

from app.rotation import batch_preview, daily, forecast as F, forecast_service as API, service as S
from app.rotation.models import RotationEvent
from test_rotation_forecast import fixture, occupants
from test_rotation_forecast_api import DAY, act, board, parity_advance, rotation
from test_rotation_shift_batch import relief_with_preassigned_rest


def test_short_shift_precedes_history_in_draft_recommendations_and_added_slots(rotation):
    aid = rotation.attraction_id
    lines = [{'id': 'A', 'posts': [{'name': '迎宾'}]},
             {'id': 'B', 'standby': True, 'posts': [{'name': '快迎1'}, {'name': '小C'}, {'name': '铁马入口'}]}]
    shifts = {'1': '07:00-16:00', '2': '07:00-16:00', '3': '07:00-16:00', '4': '07:00-16:00',
              '5': '07:15-16:00', '6': '07:15-13:30', '7': '07:15-13:45',
              '8': '07:15-13:45', '9': '07:15-13:45'}
    roster = {'people': {pid: {'name': pid} for pid in shifts}, 'days': {DAY: shifts}, 'hours': {}}
    with rotation.factory() as db, S.transaction(db):
        S.load_config(db, aid).lines_json = json.dumps(lines)
        S.save_roster(db, aid, roster, scope='day', file_name='短班接替.xlsx', uploader_id=None, uploader_name='测试')
        for pid, minute in [('7', 434), ('7', 435), ('8', 436), ('9', 435)]:
            db.add(RotationEvent(attraction_id=aid, work_date='2026-10-03', minute=minute, event_type='depart',
                                 employee_no=pid, actor_type='employee', actor_name='测试',
                                 detail_json='{"purpose":"push7"}'))
    with rotation.factory() as db:
        S.do_draft_action(db, aid, 'test', {'action': 'draft_generate', 'date': DAY})
        row = S.day_row(db, aid, DAY)
        # All three exact short shifts have more completions than the other staff.
        assert S.day_state(row)['plan']['push7'] == ['9']
        daily.edit(db, aid, 'test', DAY, {'action': 'draft_line', 'line': 'B', 'active': True, 'revision': row.version})
        state = S.day_state(S.day_row(db, aid, DAY))
        assert state['plan']['push7'] == ['9', '8', '7', '5']
        assert state['plan']['push7Targets'] == {'9': '1', '8': '2', '7': '3', '5': '4'}
        assert db.query(RotationEvent).filter_by(work_date=DAY, event_type='depart').count() == 0


def test_added_line_keeps_other_pool_out_of_saved_and_dispatched_relief(rotation):
    aid = rotation.attraction_id
    lines = [{'id': 'A', 'posts': [{'name': '迎宾'}]},
             {'id': 'B', 'standby': True, 'posts': [{'name': '快迎1'}]}]
    shifts = {'1': '07:00-16:00', '2': '07:00-16:00', '3': '07:15-16:00',
              '4': '07:15-16:00', '5': '07:15-13:45', '6': '07:15-13:45'}
    roster = {'people': {pid: {'name': pid} for pid in shifts}, 'days': {DAY: shifts}, 'hours': {}}
    with rotation.factory() as db, S.transaction(db):
        S.load_config(db, aid).lines_json = json.dumps(lines)
        S.save_roster(db, aid, roster, scope='day', file_name='加开线路.xlsx', uploader_id=None, uploader_name='测试')
    with rotation.factory() as db:
        S.do_draft_action(db, aid, 'test', {'action': 'draft_generate', 'date': DAY})

        def edit(action, **args):
            revision = S.day_row(db, aid, DAY).version
            daily.edit(db, aid, 'test', DAY, dict(action=action, revision=revision, **args))

        edit('draft_list', kind='push7', targets=['1'], pids=['6'])
        edit('draft_person', pid='5', operation='pool', pool='other')
        edit('draft_line', line='B', active=True)
        payload = daily.day_payload(db, aid, DAY)
        assert payload['draft']['persons']['5']['plannedOther']
        assert payload['draft']['plan']['push7Targets'] == {'6': '1', '3': '2'}
        assert payload['push7_recommendations'] == [
            {'target': '1', 'candidate': '6'}, {'target': '2', 'candidate': '3'}]
        S.do_draft_action(db, aid, 'test', {'action': 'publish', 'date': DAY})
    parity_advance(rotation, 420)
    for p in board(rotation)['persons']:
        pid = p['pid']
        if pid in ('3', '4', '5', '6'):
            actor = SimpleNamespace(kind='employee', member_employee_no=pid, actor_id=None, name=pid)
            assert act(rotation, dict(action='batch_check_in', pid=pid,
                                      confirmation_token=p['confirmationTokens']['batch_check_in']), actor=actor)['executed']
    parity_advance(rotation, 434)
    with rotation.factory() as db:
        events = db.query(RotationEvent).filter_by(work_date=DAY, event_type='depart').all()
        assert sorted((e.employee_no, json.loads(e.detail_json)['target']) for e in events) == [('3', '2'), ('6', '1')]


@pytest.mark.parametrize('advance_batches', [True, False])
def test_other_pool_expires_at_shift_start_without_taking_opening_relief(advance_batches):
    eng = fixture((1,), now=433)
    eng.P['A0'].update(start=420, lineStart=420, flags=['7点岗'])
    # An older draft may already have saved the ineligible worker as the only replacement.
    eng.d['plan'].update(seven={'A#0': 'A0'}, push7=['new0'], push7Targets={'new0': 'A0'})
    for i in range(4):
        eng.P[f'new{i}'].update(state='other', readyAt=None)
    short = eng.P['new0']
    short.update(state='notyet', end=825, plannedOther=True, batchCheckedInFor=435)
    preview = F.shift_previews(eng, 433.99).get('new0')
    assert not preview or preview['departAt'] >= 450
    for now in (434, 435):
        F.tick(eng, now, advance_batches=advance_batches)
        assert occupants(eng) == ['A0'] and not eng.P['A0'].get('push7Completion')
    assert not short.get('plannedOther') and short['state'] == 'rest' and short['readyAt'] == 450
    assert not short.get('openingReliefTarget') and not F.push7_history(eng)


@pytest.mark.parametrize('blocked', [None, 'unsigned', 'paused', 'absence', 'seated'])
def test_short_shift_preview_and_batch_respect_binding_and_availability(blocked):
    eng = relief_with_preassigned_rest()
    short = eng.P['new2']
    short['end'] = 825
    eng.d['push7History'] = {'new2': (5, '2026-11-01', 434)}
    if blocked == 'unsigned':
        short.pop('batchCheckedInFor')
    elif blocked == 'paused':
        short['manualPaused'] = True
    elif blocked == 'absence':
        short['absences'] = [{'start': 435, 'end': 500, 'label': 'TR'}]
    elif blocked == 'seated':
        eng.d['plan']['crew']['C#0'] = 'new2'
    expected = 'new0' if blocked else 'new2'
    preview = F.shift_previews(eng, 433.99)
    assert preview[expected]['target'] == 'A0' and preview['new3']['target'] == 'B0'
    assert F.push7_history(eng) == eng.d['push7History']
    assert occupants(eng) == ['A0']
    for now in (434, 434, 435):
        F.tick(eng, now, advance_batches=True)
        assert occupants(eng) == [expected] and occupants(eng, 'B') == ['new3']
        assert (expected, 'batch') in API.notices(eng, now)
        assert API.batch_result_view(eng.P[expected]['batchResult'])['specialTasks'] == ['推7点']
        assert F.push7_history(eng)[expected] == (1 if blocked else 6, eng.d['date'], 434)
        assert len([event for event in eng.h.events if event[0] == 'depart']) == 2


def test_free_recommendation_and_live_replanning_only_prefer_eligible_exact_shift():
    eng = fixture((2,), now=450)
    eng.P['A1'].update(start=420, flags=['7点岗'])
    eng.d['plan']['seven'] = {'A#1': 'A1'}
    eng.d['push7History'] = {'new2': (4, '2026-11-01', 434)}
    for i in range(4):
        eng.P[f'new{i}'].update(state='notyet', readyAt=None)
    eng.P['new1']['end'] = 824
    eng.P['new2']['end'] = 825
    eng.P['new3'].update(start=440, end=825)
    assert F.opening_push7_candidates(eng, planned=True) == {'new2': 'A1'}
    assert F.opening_push7_candidates(eng, now=435) == {'new2': 'A1'}
    for i in range(4):
        eng.P[f'new{i}'].update(state='rest', readyAt=450)
    eng.P['new2']['readyAt'] = 451
    F.plan(eng, 450)
    assert eng.P['new0']['assign']['kind'] == 'push7'
    F.plan(eng, 451)
    assert eng.P['new2']['assign']['kind'] == 'push7'
    assert F.execute(eng, 'new2', 451, 'test', 'A')['executed']
    assert F.push7_history(eng)['new2'] == (5, eng.d['date'], 451)


@pytest.mark.parametrize('short_shifts, expected', [
    (('new3',), 'new3'),           # Exact shift outranks a lower historical count.
    (('new1', 'new3'), 'new3'),   # Within the same shift, fewer completions win.
    ((), 'new2'),                 # Other shifts still use history, then stable order.
])
def test_0729_batch_matches_released_hold_forecast_without_reordering_other_tasks(short_shifts, expected):
    eng = fixture((1, 1, 1, 1), now=433)
    eng.P['A0'].update(start=420, continuousStart=420, lineStart=420, flags=['7点岗'])
    eng.d['plan'].update(seven={'A#0': 'A0'}, push7=[], push7Targets={})
    for pid in ('new0', 'new1', 'new2', 'new3'):
        eng.P[pid].update(state='notyet', readyAt=None, batchCheckedInFor=435,
                          end=825 if pid in short_shifts else 960)
    eng.d['push7History'] = {'new1': (5, '2026-11-01', 434), 'new3': (4, '2026-11-01', 434)}
    eng.act_post_hold('A', 0, 'A0', True, '现场', 433, 'test')
    for now in (434, 435, 447):
        F.tick(eng, now, advance_batches=True)
    eng.act_post_hold('A', 0, 'A0', False, '', 448, 'test')
    eng.P['B0']['requestedExit'] = 'sick'
    F.tick(eng, 448, advance_batches=True)
    assert eng.P['new0']['assign']['kind'] == 'sick'
    assert eng.P[expected]['assign']['kind'] == 'push7'
    assert eng.P[expected]['assign']['target'] == 'A0'
    prior_count = F.push7_history(eng).get(expected, (0,))[0]
    remaining = [pid for pid in ('new1', 'new2', 'new3') if pid != expected]
    projection = batch_preview.project(json.dumps({**eng.d, 'lastTick': 448}), eng.S, (450,))
    assert projection[expected]['line'] == 'A'
    assert projection['new0']['line'] == 'B'
    for now in (449, 449, 450):
        F.tick(eng, now, advance_batches=True)
        for pid in ('new0', 'new1', 'new2', 'new3'):
            assert projection[pid]['postKey'] == eng.P[pid]['batchResult']['postKey']
        assert eng.P['A0']['push7Completion']['owner'] == expected
        assert eng.P[expected]['batchResult']['reportAt'] == 450
        assert F.push7_history(eng)[expected] == (prior_count + 1, eng.d['date'], 449)
        assert [(e[2], e[-1]['purpose']) for e in eng.h.events if e[0] == 'depart'] == [
            ('new0', 'sick'), (expected, 'push7'), (remaining[0], 'push'), (remaining[1], 'push')]
