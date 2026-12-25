
from copy import deepcopy
import json

import pytest

from app.rotation import forecast as F, forecast_service as API, service as S
from app.rotation import policies
from app.rotation.models import RotationEvent, RotationNotice, RotationSegment
from test_rotation_forecast import fixture, occupants
from test_rotation_forecast_api import act, board, current, person, rotation, DAY


def batch_fixture(counts, ready):
    eng = fixture(counts, now=809)
    template = deepcopy(eng.P['new0'])
    for pid in ('new0', 'new1', 'new2', 'new3'):
        del eng.P[pid]
    for n, line in enumerate(eng.d['lines']):
        line['sortAt'] = 780 + n
    for n in range(16):
        pid = f'late{n:02}'
        eng.P[pid] = dict(template, pid=pid, name=pid, start=810, end=1260,
                          state='notyet', readyAt=None, forecastOrder=pid)
        if n < ready:
            eng.P[pid]['batchCheckedInFor'] = 810
    return eng


def test_batch_presentation_expires_without_deleting_the_current_route():
    eng = batch_fixture((5,), 2)
    F.tick(eng, 809, advance_batches=True)
    p = eng.P['late00']
    snapshot = deepcopy(p['batchResult'])
    assert API.batch_presentation(eng, p, 809)['notice']
    assert API.batch_presentation(eng, p, 814 - 1/60)['notice']
    assert API.batch_presentation(eng, p, 814) == {
        'current': True, 'notice': False, 'at': 809, 'expiresAt': 814,
    }
    assert (p['pid'], 'batch') not in API.notices(eng, 814)
    assert p['batchResult'] == snapshot


def test_first_batch_freezes_opening_and_dispatches_at_0859():
    eng = batch_fixture((1,), 1)
    del eng.P['A0']
    eng.line('A')['posts'][0].update(occ=None, since=None)
    for p in eng.P.values():
        p['start'] = 540
    worker = eng.P['late00']
    worker['batchCheckedInFor'] = 540

    F.tick(eng, 539 - 1/60, advance_batches=True)
    assert 'dailyOpening' not in eng.d and 'completedShiftBatches' not in eng.d
    assert F.can_check_in(eng, eng.P['late01'], 539 - 1/60)

    F.tick(eng, 539, advance_batches=True)
    assert not F.can_check_in(eng, eng.P['late01'], 539)
    assert eng.d['dailyOpening']['captured_at'] == 539
    assert eng.d['completedShiftBatches'] == {str(540 * 60): 539}
    assert eng.d['shiftBatchWindowStarts'] == {str(540 * 60): 539}
    assert worker['state'] == 'onpost' and worker['lineStart'] == 540


def test_batch_presentation_is_superseded_by_rest_and_the_next_task():
    eng = batch_fixture((5,), 2)
    F.tick(eng, 809, advance_batches=True)
    p = eng.P['late00']
    original_posts = deepcopy(p['batchResult']['afterPosts'])
    F.pool(eng, p['pid'], 'rest', 810, 'test', remaining=15)
    assert not API.person_view(eng, p, 810)['batchPresentation']['current']
    assert (p['pid'], 'batch') not in API.notices(eng, 810)
    F.tick(eng, 825)
    view = API.person_view(eng, p, 825)
    assert view['task']
    assert not view['batchPresentation']['current']
    assert view['batchResult']['afterPosts'] == original_posts


def test_batch_route_does_not_revive_after_swapping_back_at_the_same_paused_time():
    eng = batch_fixture((5,), 2)
    F.tick(eng, 809, advance_batches=True)
    p = eng.P['late00']
    line, original = eng.find_post(p['pid'])
    other = (original + 1) % len(line['posts'])
    F.manual_place(eng, p['pid'], line['id'], other, 'swap', 810, 'test')
    F.manual_place(eng, p['pid'], line['id'], original, 'swap', 810, 'test')
    assert eng.find_post(p['pid'])[1] == original
    assert not API.batch_presentation(eng, p, 810)['current']
    # Old persisted snapshots without the superseded flag still need their original batch marker.
    p['batchResult'].pop('superseded')
    assert not API.batch_presentation(eng, p, 810)['current']


@pytest.mark.parametrize('previous', [600, 610])
def test_expired_batch_notice_is_closed_by_an_otherwise_idle_tick(current, previous):
    r = current
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        row = S.day_row(db, r.attraction_id, DAY)
        state = S.day_state(row)
        eng, _ = S.engine_for(db, cfg, row, state)
        p = eng.P['1']
        line, index = eng.find_post(p['pid'])
        for worker in eng.P.values():
            worker['assign'] = None
            if worker['state'] != 'onpost':
                worker.update(state='other', manualPaused=True)
        state['completedShiftBatches'] = {'36000': 600}
        p['batchOnPost'] = 600
        p['batchResult'] = {'start': 600, 'line': line['id'], 'post': line['posts'][index]['name'],
                            'postKey': line['posts'][index]['key']}
        S.save_day(db, row, state)
        S.sync_notices(db, r.attraction_id, state, eng, 600)
        db.flush()
        assert db.query(RotationNotice).filter_by(kind='batch_result', status='open').count() == 1
        state['lastTick'] = previous
        S.advance(db, cfg, row, state, max(605, previous))
        db.flush()
        assert db.query(RotationNotice).filter_by(kind='batch_result', status='open').count() == 0
        assert p['batchResult']


@pytest.mark.parametrize('counts,expected', [
    ((2, 3), 'ABBAB'),
    ((1, 2, 3, 2, 3), 'ABCDECEBDCE'),
])
def test_batch_skips_protected_workers_and_rests_overflow(counts, expected):
    eng = batch_fixture(counts, len(expected) + 1)
    F.tick(eng, 809, advance_batches=True)
    results = [eng.P[f'late{i:02}']['batchResult'] for i in range(len(expected) + 1)]
    assert ''.join(r['line'] for r in results[:-1]) == expected
    for n, line in enumerate(eng.d['lines']):
        lid = line['id']
        ids = [f'late{i:02}' for i, choice in enumerate(expected) if choice == lid]
        assert occupants(eng, lid) == ids[::-1]
        assert line['sortAt'] == 809
        for pid in ids:
            result = eng.P[pid]['batchResult']
            assert result['handoff']['outcome'] == 'pending'
            assert result['post'] == line['posts'][occupants(eng, lid).index(pid)]['name']
            assert [p['occ'] for p in result['afterPosts']] == occupants(eng, lid)
            assert all(p['occ'].startswith(lid) for p in result['beforePosts'])
    assert results[-1]['restUntil'] == 824
    assert eng.P['late15']['state'] == 'notyet'
    stand = deepcopy(eng.d['lines'])
    F.tick(eng, 809, advance_batches=True)
    assert eng.d['lines'] == stand
    F.tick(eng, 810, advance_batches=True)
    assert eng.P['late15']['state'] == 'ready'
    assert API.person_view(eng, eng.P['late15'], 810)['canDepart']


@pytest.mark.parametrize('off, arrivals, headings', [
    ((1, 3), (1, 2, 3, 4), ('4推', '推下班', '', '推下班')),
    ((0,), (1, 2, 3, 4), ('推下班', '3推', '', '')),
    ((1,), (1, 2, 3, 4), ('4推', '推下班', '', '')),
    ((1,), (4, 3, 1), ('3推', '推下班', '2推')),
])
def test_batch_handoff_follows_original_worker_at_each_final_post(off, arrivals, headings):
    eng = batch_fixture((5,), len(arrivals))
    eng.S['lateShiftsByDay'] = {eng.d['date']: [810 * 60]}
    names = ('塔台', '上客一', '上协一', '下协一', '大出口')
    for post, name in zip(eng.line('A')['posts'], names):
        post['name'] = name
    for i in off:
        eng.P[f'A{i}']['end'] = 809
    F.tick(eng, 809, advance_batches=True)
    notices = API.notices(eng, 809)
    line_pushes = max(int(task[:-1]) for task in headings if task.endswith('推'))
    for i, (person, task) in enumerate(zip(reversed(arrivals), headings)):
        pid = f'late{arrivals.index(person):02}'
        result = API.batch_result_view(eng.P[pid]['batchResult'])
        title = f'A线 · {names[i]}' + (f' · {task}' if task else '')
        assert result['heading'] == title
        assert result['linePushes'] == line_pushes
        assert result['instruction'].startswith(f'通知原{names[i]}的A{i}')
        assert notices[(pid, 'batch')][2] == f"{title}。{result['instruction']}"
        first_instruction = result['instruction'].split('。', 1)[0]
        if task == '推下班':
            assert first_instruction.endswith('下班')
        elif not task:
            assert first_instruction.endswith('下岗，回休息室')
        else:
            assert first_instruction.endswith(f"去{names[i + int(task[0])]}")

    for pid in (f'late{i:02}' for i in range(len(arrivals))):
        eng.P[pid]['batchResult'].pop('linePushes')
    for pid in (f'late{i:02}' for i in range(len(arrivals))):
        old = eng.P[pid]['batchResult']
        assert API.person_view(eng, eng.P[pid], 809, personal=True)['batchResult']['linePushes'] == line_pushes
        assert 'linePushes' not in old


