"""Version 2 semantics; no application startup, config edits or service restart."""

from app.rotation.commands import configure_mode101
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.rotation import engine as E, forecast as F, forecast_service as API, mode101
from app.rotation.manual import Hooks


def fixture(counts=(3, 3), now=600):
    people = {}
    lines = []
    for n, count in enumerate(counts):
        lid = chr(65+n)
        posts = []
        for i in range(count):
            pid = lid + str(i)
            people[pid] = dict(pid=pid, name=pid, start=435, end=1200, state='onpost', role='rotation',
                               flags=[], visited=[lid], line=lid, lineStart=435, continuousStart=420,
                               ate=False, absences=[], assign=None, readyAt=None, breakKind=None)
            posts.append(dict(name=pid, occ=pid, key=pid, open=True, opened=True, manual=False, since=435))
        lines.append(dict(id=lid, group=lid, active=True, standby=False, posts=posts, sortAt=435))
    for i in range(4):
        pid = 'new' + str(i)
        people[pid] = dict(pid=pid, name=pid, start=435, end=1200, state='rest', role='rotation', flags=[],
                           visited=[], line=None, lineStart=None, continuousStart=None, ate=False,
                           absences=[], assign=None, readyAt=now, breakKind='rest', breakStart=now-15,
                           forecastOrder=str(i), arriveAnchor=now-15)
    day = dict(date='2026-11-05', status='live', ruleVersion=2, persons=people, lines=lines,
               plan=dict(crew={}, seven={}, push7=[], lost=[]), confirmationEpoch='test', lastTick=now)
    eng = E.Engine(day, deepcopy(E.DEFAULT_SETTINGS), Hooks({}))
    F.initialize(eng)
    return eng


def occupants(e, lid='A'):
    return [x.get('occ') for x in e.line(lid)['posts']]


def test_end_exception_before_timed_exit_replans_only_when_boardable():
    eng=fixture((1,),now=600)
    p=eng.P['new0']
    p.update(state='exception',exception={'at':580},absences=[{'start':605,'end':640,'label':'TR'}])
    assert F.can_resolve_exception(eng,p,600)
    assert not F.can_resolve_exception(eng,p,605)
    F.pool(eng,p['pid'],'rest',600,'test',remaining=0)
    assert p['state']=='rest' and not p['assign']


def test_daily_cell_training_starts_outside_without_checkin_and_keeps_all_reasons():
    eng = fixture((1,), now=410)
    p = eng.P['new0']
    raw = '07:00-15:30\n1215-1415 kapa\n电子轮岗测试'
    shift = E.classify(raw)
    p.update(state='notyet', start=shift['start'], end=shift['end'], absences=shift['absences'], readyAt=None)
    assert not F.can_check_in(eng, p, 410)
    F.tick(eng, 420)
    assert p['state'] == 'away' and p['away']['reason'].splitlines() == raw.splitlines()[1:]
    assert p['away']['until'] == 855
    assert F.fixed_away(E.classify('07:00-15:30\n电子轮岗测试')['absences'][0])['until'] is None
    F.tick(eng, 735)
    assert p['state'] == 'away' and F.can_reenter(p, 735)
    F.pool(eng, p['pid'], 'rest', 735, 'member')
    F.tick(eng, 736)
    assert p['absences'][0]['done'] and p['state'] == 'rest'


def test_kapa_at_start_time_vacates_post_once_and_waits_for_manual_return():
    eng = fixture((2,), now=734)
    p = eng.P['A0']
    p['absences'] = E.classify('08:30-17:30\n1215-1415 kapa\n热力焕新')['absences']
    assert eng.scheduled_exit(p, 734) is None
    assert eng.scheduled_exit(p, 735) == p['absences'][0]
    F.tick(eng, 735)
    assert p['state'] == 'away' and p['away']['until'] == 855
    assert eng.find_post(p['pid']) == (None, None)
    assert p['away']['reason'].splitlines() == ['1215-1415 kapa', '热力焕新']
    F.tick(eng, 862)
    assert p['state'] == 'away' and F.can_reenter(p, 862)


@pytest.mark.parametrize('open_request', [True, False])
def test_due_scheduled_exit_beats_opening_or_vacancy_and_keeps_its_owner(open_request):
    e = fixture((1, 2), now=600)
    opening = e.line('A')['posts'][0]
    opening.update(occ=None, openRequest=open_request)
    e.P['A0'].update(state='done', line=None)
    target = e.P['B1']
    target['absences'] = [{'start': 600, 'end': 660, 'label': 'TR'}]
    e.P['new1']['state'] = e.P['new2']['state'] = e.P['new3']['state'] = 'pending'
    F.plan(e, 600)
    owner = e.P['new0']
    assert (owner['assign']['kind'], owner['assign']['target']) == ('out', 'B1')
    task = F.task_view(e, owner, 600)
    # Another ready employee comes first in the queue between preview and confirmation.
    e.P['new1'].update(state='rest', readyAt=599)
    F.plan(e, 600)
    other, _ = F.confirmation_plan(e, 'new1', 600)
    assert other['kind'] == ('opening' if open_request else 'vacancy')
    assert F.execute(e, 'new1', 600, 'test', 'A')['executed']
    assert target['state'] == 'onpost' and owner['assign']['target'] == 'B1'
    assert F.execute(e, 'new0', 600, 'test', 'B', expected_kind='out',
                     expected_route=task['routeSignature'])['executed']
    assert target['state'] == 'away' and target['away'] == {'reason': 'TR', 'until': 660, 'fixed': True}
    assert not any((p.get('assign') or {}).get('target') == 'B1' for p in e.P.values())


