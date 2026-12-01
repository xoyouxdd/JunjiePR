"""101 waiting-exit priority, fresh routes and unchanged line clocks."""
from copy import deepcopy
import pytest

from app.rotation import forecast as F, mode101, service as S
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
