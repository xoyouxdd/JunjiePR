from copy import deepcopy

import pytest

from app.rotation import forecast as F, service as S
from app.rotation.engine import ActionError
from app.rotation.post_transfer import transfer
from app.rotation.staffing import warnings
from app.rotation.transfer_preview import payload as preview_payload
from test_rotation_forecast import fixture
from test_rotation_forecast_api import DAY, current, rotation, board, act, person
from test_rotation_shift_batch import batch_fixture


def test_five_and_three_become_four_and_four_without_changing_clocks_or_heads():
    eng = fixture((5, 3))
    before = deepcopy(eng.d)
    post = eng.line('A')['posts'][2]
    worker = eng.P[post['occ']]
    worker['entrySortAt'] = 450
    before_worker = deepcopy(worker)
    eng.d['plan']['crew'] = {'A#2': worker['pid'], 'A#4': 'A4', 'B#1': 'B1'}
    transfer(eng, {'line': 'A', 'post_key': post['key'], 'target_line': 'B', 'target_i': 1}, 600, 'test')
    assert [len(line['posts']) for line in eng.d['lines']] == [4, 4]
    assert eng.line('B')['posts'][1] is post
    assert post == before['lines'][0]['posts'][2]
    for field in ('lineStart', 'continuousStart', 'entrySortAt', 'state', 'readyAt'):
        assert worker[field] == before_worker[field]
    assert worker['line'] == 'B'
    assert [line['sortAt'] for line in eng.d['lines']] == [435, 435]
    assert eng.d['plan']['crew'] == {'A#3': 'A4', 'B#1': 'A2', 'B#2': 'B1'}
    assert sorted(p['occ'] for line in eng.d['lines'] for p in line['posts']) == sorted(
        p['occ'] for line in before['lines'] for p in line['posts'])


@pytest.mark.parametrize('position', [0, 3])
def test_insert_at_head_or_tail_and_accounting_does_not_double_count(position):
    eng = fixture((5, 3))
    segments = []
    eng.h.segment = lambda *args: segments.append(args)
    post = eng.line('A')['posts'][0]
    transfer(eng, {'line': 'A', 'post_key': post['key'], 'target_line': 'B', 'target_i': position}, 600, 'test')
    worker = eng.P['A0']
    assert eng.line('B')['posts'][position]['occ'] == 'A0'
    F.remove(eng, worker, 615)
    assert segments == [('A0', 'A', 435, 600), ('A0', 'B', 600, 615)]
    assert 'lineSegmentStart' not in worker


@pytest.mark.parametrize('case', ['same_line', 'bad_index', 'boolean_index', 'held', 'mode101', 'duplicate',
                                  'last_post', 'deferred_close', 'stale_occupant'])
def test_invalid_transfer_is_rejected_without_partial_mutation(case):
    eng = fixture((1 if case == 'last_post' else 5, 3))
    post = eng.line('A')['posts'][0]
    body = {'line': 'A', 'post_key': post['key'], 'target_line': 'B', 'target_i': 1}
    if case == 'same_line': body['target_line'] = 'A'
    if case == 'bad_index': body['target_i'] = 4
    if case == 'boolean_index': body['target_i'] = True
    if case == 'held': post['hold'] = {'pid': post['occ']}
    if case == 'deferred_close': post['closeAfterRelief'] = True
    if case == 'stale_occupant': post['occ'] = 'missing'
    if case == 'mode101': eng.line('B')['posts'][0]['mode101'] = {'phase': 'return'}
    if case == 'duplicate': eng.line('B')['posts'][0]['name'] = post['name']
    before = deepcopy(eng.d)
    with pytest.raises(ActionError): transfer(eng, body, 600, 'test')
    assert eng.d == before