@pytest.mark.parametrize('target_index', [0, 1, 2])
def test_due_exit_keeps_its_seat_when_another_worker_confirms_first(target_index):
    e = fixture((4,))
    posts = e.line('A')['posts']
    posts[3].update(occ=None, openRequest=True)
    e.P['A3'].update(state='done', line=None)
    target = posts[target_index]['occ']
    e.P[target]['absences'] = [{'start': 600, 'end': 660, 'label': 'TR'}]
    for pid in ('new1', 'new2', 'new3'):
        e.P[pid]['state'] = 'pending'
    F.plan(e, 600)
    assert e.P['new0']['assign']['target'] == target
    F.pool(e, 'new1', 'rest', 600, 'test', remaining=0)
    F.plan(e, 600)
    other, task = F.confirmation_plan(e, 'new1', 600)
    assert other['kind'] == 'opening'
    assert all(move['pid'] != target for move in task['routes'])
    view = API.person_view(e, e.P['new1'], 600)
    assert view['assign']['entryPost'] == view['task']['entryPost'] == task['entryPost']
    assert F.execute(e, 'new1', 600, 'test', 'A', expected_route=task['routeSignature'])['executed']
    assert posts[target_index]['occ'] == target and posts[target_index]['since'] == 435
    assert e.P['new0']['assign']['target'] == target
    assert F.execute(e, 'new0', 600, 'test', 'A')['executed']
    assert e.P[target]['state'] == 'away'
    assert len(set(occupants(e))) == len(posts)


def test_two_due_exits_on_one_line_can_confirm_in_reverse_order():
    e = fixture((2,))
    for pid in ('A0', 'A1'):
        e.P[pid]['absences'] = [{'start': 600, 'end': 660, 'label': 'TR'}]
    F.plan(e, 600)
    owners = {p['assign']['target']: p['pid'] for p in e.P.values()
              if (p.get('assign') or {}).get('kind') == 'out'}
    assert set(owners) == {'A0', 'A1'}
    assert F.confirmation_plan(e, 'new3', 600) == (None, None)
    assert F.execute(e, owners['A1'], 600, 'test', 'A')['executed']
    assert occupants(e) == ['A0', owners['A1']]
    assert e.P[owners['A0']]['assign']['target'] == 'A0'
    assert F.execute(e, owners['A0'], 600, 'test', 'A')['executed']
    assert occupants(e) == [owners['A0'], owners['A1']]


def test_scheduled_exit_releases_unavailable_owner_and_ignores_expired_window():
    e = fixture((1, 1), now=600)
    e.P['B0']['absences'] = [{'start': 600, 'end': 660, 'label': 'TR'}]
    F.plan(e, 600)
    e.P['new0']['readyAt'] = 615
    F.plan(e, 600)
    assert e.P['new1']['assign']['target'] == 'B0'
    F.plan(e, 660)
    assert not any((p.get('assign') or {}).get('target') == 'B0' for p in e.P.values())


def test_arriving_batch_cannot_take_a_reserved_timed_exit():
    e = fixture((1, 1), now=600)
    target = e.P['B0']
    target['absences'] = [{'start': 600, 'end': 660, 'label': 'TR'}]
    for pid in ('new1', 'new2', 'new3'):
        e.P[pid].update(state='notyet', start=603, readyAt=None)
    F.plan(e, 600)
    e.P['new1']['batchCheckedInFor'] = 603
    F.run_batch(e, 600, 603, [e.P['new1']])
    assert e.P['new1']['state'] == 'onpost' and target['state'] == 'onpost'
    assert e.P['new0']['assign']['target'] == 'B0'
    assert F.execute(e, 'new0', 600, 'test', 'B')['executed']
    assert target['state'] == 'away'


def test_existing_1126_preplan_fills_fourth_seven_post_and_early_rest_starts_on_shift():
    day = '2026-11-26'
    shifts = {f'early{i}': '07:00-16:00' for i in range(5)}
    shifts.update({f'relief{i}': '07:15-16:00' for i in range(40)})
    roster = {'people': {pid: {'name': pid} for pid in shifts}, 'days': {day: shifts}}
    state = E.build_draft(day, roster, {'lines': E.DEFAULT_LINES}, E.DEFAULT_SETTINGS, {}, push7_history={})
    engine = E.Engine(state, deepcopy(E.DEFAULT_SETTINGS), Hooks({}))
    engine.publish(240, 'test')
    post = engine.line('D1')['posts'][3]
    fourth = state['plan']['seven'].pop('D1#3')
    original_seven = dict(state['plan']['seven'])
    seated = set(state['plan']['crew'].values()) | set(state['plan']['push7'])
    displaced = next(pid for pid in shifts if pid.startswith('relief') and pid not in seated)
    state['plan']['push7'] = state['plan']['push7'][:3]
    state['plan']['crew']['D1#3'] = displaced
    post.update(seven=None, occ=displaced)

    assert F.tick(engine, 279)
    assert state['plan']['seven'] == {**original_seven, 'D1#3': fourth}
    assert post['occ'] == fourth and engine.P[fourth]['state'] == 'notyet'
    assert 'D1#3' not in state['plan']['crew']
    assert engine.P['early4']['readyAt'] is None and engine.P[displaced]['readyAt'] is None
    F.tick(engine, 420)
    assert engine.P[fourth]['state'] == 'onpost'
    assert engine.P['early4']['state'] == 'rest' and engine.P['early4']['readyAt'] == 435
    assert engine.P[displaced]['state'] == 'notyet' and engine.P[displaced]['readyAt'] is None
    F.tick(engine, 435)
    assert engine.P[displaced]['state'] == 'rest' and engine.P[displaced]['readyAt'] == 450