def test_batch_handoffs_keep_personal_instructions_and_share_the_lines_shift_end_marker():
    eng = batch_fixture((5,), 2)
    eng.S['lateShiftsByDay'] = {eng.d['date']: []}
    names = ('塔台', '上客一', '上协一', '下协一', '大出口')
    for post, name in zip(eng.line('A')['posts'], names):
        post['name'] = name
    eng.P['A2']['end'] = 809
    F.tick(eng, 809, advance_batches=True)

    first = API.batch_result_view(eng.P['late01']['batchResult'])
    second = API.batch_result_view(eng.P['late00']['batchResult'])
    assert first['heading'] == 'A线 · 塔台 · 2推'
    assert first['instruction'] == '通知原塔台的A0去上协一。A0到岗后通知原上协一的A2下班'
    assert [part['text'] for part in first['instructionParts'] if part.get('emphasis')] == ['A2下班']
    assert first['shiftEndPosts'] == [eng.line('A')['posts'][2]['key']]
    assert second['heading'] == 'A线 · 上客一 · 2推'
    assert second['instruction'] == ('通知原上客一的A1去下协一。A1到岗后通知原下协一的A3去大出口。'
                                     'A3到岗后通知原大出口的A4下岗，回休息室')
    assert second['shiftEndPosts'] == first['shiftEndPosts']
    assert {item['pid']: item['outcome'] for item in first['departures']} == {'A2': 'done', 'A4': 'pending'}
    assert second['departures'] == first['departures']
    assert not any(part.get('emphasis') for part in second['instructionParts'])


@pytest.mark.parametrize('added,closed,personal', [
    ((4,), (), ((), (4,))),
    ((4,), (1,), ((4,), ())),
    ((3, 4), (), ((3,), (4,))),
])
def test_batch_marks_actual_openings_and_counts_participating_posts(added, closed, personal):
    eng = batch_fixture((5,), 2)
    posts = eng.line('A')['posts']
    for i in added + closed:
        del eng.P[posts[i]['occ']]
        posts[i].update(occ=None, open=False, opened=False)
        if i in added:
            posts[i].update(openAt='13:29', openRequest=True)
    F.tick(eng, 809, advance_batches=True)
    for i, own in enumerate(personal):
        result = API.batch_result_view(eng.P[f'late{i:02}']['batchResult'])
        assert result['heading'].endswith(' · 2推')
        assert [item['key'] for item in result['openingPosts']] == [posts[pos]['key'] for pos in added]
        assert [item['key'] for item in result['ownOpeningPosts']] == [posts[pos]['key'] for pos in own]
        assert [part['text'] for part in result['instructionParts'] if part.get('emphasis')] == [
            f"{eng.P[posts[pos]['occ']]['name']}去加{posts[pos]['name']}" for pos in own
        ]


def test_early_batch_uses_shift_time_for_openings_closures_and_handoff():
    eng = batch_fixture((5,), 1)
    line = eng.line('A')
    posts = line['posts']
    posts[1]['closeAt'] = '13:30'
    for post, opening in zip(posts[2:], ('13:30', '13:30', '13:30:01')):
        del eng.P[post['occ']]
        post.update(openAt=opening, opened=False, open=False, occ=None)
    F.tick(eng, 809 - 1 / 60, advance_batches=True)
    assert not eng.P['late00'].get('batchResult')
    F.tick(eng, 809, advance_batches=True)
    result = API.batch_result_view(eng.P['late00']['batchResult'])
    assert occupants(eng) == ['late00', 'A1', 'A0', None, None]
    assert posts[2]['open'] and not posts[3]['open'] and not posts[4]['open']
    assert result['openingPosts'] == [{'key': 'A2', 'name': 'A2'}]
    assert result['handoffChain'][0]['steps'] == 1
    assert '去加A2' in result['instruction']
    assert eng.P['A0']['lineStart'] == 810
    assert line['sortAt'] == 780
    for at in (809, 809.99, 810):
        F.tick(eng, at, advance_batches=True)
    assert posts[2]['occ'] == 'A0' and not posts[2]['openRequest']
    assert not posts[1]['open'] and posts[3]['open'] and not posts[4]['open']
    assert eng.P['late00']['confirmationSequence'] == 1


def test_early_batch_leaves_direct_exit_on_post_until_shift_start():
    eng = batch_fixture((2,), 1)
    worker = eng.P['A0']
    worker['absences'] = [{'label': 'KAPA', 'start': 810, 'end': 840, 'direct': True}]
    F.tick(eng, 809, advance_batches=True)
    assert occupants(eng) == ['A0', 'late00']
    assert worker['state'] == 'onpost'
    F.tick(eng, 810, advance_batches=True)
    assert worker['state'] == 'away' and worker['away']['reason'] == 'KAPA'


def test_batch_never_enters_a_deferred_closing_head():
    eng = batch_fixture((3,), 1)
    eng.S['lateShiftsByDay'] = {eng.d['date']: []}
    line = eng.line('A')
    line['posts'][0]['closeAt'] = '13:29'
    eng.P['A2']['end'] = 812
    F.tick(eng, 809, advance_batches=True)
    result = eng.P['late00']['batchResult']
    assert result['postKey'] == line['posts'][1]['key']
    assert not line['posts'][0]['open'] and occupants(eng) == [None, 'late00', 'A1']
    assert eng.P['late00']['confirmationSequence'] == 1


@pytest.mark.parametrize('early_batch', [False, True])
def test_deferred_head_after_skipped_101_post_cannot_receive_newcomer(early_batch):
    eng = batch_fixture((4,), int(early_batch))
    eng.S['lateShiftsByDay'] = {eng.d['date']: []}
    line = eng.line('A')
    line['posts'][0]['mode101'] = {'phase': 'return', 'target': line['posts'][3]['key']}
    line['posts'][1]['closeAt'] = '13:29'
    eng.P['A3']['end'] = 818
    person = eng.P['late00']
    if not early_batch:
        person.update(start=435, state='rest', readyAt=809)
    F.tick(eng, 809, advance_batches=early_batch)
    if not early_batch:
        task = F.task_view(eng, person, 809)
        assert task['entryPost'] == 'A2'
        assert F.execute(eng, person['pid'], 809, 'test', 'A', expected_route=task['routeSignature'])['executed']
    assert occupants(eng) == ['A0', None, 'late00', 'A2']
    assert person['confirmationSequence'] == 1


@pytest.mark.parametrize(('dispatch_at', 'scheduled_close', 'legacy_batch'), [
    (809, '13:30', False), (809 + 5/60, '13:29:03', False), (809 + 5/60, '13:27:03', True),
])
def test_deferred_close_finishing_after_start_refreshes_the_batch_once(dispatch_at, scheduled_close, legacy_batch):
    eng = batch_fixture((5,), 1)
    eng.S['lateShiftsByDay'] = {eng.d['date']: []}
    line = eng.line('A')
    closing, opening = line['posts'][2], line['posts'][4]
    closing.update(closeAt='13:30')
    del eng.P[opening['occ']]
    opening.update(openAt='13:30', open=False, opened=False, occ=None)
    F.tick(eng, dispatch_at, advance_batches=True)
    assert opening['occ'] and closing['occ'] == 'A2'
    target = opening['occ']
    eng.P[target]['end'] = 824
    F.tick(eng, 810, advance_batches=True)
    assert closing['closeAfterRelief'] == target
    if legacy_batch:
        # A saved three-minute batch can dispatch late while a previously due closure stays pending.
        eng.d.pop('shiftBatchWindowStarts', None)
    closing['closeAt'] = scheduled_close
    F.pool(eng, target, 'rest', 811, 'test')
    F.finish_deferred_closures(eng, 811)
    for _ in range(2):
        F.tick(eng, 811, advance_batches=True)
        person = eng.P['late00']
        result = person['batchResult']
        assert API.batch_presentation(eng, person, 811)['current']
        assert [(p['open'], p['occ']) for p in result['afterPosts']] == [(p['open'], p['occ']) for p in line['posts']]
        assert not closing['open'] and not closing['occ']
    assert [event[0] for event in eng.h.events].count('post_close') == 1
    assert [event[0] for event in eng.h.events].count('depart') == 1