def test_occupied_post_into_inactive_line_releases_worker_and_preserves_post_settings():
    eng = fixture()
    eng.line('B')['active'] = False
    post = eng.line('A')['posts'][0]
    post.update(openAt='09:30:00', openRequest=True, closeAt='11:30:00', closeMode='rest')
    segments = []
    eng.h.segment = lambda *args: segments.append(args)
    worker = eng.P[post['occ']]
    worker['batchResult'] = {'line': 'A'}
    effect = transfer(eng, dict(line='A', target_line='B', post_key=post['key'], target_i=1), 600, 'test')
    assert effect['workerOutcome'] == 'pending' and effect['postStatus'] == 'wait_line'
    assert worker['state'] == 'pending' and worker['line'] is None and worker['batchResult']['superseded']
    assert segments == [('A0', 'A', 435, 600)]
    assert [line['sortAt'] for line in eng.d['lines']] == [435, 435]
    assert not post['open'] and post['occ'] is None and post['since'] is None
    assert not F.indexes(eng.line('B'), 601)

    back = transfer(eng, dict(line='B', target_line='A', post_key=post['key'], target_i=0), 601, 'test')
    assert back['postStatus'] == 'opening' and back['workerOutcome'] is None
    assert eng.line('A')['posts'][0] is post and post['open'] and post['occ'] is None
    assert (post['openAt'], post['closeAt'], post['closeMode']) == ('09:30:00', '11:30:00', 'rest')
    assert worker['state'] == 'pending' and segments == [('A0', 'A', 435, 600)]


def test_inactive_line_to_inactive_line_keeps_closed_and_unopened_posts_distinct():
    eng = fixture((3, 2, 2))
    source = eng.line('A')
    source['active'] = eng.line('B')['active'] = False
    closed, unopened, _ = source['posts']
    closed.update(open=False, occ=None, draftClosed=True, manual=True)
    unopened.update(open=False, occ=None, opened=True)
    for post, status in ((closed, 'closed'), (unopened, 'wait_line')):
        effect = transfer(eng, dict(line='A', target_line='B', post_key=post['key'], target_i=0), 600, 'test')
        assert effect['postStatus'] == status and not post['open'] and not eng.line('B')['active']
        result = transfer(eng, dict(line='B', target_line='C', post_key=post['key'], target_i=0), 600, 'test')
        assert result['postStatus'] == ('open' if status == 'wait_line' else 'closed')
        assert post['open'] == (status == 'wait_line') and post['occ'] is None


@pytest.mark.parametrize('enable_before_due', [True, False])
def test_early_batch_opening_keeps_its_deadline_across_two_inactive_lines(enable_before_due):
    from app.rotation.forecast_service import batch_presentation

    eng = batch_fixture((5, 2, 2), 1)
    source = eng.line('A')
    source['posts'][1]['closeAt'] = '13:30'
    for post in source['posts'][2:]:
        del eng.P[post['occ']]
        post.update(openAt='13:30', opened=False, open=False, occ=None)
    for line_id in ('B', 'C'):
        line = eng.line(line_id)
        line['active'] = False
        for post in line['posts']:
            eng.P[post['occ']].update(state='pending', line=None)
            post.update(open=False, occ=None)
    F.tick(eng, 809, advance_batches=True)
    post = source['posts'][2]
    assert post['open'] and post['occ'] == 'A0'
    incoming = eng.P['late00']
    assert batch_presentation(eng, incoming, 809)['notice']
    unaffected = eng.P['A1']
    unaffected['batchResult'] = {'line': 'A', 'handoffChain': [{'destinationKey': 'A1'}]}

    first = transfer(eng, dict(line='A', target_line='B', post_key=post['key'], target_i=0), 809, 'test')
    assert first['postStatus'] == 'scheduled' and first['workerOutcome'] == 'pending'
    assert eng.P['A0']['state'] == 'pending' and eng.P['A0']['line'] is None
    assert incoming['batchResult']['superseded'] and not batch_presentation(eng, incoming, 809)['notice']
    assert not unaffected['batchResult'].get('superseded')
    second = transfer(eng, dict(line='B', target_line='C', post_key=post['key'], target_i=0), 809.5, 'test')
    assert second['postStatus'] == 'scheduled' and second['workerOutcome'] is None
    assert not eng.line('B')['active'] and not eng.line('C')['active'] and not post['occ']
    if enable_before_due:
        eng.line('C')['active'] = True
        F.resume_line_post(post)
    F.tick(eng, 810)
    if not enable_before_due:
        eng.line('C')['active'] = True
        F.resume_line_post(post)
        F.tick(eng, 811)
    assert post['open'] == enable_before_due and bool(post.get('openExpired')) != enable_before_due
    assert post['openAt'] == '13:30' and post['occ'] is None