def test_101_skips_fixed_post_and_resumes_from_next_shadow_position():
    e = fixture((4, 2))
    line = e.line('A')
    tower, first, second, _ = line['posts']
    tower['name'], first['name'], second['name'] = '塔台', '上客1', '上协1'
    e.line('B')['posts'][0]['name'] = '塔台协助'
    mode101.toggle(e, True, 600, 'test')
    assert F.indexes(line, 600) == [1, 2, 3]
    assert F.indexes(e.line('B'), 600) == [1]
    first_push = {'owner': 'new0', 'line': 'A', 'kind': 'push'}
    moves = F.route(e, first_push, 600)
    assert moves[0]['to'] == first['key']
    F.execute_moves(e, e.P['new0'], first_push, moves, 600, 'test')
    assert tower['occ'] == 'A0' and tower['mode101']['target'] == first['key']
    assert occupants(e) == ['A0', 'new0', 'A1', 'A2']

    mode101.toggle(e, False, 601, 'test')
    assert occupants(e) == ['A0', 'new0', 'A1', 'A2']
    next_push = {'owner': 'new1', 'line': 'A', 'kind': 'push'}
    moves = F.route(e, next_push, 602)
    assert moves[:2] == [
        {'pid': 'new1', 'from': None, 'to': tower['key']},
        {'pid': 'A0', 'from': tower['key'], 'to': second['key']},
    ]
    F.execute_moves(e, e.P['new1'], next_push, moves, 602, 'test')
    assert occupants(e) == ['new1', 'new0', 'A0', 'A1']
    assert 'mode101' not in tower and e.P['A0']['continuousStart'] == 420
    assert line['sortAt'] == 602


def test_101_target_can_be_edited_and_replacement_starts_at_tower():
    e = fixture((4,))
    line = e.line('A')
    tower, first, second, tail = line['posts']
    tower['name'] = '塔台'
    mode101.toggle(e, True, 600, 'test')
    configure_mode101(e, {'action': 'mode101_target', 'post_key': tower['key'],
                          'target_post_key': second['key']}, 600, 'test')
    assert tower['mode101']['target'] == second['key']
    configure_mode101(e, {'action': 'mode101_swap', 'post_key': tower['key'], 'pid': 'A1'}, 600, 'test')
    assert occupants(e) == ['A1', 'A0', 'A2', 'A3']
    assert tower['mode101']['target'] == tower['key']
    assert line['sortAt'] == 435
    configure_mode101(e, {'action': 'mode101_target', 'post_key': tower['key'],
                          'target_post_key': tail['key']}, 600, 'test')
    mode101.toggle(e, False, 601, 'test')
    push = {'owner': 'new0', 'line': 'A', 'kind': 'push'}
    moves = F.route(e, push, 602)
    F.execute_moves(e, e.P['new0'], push, moves, 602, 'test')
    assert occupants(e) == ['new0', 'A0', 'A2', 'A3']
    assert e.P['A1']['state'] == 'pending'
    assert line['sortAt'] == 435


def test_101_drag_from_fixed_post_keeps_the_marker_with_the_post():
    e = fixture((3, 3))
    tower = e.line('A')['posts'][0]
    assist, normal, vacant = e.line('B')['posts']
    tower['name'], assist['name'] = '塔台', '塔台协助'
    e.P['A0']['entrySortAt'] = 480
    e.P['B1']['entrySortAt'] = 500
    mode101.toggle(e, True, 600, 'test')
    configure_mode101(e, {'action': 'mode101_swap', 'post_key': tower['key'],
                          'destination_post_key': normal['key'], 'pid': 'A0'}, 601, 'test')
    assert tower['occ'] == 'B1' and normal['occ'] == 'A0'
    assert e.held('B1') and not e.held('A0')
    assert e.P['A0']['line'] == 'B' and e.P['B1']['line'] == 'A'
    assert e.P['B1']['entrySortAt'] == 480 and e.P['A0']['entrySortAt'] == 500

    configure_mode101(e, {'action': 'mode101_swap', 'post_key': tower['key'],
                          'destination_post_key': assist['key'], 'pid': 'B1'}, 602, 'test')
    assert tower['occ'] == 'B0' and assist['occ'] == 'B1'
    assert e.held('B0') and e.held('B1')
    assert tower['mode101']['target'] == tower['key'] and assist['mode101']['target'] == assist['key']

    F.remove(e, e.P['B2'], 603)
    configure_mode101(e, {'action': 'mode101_swap', 'post_key': assist['key'],
                          'destination_post_key': vacant['key'], 'pid': 'B1'}, 603, 'test')
    assert assist['occ'] is None and mode101.fixed(assist)
    assert vacant['occ'] == 'B1' and not e.held('B1')
    assert e.line('A')['sortAt'] == e.line('B')['sortAt'] == 435


@pytest.mark.parametrize('mode,exit_pid,expected,sort_time', [
    ('push_off', 'A3', [None, 'A0', 'A1', 'A2'], 600),
    ('push', 'A3', [None, 'A0', 'A1', 'A2'], 600),
])
def test_withdrawal_pushes_the_earliest_finishing_worker(mode, exit_pid, expected, sort_time):
    e = fixture((4,))
    e.S['lateShiftsByDay'] = {e.d['date']: []}
    e.P['A2'].update(end=625, continuousStart=None, lineStart=450)
    e.P['A3'].update(end=610, continuousStart=500)
    plan = F.closure_plan(e, e.line('A'), 0, 600, mode)
    assert plan['exit']['pid'] == exit_pid and plan['outcome'] == 'done'
    F.withdraw_post(e, e.line('A'), 0, 600, 'test', mode)
    assert occupants(e) == expected and not e.line('A')['posts'][0]['open']
    assert e.P[exit_pid]['state'] == 'done'
    assert e.P['A0']['continuousStart'] == 420
    assert e.line('A')['sortAt'] == sort_time


def test_withdrawal_fills_a_vacancy_without_leaving_the_line_or_changing_its_clock():
    e = fixture((4,))
    line = e.line('A')
    F.remove(e, e.P['A2'], 600)
    e.P['A2']['state'] = 'pending'
    line['posts'][1]['hold'] = {'pid': 'A1'}
    assert F.closure_plan(e, line, 0, 600, 'push_off')['exit'] is None
    F.withdraw_post(e, line, 0, 600, 'test', 'push_off')
    assert occupants(e) == [None, 'A1', 'A0', 'A3']
    assert line['sortAt'] == 435