def test_deferred_post_cannot_receive_a_manual_placement_or_another_withdrawals_worker():
    eng = fixture((4,), now=600)
    line = eng.line('A')
    line['posts'][1].update(closeAt='10:00', closeAfterRelief='A3')
    before = occupants(eng)
    for mode in ('push', 'swap'):
        with pytest.raises(F.ActionError, match='等待撤岗'):
            F.manual_place(eng, 'new0', 'A', 1, mode, 600, 'test')
    assert occupants(eng) == before
    plan = F.closure_plan(eng, line, 0, 600, 'push')
    assert plan['moves'][0]['to'] == line['posts'][2]['key']
    assert all(move['to'] != line['posts'][1]['key'] for move in plan['moves'])


def test_early_seven_relief_skips_a_post_closing_at_shift_start():
    eng = fixture((1,), now=434)
    eng.P['A0'].update(start=420, continuousStart=420, lineStart=420)
    eng.line('A')['posts'][0]['closeAt'] = '07:15'
    eng.d['plan'].update(seven={'A#0': 'A0'}, push7=['new0'], push7Targets={'new0':'A0'})
    eng.P['new0'].update(state='notyet', readyAt=None, batchCheckedInFor=435)
    F.tick(eng, 434, advance_batches=True)
    assert occupants(eng) == ['A0'] and not eng.P['new0'].get('batchOnPost')
    F.tick(eng, 435, advance_batches=True)
    assert not eng.line('A')['posts'][0]['open'] and occupants(eng) == [None]


@pytest.mark.parametrize(('mode', 'dispatch_at', 'close_at'), [
    ('direct', 809, '13:30'), ('rest', 809, '13:30'), ('push', 809, '13:30'),
    ('push_open', 809, '13:30'), ('push', 807, '13:28'),
])
def test_scheduled_withdrawal_updates_personal_batch_chain_without_redispatch(mode, dispatch_at, close_at, monkeypatch):
    eng = batch_fixture((5,), 2)
    line = eng.line('A')
    posts = line['posts']
    posts[2].update(closeAt=close_at, closeMode=mode)
    del eng.P[posts[4]['occ']]
    posts[4].update(openAt='13:30', opened=False, open=False, occ=None)
    with monkeypatch.context() as previous:
        previous.setattr(policies, 'BATCH_LEAD_MINUTES', 810 - dispatch_at)
        F.tick(eng, dispatch_at, advance_batches=True)
    sequences = {pid: eng.P[pid]['confirmationSequence'] for pid in ('late00', 'late01')}
    assert posts[2]['occ'] == 'A2' and posts[4]['occ']
    assert all(eng.P[pid]['batchResult']['postKey'] != posts[2]['key'] for pid in ('late00','late01'))
    for at in (809.99, 810, 810):
        F.tick(eng, at, advance_batches=True)
    assert not posts[2]['open'] and not posts[2]['occ']
    assert sequences == {pid: eng.P[pid]['confirmationSequence'] for pid in sequences}
    assert sum(e[0]=='post_close' for e in eng.h.events) == 1
    assert sum(e[0]=='depart' for e in eng.h.events) == 2
    assert eng.d['completedShiftBatches'][str(810 * 60)] == dispatch_at
    for pid in ('late00', 'late01'):
        person = eng.P[pid]
        result = person['batchResult']
        assert API.batch_presentation(eng, person, 810)['current']
        assert [(p['occ'], p['open']) for p in result['afterPosts']] == [(p['occ'],p['open']) for p in posts]
        for step in result['handoffChain']:
            if step['outcome'] == 'post':
                assert next(p['occ'] for p in posts if p['key']==step['destinationKey']) == step['name']
    assert len({p['occ'] for p in posts if p['occ']}) == sum(bool(p['occ']) for p in posts)


def test_batch_shift_end_marker_stays_on_the_affected_line():
    eng = batch_fixture((5, 5), 4)
    eng.S['lateShiftsByDay'] = {eng.d['date']: []}
    eng.P['A2']['end'] = 809
    F.tick(eng, 809, advance_batches=True)

    results = [API.batch_result_view(eng.P[f'late{i:02}']['batchResult']) for i in range(4)]
    line_a = [result for result in results if result['line'] == 'A']
    line_b = [result for result in results if result['line'] == 'B']
    assert line_a and line_b
    assert all(result['shiftEndPosts'] == [eng.line('A')['posts'][2]['key']] for result in line_a)
    assert all(result['shiftEndPosts'] == [] for result in line_b)


def test_older_direct_shift_end_results_keep_the_shift_end_label():
    legacy = {'line': 'A', 'post': '塔台',
              'handoff': {'post': '塔台', 'name': '王明', 'outcome': 'done'},
              'beforePosts': [{'key': 'a0', 'name': '塔台', 'occName': '王明'}]}
    result = API.batch_result_view(legacy)
    assert result['heading'] == 'A线 · 塔台 · 推下班'
    assert result['instruction'] == '通知原塔台的王明下班'
    assert result['shiftEndPosts'] == ['a0']


@pytest.mark.parametrize(('ready_at', 'delay_seconds'), [(809.5, 0), (809, 0), (809, 5)])
def test_batch_uses_resting_workers_first_and_keeps_their_ready_time_for_standing(ready_at, delay_seconds):
    eng = batch_fixture((2, 3), 1)
    eng.S['lateShiftsByDay'] = {eng.d['date']: [810 * 60]}
    eng.P['resting'] = dict(eng.P['late00'], pid='resting', name='resting', state='rest',
                           start=435, end=1200, readyAt=ready_at)
    eng.P['already_ready'] = dict(eng.P['resting'], pid='already_ready', readyAt=809 - 1/60)
    eng.P['away_at_dispatch'] = dict(eng.P['resting'], pid='away_at_dispatch',
                                     absences=[{'label': 'KAPA', 'start': 809, 'end': 845, 'direct': True}])
    eng.P['A1']['end'] = 820
    dispatch_at = 809 + delay_seconds/60
    F.tick(eng, dispatch_at, advance_batches=True)
    assert eng.P['A1']['state'] == 'done'
    assert eng.P['resting']['batchResult']['handoff'] == {
        'post': 'A0', 'name': 'A0', 'outcome': 'post', 'destination': 'A1', 'steps': 1}
    assert eng.line('A')['sortAt'] == dispatch_at
    assert eng.P['resting']['entrySortAt'] == dispatch_at
    assert eng.P['A0']['lineStart'] == ready_at
    assert eng.P['resting']['batchResult']['line'] == 'A'
    assert eng.P['late00']['batchResult']['line'] == 'B'
    assert 'batchResult' not in eng.P['already_ready']
    assert eng.P['away_at_dispatch']['state'] == 'away'
    assert 'batchResult' not in eng.P['away_at_dispatch']


def test_same_second_header_keeps_real_time_in_preview_and_execution():
    eng = batch_fixture((3,) * 8, 0)
    template = deepcopy(eng.P.pop('late00'))
    for i in range(19):
        pid = f'new{i:02}'
        eng.P[pid] = dict(template, pid=pid, start=435, end=1200, state='rest',
                          readyAt=810, forecastOrder=pid)
    expected = 'ABCDEFGHABCDEFGHABC'
    F.plan(eng, 810)
    assert ''.join(eng.P[f'new{i:02}']['assign']['line'] for i in range(19)) == expected
    for i, line in enumerate(expected):
        now = 810 if i < 8 else 810 + 1/60
        assert F.execute(eng, f'new{i:02}', now, 'test', line)['executed']
        assert eng.line(line)['sortAt'] == now
        assert eng.P[f'new{i:02}']['lineStart'] == eng.line(line)['sortAt']