@pytest.mark.parametrize('source_standby', [False, True])
def test_transfer_to_inactive_line_releases_opening_reservation_without_shifting_others(source_standby):
    eng = fixture()
    eng.line('A')['standby'] = source_standby
    eng.line('B').update(active=False, standby=True)
    original = eng.line('A')['posts'][0]
    for i in range(2):
        eng.line('A')['posts'][i]['seven'] = i + 1
        eng.P[f'A{i}'].update(start=420, state='notyet')
    eng.d['plan'].update(seven={'A#0': 'A0', 'A#1': 'A1'}, crew={'A#2': 'A2'},
                         push7=['new0', 'new1'])
    effect = transfer(eng, dict(line='A', target_line='B', post_key=original['key'], target_i=0), 400, 'test')
    plan = eng.d['plan']
    assert effect['workerOutcome'] == 'unassigned'
    assert eng.P['A0']['state'] == 'notyet' and eng.P['A0']['line'] is None
    assert plan['seven'] == {'A#0': 'A1'} and plan['crew'] == {'A#1': 'A2'}
    assert plan['push7'] == ['new1'] and plan['push7Targets'] == {'new1': 'A1'}
    assert original['seven'] == 1 and original['occ'] is None


@pytest.mark.parametrize('enable_at', [629 + 59 / 60, 630, 630 + 5 / 60])
def test_transferred_waiting_post_obeys_target_line_state_at_its_original_time(current, enable_at):
    post = board(current)['lines'][0]['posts'][1]
    key = post['key']
    act(current, {'action': 'rename_post', 'post_key': key, 'name': '定时加岗迁移测试'})
    act(current, {'action': 'post', 'line': 'A', 'i': 1, 'open': False})
    act(current, {'action': 'post', 'line': 'A', 'i': 1, 'open': True, 'openAt': '10:30:00'})
    act(current, {'action': 'line', 'line': 'B', 'active': False})
    act(current, {'action': 'post_transfer', 'line': 'A', 'target_line': 'B', 'post_key': key,
                  'target_i': 1, 'expected_snapshot': board(current)['forecastSnapshot']})
    data = board(current)
    lines = data['lines']
    assert not lines[1]['active']
    assert lines[1]['posts'][1]['scheduledOpening'] and lines[1]['posts'][1]['openAt'] == '10:30:00'
    assert data['postTransferOptions'][key]['status'] == 'scheduled'
    assert all(p['key'] != key for p in lines[0]['posts'])
    with current.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, current.attraction_id), DAY, enable_at, paused=True)
    act(current, {'action': 'line', 'line': 'B', 'active': True})
    if enable_at < 630:
        assert not board(current)['lines'][1]['posts'][1]['open']
        with current.factory() as db, S.transaction(db):
            S.set_sim_clock(S.load_config(db, current.attraction_id), DAY, 630, paused=True)
        S.tick_attraction(current.attraction_id)
    moved = board(current)['lines'][1]['posts'][1]
    assert moved['key'] == key
    assert moved['open'] == (enable_at < 630) and moved['openExpired'] == (enable_at >= 630)


@pytest.mark.parametrize('move_at', [629 + 59 / 60, 630])
def test_moving_waiting_post_off_inactive_line_does_not_revive_an_expired_addition(current, move_at):
    act(current, {'action': 'line', 'line': 'A', 'active': False})
    post = board(current)['lines'][0]['posts'][1]
    act(current, {'action': 'rename_post', 'post_key': post['key'], 'name': '从未开线移出的待加岗'})
    act(current, {'action': 'post', 'line': 'A', 'i': 1, 'open': True, 'openAt': '10:30:00'})
    with current.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, current.attraction_id), DAY, move_at, paused=True)
    S.tick_attraction(current.attraction_id)
    act(current, {'action': 'post_transfer', 'line': 'A', 'target_line': 'B', 'post_key': post['key'],
                  'target_i': 1, 'expected_snapshot': board(current)['forecastSnapshot']})
    assert board(current)['postTransferOptions'][post['key']]['status'] == ('scheduled' if move_at < 630 else 'expired')
    with current.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, current.attraction_id), DAY, 631, paused=True)
    S.tick_attraction(current.attraction_id)
    moved = board(current)['lines'][1]['posts'][1]
    assert moved['open'] == (move_at < 630) and moved['openExpired'] == (move_at >= 630)


