"""101 waiting-exit priority, fresh routes and unchanged line clocks."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
import pytest

from app.rotation import forecast as F, mode101, service as S
from app.rotation.engine import ActionError
from app.rotation.models import RotationEvent
from test_rotation_forecast import fixture
from test_rotation_forecast_api import current, rotation, board, person, act


def waiting(eng, line, index=0):
    post = eng.line(line)['posts'][index]
    post['mode101'] = {'phase': 'return', 'target': None}
    return post


def depart(eng, pid, now=600):
    task = F.task_view(eng, eng.P[pid], now)
    return F.execute(eng, pid, now, 'test', expected_line=task['line'],
                    expected_route=task['routeSignature'], expected_kind=task['kind'])


@pytest.mark.parametrize('counts', [(3, 5, 2), (5, 3, 2)])
def test_waiting_exits_precede_ordinary_push_and_compare_headers_before_line_length(counts):
    eng = fixture(counts)
    waiting(eng, 'A'); waiting(eng, 'B')
    eng.line('A').update(sortAt=540, previousSortAt=535)
    eng.line('B').update(sortAt=530, previousSortAt=525)
    eng.line('C')['sortAt'] = 100  # Ordinary line is older, but the pending exits go first.
    original = deepcopy(eng.d)
    F.plan(eng, 600)
    assert [eng.P[f'new{i}']['assign']['line'] for i in (0, 1)] == ['B', 'A']
    assert all(eng.P[f'new{i}']['assign']['kind'] == 'mode101_exit' for i in (0, 1))
    assert eng.d['lines'] == original['lines']  # Planning is read-only for real positions/clocks.
    depart(eng, 'new0')
    assert eng.P['B0']['state'] == 'pending'
    assert eng.line('B')['posts'][1:] == original['lines'][1]['posts'][1:]
    assert eng.P['new0']['entrySortAt'] == 530
    assert (eng.line('B')['sortAt'], eng.line('B')['previousSortAt']) == (530, 525)


@pytest.mark.parametrize('index,count', [(0, 1), (0, 3), (1, 3), (2, 3)])
def test_releasing_waiting_worker_at_head_middle_or_tail_never_changes_either_clock(index, count):
    eng = fixture((count,))
    slot = waiting(eng, 'A', index)
    eng.line('A').update(sortAt=530, previousSortAt=520)
    old = deepcopy(eng.line('A')['posts'])
    pid = slot['occ']
    F.plan(eng, 600)
    assert eng.P['new0']['assign']['target'] == pid
    depart(eng, 'new0')
    assert slot['occ'] == 'new0' and 'mode101' not in slot
    assert eng.P[pid]['state'] == 'pending'
    assert [p for i, p in enumerate(eng.line('A')['posts']) if i != index] == [p for i, p in enumerate(old) if i != index]
    assert (eng.line('A')['sortAt'], eng.line('A')['previousSortAt']) == (530, 520)


def test_multiple_waiting_posts_on_one_line_are_each_released_once_without_advancing_virtual_clock():
    eng = fixture((3, 2))
    waiting(eng, 'A', 0); waiting(eng, 'A', 1); waiting(eng, 'B')
    eng.line('A')['sortAt'] = 500
    eng.line('B')['sortAt'] = 510
    F.plan(eng, 600)
    assert [(eng.P[f'new{i}']['assign']['line'], eng.P[f'new{i}']['assign']['target']) for i in range(3)] == [
        ('A', 'A0'), ('A', 'A1'), ('B', 'B0')]
    for i in range(3): depart(eng, f'new{i}')
    assert [eng.P[pid]['state'] for pid in ('A0', 'A1', 'B0')] == ['pending'] * 3
    assert eng.line('A')['sortAt'] == 500 and eng.line('B')['sortAt'] == 510


def test_single_post_line_virtual_clock_remains_old_until_a_subsequent_normal_push():
    eng = fixture((1, 1))
    waiting(eng, 'A'); waiting(eng, 'B')
    eng.line('A')['sortAt'] = 500
    eng.line('B')['sortAt'] = 510
    F.plan(eng, 600)
    assert [eng.P[f'new{i}']['assign']['line'] for i in range(4)] == ['A', 'B', 'A', 'B']
    assert [eng.P[f'new{i}']['assign']['kind'] for i in range(4)] == ['mode101_exit', 'mode101_exit', 'push', 'push']


def test_fixed_or_non_exit_101_posts_do_not_gain_exit_priority():
    eng = fixture((3, 2))
    eng.line('A')['posts'][0]['mode101'] = {'phase': 'fixed', 'target': None}
    eng.line('B')['posts'][0]['mode101'] = {'phase': 'return', 'target': 'B1'}
    F.plan(eng, 600)
    assert all(p['assign']['kind'] != 'mode101_exit' for p in eng.P.values() if p.get('assign'))


def test_sick_relief_keeps_its_existing_priority():
    eng = fixture((3, 3))
    waiting(eng, 'A')
    eng.P['B1']['requestedExit'] = 'sick'
    F.plan(eng, 600)
    assert eng.P['new0']['assign']['kind'] == 'sick'
    assert eng.P['new1']['assign']['kind'] == 'mode101_exit'


def test_waiting_exit_compares_line_clock_even_when_the_worker_is_not_at_the_head():
    eng = fixture((3, 3))
    waiting(eng, 'A', 0); waiting(eng, 'B', 2)
    eng.line('A')['sortAt'] = 540
    eng.line('B')['sortAt'] = 530
    F.plan(eng, 600)
    assert eng.P['new0']['assign']['line'] == 'B'


def test_priority_never_bypasses_the_incoming_workers_rest_end():
    from app.rotation.engine import ActionError
    eng = fixture((1,))
    waiting(eng, 'A')
    eng.P['new0']['readyAt'] = 610
    F.plan(eng, 600)
    before = deepcopy(eng.d['lines'])
    with pytest.raises(ActionError, match='餐休'):
        F.execute(eng, 'new0', 600, 'test', expected_line='A')
    assert eng.d['lines'] == before


def test_waiting_exit_keeps_seven_relief_owner_and_completion_history():
    eng = fixture((1,))
    waiting(eng, 'A')
    eng.P['A0'].update(start=420, flags=['7点岗'])
    eng.d['push7History'] = {'new0': (5, eng.d['date'], 500), 'new1': (0, '', 0),
                             'new2': (6, eng.d['date'], 500), 'new3': (7, eng.d['date'], 500)}
    F.plan(eng, 600)
    assert eng.P['new1']['assign']['kind'] == 'push7'
    assert F.confirmation_plan(eng, 'new1', 600)[0]['kind'] == 'push7'
    depart(eng, 'new1')
    assert eng.P['A0']['push7Completion']['owner'] == 'new1'
    assert eng.P['A0']['sevenReplaced']
    assert eng.line('A')['sortAt'] == 435


def test_waiting_exit_preserves_scheduled_absence_destination():
    eng = fixture((1,))
    waiting(eng, 'A')
    eng.P['A0']['absences'] = [{'start': 605, 'end': 650, 'label': '任务', 'done': False}]
    F.plan(eng, 600)
    depart(eng, 'new0')
    assert eng.P['A0']['state'] == 'away' and eng.P['A0']['away']['until'] == 650
    assert eng.line('A')['sortAt'] == 435


@pytest.mark.parametrize('exit_kind,state_after', [('sick', 'sick'), ('out', 'away'), ('end', 'done')])
def test_waiting_exit_keeps_real_sick_away_and_shift_end_outcomes(exit_kind, state_after):
    eng = fixture((1,))
    waiting(eng, 'A')
    if exit_kind == 'end': eng.P['A0']['end'] = 600
    else: eng.P['A0']['requestedExit'] = exit_kind
    F.plan(eng, 600)
    depart(eng, 'new0')
    assert eng.P['A0']['state'] == state_after
    assert eng.line('A')['sortAt'] == 435


def test_manual_push_cannot_override_waiting_exit_clock_preservation():
    eng = fixture((1,))
    waiting(eng, 'A')
    eng.line('A').update(sortAt=530, previousSortAt=520)
    F.manual_place(eng, 'new0', 'A', 0, 'push', 600, 'supervisor', update_sort_time=True)
    assert eng.P['A0']['state'] == 'pending'
    assert (eng.line('A')['sortAt'], eng.line('A')['previousSortAt']) == (530, 520)


def test_ending_101_refreshes_tasks_and_changed_route_requires_reconfirmation(current):
    date = board(current)['date']
    with current.factory() as db, S.transaction(db):
        cfg = S.load_config(db, current.attraction_id)
        row = S.day_row(db, current.attraction_id, date)
        state = S.day_state(row)
        state['lines'][0]['posts'][0]['name'] = '塔台'
        state['lines'][1]['posts'][0]['name'] = '塔台协助'
        state['lines'][0].update(sortAt=500, previousSortAt=490)
        state['lines'][1].update(sortAt=550, previousSortAt=540)
        eng, _ = S.engine_for(db, cfg, row, state)
        mode101.toggle(eng, True, 600, 'test')
        eng.line('B')['posts'][0]['mode101']['target'] = None
        F.plan(eng, 600)
        S.save_day(db, row, state)
    old = person(current)['task']
    assert old['line'] == 'A' and old['kind'] == 'push'
    day = board(current)
    act(current, {'action': 'mode101', 'on': False, 'expected_snapshot': day['forecastSnapshot']})
    new = person(current)
    assert new['task']['kind'] == 'mode101_exit' and new['task']['line'] == 'B'
    before = board(current)['lines']
    body = {'action': 'depart', 'pid': '5', 'confirmation_token': new['confirmationTokens']['depart'],
            'expected_line': old['line'], 'expected_route': old['routeSignature'], 'expected_kind': old['kind']}
    changed = act(current, body)
    assert changed['line_changed'] and board(current)['lines'] == before
    task = changed['task']
    body.update(expected_line=task['line'], expected_route=task['routeSignature'], expected_kind=task['kind'])
    result = act(current, body)
    assert result['executed'] and person(current, '3')['state'] == 'pending'
    after = board(current)['lines']
    assert [(l['sortAt'], l.get('previousSortAt')) for l in after] == [(l['sortAt'], l.get('previousSortAt')) for l in before]
    assert act(current, body)['duplicate'] and board(current)['lines'] == after


def towers(r, *, preparing=False):
    day = board(r)['date']
    with r.factory() as db, S.transaction(db):
        row = S.day_row(db, r.attraction_id, day)
        state = S.day_state(row)
        for line, name in zip(state['lines'], ('塔台', '塔协')):
            line['posts'][0]['name'] = name
        if preparing:
            state['persons']['3'].update(start=430, end=625)
        eng, _ = S.engine_for(db, S.load_config(db, r.attraction_id), row, state)
        F.plan(eng, 600)
        S.save_day(db, row, state)
    act(r, {'action': 'mode101', 'on': True, 'expected_snapshot': board(r)['forecastSnapshot']})
    return board(r)


def confirm_route(r, pid='5'):
    p = person(r, pid)
    task = p['task']
    return dict(action='depart', pid=pid, expected_line=task['line'], expected_kind=task['kind'],
                expected_route=task['routeSignature'], confirmation_token=p['confirmationTokens']['depart'])


@pytest.mark.parametrize('index,pid', [(0, '1'), (1, '3')])
def test_fixed_101_away_is_direct_handoff_then_stays_fixed(current, index, pid):
    day = towers(current)
    line = day['lines'][index]
    slot, other = line['posts']
    act(current, dict(action='mode101_target', post_key=slot['key'], target_post_key=other['key'],
                      expected_snapshot=day['forecastSnapshot']))
    before = board(current)
    old = confirm_route(current)
    act(current, dict(action='away', pid=pid, expected_snapshot=before['forecastSnapshot'], reason='外出支援'))
    assert person(current, pid)['state'] == 'onpost' and person(current, pid)['pendingAwayRequest']
    assert board(current)['lines'] == before['lines']
    task = person(current)['task']
    assert task['kind'] == 'out' and task['entryPost'] == slot['name']
    assert task['departures'] == [{'pid': pid, 'outcome': 'away'}]
    assert [step['pid'] for step in task['routes']] == ['5', pid]
    assert act(current, old)['line_changed']
    body = confirm_route(current)
    assert act(current, body)['executed']
    after = board(current)
    updated = after['lines'][index]
    replacement = updated['posts'][0]
    assert after['mode101Active'] and replacement['occ'] == '5'
    assert replacement['mode101'] == {'phase': 'fixed', 'target': slot['key']}
    assert updated['posts'][1] == other and updated['sortAt'] == line['sortAt']
    assert after['lines'][1-index] == day['lines'][1-index]
    assert person(current, pid)['state'] == 'away'
    with current.factory() as db:
        row = S.day_row(db, current.attraction_id, day['date'])
        assert S.day_state(row)['persons'][pid]['away']['manual']['reason'] == '外出支援'
    assert act(current, body)['duplicate'] and board(current)['lines'] == after['lines']


def test_103_preparing_worker_goes_home_before_another_waiting_exit(current):
    day = towers(current, preparing=True)
    a, b = day['lines']
    for line, target in ((a, None), (b, b['posts'][1]['key'])):
        act(current, dict(action='mode101_target', post_key=line['posts'][0]['key'], target_post_key=target,
                          expected_snapshot=board(current)['forecastSnapshot']))
    assert person(current, '3')['preparing'] == '推下班'
    act(current, dict(action='mode101', on=False, expected_snapshot=board(current)['forecastSnapshot']))
    before = board(current)
    assert not before['mode101Active'] and person(current, '3')['state'] == 'onpost'
    assert mode101.waiting_exit(before['lines'][1]['posts'][0])
    task = person(current)['task']
    assert task['kind'] == 'off' and task['entryPost'] == '塔协'
    assert [m['pid'] for m in task['routes']] == ['5', '3']
    assert task['departures'] == [{'pid': '3', 'outcome': 'done'}]
    assert act(current, confirm_route(current))['executed']
    assert person(current, '3')['state'] == 'done' and not person(current, '3')['task']
    after = board(current)
    assert after['lines'][0] == before['lines'][0]
    assert after['lines'][1]['posts'][0]['occ'] == '5' and not after['lines'][1]['posts'][0]['mode101']
    assert after['lines'][1]['posts'][1] == b['posts'][1]
    assert after['lines'][1]['sortAt'] == b['sortAt']


def test_only_fixed_101_post_away_is_available_once_and_keeps_clock():
    eng = fixture((1,))
    line = eng.line('A')
    line['posts'][0]['name'] = '塔台协助'
    line.update(sortAt=555, previousSortAt=520)
    mode101.toggle(eng, True, 599, 'test')
    F.tick(eng, 599)
    assert eng.d['forecastPausedAt'] == 599
    eng.P['A0'].update(requestedExit='out', requestedAway={'manual': {'requestId': 'r'}})
    F.tick(eng, 600)
    assert 'forecastPausedAt' not in eng.d
    assert [p['pid'] for p in eng.P.values() if p.get('assign')] == ['new0']
    assert F.can_depart(eng, eng.P['new0'], 600)
    depart(eng, 'new0')
    assert (line['sortAt'], line['previousSortAt']) == (555, 520)
    assert not any(p.get('assign') for p in eng.P.values()) and mode101.fixed(line['posts'][0])
    assert eng.P['A0']['state'] == 'away'


def test_101_manual_swaps_include_other_tower_and_pool_after_request(current):
    day = towers(current)
    a, b = [line['posts'][0] for line in day['lines']]
    def swap(pid):
        act(current, dict(action='mode101_swap', post_key=a['key'], pid=pid,
                          expected_snapshot=board(current)['forecastSnapshot']))
    swap('3')
    switched = board(current)
    assert switched['mode101Active']
    assert [line['posts'][0]['occ'] for line in switched['lines']] == ['3', '1']
    assert [line['posts'][0]['mode101']['target'] for line in switched['lines']] == [a['key'], b['key']]
    act(current, dict(action='away', pid='3', expected_snapshot=switched['forecastSnapshot']))
    with pytest.raises(ActionError, match='取消等待接替'):
        swap('2')
    assert person(current, '3')['pendingAwayRequest']
    swap('5')
    assert person(current, '3')['state'] == 'away'
    assert person(current)['state'] == 'onpost'
    after = board(current)
    assert after['mode101Active'] and after['lines'][0]['posts'][0]['occ'] == '5'
    assert mode101.fixed(after['lines'][0]['posts'][0])


def test_101_cancel_is_scoped_and_a_stale_route_cannot_relieve(current):
    day = towers(current)
    request = dict(action='away', pid='1', expected_snapshot=day['forecastSnapshot'])
    for role in ('member', 'screen'):
        with pytest.raises(ActionError):
            act(current, request, SimpleNamespace(kind=role, member_employee_no='1'))
    with pytest.raises(S.ConfirmationConflict):
        act(current, dict(action='away', pid='1'))
    assert board(current)['forecastSnapshot'] == day['forecastSnapshot']
    act(current, request)
    p = person(current, '1')
    old = confirm_route(current)
    context = dict(date=day['date'], state='onpost', readyAt=p['readyAt'],
                   sequence=p.get('confirmationSequence', 0), line='A', postIndex=0)
    cancel = dict(action='cancel_pending_away', pid='1', person_context=context,
                  expected_request=p['pendingAwayRequest'])
    with pytest.raises(S.ConfirmationConflict):
        act(current, {**cancel, 'expected_request': 'old'})
    act(current, cancel)
    assert act(current, old)['line_changed']
    assert board(current)['lines'] == day['lines'] and not person(current, '1').get('requestedExit')
    act(current, {**request, 'expected_snapshot': board(current)['forecastSnapshot']})
    with pytest.raises(S.ConfirmationConflict):
        act(current, cancel)
    assert person(current, '1')['pendingAwayRequest'] != cancel['expected_request']


def test_101_duplicate_departure_concurrently_relieves_exactly_one_person(current):
    day = towers(current)
    act(current, dict(action='away', pid='3', expected_snapshot=day['forecastSnapshot']))
    request = confirm_route(current)
    barrier = Barrier(8)
    def confirm(_):
        barrier.wait(timeout=10)
        return act(current, request)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(confirm, range(8)))
    assert sum(bool(r.get('executed')) for r in results) == 1
    assert sum(bool(r.get('duplicate')) for r in results) == 7
    assert person(current, '3')['state'] == 'away'
    assert board(current)['lines'][1]['posts'][0]['occ'] == '5'
    with current.factory() as db:
        assert db.query(RotationEvent).filter_by(employee_no='5', event_type='depart').count() == 1


@pytest.mark.parametrize('ending', [True, False])
def test_101_manual_away_keeps_original_worker_until_relief_even_across_103(current, ending):
    day = towers(current)
    act(current, dict(action='away', pid='1', expected_snapshot=day['forecastSnapshot']))
    if ending:
        act(current, dict(action='mode101', on=False, expected_snapshot=board(current)['forecastSnapshot']))
    with current.factory() as db:
        views = [S.member_payload(db, current.attraction_id, '5')['person'],
                 next(p for p in S.screen_payload(db, current.attraction_id)['day']['persons'] if p['pid'] == '5')]
    for view in views:
        assert view['task']['entryPost'] == '塔台' and view['task']['departures'] == [{'pid': '1', 'outcome': 'away'}]
    assert person(current, '1')['state'] == 'onpost'
    assert act(current, confirm_route(current))['executed']
    slot = board(current)['lines'][0]['posts'][0]
    assert slot['occ'] == '5' and bool(slot['mode101']) == (not ending)
    assert person(current, '1')['state'] == 'away'


@pytest.mark.parametrize('ending', [True, False])
def test_101_103_batch_preview_matches_direct_handoffs_without_moving_others(ending):
    from test_rotation_shift_batch import batch_fixture
    from app.rotation.batch_preview import project
    import json
    eng = batch_fixture((3, 2), 1)
    eng.S['lateShiftsByDay'] = {eng.d['date']: []}
    line = eng.line('B')
    slot = line['posts'][1]
    slot['name'] = '塔协'
    mode101.toggle(eng, True, 805, 'test')
    if ending:
        eng.P['B1']['end'] = 834
        mode101.toggle(eng, False, 809, 'test')
    else:
        eng.P['B1'].update(requestedExit='out', requestedAway={'manual': {'requestId': 'r'}})
    before = deepcopy(eng.d)
    preview = project(json.dumps(eng.d), eng.S, (810,))
    assert eng.d == before
    assert preview['late00']['postKey'] == slot['key']
    F.tick(eng, 809, advance_batches=True)
    assert eng.P['late00']['batchResult']['postKey'] == slot['key']
    assert eng.P['B1']['state'] == ('done' if ending else 'away')
    assert bool(slot.get('mode101')) == (not ending)
    assert line['posts'][0] == before['lines'][1]['posts'][0] and line['sortAt'] == 781
    assert eng.line('A') == before['lines'][0]


def test_101_held_worker_and_other_outcomes_still_protected(current):
    day = board(current)
    act(current, dict(action='post_hold', line='A', i=0, pid='1', on=True,
                      reason='持续定岗', expected_snapshot=day['forecastSnapshot']))
    day = towers(current)
    for action in (dict(action='away', pid='1'), dict(action='pool', pid='3', pool='away'),
                   dict(action='sick', pid='3'), dict(action='mode101_swap', pid='5', post_key=day['lines'][0]['posts'][0]['key'])):
        with pytest.raises(ActionError):
            act(current, {**action, 'expected_snapshot': day['forecastSnapshot']})
    assert board(current)['lines'] == day['lines']


def test_103_does_not_force_exit_before_preparation_or_for_late_shift():
    eng = fixture((3, 2))
    eng.S['lateShiftsByDay'] = {eng.d['date']: [435 * 60]}
    eng.P['A0'].update(start=430, end=626)
    eng.P['B0']['end'] = 615
    for line in eng.d['lines']:
        line['posts'][0]['name'] = '塔台'
    mode101.toggle(eng, True, 599, 'test')
    mode101.toggle(eng, False, 600, 'test')
    for line in eng.d['lines']:
        slot = line['posts'][0]
        assert mode101.returning(slot) and slot['mode101']['target'] == slot['key']


def test_101_away_with_no_candidates_invalidates_pre_request_swap(current):
    day = towers(current)
    with current.factory() as db, S.transaction(db):
        row = S.day_row(db, current.attraction_id, day['date'])
        state = S.day_state(row)
        eng, _ = S.engine_for(db, S.load_config(db, current.attraction_id), row, state)
        F.pool(eng, '5', 'pending', 600, 'test')
        S.save_day(db, row, state)
    before = board(current)
    stale = dict(action='mode101_swap', pid='5', post_key=before['lines'][0]['posts'][0]['key'],
                 expected_snapshot=before['forecastSnapshot'])
    act(current, dict(action='away', pid='1', expected_snapshot=before['forecastSnapshot']))
    assert board(current)['lines'] == before['lines']
    assert not any(p.get('canDepart') for p in board(current)['persons'])
    with pytest.raises(S.ConfirmationConflict):
        act(current, stale)
    assert person(current, '1')['state'] == 'onpost' and person(current, '1')['pendingAwayRequest']
    act(current, {**stale, 'expected_snapshot': board(current)['forecastSnapshot']})
    assert person(current, '1')['state'] == 'away'


def test_103_two_finishing_towers_use_off_duty_order_and_keep_sickness_first():
    eng = fixture((3, 2))
    eng.S['lateShiftsByDay'] = {eng.d['date']: []}
    a = eng.line('A')
    a.update(sortAt=530, previousSortAt=520)
    for i, name in enumerate(('塔台', '塔协')):
        a['posts'][i]['name'] = name
        eng.P[f'A{i}']['end'] = 625 - i
    eng.P['B1']['requestedExit'] = 'sick'
    mode101.toggle(eng, True, 599, 'test')
    mode101.toggle(eng, False, 600, 'test')
    F.plan(eng, 600)
    assert [eng.P[f'new{i}']['assign']['target'] for i in range(3)] == ['B1', 'A1', 'A0']
    for i in range(3):
        assert depart(eng, f'new{i}')['executed']
    assert eng.P['B1']['state'] == 'sick'
    assert [eng.P[pid]['state'] for pid in ('A0', 'A1')] == ['done', 'done']
    assert [slot['occ'] for slot in a['posts']] == ['new2', 'new1', 'A2']
    assert (a['sortAt'], a['previousSortAt']) == (530, 520)


def test_101_away_still_skips_the_tower_on_an_unrelated_vacancy_after_103():
    eng = fixture((3,))
    a = eng.line('A')
    a['posts'][0]['name'] = '塔台'
    mode101.toggle(eng, True, 599, 'test')
    eng.P['A0'].update(requestedExit='out', requestedAway={'manual': {'requestId': 'r'}})
    F.pool(eng, 'A2', 'other', 600, 'test')
    mode101.toggle(eng, False, 600, 'test')
    F.plan(eng, 600)
    assert eng.P['new0']['assign']['kind'] == 'vacancy'
    assert depart(eng, 'new0')['executed']
    assert a['posts'][0]['occ'] == 'A0'
    assert mode101.returning(a['posts'][0])
    assert eng.P['new1']['assign']['target'] == 'A0'
    assert depart(eng, 'new1')['executed'] and eng.P['A0']['state'] == 'away'
    assert a['posts'][0]['occ'] == 'new1'