def test_seven_people_over_three_lines_use_following_positions_after_the_batch():
    eng = batch_fixture((4, 4, 4), 7)
    F.tick(eng, 809, advance_batches=True)

    first_seven = [eng.P[f'late{i:02}'] for i in range(7)]
    assert ''.join(p['batchResult']['line'] for p in first_seven) == 'ABCABCA'
    assert all(p['lineStart'] == 810 and p['continuousStart'] == 810 for p in first_seven)
    assert {line['sortAt'] for line in eng.d['lines']} == {809}
    assert eng.line('A')['previousSortAt'] == 809

    F.tick(eng, 810, advance_batches=True)
    eighth = eng.P['late07']
    assert eighth['assign']['line'] == 'B'
    assert F.execute(eng, eighth['pid'], 810, 'test', 'B')['executed']
    assert eng.line('B')['sortAt'] == eighth['lineStart'] == 810


@pytest.mark.parametrize('shifts,expected', [
    ([(630, 7), (795, 27), (885, 7), (900, 1), (915, 6)], [795, 885, 915]),
    ([(885, 2), (900, 1), (915, 5)], [885, 915]),
    ([(900, 1), (915, 1)], []),
])
def test_late_shifts_default_to_latest_three_with_at_least_two_people(shifts, expected):
    eng = fixture()
    template = eng.P['new0']
    for start, p in enumerate(eng.P.values(), start=435):
        p['start'] = start
    for start, count in shifts:
        for i in range(count):
            pid = f'{start}-{i}'
            eng.P[pid] = dict(template, pid=pid, start=start, end=1200, forecastOrder=pid)
    assert F.default_late_shifts(policies.shift_counts(eng)) == [start * 60 for start in expected]
    assert {p['start'] for p in eng.P.values() if F.late_shift(eng, p)} == set(expected)


def test_late_shift_works_last_twenty_minutes_and_ordinary_exit_is_inclusive():
    eng = fixture()
    for start, p in enumerate(eng.P.values(), start=430):
        p.update(start=750 if p['state']=='onpost' else start, end=900)
    for i in range(3):
        eng.P[f'new{i}'].update(start=750, readyAt=885 if i == 0 else 895)
    eng.P['new2']['start'] = 700
    eng.P['new3'].update(state='pending')
    eng.P['A2'].update(start=430, end=910)
    F.tick(eng, 870)
    assert eng.P['new3']['state'] == 'done'
    assert not eng.preparing_shift_end(eng.P['B0'], 885)
    assert eng.can_board(eng.P['new0'], 885, 885)
    assert F.execute(eng, 'new0', 885, 'test', 'A')['executed']
    assert eng.P['A2']['state'] == 'done'
    assert F.execute(eng, 'new1', 895, 'test', 'B')['executed']
    assert eng.P['new1']['state'] == 'onpost'


def test_due_close_on_departing_worker_needs_no_relief():
    eng = batch_fixture((2, 3), 1)
    eng.P['A1']['end'] = 809
    eng.line('A')['posts'][1]['closeAt'] = '13:29'
    F.tick(eng, 809, advance_batches=True)
    assert eng.P['A1']['state'] == 'done'
    assert eng.line('A')['sortAt'] == 809
    assert eng.P['late00']['batchResult']['line'] == 'B'


def test_check_in_window_and_batch_commit_with_isolated_database(current, monkeypatch):
    r = current
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        row = S.day_row(db, r.attraction_id, DAY)
        state = S.day_state(row)
        base = state['persons']['5']
        for i in range(16):
            pid = f'{101+i}'
            state['persons'][pid] = dict(base, pid=pid, name=pid, state='notyet', start=810,
                                         end=1260, readyAt=None, forecastOrder=pid)
        state['persons']['5']['readyAt'] = 809
        S.save_day(db, row, state)
        S.set_sim_clock(cfg, DAY, 794, paused=True)
    def advance(minute):
        with r.factory() as db, S.transaction(db):
            S.set_sim_clock(S.load_config(db, r.attraction_id), DAY, minute, paused=True)
        S.tick_attraction(r.attraction_id)
    advance(794)
    assert person(r, '101')['upcomingShift']
    assert not person(r, '101')['canBatchCheckIn']
    advance(795)
    assert person(r, '101')['canBatchCheckIn']
    advance(809 - 1/60)
    worker = person(r, '101')
    assert worker['canBatchCheckIn'] and worker['batchCheckInDeadline'] == 809
    payload = dict(action='batch_check_in', pid='101', confirmation_token=worker['confirmationTokens']['batch_check_in'])
    assert act(r, payload)['executed']
    assert act(r, payload)['duplicate']
    assert person(r, '101')['batchCheckedIn']
    assert person(r, '101')['state'] == 'notyet'
    dispatch_at = 809 + 5/60
    with r.factory() as db:
        cfg = S.load_config(db, r.attraction_id)
        row = S.day_row(db, r.attraction_id, DAY)
        with monkeypatch.context() as patch:
            def fail_commit():
                raise RuntimeError('injected batch commit failure')
            patch.setattr(db, 'commit', fail_commit)
            with pytest.raises(RuntimeError, match='injected batch commit failure'), S.transaction(db):
                S.advance(db, cfg, row, S.day_state(row), dispatch_at)
    assert person(r, '101')['state'] == 'notyet'
    with r.factory() as db:
        state = S.day_state(S.day_row(db, r.attraction_id, DAY))
        assert not state.get('completedShiftBatches') and not state.get('shiftBatchWindowStarts')
    advance(dispatch_at)
    worker = person(r, '101')
    assert worker['state'] == 'onpost'
    assert worker['lineStart'] == 810
    assert worker['entrySortAt'] == dispatch_at
    assert next(l for l in board(r)['lines'] if l['id'] == worker['line'])['sortAt'] == dispatch_at
    assert person(r, '5')['state'] == 'onpost'
    assert person(r, '102')['state'] == 'notyet'
    advance(dispatch_at)
    with r.factory() as db:
        events = db.query(RotationEvent).filter_by(event_type='depart', actor_type='system').all()
        assert len(events) == 2 and all(e.minute == dispatch_at for e in events)
        assert db.query(RotationNotice).filter_by(kind='batch_result', status='open').count() == 2
        assert {seg.end_min for seg in db.query(RotationSegment)} == {809, 810}
    advance(810)
    assert person(r, '102')['awaitingShiftEntry']


def test_late_tick_dispatches_after_opening_and_carries_the_entry_header_through_a_push(rotation):
    from app.rotation.models import RotationDay
    eng = batch_fixture((4,), 1)
    line = eng.line('A')
    post = line['posts'][-1]
    del eng.P[post['occ']]
    post.update(occ=None, open=False, opened=False, openAt='13:29:03')
    state = eng.d
    state.update(date=DAY, lastTick=808)
    dispatch_at = 809 + 5/60
    with rotation.factory() as db, S.transaction(db):
        aid = rotation.attraction_id
        cfg = S.load_config(db, aid)
        row = RotationDay(attraction_id=aid, work_date=DAY, status='live',
                          state_json=json.dumps(state), version=1)
        db.add(row)
        db.flush()
        assert S.advance(db, cfg, row, state, dispatch_at)
        saved, _ = S.engine_for(db, cfg, row, S.day_state(row))
        arriving = saved.P['late00']
        assert saved.d['completedShiftBatches'][str(810 * 60)] == dispatch_at
        assert saved.d['shiftBatchWindowStarts'][str(810 * 60)] == 809
        assert saved.line('A')['sortAt'] == arriving['entrySortAt'] == 780
        assert arriving['lineStart'] == 810
        assert arriving['batchResult']['openingPosts'] == [{'key': post['key'], 'name': post['name']}]
        assert arriving['batchResult']['afterPosts'][0]['entrySortAt'] == 780

        F.tick(saved, 811)
        next_person = saved.P['late01']
        assert F.execute(saved, next_person['pid'], 811, 'test', 'A')['executed']
        assert occupants(saved)[:2] == ['late01', 'late00']
        assert saved.line('A')['sortAt'] == next_person['entrySortAt'] == 811
        assert arriving['entrySortAt'] == 780
        assert S.lines_view(saved)[0]['posts'][1]['entrySortAt'] == 780


def test_scheduled_close_inside_relief_path_waits_for_relief():
    eng = batch_fixture((3, 3), 1)
    eng.S['lateShiftsByDay'] = {eng.d['date']: [810 * 60]}
    eng.P['A2']['end'] = 809
    eng.line('A')['posts'][1]['closeAt'] = '13:29'
    F.tick(eng, 809, advance_batches=True)
    assert eng.P['A2']['state'] == 'done'
    assert occupants(eng, 'A') == ['late00', None, 'A1']
    assert eng.line('A')['sortAt'] == 809
    assert eng.P['late00']['batchResult']['handoff'] == {
        'post': 'A0', 'name': 'A0', 'outcome': 'pending'}


