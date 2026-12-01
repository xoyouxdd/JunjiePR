"""101 restoration/closure boundaries and the shared sort-clock decision."""

from app.rotation.commands import configure_mode101
from copy import deepcopy
import pytest

from app.rotation import forecast as F, mode101, service as S
from test_rotation_forecast import fixture
from test_rotation_forecast_api import current, rotation, board, person, act


def execute(eng, pid, now):
    F.plan(eng, now)
    task = F.task_view(eng, eng.P[pid], now)
    result = F.execute(eng, pid, now, 'test', expected_line=task['line'],
                       expected_kind=task['kind'], expected_route=task['routeSignature'])
    assert result['executed']
    return task


def test_two_returning_workers_do_not_transfer_a_shadow_marker_to_another_person():
    eng = fixture((4,), now=602)
    line = eng.line('A'); line.update(sortAt=530, previousSortAt=520)
    line['posts'][0]['name'], line['posts'][1]['name'] = '塔台', '塔协'
    mode101.toggle(eng, True, 600, 'test')
    configure_mode101(eng, {'action': 'mode101_target', 'post_key': 'A1', 'target_post_key': 'A3'}, 600, 'test')
    mode101.toggle(eng, False, 601, 'test')
    F.plan(eng, 602)
    predicted = deepcopy(eng.P['new1']['assign'])
    execute(eng, 'new0', 602)
    assert [p['occ'] for p in line['posts']] == ['new0', 'A0', 'A2', 'A3']
    assert not any(p.get('mode101') for p in line['posts'])
    assert (line['sortAt'], line['previousSortAt']) == (530, 520)
    task = execute(eng, 'new1', 602)
    assert predicted['kind'] == task['kind'] == 'push'
    assert eng.P['A0']['state'] == 'onpost' and eng.P['A3']['state'] == 'pending'
    assert [p['occ'] for p in line['posts']] == ['new1', 'new0', 'A0', 'A2']
    assert (line['sortAt'], line['previousSortAt']) == (602, 530)


def test_unmoved_returning_worker_keeps_their_own_shadow():
    eng = fixture((4,), now=602); line = eng.line('A')
    line['posts'][0]['name'], line['posts'][1]['name'] = '塔台', '塔协'
    mode101.toggle(eng, True, 600, 'test')
    configure_mode101(eng, {'action': 'mode101_target', 'post_key': 'A0', 'target_post_key': 'A2'}, 600, 'test')
    mode101.toggle(eng, False, 601, 'test')
    execute(eng, 'new0', 602)
    assert 'mode101' not in line['posts'][0]
    assert line['posts'][1]['occ'] == 'A1' and mode101.returning(line['posts'][1])


@pytest.mark.parametrize('close_mode', [None, 'push', 'push_off', 'push_open', 'push_sick', 'rest'])
def test_due_closure_after_101_finishes_does_not_require_a_new_worker_or_change_clock(close_mode):
    eng = fixture((1,), now=600); line = eng.line('A')
    line.update(sortAt=530, previousSortAt=520)
    post = line['posts'][0]; post.update(name='塔台', closeAt='10:00', closeMode=close_mode)
    mode101.toggle(eng, True, 599, 'test'); post['mode101']['target'] = None
    F.tick(eng, 600)
    assert post['open'] and mode101.fixed(post) and eng.P['A0']['state'] == 'onpost'
    mode101.toggle(eng, False, 600, 'test'); F.tick(eng, 600)
    assert not post['open'] and not post['occ'] and 'mode101' not in post
    assert eng.P['A0']['state'] == 'pending' and eng.P['A0']['readyAt'] is None
    assert (line['sortAt'], line['previousSortAt']) == (530, 520)
    assert all(not p.get('assign') for p in eng.P.values())
    F.tick(eng, 605)
    assert eng.P['A0']['state'] == 'pending'
    assert not any(p['state'] == 'exception' for p in eng.P.values())


def test_due_closure_before_shadow_finishes_uses_the_previously_selected_push_mode():
    eng = fixture((3,), now=600); line = eng.line('A')
    line.update(sortAt=530, previousSortAt=520)
    post = line['posts'][0]; post.update(name='塔台', closeAt='10:00', closeMode='push')
    mode101.toggle(eng, True, 599, 'test'); mode101.toggle(eng, False, 600, 'test')
    F.tick(eng, 600)
    assert not post['open'] and 'mode101' not in post
    assert [p['occ'] for p in line['posts']] == [None, 'A0', 'A1']
    assert eng.P['A0']['state'] == 'onpost' and eng.P['A0']['continuousStart'] == 420
    assert eng.P['A2']['state'] == 'pending'
    assert (line['sortAt'], line['previousSortAt']) == (600, 530)