def test_withdrawal_can_fill_a_requested_opening_past_an_unrelated_vacancy():
    e = fixture((4,))
    line = e.line('A')
    for pid in ('A1', 'A3'):
        F.remove(e, e.P[pid], 600)
        e.P[pid]['state'] = 'pending'
    line['posts'][3]['openRequest'] = True
    variants = F.closure_previews(e, 600)['A0']
    assert variants['push_open']['openingPost'] == 'A3'
    assert variants['push_open']['exitName'] is None
    assert variants['push_sick'] is None
    F.withdraw_post(e, line, 0, 600, 'test', 'push_open')
    assert occupants(e) == [None, None, 'A0', 'A2']
    assert not line['posts'][0]['open'] and not line['posts'][3]['openRequest']
    assert line['sortAt'] == 435


def test_withdrawal_to_relieve_a_sick_worker_in_the_middle_keeps_tail_and_clock():
    e = fixture((4,))
    line = e.line('A')
    e.P['A2']['requestedExit'] = 'sick'
    assert F.closure_previews(e, 600)['A0']['push_sick']['target'] == 'A2'
    F.withdraw_post(e, line, 0, 600, 'test', 'push_sick')
    assert occupants(e) == [None, 'A0', 'A1', 'A3']
    assert e.P['A2']['state'] == 'sick' and 'requestedExit' not in e.P['A2']
    assert line['sortAt'] == 435


def add_later_shifts(people, starts=(480, 495, 510)):
    # Give the roster three qualifying batches when the earlier workers must remain ordinary.
    template = next(iter(people.values()))
    for start in starts:
        for index in range(2):
            pid = str(980000 + start * 2 + index)
            people[pid] = dict(template, pid=pid, name=pid, start=start, end=1200,
                               state='other', assign=None, line=None, lineStart=None, readyAt=None)


def test_sequential_forecasts_use_head_time_then_active_count_without_mutating_positions():
    e = fixture((4, 3))
    before = deepcopy(e.d['lines'])
    F.plan(e, 600)
    assert [e.P['new'+str(i)]['assign']['line'] for i in range(2)] == ['A', 'B']
    assert e.d['lines'] == before
    e.line('B')['sortAt'] = 430
    F.plan(e, 600)
    assert e.P['new0']['assign']['line'] == 'B'
    assert e.P['new0']['readyAt'] == 600


def test_ordinary_push_uses_position_not_longest_and_records_real_head_time():
    e = fixture()
    e.P['A0']['continuousStart'] = 0
    F.plan(e, 600)
    assert F.execute(e, 'new0', 600, 'test', 'A')['executed']
    assert occupants(e) == ['new0', 'A0', 'A1']
    assert e.P['A2']['state'] == 'pending'
    assert e.line('A')['sortAt'] == 600
    assert e.P['new1']['state'] == 'rest'


def test_changed_line_does_not_move_anyone_until_second_confirmation():
    e = fixture()
    F.plan(e, 600)
    old = e.P['new0']['assign']['line']
    e.line('B')['sortAt'] = 1
    before = occupants(e)
    result = F.execute(e, 'new0', 600, 'test', old)
    assert result['line_changed'] and result['line'] == 'B'
    assert occupants(e) == before and e.P['new0']['state'] == 'rest'
    F.execute(e, 'new0', 600, 'test', 'B')
    assert e.P['new0']['state'] == 'onpost'


def test_vacancy_stops_push_without_ejecting_last_person():
    e = fixture()
    e.line('A')['posts'][1]['occ'] = None
    F.pool(e, 'A1', 'other', 600, 'test')
    F.execute(e, 'new0', 600, 'test', 'A')
    assert occupants(e) == ['new0', 'A0', 'A2']
    assert e.P['A2']['state'] == 'onpost'


@pytest.mark.parametrize('kind', ['sick', 'off', 'out'])
@pytest.mark.parametrize('index', [1, 2])
def test_targeted_prefix_push_updates_head_only_when_target_is_last(kind, index):
    e = fixture()
    p = e.P['A'+str(index)]
    if kind == 'off':
        add_later_shifts(e.P)
        p.update(start=430, end=620)
    else:
        p['requestedExit'] = kind
    F.plan(e, 600)
    a = e.P['new0']['assign']
    assert a['kind'] == kind and a['target'] == p['pid']
    F.execute(e, 'new0', 600, 'test', 'A')
    assert p['state'] == {'sick': 'sick', 'off': 'done', 'out': 'away'}[kind]
    assert e.P['new0']['entrySortAt'] == e.line('A')['sortAt'] == (600 if index == 2 else 435)


@pytest.mark.parametrize('index,expected,sort_time', [
    (1, ['A0', 'new0', 'A2'], 435),
    (2, ['A0', 'A1', 'new0'], 600),
])
def test_push7_replaces_actual_post_and_updates_sort_time_only_at_tail(index, expected, sort_time):
    e = fixture()
    target = e.P[f'A{index}']
    target.update(start=420, flags=['7点岗', '送失物'])
    F.plan(e, 600)
    task = F.task_view(e, e.P['new0'], 600)
    assert task['mode'] == 'chain' and task['push7Route']
    assert F.execute(e, 'new0', 600, 'test', 'A', task['push7Route'])['executed']
    assert occupants(e) == expected
    assert target['state'] == 'pending' and target['flags'] == ['送失物'] and target['sevenReplaced']
    assert e.line('A')['sortAt'] == sort_time
    assert F.push7_history(e)['new0'] == (1, e.d['date'], 600)


def test_priority_sick_then_push7_then_earliest_shift_and_later_post():
    e = fixture((4, 4))
    e.S['lateShiftsByDay'] = {e.d['date']: []}
    e.P['A0']['requestedExit'] = 'sick'
    e.P['A1'].update(start=420, flags=['7点岗'])
    e.P['A2'].update(start=415, end=620)
    e.P['B3'].update(start=415, end=620)
    F.plan(e, 600)
    assert [e.P['new'+str(i)]['assign']['kind'] for i in range(4)] == ['sick', 'push7', 'off', 'off']
    assert e.P['new2']['assign']['target'] == 'B3'