@pytest.mark.parametrize('count', [1, 15])
def test_ordinary_shifts_use_the_check_in_window_at_any_headcount(count):
    eng = batch_fixture((2, 3), 2)
    for i in range(count, 16):
        del eng.P[f'late{i:02}']
    p = eng.P['late00']
    assert not F.can_check_in(eng, p, 795 - 1/60)
    assert F.can_check_in(eng, p, 795)
    assert not F.can_check_in(eng, p, 809)
    F.tick(eng, 809, advance_batches=True)
    assert p['state'] == 'onpost'
    assert p['batchResult']['start'] == 810


@pytest.mark.parametrize(('start', 'cutoff'), [(420, 417), (435, 434)])
def test_prearranged_early_post_only_marks_unsigned_workers(start, cutoff):
    eng = fixture((1,), now=start - 15)
    worker = eng.P['A0']
    worker.update(state='notyet', start=start)

    post_before = S.lines_view(eng, now=start - 15 - 1/60)[0]['posts'][0]
    assert 'pendingCheckIn' not in post_before and 'missedCheckIn' not in post_before
    assert S.lines_view(eng, now=start - 15)[0]['posts'][0]['pendingCheckIn']
    assert S.lines_view(eng, now=cutoff - 1/60)[0]['posts'][0]['pendingCheckIn']
    assert S.lines_view(eng, now=cutoff)[0]['posts'][0]['missedCheckIn']

    worker['batchCheckedInFor'] = start
    for minute in (start - 15, cutoff):
        signed_post = S.lines_view(eng, now=minute)[0]['posts'][0]
        assert signed_post['occ'] == worker['pid']
        assert 'pendingCheckIn' not in signed_post and 'missedCheckIn' not in signed_post


@pytest.mark.parametrize('start', [300, 315])
def test_0500_and_0515_can_check_in_but_enter_pending_rest(start):
    eng = fixture(now=start - 15)
    worker = eng.P['new0']
    worker.update(state='notyet', start=start, readyAt=None, batchCheckedInFor=start)
    eng.d['plan']['crew']['A#0'] = worker['pid']
    assert F.can_check_in(eng, worker, start - 15)
    assert F.can_check_in(eng, worker, start - 1 - 1/60)
    assert not F.can_check_in(eng, worker, start - 1)
    F.tick(eng, start - 1, advance_batches=True)
    assert worker['state'] == 'notyet'
    F.tick(eng, start, advance_batches=True)
    assert worker['state'] == 'pending' and not worker.get('batchResult')


@pytest.mark.parametrize(('shift', 'pool', 'duration'), [
    (420, 'rest', 15), (435, 'rest', 15), (435, 'pending', None), (435, 'meal', 45),
])
def test_early_prearranged_pool_move_keeps_original_shift(shift, pool, duration):
    moved_at = 241 + 2/60
    eng = fixture((2,), now=moved_at)
    worker = eng.P['A0']
    worker['start'] = shift
    eng.d['plan']['crew']['A#0'] = worker['pid']

    F.pool(eng, worker['pid'], pool, moved_at, 'test')
    assert worker['state'] == 'notyet' and worker['initialPool'] == pool
    assert worker['start'] == shift and worker['readyAt'] is None
    assert worker['pid'] not in eng.d['plan']['crew'].values()
    for minute in (moved_at + 16, shift - 1/60):
        F.tick(eng, minute)
        assert worker['state'] == 'notyet' and not worker.get('assign') and not worker.get('exception')
    assert F.can_check_in(eng, worker, shift - 15)
    F.tick(eng, shift)
    assert worker['state'] == pool
    if duration is None:
        assert worker['readyAt'] is None
    else:
        assert worker['breakStart'] == shift
        assert worker['readyAt'] == shift + duration
        assert F.deadline(eng, worker, shift) == shift + duration + 1


@pytest.mark.parametrize('start', [360, 390, 420, 430, 435])
def test_shifts_at_or_before_0715_are_not_dispatched_three_minutes_early(start):
    eng = fixture(now=start - 15)
    worker = eng.P['new0']
    worker.update(state='notyet', start=start, readyAt=None, batchCheckedInFor=start)
    F.tick(eng, start - 3, advance_batches=True)
    assert worker['state'] == 'notyet' and not worker.get('batchResult')


def relief_with_preassigned_rest():
    eng = fixture((1, 1, 1), now=433)
    for pid in ('A0', 'B0'):
        eng.P[pid].update(start=420, lineStart=420)
    eng.d['plan'].update(seven={'A#0': 'A0', 'B#0': 'B0'},
                         push7=['C0', 'new3'], push7Targets={'C0': 'A0', 'new3': 'B0'})
    eng.P['C0']['batchCheckedInFor'] = 435
    for pid in ('new0', 'new1', 'new2', 'new3'):
        eng.P[pid].update(state='notyet', readyAt=None, initialPool='rest',
                          initialPoolRemaining=15, batchCheckedInFor=435)
    return eng


@pytest.mark.parametrize('mode', ['rest', 'push', None])
def test_seven_worker_returning_after_scheduled_closure_is_not_a_new_relief_target(mode):
    eng = fixture((1, 2), now=433)
    worker = eng.P['A0']
    worker.update(start=420, lineStart=420, flags=['7点岗', '送失物'], batchCheckedInFor=420)
    eng.d['plan']['seven'] = {'A#0': 'A0'}
    eng.line('A')['posts'][0].update(closeAt='07:15', closeMode=mode)
    for i in range(4):
        eng.P[f'new{i}'].update(state='pending', readyAt=None, breakStart=None)
    for now in (434, 435, 435, 436):
        F.tick(eng, now, advance_batches=True)
    assert worker['state'] == 'pending' and worker['readyAt'] is None
    assert worker['walkbackSince'] == 435 and worker['flags'] == ['送失物']
    assert worker['sevenReplaced'] and not worker.get('push7Completion')
    F.pool(eng, 'A0', 'rest', 437, 'test', confirmed=True)
    F.pool(eng, 'new0', 'rest', 438, 'test', confirmed=True)
    F.tick(eng, 452)
    assert F.execute(eng, 'A0', 452, 'test', 'B')['executed']
    assert eng.P['new0']['assign']['kind'] == 'push'
    assert F.execute(eng, 'new0', 453, 'test', 'B')['executed']
    assert occupants(eng, 'B') == ['new0', 'A0']
    assert not F.push7_history(eng)


def test_withdrawal_during_opening_preserves_other_binding_and_real_completion():
    eng = relief_with_preassigned_rest()
    eng.line('A')['posts'][0].update(closeAt='07:15', closeMode='rest')
    F.tick(eng, 434, advance_batches=True)
    assert occupants(eng) == ['A0'] and occupants(eng, 'B') == ['new3']
    completion = deepcopy(eng.P['B0']['push7Completion'])
    assert completion['owner'] == 'new3'
    F.withdraw_post(eng, eng.line('B'), 0, 434.5, 'test', 'rest')
    for now in (434.5, 435, 435, 436):
        F.tick(eng, now, advance_batches=True)
    assert eng.P['new3']['state'] == 'pending' and eng.P['new3']['readyAt'] is None
    assert not eng.P['A0'].get('push7Completion')
    assert eng.P['B0']['push7Completion'] == completion
    assert F.push7_history(eng) == {'new3': (1, eng.d['date'], 434)}
    assert [e[2] for e in eng.h.events if e[0] == 'depart'] == ['new3']
    assert eng.line('A')['sortAt'] == 435


def test_withdrawal_only_retires_the_seven_worker_who_actually_exits():
    eng = fixture((2,))
    for pid in ('A0', 'A1'):
        eng.P[pid].update(start=420, flags=['7点岗'])
    F.withdraw_post(eng, eng.line('A'), 0, 600, 'test', 'push')
    assert occupants(eng) == [None, 'A0'] and F.seven_target(eng.P['A0'])
    assert eng.P['A1']['sevenReplaced'] and not F.push7_history(eng)