def test_future_closure_does_not_close_a_101_return_early():
    eng = fixture((2,), now=600); line = eng.line('A')
    post = line['posts'][0]; post.update(name='塔台', closeAt='10:10', closeMode='push')
    mode101.toggle(eng, True, 599, 'test'); post['mode101']['target'] = None
    mode101.toggle(eng, False, 600, 'test'); F.tick(eng, 600)
    assert post['open'] and mode101.waiting_exit(post)
    assert eng.P['new0']['assign']['kind'] == 'mode101_exit'


def test_deferred_closure_cannot_overwrite_101_exit_preserved_clock():
    eng = fixture((3, 2), now=600); line = eng.line('A')
    line.update(sortAt=530, previousSortAt=520); eng.line('B')['sortAt'] = 540
    eng.S['lateShiftsByDay'] = {eng.d['date']: []}; eng.P['A2']['end'] = 620
    line['posts'][0]['closeAt'] = '10:00'; F.schedule_closure(eng, line, 0, 600)
    assert line['posts'][0]['closeAfterRelief'] == 'A2'
    line['posts'][2]['name'] = '塔台'
    mode101.toggle(eng, True, 600, 'test'); line['posts'][2]['mode101']['target'] = None
    mode101.toggle(eng, False, 600, 'test')
    execute(eng, 'new0', 600)
    assert not line['posts'][0]['open'] and line['posts'][2]['occ'] == 'new0'
    assert eng.P['A0']['state'] == 'pending' and eng.P['A2']['state'] == 'done'
    assert (line['sortAt'], line['previousSortAt']) == (530, 520)


@pytest.mark.parametrize('phase,expected_clock', [('fixed', 600), ('return', 530)])
def test_withdrawal_tail_definition_matches_101_phase(phase, expected_clock):
    eng = fixture((3,), now=600); line = eng.line('A')
    line.update(sortAt=530, previousSortAt=520)
    line['posts'][2]['mode101'] = {'phase': phase, 'target': 'A2'}
    preview = F.closure_plan(eng, line, 1, 600, 'push')
    assert preview['updateSortTime'] is (phase == 'fixed')
    F.withdraw_post(eng, line, 1, 600, 'test', 'push', preview)
    assert eng.P['A2']['state'] == 'onpost' and line['posts'][2]['occ'] == 'A2'
    assert line['sortAt'] == expected_clock


def test_withdrawal_consumes_all_return_markers_that_its_route_replaced():
    eng = fixture((4,), now=600); line = eng.line('A')
    line['posts'][2]['mode101'] = {'phase': 'return', 'target': 'A3'}
    F.withdraw_post(eng, line, 0, 600, 'test', 'push')
    assert 'mode101' not in line['posts'][2]
    assert eng.P['A2']['state'] == 'pending'


def test_empty_deferred_closure_does_not_advance_the_clock():
    eng = fixture((1,), now=600); line = eng.line('A')
    line.update(sortAt=530, previousSortAt=520)
    line['posts'][0].update(occ=None, closeAfterRelief='A0')
    F.finish_deferred_closures(eng, 600)
    assert not line['posts'][0]['open'] and line['sortAt'] == 530


def test_closing_a_waiting_seven_post_does_not_award_an_unperformed_relief():
    eng = fixture((1,), now=600); line = eng.line('A')
    post = line['posts'][0]; post.update(name='塔台', closeAt='10:00', closeMode='push')
    eng.P['A0'].update(start=420, flags=['7点岗'])
    mode101.toggle(eng, True, 599, 'test'); post['mode101']['target'] = None
    mode101.toggle(eng, False, 600, 'test'); F.tick(eng, 600)
    assert eng.P['A0']['sevenReplaced'] and not eng.P['A0'].get('push7Completion')
    assert line['sortAt'] == 435