def test_timeout_removes_only_unconfirmed_person_and_refreshes_forecasts():
    e = fixture()
    e.P['new1']['readyAt'] = 601
    e.P['new2']['readyAt'] = e.P['new3']['readyAt'] = 610
    F.tick(e, 600 + 59/60)
    assert e.P['new0']['state'] == 'rest' and e.P['new0']['assign']
    F.tick(e, 601)
    assert e.P['new0']['state'] == 'exception' and e.P['new0']['assign'] is None
    assert e.P['new1']['assign'] and e.P['new1']['state'] == 'rest'
    with pytest.raises(E.ActionError):
        F.execute(e, 'new0', 601, 'test', 'A')
    F.manual_place(e, 'new0', 'A', 0, 'push', 604, 'screen')
    assert e.P['new0']['state'] == 'onpost' and not e.P['new0'].get('exception')


@pytest.mark.parametrize('status', ['pending', 'reported'])
def test_kapa_moves_timed_out_worker_without_resolving_original_incident(status):
    eng = fixture()
    person = eng.P['new0']
    raw = '08:30-17:30\n1100-1130 Talent Pool\n1215-1415 KAPA\n热力焕新'
    person['absences'] = E.classify(raw)['absences']
    F.tick(eng, 600)
    F.tick(eng, 601)
    report = next(r for r in eng.d['exceptionReports'] if r['pid'] == person['pid'])
    if status == 'reported':
        report.update(reason='原异常说明', reportedAt=602, status=status)
    original = deepcopy(report)
    for minute in (660, 734):
        F.tick(eng, minute)
        assert person['state'] == 'exception'
    for minute in (735, 735, 855, 862):
        F.tick(eng, minute)
        assert person['state'] == 'away' and not person.get('exception')
        assert person['away'] == {'reason': '\n'.join(raw.splitlines()[1:]), 'until': 855, 'fixed': True}
    moves = [event[-1] for event in eng.h.events if event[0] == 'pool_move' and event[2] == person['pid']]
    assert len(moves) == 1 and not moves[0].get('endedException')
    assert F.can_reenter(person, 862)
    F.pool(eng, person['pid'], 'rest', 862, 'member')
    assert [r for r in eng.d['exceptionReports'] if r['pid'] == person['pid']] == [original]


def test_fixed_absence_does_not_clear_a_boarding_timeout_without_manager_action():
    eng = fixture()
    person = eng.P['new0']
    person['absences'] = [{'start': 640, 'end': 670, 'label': '固定出圈'}]
    F.tick(eng, 600)
    F.tick(eng, 601)
    assert person['state'] == 'exception'
    report = next(item for item in eng.d['exceptionReports'] if item['pid'] == person['pid'])

    F.tick(eng, 640)
    F.tick(eng, 650)
    assert person['state'] == 'exception' and report['status'] == 'pending'
    assert not person.get('away') and not person['absences'][0].get('done')

    F.pool(eng, person['pid'], 'away', 650, '主管')
    assert person['state'] == 'away' and not person.get('exception')
    assert report['status'] == 'manager_resolved'
    assert person['absences'][0]['cancelledByManual']


def test_saved_three_minute_deadline_shortens_without_losing_paused_time():
    e = fixture()
    waiting = e.P['new0']
    waiting['timeoutAt'] = 633
    F.tick(e, 630 + 59/60)
    assert F.task_view(e, waiting, 630 + 59/60)['deadlineAt'] == 631
    F.tick(e, 631)
    assert waiting['state'] == 'exception'
    assert waiting['exception']['deadlineAt'] == 631
    assert waiting['exception']['timeoutWindowMinutes'] == 1


def test_pool_return_and_remaining_time_and_repeat_meal_confirmation():
    e = fixture()
    e.S['mealReserveMinPeople'] = 1
    F.pool(e, 'new0', 'away', 600, 'test')
    assert e.P['new0']['assign'] is None
    F.pool(e, 'new0', 'rest', 601, 'test', remaining=15)
    assert e.P['new0']['readyAt'] == 616
    F.pool(e, 'new0', 'meal', 602, 'test')
    assert e.P['new0']['readyAt'] == 601 + e.S['mealMin']
    with pytest.raises(E.ActionError, match='已进过'):
        F.pool(e, 'new0', 'meal', 603, 'test')
    F.pool(e, 'new0', 'meal', 603, 'test', repeat_meal=True)


def test_all_closed_pauses_timeouts_and_manual_other_does_not_auto_restore():
    e = fixture()
    F.pool(e, 'new1', 'other', 600, 'test')
    for L in e.d['lines']:
        L['active'] = False
    F.tick(e, 600)
    F.tick(e, 620)
    assert not e.P['new0'].get('exception')
    e.line('A')['active'] = True
    F.tick(e, 621)
    assert e.P['new0']['timeoutAt'] == 622
    assert e.P['new1']['state'] == 'other' and e.P['new1']['assign'] is None


def test_version2_cross_midnight_does_not_end_at_24_and_legacy_still_does():
    e = fixture()
    for p in e.P.values():
        p['end'] = 1500
    assert E.rotation_end(e.d) == 1500
    F.tick(e, 1440)
    assert e.d['status'] == 'live'
    F.tick(e, 1500)
    assert e.d['status'] == 'ended'
    old = deepcopy(e.d)
    old.pop('ruleVersion')
    from app.rotation.replay import board_view
    assert board_view(old, 1440)['rotationEnd'] == 1440