def test_partial_relief_never_redispatches_a_reliever_moved_back_to_rest():
    eng = relief_with_preassigned_rest()
    eng.act_post_hold('A', 0, 'A0', True, '现场', 433, 'test')
    F.tick(eng, 434, advance_batches=True)
    F.pool(eng, 'new3', 'rest', 434.1, 'test')
    eng.act_post_hold('A', 0, 'A0', False, '', 434.2, 'test')
    eng.d['push7History'] = {pid: (5, '2026-11-01', 434) for pid in ('new0', 'new1', 'new2')}
    F.tick(eng, 434.5, advance_batches=True)
    assert occupants(eng) == ['new0'] and eng.P['new3']['initialPool'] == 'rest'
    assert [e[2] for e in eng.h.events if e[0] == 'depart'] == ['new3', 'new0']


def test_partial_relief_retries_after_hold_without_resetting_first_receipt():
    eng = relief_with_preassigned_rest()
    eng.act_post_hold('A', 0, 'A0', True, '现场', 433, 'test')
    F.tick(eng, 434, advance_batches=True)
    first = deepcopy(eng.P['new3']['batchResult'])
    assert occupants(eng) == ['A0'] and occupants(eng, 'B') == ['new3']
    eng.act_post_hold('A', 0, 'A0', False, '', 434.2, 'test')
    assert F.shift_previews(eng, 434.2)['new0']['target'] == 'A0'
    for now in (434.5, 434.5, 434.99, 435):
        F.tick(eng, now, advance_batches=True)
        assert occupants(eng) == ['new0'] and occupants(eng, 'B') == ['new3']
        assert eng.P['new3']['batchResult'] == first
        assert eng.d['completedShiftBatches']['26100'] == 434
        assert [e[-1]['target'] for e in eng.h.events if e[0] == 'depart'] == ['B0', 'A0']
    assert not API.batch_presentation(eng, eng.P['new3'], 439)['notice']
    assert API.batch_presentation(eng, eng.P['new0'], 439)['expiresAt'] == 439.5


@pytest.mark.parametrize('start,end,expected', [
    (430, 434, 434), (430, 434.5, 434.5), (430, 435, None),
    (434, 435, None), (434.25, 434.75, 434.75), (435, 480, None),
])
def test_relief_absence_covers_dispatch_through_shift(start, end, expected):
    eng = relief_with_preassigned_rest()
    for pid in ('new1', 'new2', 'new3'):
        eng.P[pid].pop('batchCheckedInFor')
    eng.P['new0']['absences'] = [{'start': start, 'end': end, 'label': 'TR'}]
    for now in (434, 434.5, 434.75, 434.99):
        F.tick(eng, now, advance_batches=True)
        assert occupants(eng) == (['new0'] if expected is not None and now >= expected else ['A0'])
    assert eng.d.get('completedShiftBatches', {}).get('26100') == expected


@pytest.mark.parametrize('legacy', [False, True])
def test_cancelled_binding_cannot_override_push7_history(legacy):
    eng = relief_with_preassigned_rest()
    eng.d['push7History'] = {'new3': (10, '2026-11-01', 434)}
    F.pool(eng, 'new3', 'rest', 433, 'test')
    plan = eng.d['plan']
    assert 'new3' not in plan['push7']
    if legacy:
        plan['push7Targets']['new3'] = 'B0'
    else:
        assert 'new3' not in plan['push7Targets']
    assert F.shift_previews(eng, 433)['new0']['target'] == 'B0'
    F.tick(eng, 434, advance_batches=True)
    assert occupants(eng, 'B') == ['new0'] and occupants(eng) == ['new1']
    assert eng.P['new3']['initialPool'] == 'rest'


def test_signed_rest_fills_actual_seven_posts_once_and_preserves_original_binding():
    eng = relief_with_preassigned_rest()
    eng.P['new0'].pop('batchCheckedInFor')
    F.tick(eng, 433.99, advance_batches=True)
    preview = F.shift_previews(eng, 433.99)
    assert preview['new1']['target'] == 'A0' and preview['new3']['target'] == 'B0'
    assert eng.P['new1']['initialPool'] == 'rest'
    assert occupants(eng) == ['A0'] and occupants(eng, 'B') == ['B0']
    for now in (434, 434, 434.99, 435):
        F.tick(eng, now, advance_batches=True)
        assert occupants(eng) == ['new1'] and occupants(eng, 'B') == ['new3']
        assert occupants(eng, 'C') == ['C0']
        assert len([e for e in eng.h.events if e[0] == 'depart']) == 2
        for pid in ('new1', 'new3'):
            p = eng.P[pid]
            assert p['lineStart'] == 434 and p['batchOnPost'] == 435
            assert 'initialPool' not in p and 'initialPoolRemaining' not in p
            assert API.batch_result_view(p['batchResult'])['specialTasks'] == ['推7点']
    assert all(F.morning_rest(eng.P[pid]) for pid in ('new0', 'new2'))
    F.tick(eng, 449, advance_batches=True)
    assert eng.P['new0']['state'] == 'rest'
    assert eng.P['new2']['batchResult']['start'] == 450


def test_unbound_original_reliever_precedes_fallback_then_history_breaks_tie():
    eng = relief_with_preassigned_rest()
    eng.d['plan']['push7Targets'].pop('new3')
    eng.d['push7History'] = {'new3': (5, '2026-11-01', 434), 'new0': (1, '2026-11-02', 434)}
    F.tick(eng, 434, advance_batches=True)
    assert occupants(eng, 'B') == ['new3']
    assert occupants(eng) == ['new1']
    assert eng.P['new0']['initialPool'] == eng.P['new2']['initialPool'] == 'rest'


@pytest.mark.parametrize('blocked', [
    {'initialPool': 'sick'}, {'initialPool': 'away'}, {'initialPool': 'meal'},
    {'initialPool': 'pending'}, {'manualPaused': True}, {'role': 'op'},
    {'absences': [{'start': 435, 'end': 500}]}, {'batchCheckedInFor': 420},
])
def test_empty_relief_can_retry_but_never_bypasses_restrictions(blocked):
    eng = relief_with_preassigned_rest()
    eng.P['new3'].update(blocked)
    eng.d['plan']['crew']['C#1'] = 'new0'
    eng.line('C')['posts'].append(dict(name='C1', key='C1', open=True, opened=True, occ=None))
    for pid in ('new1', 'new2'):
        eng.P[pid].pop('batchCheckedInFor')
    F.tick(eng, 434, advance_batches=True)
    assert str(435 * 60) not in eng.d.get('completedShiftBatches', {})
    assert occupants(eng) == ['A0'] and occupants(eng, 'B') == ['B0']
    eng.P['new1']['batchCheckedInFor'] = 435
    F.tick(eng, 434.5, advance_batches=True)
    assert occupants(eng) == ['new1'] and occupants(eng, 'B') == ['B0']
    assert eng.d['completedShiftBatches'][str(435 * 60)] == 434.5


@pytest.mark.parametrize('reason', ['closing', 'timed', 'hold', 'sick'])
def test_only_available_reliever_skips_unavailable_first_target(reason):
    eng = relief_with_preassigned_rest()
    for pid in ('new1', 'new2', 'new3'):
        eng.P[pid].pop('batchCheckedInFor')
    post = eng.line('A')['posts'][0]
    if reason == 'closing':
        post['closeAt'] = '07:15'
    elif reason == 'timed':
        eng.P['A0']['absences'] = [{'start': 435, 'end': 480, 'label': 'TR'}]
    elif reason == 'hold':
        post['hold'] = {'reason': '定岗'}
    else:
        eng.P['A0']['requestedExit'] = 'sick'
    F.tick(eng, 434, advance_batches=True)
    assert occupants(eng) == ['A0'] and occupants(eng, 'B') == ['new0']


def test_partial_relief_reloads_between_dispatches_and_expires_notices_separately(rotation):
    from app.rotation.models import RotationDay
    eng = relief_with_preassigned_rest()
    eng.d['date'] = DAY
    eng.P['new3']['absences'] = [{'start': 430, 'end': 434.5}]
    for pid in ('new1', 'new2'):
        eng.P[pid].pop('batchCheckedInFor')
    with rotation.factory() as db, S.transaction(db):
        row = RotationDay(attraction_id=rotation.attraction_id, work_date=DAY, status='live',
                          state_json=json.dumps(eng.d), version=1)
        db.add(row)
        db.flush()
        S.advance(db, S.load_config(db, rotation.attraction_id), row, eng.d, 434)
        assert db.query(RotationEvent).filter_by(event_type='depart').one().employee_no == 'new0'
    for now in (435, 435, 439, 439.5):
        with rotation.factory() as db, S.transaction(db):
            row = S.day_row(db, rotation.attraction_id, DAY)
            state = S.day_state(row)
            S.advance(db, S.load_config(db, rotation.attraction_id), row, state, now)
            events = db.query(RotationEvent).filter_by(event_type='depart').order_by(RotationEvent.id).all()
            assert [(e.employee_no, e.minute) for e in events] == [('new0', 434), ('new3', 434.5)]
            assert db.query(RotationSegment).count() == 2
            notices = db.query(RotationNotice).filter_by(slot='batch', status='open').all()
            assert sorted(n.employee_no for n in notices) == [
                e.employee_no for e in events if now < e.minute + 5]