@pytest.mark.parametrize('counts', [(1, 2), (3, 4)])
@pytest.mark.parametrize('phase', ['fixed', 'return'])
@pytest.mark.parametrize('target', ['own', 'tail', 'exit'])
@pytest.mark.parametrize('position', ['head', 'tail'])
def test_review_matrix_forecasts_match_four_sequential_confirmations(counts, phase, target, position):
    eng = fixture(counts, now=600); line = eng.line('A')
    line.update(sortAt=500, previousSortAt=490); eng.line('B').update(sortAt=510, previousSortAt=480)
    index = 0 if position == 'head' else len(line['posts']) - 1
    post = line['posts'][index]
    post['mode101'] = {'phase': phase, 'target': None if target == 'exit' else
                       post['key'] if target == 'own' else line['posts'][-1]['key']}
    F.plan(eng, 600)
    keys = ('line', 'kind', 'target')
    expected = [{k: eng.P[f'new{i}']['assign'].get(k) for k in keys} for i in range(4)]
    for i in range(4):
        pid = f'new{i}'
        assignment, task = F.confirmation_plan(eng, pid, 600)
        assert {k: assignment.get(k) for k in keys} == expected[i]
        clocks = [(L['sortAt'], L.get('previousSortAt')) for L in eng.d['lines']]
        preserve = mode101.exits_waiting_worker(eng.line(assignment['line']), F.route(eng, assignment, 600))
        result = F.execute(eng, pid, 600, 'test', expected_line=task['line'],
                           expected_kind=task['kind'], expected_route=task['routeSignature'])
        assert result['executed']
        if preserve:
            assert [(L['sortAt'], L.get('previousSortAt')) for L in eng.d['lines']] == clocks


def test_real_ending_action_processes_due_closure_before_refreshing_tasks(current):
    date = board(current)['date']
    with current.factory() as db, S.transaction(db):
        cfg = S.load_config(db, current.attraction_id)
        row = S.day_row(db, current.attraction_id, date)
        saved = S.day_state(row)
        line = saved['lines'][0]; line.update(sortAt=530, previousSortAt=520)
        line['posts'][0].update(name='塔台', closeAt='10:00', closeMode='push')
        eng, _ = S.engine_for(db, cfg, row, saved)
        mode101.toggle(eng, True, 600, 'test'); line['posts'][0]['mode101']['target'] = None
        F.tick(eng, 600)
        S.save_day(db, row, saved)
    before = board(current)
    act(current, {'action': 'mode101', 'on': False, 'expected_snapshot': before['forecastSnapshot']})
    after = board(current); line = after['lines'][0]
    assert not line['posts'][0]['open'] and line['posts'][0]['occ'] is None
    assert not line['posts'][0].get('mode101')
    assert person(current, '1')['state'] == 'pending'
    assert (line['sortAt'], line['previousSortAt']) == (530, 520)
    for p in after['persons']:
        if p.get('task'):
            assert all(r['to'] != '塔台' for r in p['task']['routes'])
    with pytest.raises(S.ConfirmationConflict):
        act(current, {'action': 'mode101', 'on': False, 'expected_snapshot': before['forecastSnapshot']})
    assert board(current)['lines'] == after['lines']


def test_later_ordinary_tail_withdrawal_still_updates_after_a_101_exit():
    eng = fixture((3,), now=600); line = eng.line('A')
    line.update(sortAt=530, previousSortAt=520)
    line['posts'][0]['mode101'] = {'phase': 'return', 'target': None}
    execute(eng, 'new0', 600)
    assert line['sortAt'] == 530
    F.withdraw_post(eng, line, 2, 601, 'test', 'push')
    assert eng.P['A2']['state'] == 'pending'
    assert (line['sortAt'], line['previousSortAt']) == (601, 530)


def test_due_101_close_and_opening_at_same_time_preserve_both_clock_fields():
    eng = fixture((3,), now=600); line = eng.line('A')
    line.update(sortAt=530, previousSortAt=520)
    post = line['posts'][0]; post.update(name='塔台', closeAt='10:00', closeMode='push')
    line['posts'][2].update(occ=None, open=False, opened=False, openAt='10:00')
    eng.P['A2'].update(state='other', line=None, manualPaused=True)
    mode101.toggle(eng, True, 599, 'test'); post['mode101']['target'] = None
    mode101.toggle(eng, False, 600, 'test'); F.tick(eng, 600)
    assert not post['open'] and line['posts'][2]['openRequest']
    assert eng.P['A0']['state'] == 'pending'
    execute(eng, 'new0', 600)
    assert not line['posts'][2]['openRequest']
    assert (line['sortAt'], line['previousSortAt']) == (530, 520)