def test_tie_order_is_stable_and_seconds_are_not_rounded_to_minutes():
    e = fixture()
    e.P['new0']['readyAt'] = 600 + 20/60
    e.P['new1']['readyAt'] = 600 + 10/60
    F.plan(e, 600)
    assert e.P['new1']['assign']['line'] == 'A'
    first = deepcopy([p.get('assign') for p in e.P.values()])
    F.plan(e, 600)
    assert first == [p.get('assign') for p in e.P.values()]


def test_multiple_same_line_forecasts_are_independent_and_replan_after_first_execution():
    e = fixture((3,))
    F.plan(e, 600)
    assert e.P['new0']['assign']['batchSize'] == 4
    F.execute(e, 'new1', 600, 'test', 'A')
    assert occupants(e) == ['new1', 'A0', 'A1']
    assert e.P['new0']['state'] == 'rest' and e.P['new0']['assign']['batchSize'] == 3
    F.execute(e, 'new0', 600, 'test', 'A')
    assert occupants(e) == ['new0', 'new1', 'A0']


@pytest.mark.parametrize('sick', [False, True])
def test_each_added_post_preserves_header_even_after_higher_priority_work(sick):
    e = fixture((4,))
    line = e.line('A')
    for i in (2, 3):
        line['posts'][i].update(occ=None, openRequest=True)
        e.P[f'A{i}'].update(state='other', line=None, manualPaused=True)
    if sick:
        e.P['A0']['requestedExit'] = 'sick'
    F.plan(e, 600)
    assert [e.P[f'new{i}']['assign']['kind'] for i in range(2 + sick)] == ['sick'] * sick + ['opening', 'opening']
    if sick:
        F.execute(e, 'new0', 600, 'test', 'A')
        assert sum(bool(p.get('openRequest')) for p in line['posts']) == 2
    for i in range(2):
        pid = f'new{i + sick}'
        assert e.P[pid]['assign']['kind'] == 'opening'
        assert F.execute(e, pid, 600, 'test', 'A', expected_kind='opening')['executed']
        assert line['sortAt'] == 435
        assert sum(bool(p.get('openRequest')) for p in line['posts']) == 1 - i
    assert all(occupants(e))


def test_single_opening_counts_one_push_across_closed_post():
    e = fixture((5,))
    line = e.line('A')
    line['posts'][1].update(open=False, occ=None)
    line['posts'][3].update(openRequest=True, occ=None)
    for pid in ('A1', 'A3'):
        e.P[pid].update(state='other', line=None, manualPaused=True)
    F.plan(e, 600)
    preview = F.task_view(e, e.P['new0'], 600)
    assert preview['pushes'] == 1
    assert preview['instruction'] == '顺推加在「A2」后'
    assert preview['opening']['key'] == 'A3'
    result = F.execute(e, 'new0', 600, 'test', 'A', expected_opening=preview['openingRoute'])
    assert result['executed'] and result['task']['pushes'] == 1
    assert occupants(e) == ['new0', None, 'A0', 'A2', 'A4']


def test_relief_moves_the_pending_addition_if_it_relocates_its_vacancy():
    e = fixture((3,))
    line = e.line('A')
    line['posts'][1].update(occ=None, openRequest=True)
    e.P['A1'].update(state='other', line=None, manualPaused=True)
    e.P['A2']['requestedExit'] = 'sick'
    F.plan(e, 600)
    assert e.P['new1']['assign']['kind'] == 'opening'
    F.execute(e, 'new0', 600, 'test', 'A')
    assert occupants(e) == ['new0', 'A0', None]
    assert [p['key'] for p in line['posts'] if p.get('openRequest')] == ['A2']
    assert line['sortAt'] == 600  # The last-post relief has its own clock rule.
    assert F.execute(e, 'new1', 601, 'test', 'A', expected_kind='opening')['executed']
    assert line['sortAt'] == 600 and all(occupants(e))


def test_manual_push_filling_an_addition_ignores_header_opt_in():
    e = fixture((3,))
    line = e.line('A')
    line['posts'][2].update(occ=None, openRequest=True)
    e.P['A2'].update(state='other', line=None, manualPaused=True)
    F.manual_place(e, 'new0', 'A', 0, 'push', 600, 'test', update_sort_time=True)
    assert occupants(e) == ['new0', 'A0', 'A1']
    assert line['sortAt'] == 435 and not line['posts'][2]['openRequest']


def test_same_shift_end_time_uses_later_post_but_earlier_shift_beats_position():
    e = fixture((4, 4))
    add_later_shifts(e.P)
    e.P['A1'].update(start=430, end=610)
    e.P['A3'].update(start=430, end=615)
    e.P['B3'].update(start=430, end=615)
    F.plan(e, 600)
    assert e.P['new0']['assign']['target'] == 'A1'
    assert e.P['new1']['assign']['target'] in {'A3', 'B3'}


@pytest.mark.parametrize('short_stint', ['A2', 'B2'], ids=['same-line', 'cross-line'])
def test_off_duty_ranks_end_time_before_continuous_standing_time(short_stint):
    e = fixture(now=935)
    add_later_shifts(e.P)
    e.P['A1'].update(end=960, continuousStart=880)
    e.P[short_stint].update(end=930, continuousStart=915)
    F.plan(e, 935)
    assert e.P['new0']['assign']['target'] == short_stint

    e.P[short_stint]['end'] = 960
    F.plan(e, 935)
    assert e.P['new0']['assign']['target'] == 'A1'


def test_off_duty_uses_segment_start_then_position_for_old_records():
    e = fixture((3,), now=935)
    add_later_shifts(e.P)
    e.P['A1'].update(end=960, continuousStart=None, lineStart=880)
    e.P['A2'].update(end=960, continuousStart=915, lineStart=850)
    F.plan(e, 935)
    assert e.P['new0']['assign']['target'] == 'A1'

    for pid in ('A1', 'A2'):
        e.P[pid].update(continuousStart=None, lineStart=None)
    F.plan(e, 935)
    assert e.P['new0']['assign']['target'] == 'A2'