def test_past_due_scheduled_withdrawal_follows_post_back_to_active_line(current):
    post = board(current)['lines'][0]['posts'][1]
    act(current, {'action': 'rename_post', 'post_key': post['key'], 'name': '定时撤岗迁移测试'})
    act(current, {'action': 'post', 'line': 'A', 'i': 1, 'open': False, 'closeAt': '10:05:00', 'close_mode': 'rest'})
    act(current, {'action': 'line', 'line': 'B', 'active': False})
    act(current, {'action': 'post_transfer', 'line': 'A', 'target_line': 'B', 'post_key': post['key'],
                  'target_i': 1, 'expected_snapshot': board(current)['forecastSnapshot']})
    with current.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, current.attraction_id), DAY, 610, paused=True)
    S.tick_attraction(current.attraction_id)
    body = {'line': 'B', 'target_line': 'A', 'post_key': post['key'], 'target_i': 1,
            'expected_snapshot': board(current)['forecastSnapshot']}
    with current.factory() as db:
        preview = preview_payload(db, current.attraction_id, body)
    assert preview['effect']['postStatus'] == 'closing'
    act(current, {**body, 'action': 'post_transfer', 'expected_preview': preview['digest']})
    data = board(current)
    moved = data['lines'][0]['posts'][1]
    assert not moved['open'] and moved['closeAt'] == '10:05:00'
    assert moved['closedAuto']
    assert data['postTransferOptions'][post['key']]['status'] == 'closed'


def test_warning_uses_shift_end_and_confirmed_breaks_and_does_not_mutate_state():
    eng = fixture((5, 3), now=1140)
    for p in eng.P.values(): p['end'] = 1300
    eng.P['A0']['end'] = eng.P['B0']['end'] = 1200
    for i in range(4):
        eng.P[f'new{i}'].update(state='pending', readyAt=None)
    before = deepcopy(eng.d)
    result = warnings(eng, 1140)
    point = next(item for item in result if item['at'] == 1200)
    assert point['requiredPosts'] == 8 and point['gap'] == 2
    assert {p['pid'] for p in point['leaving']} == {'A0', 'B0'}
    assert len(point['uncertain']) == 4
    assert eng.d == before
    eng.P['new0'].update(state='rest', readyAt=1199)
    assert next(p for p in warnings(eng, 1140) if p['at'] == 1200)['gap'] == 1


def test_future_unsigned_shift_is_not_guaranteed_supply_and_fixed_workers_are_counted():
    eng = fixture((3,), now=1140)
    for p in eng.P.values(): p['end'] = 1300
    eng.P['A0']['end'] = 1200
    for i in range(4): eng.P[f'new{i}'].update(state='other', manualPaused=True)
    eng.P['new0'].update(state='notyet', manualPaused=False, start=1200)
    eng.line('A')['posts'][1]['hold'] = {'pid': 'A1'}
    point = next(p for p in warnings(eng, 1140) if p['at'] == 1200)
    assert point['gap'] == 0 and point['available'] == 2 and point['pendingArrival'] == 1
    assert point['uncertain'][0]['reason'] == '未签到'
    eng.P['new0']['batchCheckedInFor'] = 1200
    point = next(p for p in warnings(eng, 1140) if p['at'] == 1200)
    assert point['gap'] == point['pendingArrival'] == 0 and point['available'] == 3
    eng.d['status'] = 'ended'
    assert warnings(eng, 1140) == []


def test_preopening_prearrangement_is_not_reported_as_an_operating_shortage():
    eng = fixture((5, 3), now=240)
    for p in eng.P.values():
        if p['state'] == 'onpost': p['state'] = 'notyet'
    assert warnings(eng, 240) == []


@pytest.mark.parametrize('missing', [0, 1])
def test_unsigned_opening_relief_and_seven_worker_cover_one_post(missing):
    eng = fixture((3,), now=404)
    for p in eng.P.values():
        p.update(state='other', manualPaused=True)
    plan = eng.d['plan']
    plan.update(seven={'A#0':'A0'}, crew={'A#1':'A1', 'A#2':'A2'},
                push7=['new0'], push7Targets={'new0':'A0'})
    for pid in ('A0', 'A1', 'A2', 'new0'):
        eng.P[pid].update(state='notyet', start=420 if pid=='A0' else 435, manualPaused=False)
    if missing:
        eng.P['A2']['state']='sick'
    eng.P['A1']['batchCheckedInFor']=435
    eng.P['new1'].update(state='pending', role='op', start=315, manualPaused=False)
    for minute in (404,435):
        if minute==435:
            for pid in ('A0','A1','A2'):
                p=eng.P[pid]
                if p['state']=='notyet':
                    p.update(state='onpost', lineStart=p['start'])
            eng.P['new0'].update(state='ready', openingReliefTarget='A0')
        point=next(w for w in warnings(eng,minute) if w['at']==435)
        assert (point['available'],point['pendingArrival'],point['gap'])==(1,2-missing,missing)
    eng.P['A0']['batchCheckInCorrectionFor']=420
    point=next(w for w in warnings(eng,435) if w['at']==435)
    assert (point['available'],point['pendingArrival'],point['gap'])==(2,1-missing,missing)