def test_rest_relief_commits_once_across_clock_jump_and_reload(rotation):
    from app.rotation.models import RotationDay
    eng = relief_with_preassigned_rest()
    state = eng.d
    state['date'] = DAY
    with rotation.factory() as db, S.transaction(db):
        cfg = S.load_config(db, rotation.attraction_id)
        row = RotationDay(attraction_id=rotation.attraction_id, work_date=DAY, status='live',
                          state_json=json.dumps(state), version=1)
        db.add(row)
        db.flush()
        S.advance(db, cfg, row, state, 435)
        S.save_day(db, row, state)
    assert S.RUNTIME.draft_version == S.RUNTIME.version
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, rotation.attraction_id, DAY)
        state = S.day_state(row)
        S.advance(db, S.load_config(db, rotation.attraction_id), row, state, 435)
        assert state['completedShiftBatches'][str(435 * 60)] == 434
        events = db.query(RotationEvent).filter_by(event_type='depart').all()
        assert len(events) == 2 and all(e.minute == 434 for e in events)
        assert {json.loads(e.detail_json)['target'] for e in events} == {'A0', 'B0'}
        assert db.query(RotationSegment).filter_by(end_min=434).count() == 2
        for event in events:
            p = state['persons'][event.employee_no]
            assert p['state'] == 'onpost' and 'initialPool' not in p
            assert db.query(RotationNotice).filter_by(employee_no=p['pid'], slot='batch').count() == 1


def test_partial_opening_batch_preserves_manual_target_and_leaves_shortage_for_rest():
    eng = fixture((3,), now=435)
    for pid in ('A0', 'A1', 'A2'):
        eng.P[pid].update(start=420, continuousStart=420, lineStart=420)
    eng.d['plan'].update(seven={f'A#{i}': f'A{i}' for i in range(3)},
                         push7=['new0', 'new1'], push7Targets={'new0': 'A2', 'new1': 'A0'})
    for pid in ('new0', 'new1'):
        eng.P[pid].update(state='notyet', readyAt=None)
    eng.P['new0']['batchCheckedInFor'] = 435
    eng.P['new2'].update(start=300, readyAt=435)
    eng.P['new3'].update(state='notyet', initialPool='away')
    F.tick(eng, 434, advance_batches=True)
    assert occupants(eng) == ['A0', 'A1', 'new0']
    F.tick(eng, 434, advance_batches=True)
    F.tick(eng, 435, advance_batches=True)
    assert eng.P['new1']['assign']['target'] == 'A0'
    assert eng.P['new2']['assign']['target'] == 'A1'
    # The fallback confirms first on the same line without taking the original task.
    for pid, target in [('new2', 'A1'), ('new1', 'A0')]:
        task = F.task_view(eng, eng.P[pid], 435)
        assert F.execute(eng, pid, 435, 'test', 'A', task['push7Route'])['executed']
        assert eng.P[target]['push7Completion']['owner'] == pid
    assert occupants(eng) == ['new1', 'new2', 'new0']
    assert eng.P['new3']['state'] == 'away'


@pytest.mark.parametrize('second_signed', [False, True])
def test_seven_timed_relief_keeps_occupants_and_single_confirmation_owner(second_signed):
    eng = fixture((1, 1, 1), now=435)
    plan = eng.d['plan']
    plan.update(seven={'A#0': 'A0', 'B#0': 'B0'}, push7=['new0', 'new1'],
                push7Targets={'new0': 'A0', 'new1': 'B0'})
    for target, start in [('A0', 434), ('B0', 435)]:
        eng.P[target].update(start=420, continuousStart=420, lineStart=420,
                             absences=[{'start': start, 'end': 480, 'label': 'TR'}])
    for pid in plan['push7']:
        eng.P[pid].update(state='notyet', readyAt=None)
    eng.P['new0']['batchCheckedInFor'] = 435
    if second_signed:
        eng.P['new1']['batchCheckedInFor'] = 435
    eng.P['new2'].update(start=300, readyAt=435)
    eng.P['new3']['state'] = 'other'
    for at in [420, 433.99, 434, 434.99, 435]:
        F.tick(eng, at, advance_batches=True)
        assert occupants(eng, 'B') == ['B0']
        assert occupants(eng) == (['A0'] if at < 434 else ['new0'])
        assert (eng.P['new2'].get('assign') or {}).get('target') not in ('A0', 'B0')
    assert eng.P['A0']['away'] == {'reason': 'TR', 'until': 480, 'fixed': True}
    assert eng.P['new1']['assign']['target'] == 'B0'
    rival, _ = F.confirmation_plan(eng, 'new2', 435)
    assert not rival or rival.get('target') != 'B0'
    task = F.task_view(eng, eng.P['new1'], 435)
    assert F.execute(eng, 'new1', 435, 'test', 'B', task['push7Route'])['executed']
    assert occupants(eng, 'B') == ['new1']
    assert eng.P['B0']['away'] == eng.P['A0']['away']


def test_competing_confirmation_leaves_timed_seven_worker_in_original_middle_post():
    eng = fixture((3, 2), now=435)
    eng.P['A1'].update(start=420, absences=[{'start': 435, 'end': 480}])
    eng.P['new0']['openingReliefTarget'] = 'A1'
    eng.P['new2']['state'] = eng.P['new3']['state'] = 'other'
    F.plan(eng, 435)
    # Other posts on A can rotate while the middle worker waits for their owner.
    rival, task = F.confirmation_plan(eng, 'new1', 435)
    assert (rival['line'], rival['kind']) == ('A', 'push')
    assert all(move['pid'] != 'A1' for move in task['routes'])
    assert F.execute(eng, 'new1', 435, 'test', 'A')['executed']
    assert occupants(eng) == ['new1', 'A1', 'A0']
    assert eng.P['A1']['state'] == 'onpost'
    assert eng.P['new0']['assign']['target'] == 'A1'
    assert F.execute(eng, 'new0', 435, 'test', 'A')['executed']
    assert occupants(eng) == ['new1', 'new0', 'A0']
    assert eng.P['A1']['state'] == 'away'


def test_due_seven_outing_waits_on_post_until_a_rested_worker_confirms():
    eng = fixture((1,), now=434)
    target = eng.P['A0']
    target.update(start=420, absences=[{'start': 434, 'end': 480, 'label': 'TR'}])
    for pid in ('new0', 'new1', 'new2', 'new3'):
        eng.P[pid]['state'] = 'other'
    F.tick(eng, 434, advance_batches=True)
    assert occupants(eng) == ['A0'] and target['state'] == 'onpost'
    eng.P['new0'].update(state='rest', start=300, readyAt=434)
    F.plan(eng, 434)
    assert eng.P['new0']['assign']['target'] == 'A0'
    assert F.execute(eng, 'new0', 434, 'test', 'A')['executed']
    assert occupants(eng) == ['new0']
    assert target['away'] == {'until': 480, 'reason': 'TR', 'fixed': True}


def test_0729_without_a_0730_shift_only_picks_signed_in_morning_rest():
    eng = fixture(now=449)
    for pid in ('new0', 'new1'):
        eng.P[pid].update(start=435, breakStart=435, readyAt=450)
    eng.P['new0']['batchCheckedInFor'] = 435
    eng.P['new2'].update(start=300, breakStart=435, readyAt=450)
    F.tick(eng, 449 - 1/60, advance_batches=True)
    assert not eng.P['new0'].get('batchResult')
    assert API.person_view(eng, eng.P['new0'], 449 - 1/60)['morningRestBatchAt'] == 449
    assert '07:29' in API.notices(eng, 449 - 1/60)[('new0', 'step')][2]
    F.tick(eng, 449, advance_batches=True)
    assert eng.P['new0']['batchResult']['reportAt'] == 450
    assert eng.P['new0']['lineStart'] == 450
    assert all(eng.P[pid]['state'] == 'rest' and not eng.P[pid].get('batchResult')
               for pid in ('new1', 'new2'))


