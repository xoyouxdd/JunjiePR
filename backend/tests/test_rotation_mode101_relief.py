"""Real-day state transitions around 101, recovery (103) and morning handoffs."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from threading import Barrier, current_thread

import pytest

from app.rotation import batch_preview as BP, forecast as F, mode101, service as S
from app.rotation.models import RotationEvent
from test_rotation_batch_preview import advance, destination, display, roster, seed, settled, simultaneous_signs
from test_rotation_forecast import fixture, occupants
from test_rotation_forecast_api import DAY, act, board, current, person, rotation
from test_rotation_mode101_exit import confirm_route, depart, towers


def command(r, action, **fields):
    return act(r, dict(action=action, expected_snapshot=board(r)['forecastSnapshot'], **fields))


def saved(r):
    with r.factory() as db:
        return S.day_state(S.day_row(db, r.attraction_id, DAY))


def mark_out(eng, pid):
    eng.P[pid].update(requestedExit='out', requestedAway={'reason': '出圈', 'until': None,
                      'manual': {'actorName': 'test', 'reason': '现场支援', 'requestId': 'request'}})


@pytest.mark.parametrize('waiting', [False, True])
def test_tower_sickness_precedes_another_tower_finishing(current, waiting):
    command(current, 'sick', pid='1')
    day = towers(current, preparing=True)
    if waiting:
        command(current, 'mode101_target', post_key=day['lines'][0]['posts'][0]['key'], target_post_key=None)
    command(current, 'mode101', on=False)
    task = person(current)['task']
    assert (task['kind'], task['entryPost']) == ('sick', '塔台')
    assert task['departures'] == [{'pid': '1', 'outcome': 'sick'}]
    assert act(current, confirm_route(current))['executed']
    assert person(current, '1')['state'] == 'sick' and person(current, '3')['state'] == 'onpost'
    assert person(current, '2')['post'] == '出口'
    assert board(current)['lines'][1]['posts'][0]['mode101']['target'] is None


def morning_day(r):
    """One opening employee and four unseated, signed-in 07:15 candidates."""
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        S.set_sim_clock(cfg, DAY, 433, paused=True)
        row = S.day_row(db, r.attraction_id, DAY)
        state = S.day_state(row)
        state.update(lastTick=433, completedShiftBatches={}, shiftBatchWindowStarts={},
                     push7History={'5': [5, '2026-10-01', 434]})
        state['lines'] = state['lines'][:1]
        line = state['lines'][0]
        line.update(posts=line['posts'][:1], sortAt=420, previousSortAt=415)
        line['posts'][0].update(name='塔台', since=420, occ='1')
        state['persons']['1'].update(start=420, continuousStart=420, lineStart=420,
                                     flags=['7点岗'], batchCheckedInFor=420)
        for pid in ('2', '3', '4', '5'):
            state['persons'][pid].update(start=435, end=825 if pid == '5' else 960, state='notyet',
                                         readyAt=None, line=None, lineStart=None, continuousStart=None,
                                         assign=None, breakKind=None, batchCheckedInFor=435, forecastOrder=pid)
        state['plan'].update(seven={'A#0': '1'}, crew={}, push7=[], push7Targets={})
        eng, _ = S.engine_for(db, cfg, row, state)
        F.tick(eng, 433, advance_batches=True)
        S.save_day(db, row, state)
    command(r, 'mode101', on=True)


@pytest.mark.parametrize('active,requested', [(False, False), (False, True), (True, True)])
def test_opening_recovery_before_0714_keeps_preview_and_real_destination(current, active, requested):
    morning_day(current)
    if requested:
        command(current, 'away', pid='1', reason='现场支援')
    if not active:
        command(current, 'mode101', on=False)
    before = saved(current)
    assert not before['persons']['1'].get('push7Completion')
    assert before['mode101Active'] == active
    expected = 'away' if requested else 'pending'
    preview = person(current, '5')['previewAssign']
    assert preview['entryPost'] == '塔台' and preview['kind'] == 'push7'
    assert ('出圈' if requested else '休息室') in preview['routes'][-1]['to']
    for at in (434, 434, 435):
        advance(current, at)
        state = saved(current)
        line = state['lines'][0]
        assert (line['sortAt'], line['previousSortAt']) == (420, 415)
        assert line['posts'][0]['occ'] == '5' and bool(line['posts'][0].get('mode101')) == active
        worker = state['persons']['1']
        assert worker['state'] == expected and worker['push7Completion']['owner'] == '5'
        if requested:
            assert worker['away']['manual']['reason'] == '现场支援'
        assert state['persons']['5']['batchResult']['handoff']['outcome'] == expected
    with current.factory() as db:
        assert db.query(RotationEvent).filter_by(event_type='depart', employee_no='5').count() == 1


@pytest.mark.parametrize('active,waiting,requested', [
    (True, False, True), (False, True, True), (False, False, True), (False, False, False),
])
def test_delayed_0729_keeps_short_shift_and_never_repeats_on_reentry(current, active, waiting, requested):
    morning_day(current)
    advance(current, 448)
    if waiting:
        command(current, 'mode101_target', post_key=board(current)['lines'][0]['posts'][0]['key'], target_post_key=None)
    if requested:
        command(current, 'away', pid='1', reason='现场支援')
    if not active:
        command(current, 'mode101', on=False)
    settled()
    before = saved(current)
    assert before['persons']['1']['state'] == 'onpost'
    assert not before['persons']['1'].get('push7Completion')
    assert person(current, '5')['batchPreview']['entryPost'] == '塔台'
    for at in (449, 449, 450):
        advance(current, at)
    state = saved(current)
    outgoing = state['persons']['1']
    assert outgoing['state'] == ('away' if requested else 'pending')
    assert outgoing['sevenReplaced'] and outgoing['push7Completion']['owner'] == '5'
    post = state['lines'][0]['posts'][0]
    assert post['occ'] == '5' and bool(post.get('mode101')) == active
    if active:
        assert post['mode101']['target'] == post['key']
    with current.factory() as db:
        departures = db.query(RotationEvent).filter_by(event_type='depart').all()
        assert [(e.employee_no, json.loads(e.detail_json)['purpose']) for e in departures] == [('5', 'push7')]
        assert S.completed_push7(db, current.attraction_id, '2026-10-05')['5'][0] == 1
    if requested:
        command(current, 'back', pid='1')
        if active:
            command(current, 'mode101_swap', post_key=post['key'], pid='1')
        else:
            command(current, 'place', pid='1', line='A', i=0, place_mode='swap')
        returned = saved(current)['persons']['1']
        assert returned['state'] == 'onpost' and not F.seven_target(returned)


@pytest.mark.parametrize('cursor', [None, 0, 1])
def test_manual_103_push_honors_the_same_away_request_as_automatic_relief(current, cursor):
    day = towers(current)
    line = day['lines'][0]
    command(current, 'mode101_target', post_key=line['posts'][0]['key'],
            target_post_key=None if cursor is None else line['posts'][cursor]['key'])
    command(current, 'away', pid='1', reason='现场支援')
    command(current, 'mode101', on=False)
    expected = person(current)['task']
    assert expected['departures'] == [{'pid': '1', 'outcome': 'away'}]
    command(current, 'place', pid='5', line='A', i=0, place_mode='push', update_sort_time=True)
    state = saved(current)
    assert state['persons']['1']['state'] == 'away'
    assert state['persons']['1']['away']['manual']['reason'] == '现场支援'
    assert state['persons']['2']['state'] == 'onpost'
    actual = state['lines'][0]
    assert actual['sortAt'] == line['sortAt']
    assert [p['occ'] for p in actual['posts']] == [p['occ'] for p in expected['afterPosts']]
    assert not actual['posts'][0].get('mode101')


def test_manual_push_for_another_post_does_not_move_pending_103_worker():
    eng = fixture((4,))
    line = eng.line('A')
    slot = line['posts'][1]
    slot['name'] = '塔协'
    mode101.toggle(eng, True, 599, 'test')
    mark_out(eng, 'A1')
    mode101.toggle(eng, False, 600, 'test')
    before = deepcopy(slot)
    F.manual_place(eng, 'new0', 'A', 0, 'push', 600, 'test')
    assert slot == before and eng.P['A1']['requestedExit'] == 'out'
    assert occupants(eng) == ['new0', 'A1', 'A0', 'A2']
    assert depart(eng, 'new1')['executed'] and eng.P['A1']['state'] == 'away'


@pytest.mark.parametrize('cursor', [None, 'A1', 'A3'])
def test_0713_ordinary_dispatch_cannot_consume_a_reserved_103_handoff(cursor):
    eng = fixture((4,), now=433)
    for person in eng.P.values():
        person.update(start=390, lineStart=401, continuousStart=401)
    post = eng.line('A')['posts'][1]
    post['name'] = '塔台'
    eng.P['A1'].update(start=420, flags=['7点岗'])
    mode101.toggle(eng, True, 432, 'test')
    post['mode101']['target'] = cursor
    mode101.toggle(eng, False, 433, 'test')
    F.plan(eng, 433)
    assert eng.P['new0']['assign']['kind'] == 'push'
    assert depart(eng, 'new0', 433)['executed']
    assert occupants(eng) == ['new0', 'A1', 'A0', 'A2']
    assert mode101.returning(post) and F.seven_target(eng.P['A1'])
    assert not eng.P['A1'].get('push7Completion')


def test_manual_push_keeps_an_ordinary_103_waiting_exit_in_the_chain():
    eng = fixture((4,))
    post = eng.line('A')['posts'][1]
    post['name'] = '塔台'
    mode101.toggle(eng, True, 599, 'test')
    post['mode101']['target'] = None
    mode101.toggle(eng, False, 600, 'test')
    F.manual_place(eng, 'new0', 'A', 0, 'push', 600, 'test')
    assert occupants(eng) == ['new0', 'A0', 'A2', 'A3']
    assert eng.P['A1']['state'] == 'pending' and not post.get('mode101')


@pytest.mark.parametrize('request_kind', ['sick', 'away'])
def test_103_competing_manual_and_confirmed_relief_moves_only_once(current, request_kind):
    if request_kind == 'sick':
        command(current, 'sick', pid='1')
    towers(current, preparing=request_kind == 'sick')
    if request_kind == 'away':
        command(current, 'away', pid='1', reason='现场支援')
    command(current, 'mode101', on=False)
    request = confirm_route(current)
    manual = dict(action='place', pid='5', line='A', i=0, place_mode='push',
                  expected_snapshot=board(current)['forecastSnapshot'])
    gate = Barrier(8)

    def compete(i):
        gate.wait(timeout=10)
        try:
            result = act(current, dict(request if i % 2 else manual))
        except S.ConfirmationConflict:
            return 'stale'
        return 'duplicate' if result.get('duplicate') else 'applied'

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(compete, range(8)))
    assert results.count('applied') == 1
    state = saved(current)
    assert state['persons']['1']['state'] == request_kind
    assert state['persons']['3']['state'] == 'onpost'
    assert [post['occ'] for post in state['lines'][0]['posts']] == ['5', '2']
    with current.factory() as db:
        events = db.query(RotationEvent).filter_by(employee_no='5').filter(
            RotationEvent.event_type.in_(['depart', 'manual_forecast_complete'])).all()
        assert len(events) == 1
        moves = json.loads(events[0].detail_json)['moves']
        assert [(m['pid'], m.get('outcome')) for m in moves] == [('5', None), ('1', request_kind)]


@pytest.mark.parametrize('tower', [0, 1])
def test_101_pool_swap_honors_existing_sick_request(current, tower):
    pid = '1' if tower == 0 else '3'
    command(current, 'sick', pid=pid)
    day = towers(current)
    line = day['lines'][tower]
    command(current, 'mode101_swap', post_key=line['posts'][0]['key'], pid='5')
    d = saved(current)
    assert d['persons'][pid]['state'] == 'sick'
    assert not d['persons'][pid].get('requestedExit') and not d['persons'][pid].get('requestedSickId')
    post = d['lines'][tower]['posts'][0]
    assert mode101.fixed(post) and post['occ'] == '5' and post['mode101']['target'] == post['key']
    assert d['lines'][tower]['sortAt'] == line['sortAt']
    command(current, 'mode101', on=False)
    assert person(current, pid)['state'] == 'sick'


@pytest.mark.parametrize('kind', ['sick', 'away'])
def test_103_cancel_with_no_available_reliever_rejects_stale_manual_push(current, kind):
    if kind == 'sick':
        command(current, 'sick', pid='1')
    towers(current)
    with current.factory() as db, S.transaction(db):
        row = S.day_row(db, current.attraction_id, DAY)
        state = S.day_state(row)
        eng, _ = S.engine_for(db, S.load_config(db, current.attraction_id), row, state)
        F.pool(eng, '5', 'pending', 600, 'test')
        S.save_day(db, row, state)
    if kind == 'away':
        command(current, 'away', pid='1', reason='现场支援')
    command(current, 'mode101', on=False)
    day = board(current)
    assert not any(p.get('canDepart') for p in day['persons'])
    stale = dict(action='place', pid='5', line='A', i=0, place_mode='push',
                 expected_snapshot=day['forecastSnapshot'])
    p = person(current, '1')
    context = dict(date=DAY, state='onpost', readyAt=p['readyAt'],
                   sequence=p.get('confirmationSequence', 0), line='A', postIndex=0)
    act(current, dict(action='cancel_pending_' + kind, pid='1', person_context=context,
                      expected_request=p['pendingAwayRequest' if kind == 'away' else 'pendingSickRequest']))
    with pytest.raises(S.ConfirmationConflict):
        act(current, stale)
    assert board(current)['lines'] == day['lines']
    assert person(current, '5')['state'] == 'pending'
    assert not person(current, '1').get('towerRelief')


@pytest.mark.parametrize('kind,expected', [('sick', 'sick'), ('away', 'away'), ('off', 'done'), ('waiting', 'pending')])
def test_103_manual_confirmation_matches_direct_handoff(current, kind, expected):
    pid, i = ('3', 1) if kind == 'off' else ('1', 0)
    if kind == 'sick':
        command(current, 'sick', pid=pid)
    day = towers(current, preparing=kind == 'off')
    if kind == 'waiting':
        command(current, 'mode101_target', post_key=day['lines'][0]['posts'][0]['key'], target_post_key=None)
    if kind == 'away':
        command(current, 'away', pid=pid, reason='临时支援')
    command(current, 'mode101', on=False)
    line = board(current)['lines'][i]
    assert person(current, pid)['towerRelief']['outcome'] == ('rest' if expected == 'pending' else expected)
    command(current, 'place', pid='5', line=line['id'], i=0, place_mode='push', update_sort_time=True)
    actual = board(current)['lines'][i]
    assert person(current, pid)['state'] == expected
    assert actual['sortAt'] == line['sortAt']
    assert actual['posts'][0]['occ'] == '5' and actual['posts'][1]['occ'] == line['posts'][1]['occ']


@pytest.mark.parametrize('seven_index', [0, 1, 3])
def test_delayed_seven_receipt_matches_owner_and_only_protects_one_batch(seven_index):
    eng = fixture((4,), now=449)
    line = eng.line('A')
    worker = eng.P[f'A{seven_index}']
    worker.update(start=420, flags=['7点岗'])
    eng.d['plan']['seven'] = {f'A#{seven_index}': worker['pid']}
    for i in range(4):
        eng.P[f'new{i}'].update(start=435, end=825 if i == 3 else 960, readyAt=450,
                                breakStart=435, arriveAnchor=435, batchCheckedInFor=435)
    F.run_batch(eng, 449, 450, [])
    owner = worker['push7Completion']['owner']
    assert owner == 'new3' == line['posts'][seven_index]['occ']
    assert all(eng.P[f'new{i}']['state'] == 'onpost' for i in range(4))
    receipt = eng.P[owner]['batchResult']
    assert receipt['postKey'] == worker['pid'] and receipt['handoffChain'][0]['kind'] == 'push7'
    assert all(not p.get('hold') for p in line['posts'])
    assert [m['from'] for m in F.route(eng, {'owner': 'next', 'kind': 'push', 'line': 'A'}, 451)
            if m['from']] == [p['key'] for p in line['posts']]


@pytest.mark.parametrize('sick_index,seven_indexes', [(1, (0,)), (3, (1,)), (3, (0, 2)), (0, (1, 2))])
def test_sickness_on_same_line_first_preserves_original_seven_seats(sick_index, seven_indexes):
    eng = fixture((4,), now=449)
    eng.P[f'A{sick_index}']['requestedExit'] = 'sick'
    for index in seven_indexes:
        eng.P[f'A{index}'].update(start=420, flags=['7点岗'])
    for i in range(4):
        eng.P[f'new{i}'].update(start=435, end=825 if i >= 2 else 960, readyAt=450,
                                breakStart=435, arriveAnchor=435, batchCheckedInFor=435)
    F.run_batch(eng, 449, 450, [])
    assert eng.P[f'A{sick_index}']['state'] == 'sick'
    departures = [e for e in eng.h.events if e[0] == 'depart']
    assert departures[0][-1]['purpose'] == 'sick'
    assert len(departures) == 4
    owners = set()
    for index in seven_indexes:
        pid = f'A{index}'
        owner = eng.P[pid]['push7Completion']['owner']
        owners.add(owner)
        receipt = eng.P[owner]['batchResult']
        assert receipt['postKey'] == pid
        assert receipt['handoffChain'][0]['kind'] == 'push7'
        assert receipt['handoffChain'][0]['name'] == eng.P[pid]['name']
    assert len(owners) == len(seven_indexes) and owners <= {'new2', 'new3'}


def peak_day(case):
    eng, ids = roster(60, widths=(4, 5, 5, 5, 5, 5, 4, 4), total=168)
    a, b = (eng.line(lid)['posts'][0] for lid in ('A', 'B'))
    a['name'], b['name'] = '塔台', '塔协'
    if case == 'adjacent':
        for pid in ids[30:]:
            eng.P[pid]['start'] = 815
        for i in range(60, 90):
            eng.P[str(9010000 + i)]['start'] = 825
        eng.P['A0']['requestedExit'] = 'sick'
        eng.P['B0'].update(start=430, end=830)
        mode101.toggle(eng, True, 805, 'test')
        mode101.toggle(eng, False, 805, 'test')
        return eng, ids, [(809, ids[:30]), (814, ids[30:])]

    eng.d['lastTick'] = 445
    for i, line in enumerate(eng.d['lines']):
        line['sortAt'] = 420 + i
    for pid in ids:
        eng.P[pid].update(start=450, end=960)
    eng.P['A0'].update(start=420, lineStart=420, flags=['7点岗'], batchCheckedInFor=420)
    eng.d['plan'].update(seven={'A#0': 'A0'}, push7=[], push7Targets={})
    workers = [str(9010060 + i) for i in range(4)]
    for i, pid in enumerate(workers):
        eng.P[pid].update(state='rest', start=435, end=825 if i >= 2 else 960, readyAt=450,
                          breakStart=435, breakKind='rest', arriveAnchor=435, batchCheckedInFor=435)
    eng.d['push7History'] = {workers[2]: [5, '2026-10-01', 434], workers[3]: [3, '2026-10-01', 434]}
    if case != 'ordinary':
        mode101.toggle(eng, True, 445, 'test')
        mark_out(eng, 'A0')
        if case == 'resume':
            mode101.toggle(eng, False, 445, 'test')
    return eng, ids, [(449, ids + workers)]


@pytest.mark.parametrize('case', ['fixed', 'resume', 'adjacent'])
def test_concurrent_tower_check_ins_keep_dispatch_and_receipts(rotation, monkeypatch, case):
    """168 staff, 37 posts, 60 simultaneous sign-ins. Replaying a cutoff cannot repeat handoffs."""
    eng, ids, batches = peak_day(case)
    tokens = seed(rotation, eng)
    settled()
    trials = []
    project = BP.project

    def observe(*args, **kwargs):
        trials.append(current_thread().name)
        return project(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(F, 'shift_previews', lambda *a, **kw: pytest.fail('planned during sign-in'))
        patch.setattr(BP, 'project', observe)
        simultaneous_signs(rotation, ids, tokens)
        settled()
        assert set(trials) == {'rotation-batch-preview'}
    before = display(rotation, True)
    for at, workers in batches:
        expected = {pid: destination(before[pid]['batchPreview']) for pid in workers}
        advance(rotation, at)
        advance(rotation, at)
        after = display(rotation)
        assert {pid: destination(after[pid]['batchResult']) for pid in workers} == expected
        assert all(not after[pid]['batchPreview'] for pid in workers)
    state = saved(rotation)
    with rotation.factory() as db:
        events = db.query(RotationEvent)
        assert sorted(e.employee_no for e in events.filter_by(event_type='batch_check_in')) == ids
        departures = events.filter_by(event_type='depart').order_by(RotationEvent.id).all()
        assigned = [pid for _, group in batches for pid in group if before[pid]['batchPreview']['line']]
        assert sorted(e.employee_no for e in departures) == sorted(assigned)
        purposes = [json.loads(e.detail_json)['purpose'] for e in departures]
        people = state['persons']
        if case == 'adjacent':
            assert len(departures) == 60 and purposes[:2] == ['sick', 'off']
            assert people['A0']['state'] == 'sick' and people['B0']['state'] == 'done'
            assert all(not line['posts'][0].get('mode101') for line in state['lines'][:2])
        else:
            assert len(departures) == (36 if case == 'fixed' else 37)
            assert purposes[0] == 'push7' and purposes.count('push7') == 1
            assert departures[0].employee_no == people['A0']['push7Completion']['owner'] == '9010063'
            assert state['lines'][0]['posts'][0]['occ'] == '9010063'
            assert people['9010063']['batchResult']['handoffChain'][0]['kind'] == 'push7'
            assert before['9010063']['batchPreview']['postKey'] == 'A0'
            assert people['A0']['state'] == 'away' and people['A0']['away']['manual']['reason'] == '现场支援'
            assert mode101.fixed(state['lines'][0]['posts'][0]) == (case == 'fixed')
            assert S.completed_push7(db, rotation.attraction_id, '2026-10-05')['9010063'][0] == 1


def morning_adjacent(case):
    eng, ids, batches = peak_day(case)
    for pid in ids[30:]:
        eng.P[pid]['start'] = 455
    return eng, ids, [(449, ids[:30] + batches[0][1][60:]), (454, ids[30:])]


@pytest.mark.parametrize('case', ['fixed', 'resume', 'ordinary'])
def test_adjacent_morning_sign_ins_credit_only_the_final_tower_worker(rotation, monkeypatch, case):
    eng, ids, batches = morning_adjacent(case)
    tokens = seed(rotation, eng)
    settled()
    assert len(tokens) == 60
    with monkeypatch.context() as patch:
        patch.setattr(F, 'shift_previews', lambda *a, **kw: pytest.fail('planned during sign-in'))
        simultaneous_signs(rotation, ids, tokens)
        settled()
    before = display(rotation, True)
    owner = '9010063'
    assert before[owner]['batchPreview']['postKey'] == 'A0'
    for at, workers in batches:
        expected = {pid: destination(before[pid]['batchPreview']) for pid in workers}
        advance(rotation, at)
        advance(rotation, at)
        actual = display(rotation)
        assert {pid: destination(actual[pid]['batchResult']) for pid in workers} == expected
        d = saved(rotation)
        assert d['persons']['A0']['push7Completion']['owner'] == owner
        actual_seats = [post['occ'] for line in d['lines'] for post in line['posts'] if post.get('occ')]
        assert len(set(actual_seats)) == len(actual_seats)
        if at == 449:
            assert d['lines'][0]['posts'][0]['occ'] == owner
            assert d['persons']['A0']['state'] == ('pending' if case == 'ordinary' else 'away')
            assert [pid for pid in workers if '推7点' in actual[pid]['batchResult'].get('specialTasks', [])] == [owner]
        else:
            assert not any('推7点' in actual[pid]['batchResult'].get('specialTasks', []) for pid in workers)
            assert mode101.fixed(d['lines'][0]['posts'][0]) == (case == 'fixed')
        with rotation.factory() as db:
            events = db.query(RotationEvent)
            assert events.filter_by(event_type='batch_check_in').count() == 60
            assert [e.employee_no for e in events.filter_by(event_type='depart')
                    if json.loads(e.detail_json)['purpose'] == 'push7'] == [owner]
            assert S.completed_push7(db, rotation.attraction_id, '2026-10-05')[owner][0] == 1
    settled()