def test_longer_stint_midline_relief_keeps_header_until_actual_last_open_post():
    e = fixture((4,), now=935)
    add_later_shifts(e.P)
    e.line('A')['posts'][3].update(open=False, occ=None)
    e.P['A3']['state'] = 'other'
    e.P['A1'].update(end=960, continuousStart=880)
    e.P['A2'].update(end=960, continuousStart=915)
    F.plan(e, 935)
    assert e.P['new0']['assign']['target'] == 'A1'
    assert F.execute(e, 'new0', 935, 'test', 'A')['executed']
    assert e.P['A1']['state'] == 'done' and e.line('A')['sortAt'] == 435
    assert F.execute(e, 'new1', 935, 'test', 'A')['executed']
    assert e.P['A2']['state'] == 'done' and e.line('A')['sortAt'] == 935


def test_manual_middle_placement_keeps_head_clock():
    e = fixture()
    F.manual_place(e, 'new0', 'A', 1, 'swap', 600, 'screen')
    assert occupants(e) == ['A0', 'new0', 'A2']
    assert e.line('A')['sortAt'] == 435 and e.P['A1']['state'] == 'pending'


@pytest.mark.parametrize('lid,index,entry_time', [('A', 1, 0), ('B', 1, 460), ('B', 0, None)])
def test_manual_person_exchange_keeps_post_times_and_both_headers(lid, index, entry_time):
    e = fixture()
    a, b = e.line('A'), e.line('B')
    a.update(sortAt=540, previousSortAt=535)
    b.update(sortAt=550, previousSortAt=544)
    first, second = e.P['A0'], e.P[f'{lid}{index}']
    first.update(entrySortAt=470, continuousStart=410)
    second.update(entrySortAt=entry_time, continuousStart=412)

    F.manual_place(e, first['pid'], lid, index, 'swap', 600, 'screen', update_sort_time=True)

    assert a['posts'][0]['occ'] == second['pid'] and e.line(lid)['posts'][index]['occ'] == first['pid']
    assert (second['line'], first['line']) == ('A', lid)
    assert (second['entrySortAt'], first['entrySortAt']) == (470, entry_time)
    assert (a['sortAt'], a['previousSortAt'], b['sortAt'], b['previousSortAt']) == (540, 535, 550, 544)
    assert (first['continuousStart'], second['continuousStart']) == (410, 412)
    assert first['lineStart'] == second['lineStart'] == 600


def test_manual_push7_exchange_clears_badges_but_is_not_counted_as_a_chain():
    e = fixture()
    e.P['A1'].update(start=420, flags=['7点岗', '送失物'])
    e.P['new0']['flags'] = ['推7点']
    e.P['new0']['exception'] = {'at': 603, 'assignment': {'kind': 'push7', 'target': 'A1'}}
    e.P['new0']['state'] = 'exception'
    F.manual_place(e, 'new0', 'A', 1, 'swap', 604, 'screen')
    assert e.P['A1']['flags'] == ['送失物'] and e.P['new0']['flags'] == []
    assert not e.P['new0'].get('exception')
    assert 'new0' not in F.push7_history(e)


def test_manual_recovery_from_head_replaces_the_original_middle_target_once():
    e = fixture()
    e.P['A1'].update(start=420, flags=['7点岗'])
    e.P['new0'].update(state='exception', exception={'at': 603, 'assignment': {
        'kind': 'push7', 'line': 'A', 'target': 'A1'}})
    F.manual_place(e, 'new0', 'A', 0, 'push', 604, 'manager', update_sort_time=True)
    assert occupants(e) == ['A0', 'new0', 'A2']
    assert e.P['A1']['state'] == 'pending'
    assert e.line('A')['sortAt'] == 435
    assert F.push7_history(e)['new0'] == (1, e.d['date'], 604)


def test_push7_history_ranks_only_currently_ready_people_and_protects_the_assigned_target():
    e = fixture()
    e.P['A2'].update(start=420, flags=['7点岗'])
    e.P['new0']['readyAt'] = 599
    e.P['new3']['readyAt'] = 601
    e.d['push7History'] = {'new0': [4, '2026-11-01', 435],
                          'new1': [2, '2026-11-02', 435],
                          'new2': [2, '2026-11-01', 435]}
    F.plan(e, 600)
    assert e.P['new2']['assign']['kind'] == 'push7'
    assert e.P['new0']['assign']['kind'] != 'push7'
    a, _ = F.confirmation_plan(e, 'new0', 600)
    assert a['line'] == 'B' and a['kind'] == 'push'
    assert F.execute(e, 'new2', 600, 'test', 'A')['executed']
    assert F.push7_history(e)['new2'] == (3, e.d['date'], 600)


def test_push7_updates_same_line_route_before_any_execution():
    e = fixture((4,))
    e.P['A1'].update(start=420, flags=['7点岗'])
    F.plan(e, 600)
    original = F.task_view(e, e.P['new0'], 600)
    e.line('A')['posts'][1]['occ'], e.line('A')['posts'][2]['occ'] = 'A2', 'A1'
    result = F.execute(e, 'new0', 600, 'test', 'A', original['push7Route'])
    assert result['line_changed'] and result['task']['line'] == 'A'
    assert occupants(e) == ['A0', 'A2', 'A1', 'A3']
    assert F.push7_history(e) == {}
    assert F.execute(e, 'new0', 600, 'test', 'A', result['task']['push7Route'])['executed']
    assert occupants(e) == ['A0', 'A2', 'new0', 'A3']


def test_push7_timeout_gives_next_ready_candidate_the_route_without_recording_a_completion():
    e = fixture((3,))
    e.P['A2'].update(start=420, flags=['7点岗'])
    e.P['new1']['readyAt'] = 602
    e.P['new2']['state'] = e.P['new3']['state'] = 'pending'
    F.tick(e, 600)
    assert e.P['new0']['assign']['kind'] == 'push7'
    F.tick(e, 602)
    assert e.P['new0']['state'] == 'exception'
    assert e.P['new1']['assign']['kind'] == 'push7'
    assert occupants(e) == ['A0', 'A1', 'A2'] and F.push7_history(e) == {}
    assert F.execute(e, 'new1', 602, 'test', 'A')['executed']
    assert F.push7_history(e) == {'new1': (1, e.d['date'], 602)}