def test_signed_batch_already_placed_before_shift_start_is_not_counted_as_missing():
    eng = fixture((3,), now=1140)
    for p in eng.P.values(): p['end'] = 1300
    eng.P['A0']['start'] = 1200
    eng.P['A0']['batchOnPost'] = 1200
    eng.P['A1']['end'] = 1180
    for i in range(4): eng.P[f'new{i}'].update(state='other', manualPaused=True)
    point = next(p for p in warnings(eng, 1140) if p['at'] == 1180)
    assert point['available'] == 2 and point['gap'] == 1


def test_a_known_break_end_resolves_the_estimated_gap():
    eng = fixture((3,), now=1140)
    for p in eng.P.values(): p['end'] = 1300
    eng.P['A0']['end'] = 1180
    for i in range(4): eng.P[f'new{i}'].update(state='other', manualPaused=True)
    eng.P['new0'].update(state='rest', manualPaused=False, readyAt=1190)
    points = {p['at']: p for p in warnings(eng, 1140)}
    assert points[1180]['gap'] == 1 and points[1190]['gap'] == 0


def test_released_op_with_a_confirmed_break_counts_as_supply():
    eng = fixture((3,), now=1140)
    for p in eng.P.values(): p['end'] = 1300
    eng.P['A0']['end'] = 1200
    for i in range(4): eng.P[f'new{i}'].update(state='other', manualPaused=True)
    eng.P['new0'].update(role='op', state='rest', manualPaused=False, readyAt=1190)
    point = next(p for p in warnings(eng, 1140) if p['at'] == 1200)
    assert point['gap'] == 0 and point['available'] == 3


def test_persisted_transfer_is_atomic_and_stale_duplicate_cannot_move_again(current):
    initial = board(current)
    act(current, {'action': 'rename_post', 'post_key': initial['lines'][0]['posts'][0]['key'], 'name': 'A线塔台'})
    day = board(current)
    post = day['lines'][0]['posts'][0]
    source_worker = person(current, post['occ'])
    body = {'action': 'post_transfer', 'line': 'A', 'post_key': post['key'],
            'target_line': 'B', 'target_i': 1, 'expected_snapshot': day['forecastSnapshot']}
    assert act(current, body)['executed']
    changed = board(current)
    assert [len(line['posts']) for line in changed['lines']] == [1, 3]
    moved = person(current, post['occ'])
    assert moved['line'] == 'B'
    for field in ('continuousStart', 'lineStart', 'entrySortAt'):
        assert moved.get(field) == source_worker.get(field)
    with pytest.raises(S.ConfirmationConflict): act(current, body)
    assert board(current)['lines'] == changed['lines']
    for line, original in zip(changed['lines'], day['lines']):
        assert line['sortAt'] == original['sortAt']


def test_transfer_requires_snapshot_and_refuses_screen_actor(current):
    from types import SimpleNamespace
    day = board(current)
    body = {'action': 'post_transfer', 'line': 'A', 'post_key': day['lines'][0]['posts'][0]['key'],
            'target_line': 'B', 'target_i': 1}
    with pytest.raises(S.ConfirmationConflict): act(current, body)
    with pytest.raises(ActionError): act(current, {**body, 'expected_snapshot': day['forecastSnapshot']}, actor=SimpleNamespace(kind='screen'))


def test_employee_must_recheck_a_route_that_changed_after_a_post_transfer(current):
    initial = board(current)
    act(current, {'action': 'rename_post', 'post_key': initial['lines'][0]['posts'][0]['key'], 'name': 'A线入口'})
    before = board(current)
    employee = person(current, '5')
    task = employee['task']
    assert task
    act(current, {'action': 'post_transfer', 'line': 'A', 'post_key': before['lines'][0]['posts'][0]['key'],
                  'target_line': 'B', 'target_i': 1, 'expected_snapshot': before['forecastSnapshot']})
    stand = board(current)['lines']
    result = act(current, {'action': 'depart', 'pid': '5', 'confirmation_token': employee['confirmationTokens']['depart'],
                           'expected_line': task['line'], 'expected_route': task['routeSignature'],
                           'expected_kind': task['kind'], 'expected_push7': task.get('push7Route'),
                           'expected_opening': task.get('openingRoute')})
    assert result['line_changed']
    assert board(current)['lines'] == stand
    assert person(current, '5')['state'] == employee['state']