def test_direct_shift_entry_waits_for_a_route_before_starting_timeout():
    eng = fixture()
    p = eng.P['new0']
    p.update(state='notyet', start=810, readyAt=None, breakStart=None)
    for pid in ('new1', 'new2', 'new3'):
        eng.P[pid]['state'] = 'other'
    for line in eng.d['lines']:
        line['active'] = False
    F.tick(eng, 810)
    F.tick(eng, 815)
    waiting = API.person_view(eng, p, 815)
    assert waiting['awaitingShiftEntry'] and not waiting['canDepart']
    assert p.get('timeoutAt') is None

    eng.line('A')['active'] = True
    F.tick(eng, 816)
    ready = API.person_view(eng, p, 816)
    assert ready['awaitingShiftEntry'] and ready['canDepart']
    assert ready['task']['deadlineAt'] == 817
    assert F.execute(eng, p['pid'], 816, 'test', 'A')['executed']
    assert not API.person_view(eng, p, 816)['awaitingShiftEntry']


def test_direct_shift_entry_is_not_picked_up_by_a_later_batch():
    eng = batch_fixture((2, 3), 1)
    eng.P['direct'] = dict(eng.P['late15'], pid='direct', start=809, state='notyet')
    F.tick(eng, 809, advance_batches=True)
    assert F.awaiting_shift_entry(eng.P['direct'])
    assert not eng.P['direct'].get('batchResult')
    assert eng.P['late00']['state'] == 'onpost'


@pytest.mark.parametrize('actor_kind', ['member', 'screen', 'supervisor'])
def test_morning_check_in_direct_relief_and_scheduled_rest(rotation, actor_kind):
    aid = rotation.attraction_id
    names = ['迎宾', '快迎1', '小C', '铁马入口', '铁马检票1', '熊出口']
    early = [str(i) for i in range(1, 17)]
    relief = [str(i) for i in range(17, 33)]
    people = {pid: {'name': f'员工{int(pid):02d}'} for pid in early + relief}
    shifts = {**dict.fromkeys(early, '07:00-16:00'), **dict.fromkeys(relief, '07:15-16:00')}
    with rotation.factory() as db, S.transaction(db):
        S.load_config(db, aid).lines_json = json.dumps([
            {'id': str(i), 'posts': [{'name': name}]} for i, name in enumerate(reversed(names))
        ])
        S.save_roster(db, aid, {'people': people, 'days': {DAY: shifts}, 'hours': {}},
                      scope='day', file_name='隔离早班.xlsx', uploader_id=None, uploader_name='测试')
        # The first signed-in 07:15 worker has already relieved more people.
        db.add_all(RotationEvent(
            attraction_id=aid, work_date='2026-10-03', minute=435, employee_no=pid,
            event_type='depart', actor_type='employee', actor_name='测试',
            detail_json='{"purpose":"push7"}',
        ) for pid in [relief[0], *early[6:]])
    with rotation.factory() as db:
        S.do_draft_action(db, aid, 'test', {'action': 'draft_generate', 'date': DAY})
        S.do_draft_action(db, aid, 'test', {'action': 'publish', 'date': DAY})

    def advance(minute):
        with rotation.factory() as db, S.transaction(db):
            cfg = S.load_config(db, aid)
            S.set_sim_clock(cfg, DAY, minute, paused=True)
        S.tick_attraction(aid)
        day = board(rotation)
        return {p['pid']: p for p in day['persons']}, day['lines']

    def check_in(p):
        from types import SimpleNamespace
        actor = SimpleNamespace(kind=actor_kind, member_employee_no=p['pid'], actor_id=None, name=p['pid'])
        request = {'action': 'batch_check_in', 'pid': p['pid'],
                   'confirmation_token': p['confirmationTokens']['batch_check_in']}
        assert act(rotation, request, actor=actor)['executed']
        assert act(rotation, request, actor=actor)['duplicate']

    by_id, _ = advance(405)
    assert all(by_id[pid]['upcomingShift'] and by_id[pid]['canBatchCheckIn'] for pid in early)
    check_in(by_id[early[0]])
    by_id, _ = advance(417)
    assert not by_id[early[0]]['missedCheckIn']
    assert all(by_id[pid]['missedCheckIn'] and not by_id[pid]['canBatchCheckIn'] for pid in early[1:])
    by_id, lines = advance(420)
    assert [line['posts'][0]['occ'] for line in reversed(lines)] == early[:6]
    assert all(by_id[pid]['state'] == 'rest' and by_id[pid]['readyAt'] == 435 for pid in early[6:])
    assert all(by_id[pid]['upcomingShift'] and by_id[pid]['canBatchCheckIn'] for pid in relief)
    for pid in relief[:7]:
        check_in(by_id[pid])
    by_id, early_batch = advance(434)
    assert {line['posts'][0]['occ'] for line in early_batch} == set(relief[1:7])
    assert all(not by_id[pid]['canBatchCheckIn'] for pid in relief)
    by_id, at_relief = advance(435)
    assert {line['posts'][0]['occ'] for line in at_relief} == set(relief[1:7])
    assert all(by_id[pid]['batchResult']['specialTasks'] == ['推7点'] for pid in relief[1:7])
    assert all(by_id[pid]['state'] == 'rest' and by_id[pid]['readyAt'] == 450
               for pid in [relief[0], *relief[7:]])
    assert by_id[relief[0]]['morningRest']
    assert not by_id[early[0]]['missedCheckIn']
    with rotation.factory() as db:
        state = S.day_state(S.day_row(db, aid, DAY))
        assert state['dailyOpening']['captured_at'] == 420
        assert state['completedShiftBatches'][str(435 * 60)] == 434
        assert db.query(RotationEvent).filter_by(work_date=DAY, event_type='depart').count() == 6
    by_id, _ = advance(448)
    assert by_id[relief[0]]['state'] == 'rest'
    by_id, _ = advance(449)
    assert by_id[relief[0]]['state'] == 'onpost'
    assert by_id[relief[0]]['batchResult']['reportAt'] == 450
    assert all(by_id[pid]['state'] == 'rest' and not by_id[pid].get('batchResult') for pid in relief[7:])
    by_id, _ = advance(450)
    worker = by_id[relief[7]]
    assert worker['canDepart']
    request = {'action': 'depart', 'pid': worker['pid'], 'expected_line': worker['assign']['line'],
               'confirmation_token': worker['confirmationTokens']['depart']}
    result = act(rotation, request)
    if result.get('line_changed'):
        result = act(rotation, {**request, 'expected_line': result['line']})
    assert result['executed']


def test_batch_push7_accepts_attendee_before_their_scheduled_start():
    eng = batch_fixture((2, 3), 1)
    eng.P['B0']['start'] = 420
    F.tick(eng, 809, advance_batches=True)
    assert eng.P['B0']['state'] == 'pending'
    assert eng.P['late00']['batchResult']['handoff']['outcome'] == 'pending'
    result = API.batch_result_view(eng.P['late00']['batchResult'])
    assert result['specialTasks'] == ['推7点']
    assert result['instructionParts'][-1] == {'text': 'B0（7点班）下岗，回休息室', 'emphasis': True}
    assert [post['occ'] for post in result['beforePosts'] if post['seven']] == ['B0']
    assert not any(post['seven'] for post in result['afterPosts'])


def test_batch_write_preserves_closure_event_order(rotation):
    r = rotation
    eng = batch_fixture((2, 3), 4)
    eng.P['A1']['end'] = 809
    eng.line('A')['posts'][1]['closeAt'] = '13:29'
    state = eng.d
    state['date'] = DAY
    expected = deepcopy(state)
    F.tick(type(eng)(expected, eng.S, eng.h), 809, advance_batches=True)

    from app.rotation.models import RotationDay
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        row = RotationDay(attraction_id=r.attraction_id, work_date=DAY, status='live',
                          state_json=json.dumps(state), version=1)
        db.add(row)
        db.flush()
        assert S.advance(db, cfg, row, state, 809)
        assert state['lines'] == expected['lines']
        assert state['persons'] == expected['persons']

    with r.factory() as db:
        events = db.query(RotationEvent).order_by(RotationEvent.id).all()
        assert [e.event_type for e in events] == ['post_close', *['depart'] * 4]
        assert json.loads(events[1].detail_json)['effectiveAt'] == 810
        assert db.query(RotationSegment).filter_by(employee_no='A1').one().end_min == 809