def test_first_prearranged_person_is_never_shifted_before_their_start():
    e = fixture()
    e.P['A0'].update(state='notyet', start=700, line=None)
    F.plan(e, 600)
    F.execute(e, 'new0', 600, 'test', 'A')
    assert e.P['A0']['state'] == 'notyet' and e.P['A0']['line'] is None
    assert occupants(e) == ['new0', 'A1', 'A2']


def test_holds_are_skipped_and_cannot_be_dragged_until_released():
    e = fixture()
    e.line('A')['posts'][1]['hold'] = {'pid': 'A1', 'reason': '现场任务', 'since': 500}
    e.line('B')['active'] = False
    F.plan(e, 600)
    F.execute(e, 'new0', 600, 'test', 'A')
    assert occupants(e) == ['new0', 'A1', 'A0']
    with pytest.raises(E.ActionError, match='解除定岗'):
        F.manual_place(e, 'A1', 'A', 0, 'swap', 601, 'screen')


def test_restored_future_and_sick_person_can_be_manually_placed_without_changing_shift():
    e = fixture()
    e.P['new0'].update(state='notyet', start=700)
    F.manual_place(e, 'new0', 'A', 0, 'swap', 600, 'screen')
    assert e.P['new0']['state'] == 'onpost' and e.P['new0']['start'] == 700
    e.P['new1']['state'] = 'sick'
    F.pool(e, 'new1', 'rest', 600, 'test')
    assert e.P['new1']['state'] == 'rest' and e.P['new1']['assign']


@pytest.mark.parametrize('legacy', [False, True])
def test_early_manual_placement_obeys_inclusive_shift_end_on_push(legacy):
    early = 426 + 17/60
    eng = fixture((1,), now=early)
    person = eng.P['new0']
    person.update(state='notyet', start=435, end=960, readyAt=None)
    relief = eng.P['new1']
    relief.update(start=600, readyAt=930)
    for pid in ('new2', 'new3'):
        eng.P[pid].update(state='other')
    add_later_shifts(eng.P, (945, 975, 990))

    F.manual_place(eng, person['pid'], 'A', 0, 'swap', early, 'test')
    assert person['manualRestored'] and occupants(eng) == [person['pid']]
    if legacy:
        person.pop('manualRestoredAt')
    F.tick(eng, 435)
    assert not person['manualRestored'] and occupants(eng) == [person['pid']]
    F.tick(eng, 930)
    assert F.execute(eng, relief['pid'], 930, 'screen', 'A')['executed']
    assert occupants(eng) == [relief['pid']]
    assert person['state'] == 'done' and person['readyAt'] is None


def test_early_manual_placement_keeps_late_shift_in_rotation_in_last_twenty_minutes():
    eng = fixture((1,), now=944)
    add_later_shifts(eng.P, (810, 945, 975))
    person = eng.P['new0']
    person.update(state='notyet', start=945, end=1275, readyAt=None)
    for pid in ('new1', 'new2', 'new3'):
        eng.P[pid].update(state='other')

    F.manual_place(eng, person['pid'], 'A', 0, 'swap', 944, 'test')
    F.tick(eng, 945)
    assert not person['manualRestored']
    eng.d['closeAt'] = '23:59'
    F.pool(eng, person['pid'], 'pending', 1240, 'test')
    F.tick(eng, 1240)
    assert person['state'] == 'pending'
    F.pool(eng, person['pid'], 'rest', 1240, 'screen')
    F.tick(eng, 1255)
    assert F.execute(eng, person['pid'], 1255, 'screen', 'A')['executed']
    assert occupants(eng) == [person['pid']]


@pytest.mark.parametrize('break_start', [925, 930, 940 + 12 / 60])
def test_confirmed_break_allows_final_twenty_minute_push_but_respects_absence_and_shift_end(break_start):
    ready_at = break_start + 15
    e = fixture((1,), now=ready_at)
    person = e.P['new0']
    person.update(start=430, breakStart=break_start, readyAt=ready_at)
    for pid in ('new1', 'new2', 'new3'):
        e.P[pid]['state'] = 'other'
    for p in e.P.values():
        p['end'] = 960
    # The only occupied post belongs to the late shift, so the route is an ordinary push.
    e.S['lateShiftsByDay'] = {e.d['date']: [435 * 60]}
    F.plan(e, ready_at)
    assert person['assign']['kind'] == 'push'
    assert F.task_view(e, person, ready_at)['routes']
    person['absences'] = [{'start': 957, 'end': 970}]
    assert not F.eligible(e, person, ready_at)
    person['absences'] = []
    assert not F.eligible(e, person, 960)
    person['breakStart'] = None
    assert not F.eligible(e, person, ready_at)


def test_scheduled_opening_is_forecast_but_cannot_execute_early_or_timeout_while_closed():
    e = fixture((1,))
    e.line('A')['posts'][0].update(open=False, opened=False, openAt='10:30', manual=False, occ=None)
    F.tick(e, 600)
    assert e.P['new0']['assign']['notBefore'] == 630
    assert F.task_view(e, e.P['new0'], 600)['allowedAt'] == 630
    with pytest.raises(E.ActionError, match='计划加岗'):
        F.execute(e, 'new0', 600, 'test', 'A')
    F.tick(e, 620)
    assert e.P['new0']['state'] == 'rest'
    F.tick(e, 630)
    assert e.P['new0']['timeoutAt'] == 631
    F.execute(e, 'new0', 630, 'test', 'A')
    assert occupants(e) == ['new0'] and not e.line('A').get('adding')
    assert e.line('A')['sortAt'] == 435 and not e.line('A')['posts'][0]['openRequest']
