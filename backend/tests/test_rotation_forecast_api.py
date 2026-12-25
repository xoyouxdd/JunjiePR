"""Real isolated SQLite, version-2 service transactions and committed projections."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json
from threading import Barrier
from types import SimpleNamespace

import pytest

from test_rotation_transaction_boundaries import rotation, DAY
from test_rotation_forecast import add_later_shifts
from app.rotation import daily as D, service as S, forecast as F, records
from app.rotation.forecast_service import snapshot, search_people
from app.rotation.models import RotationDay, RotationDuty, RotationEvent, RotationSegment, RotationSnapshot


@pytest.fixture
def current(rotation):
    with rotation.factory() as db:
        S.do_draft_action(db, rotation.attraction_id, 'test', {'action': 'draft_generate', 'date': DAY})
        S.do_draft_action(db, rotation.attraction_id, 'test', {'action': 'publish', 'date': DAY})
        with S.transaction(db):
            cfg = S.load_config(db, rotation.attraction_id)
            S.set_sim_clock(cfg, DAY, 600, paused=True)
            row = S.day_row(db, rotation.attraction_id, DAY)
            state = S.day_state(row)
            state.update(ruleVersion=2, lastTick=600)
            eng, _ = S.engine_for(db, cfg, row, state)
            for n, p in enumerate(eng.P.values()):
                p.update(end=1200, state='onpost' if n < 4 else 'rest', readyAt=600 if n == 4 else None,
                         breakKind='rest' if n == 4 else None, continuousStart=435 if n < 4 else None,
                         lineStart=435 if n < 4 else None, line='A' if n < 2 else 'B' if n < 4 else None,
                         forecastOrder=str(n))
            for L, ids in zip(state['lines'], [('1', '2'), ('3', '4')]):
                L.update(active=True, sortAt=435)
                for post, pid in zip(L['posts'], ids):
                    post.update(open=True, opened=True, occ=pid, since=435)
            F.plan(eng, 600)
            S.save_day(db, row, state)
    return rotation


def board(r):
    with r.factory() as db:
        return S.board_payload(db, r.attraction_id)['day']


def act(r, body, actor='test'):
    with r.factory() as db:
        return S.do_live_action(db, r.attraction_id, actor, body)


def person(r, pid='5'):
    return next(p for p in board(r)['persons'] if p['pid'] == pid)


@pytest.mark.parametrize('hour,minute,second,confirm', [
    (8, 18, 50, False), (8, 22, 4, True), (15, 59, 59, False),
    (16, 58, 23, True), (17, 0, 55, False),
    (8, 22, 10, False), (17, 0, 5, True),  # saved readyAt just above the clock
])
def test_rest_boundary_preserves_full_confirmation_window(current, hour, minute, second, confirm):
    from app.rotation.models import RotationNotice

    aid = current.attraction_id
    # A saved break and the wall clock can differ by one floating-point step.
    start = hour * 60 + minute + second / 60
    ready = start + 15
    target = hour * 60 + minute + 15 + second / 60
    with current.factory() as db, S.transaction(db):
        row = S.day_row(db, aid, DAY)
        state = S.day_state(row)
        state['lastTick'] = target - 2 / 60
        p = state['persons']['5']
        p.update(breakStart=start, readyAt=ready, assign=None)
        F.save_boarding_deadline(p, ready + 1)
        S.save_day(db, row, state)

    def advance(seconds):
        at = target + seconds / 60
        with current.factory() as db, S.transaction(db):
            cfg = S.load_config(db, aid)
            S.set_sim_clock(cfg, DAY, at, paused=True)
            row = S.day_row(db, aid, DAY)
            state = S.day_state(row)
            changed = S.advance(db, cfg, row, state, at)
            assert state['lastTick'] == at
            return changed

    advance(-1)
    assert not person(current)['canDepart']
    for seconds, notify in ((0, True), (0, False), (1, False), (59, False)):
        assert advance(seconds) == notify
        with current.factory() as db:
            screen = next(p for p in S.screen_payload(db, aid)['day']['persons'] if p['pid'] == '5')
            member = S.member_payload(db, aid, '5')['person']
            notice = db.query(RotationNotice).filter_by(employee_no='5', slot='step', status='open').one()
            assert notice.kind == 'depart'
        for view in (screen, member, person(current)):
            assert view['canDepart'] and view['task']['deadlineAt'] == ready + 1

    if confirm:
        assert act(current, depart_body(current, '5'))['executed']
    advance(60)
    advance(60)
    assert person(current)['state'] == ('onpost' if confirm else 'exception')
    with current.factory() as db:
        events = db.query(RotationEvent).filter_by(employee_no='5', event_type='forecast_timeout').all()
        assert len(events) == (0 if confirm else 1)
        if not confirm:
            assert abs(events[0].minute - (ready + 1)) <= F.EPS


def test_rest_queue_updates_on_both_displays_when_readiness_changes(current):
    for pid, remaining in [('1', 30), ('3', 15)]:
        act(current, {'action': 'pool', 'pid': pid, 'pool': 'rest'})
        act(current, {'action': 'break_time', 'pid': pid, 'remaining': remaining})

    def queue(day):
        resting = [p for p in day['persons'] if p['pid'] in {'1', '3', '5'}]
        return [p['pid'] for p in sorted(resting, key=lambda p: p['boardingOrder'])]

    assert queue(board(current)) == ['5', '3', '1']
    act(current, {'action': 'break_time', 'pid': '1', 'remaining': 5})
    assert queue(board(current)) == ['5', '1', '3']
    with current.factory() as db:
        assert queue(S.screen_payload(db, current.attraction_id)['day']) == ['5', '1', '3']


def test_rest_queue_displays_planned_opening_time_when_rest_ends_earlier(current):
    with current.factory() as db, S.transaction(db):
        row = S.day_row(db, current.attraction_id, DAY)
        state = S.day_state(row)
        state['persons']['5']['assign'].update(allowedAt=608, departAt=608, notBefore=608)
        S.save_day(db, row, state)

    member = person(current)
    assert member['readyAt'] == 600
    assert member['boardingAt'] == member['task']['allowedAt'] == 608
    assert not member['canDepart']
    with current.factory() as db:
        colleague = next(p for p in S.screen_payload(db, current.attraction_id)['day']['persons'] if p['pid'] == '5')
    assert (colleague['boardingAt'], colleague['boardingOrder']) == (member['boardingAt'], member['boardingOrder'])


def test_early_0715_staff_waiting_for_rest_is_done_thirty_minutes_before_end(current):
    aid = current.attraction_id
    early = 426 + 17/60
    with current.factory() as db, S.transaction(db):
        cfg = S.load_config(db, aid)
        row = S.day_row(db, aid, DAY)
        state = S.day_state(row)
        S.set_sim_clock(cfg, DAY, early, paused=True)
        state['lastTick'] = early
        state['persons']['5'].update(state='notyet', start=435, end=960, readyAt=None, assign=None)
        add_later_shifts(state['persons'], (945, 975, 990))
        S.save_day(db, row, state)

    act(current, {'action': 'place', 'pid': '5', 'line': 'A', 'i': 0, 'place_mode': 'swap',
                  'expected_snapshot': board(current)['forecastSnapshot']})
    assert person(current)['state'] == 'onpost'

    def advance_to(minute):
        with current.factory() as db, S.transaction(db):
            cfg = S.load_config(db, aid)
            row = S.day_row(db, aid, DAY)
            S.set_sim_clock(cfg, DAY, minute, paused=True)
            S.advance(db, cfg, row, S.day_state(row), minute)

    advance_to(930 - 1/60)
    act(current, {'action': 'pool', 'pid': '5', 'pool': 'pending'})
    waiting = person(current)
    assert waiting['canArrive']
    old_token = waiting['confirmationTokens']['arrive']
    advance_to(930)
    advance_to(958 + 48/60)

    manager = person(current)
    with current.factory() as db:
        screen = next(p for p in S.screen_payload(db, aid)['day']['persons'] if p['pid'] == '5')
        member = S.member_payload(db, aid, '5')['person']
    for view in (manager, screen, member):
        assert view['state'] == 'done'
        assert not view['canArrive'] and not view['canDepart']
        assert view['readyAt'] is None and view['assign'] is None
    with pytest.raises(S.ConfirmationConflict):
        act(current, {'action': 'arrive', 'pid': '5', 'confirmation_token': old_token})


@pytest.mark.parametrize('break_start,shift_end', [(925, 960), (805 + 12 / 60, 825)])
def test_confirmed_break_still_gets_a_task_and_returns_preparing_to_leave(current, break_start, shift_end):
    aid = current.attraction_id
    cutoff = shift_end - 30
    ready_at = break_start + 15
    with current.factory() as db, S.transaction(db):
        cfg = S.load_config(db, aid)
        row = S.day_row(db, aid, DAY)
        state = S.day_state(row)
        state['lastTick'] = break_start
        state['persons']['5'].update(state='pending' if break_start < cutoff else 'done',
                                     start=435, end=shift_end, readyAt=None, assign=None)
        add_later_shifts(state['persons'], (945, 975, 990))
        S.set_sim_clock(cfg, DAY, break_start, paused=True)
        S.save_day(db, row, state)

    waiting = person(current)
    if break_start < cutoff:
        assert waiting['canArrive']
        confirmed = act(current, {'action': 'arrive', 'pid': '5', 'meal_choice': 'rest',
                                  'confirmation_token': waiting['confirmationTokens']['arrive']})
    else:
        assert not waiting['canArrive']
        confirmed = act(current, {'action': 'pool', 'pid': '5', 'pool': 'rest'})
    assert confirmed['executed']
    assert person(current)['readyAt'] == ready_at

    def advance_to(minute):
        with current.factory() as db, S.transaction(db):
            cfg = S.load_config(db, aid)
            row = S.day_row(db, aid, DAY)
            S.set_sim_clock(cfg, DAY, minute, paused=True)
            S.advance(db, cfg, row, S.day_state(row), minute)

    if break_start < cutoff:
        advance_to(cutoff)
    with current.factory() as db:
        screen = next(p for p in S.screen_payload(db, aid)['day']['persons'] if p['pid'] == '5')
        member = S.member_payload(db, aid, '5')['person']
    for resting in (person(current), screen, member):
        assert resting['state'] == 'rest' and not resting['canDepart']
        assert resting['task']['allowedAt'] == ready_at and resting['task']['routes']
    advance_to(ready_at)
    ready = person(current)
    assert ready['canDepart'] and ready['task']['deadlineAt'] == ready_at + 1
    assert act(current, depart_body(current, '5'))['executed']
    with current.factory() as db:
        screen = next(p for p in S.screen_payload(db, aid)['day']['persons'] if p['pid'] == '5')
        member = S.member_payload(db, aid, '5')['person']
    for view in (person(current), screen, member):
        assert view['state'] == 'onpost' and view['preparing'] == '推下班'


@pytest.mark.parametrize('count,skip', [(6, ()), (2, ()), (6, ('快迎1', '铁马入口', '熊出口'))])
def test_new_workday_prearranges_open_early_posts_in_priority_order(rotation, count, skip):
    names = ['迎宾', '快迎1', '小C', '铁马入口', '铁马检票1', '熊出口']
    people = {str(i): {'name': f'员工{i:02d}'} for i in range(1, count + 1)}
    parsed = {'people': people, 'days': {DAY: dict.fromkeys(people, '07:00-16:00')}, 'hours': {}}
    lines = [{'id': f'L{i}', 'standby': name == '熊出口' and name in skip, 'posts': [
        {'name': name, **({'draftClosed': True} if name == '快迎1' and name in skip else {}),
         **({'openAt': '07:10'} if name == '铁马入口' and name in skip else {})},
    ]} for i, name in enumerate(reversed(names))]
    with rotation.factory() as db:
        with S.transaction(db):
            S.load_config(db, rotation.attraction_id).lines_json = json.dumps(lines)
            S.save_roster(db, rotation.attraction_id, parsed, scope='day', file_name='六个早班岗.xlsx',
                          uploader_id=None, uploader_name='测试')
        S.do_draft_action(db, rotation.attraction_id, 'test', {'action': 'draft_generate', 'date': DAY})
        state = S.day_state(S.day_row(db, rotation.attraction_id, DAY))
        post_names = {f"{line['id']}#{i}": post['name'] for line in state['lines']
                      for i, post in enumerate(line['posts'])}
        assert list(map(post_names.__getitem__, state['plan']['seven'])) == [
            name for name in names if name not in skip][:count]
        assert list(state['plan']['seven'].values()) == list(people)[:len(state['plan']['seven'])]
        assert db.query(RotationDuty).filter_by(kind='push7').count() == 0


def test_opening_relief_uses_actual_history_and_other_unseated_staff_rest(rotation):
    aid = rotation.attraction_id
    previous = (date.fromisoformat(DAY) - timedelta(days=8)).isoformat()
    people = {str(i): {'name': f'员工{i}'} for i in range(1, 5)}
    shifts = dict.fromkeys(people, '07:15-16:00')
    shifts['1'] = '07:00-16:00'
    with rotation.factory() as db, S.transaction(db):
        S.load_config(db, aid).lines_json = '[{"id":"A","posts":[{"name":"迎宾"}]}]'
        S.save_roster(db, aid, {'people': people, 'days': {DAY: shifts}, 'hours': {}},
                      scope='day', file_name='早班接替.xlsx', uploader_id=None, uploader_name='测试')
        for pid, minute in [('2', 435), ('2', 455), ('3', 445), ('4', 435)]:
            db.add(RotationEvent(attraction_id=aid, work_date=previous, minute=minute, event_type='depart',
                                 employee_no=pid, actor_type='employee', actor_name='测试',
                                 detail_json='{"purpose":"push7"}'))
        db.add(RotationDuty(attraction_id=aid, work_date=previous, employee_no='4', kind='push7'))
    with rotation.factory() as db:
        S.do_draft_action(db, aid, 'test', {'action': 'draft_generate', 'date': DAY})
        state = S.day_state(S.day_row(db, aid, DAY))
        assert state['plan']['push7'] == ['4']
        S.do_draft_action(db, aid, 'test', {'action': 'publish', 'date': DAY})
    with rotation.factory() as db, S.transaction(db):
        cfg = S.load_config(db, aid)
        S.set_sim_clock(cfg, DAY, 415, paused=True)
        row = S.day_row(db, aid, DAY)
        S.advance(db, cfg, row, S.day_state(row), 415)
    opening = person(rotation, '1')
    reliever = person(rotation, '4')
    assert opening['upcomingShift'] and opening['previewAssign']['entryPost'] == '迎宾'
    assert reliever['upcomingShift'] and reliever['previewAssign']['kind'] == 'push7'
    assert reliever['previewAssign']['target'] == '1' and not reliever['canDepart']
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, aid, DAY)
        state = S.day_state(row)
        S.advance(db, S.load_config(db, aid), row, state, 435)
        assert state['persons']['4']['assign']['target'] == '1'
        assert all(state['persons'][pid]['state'] == 'rest' and state['persons'][pid]['readyAt'] == 450
                   for pid in ('2', '3'))
        assert db.query(RotationDuty).filter_by(work_date=DAY, kind='push7').count() == 0


def test_1126_uses_four_early_posts_and_legacy_names_still_work(rotation):
    aid = rotation.attraction_id
    people = {str(i): {'name': f'员工{i}'} for i in range(1, 7)}
    roster = {'people': people, 'days': {DAY: dict.fromkeys(people, '07:00-16:00')}, 'hours': {}}
    state = S.E.build_draft(DAY, roster, {'lines': S.E.DEFAULT_LINES}, S.E.DEFAULT_SETTINGS, {}, push7_history={})
    assert list(state['plan']['seven']) == ['B2#1', 'C2#0', 'A2#1', 'D1#3']
    assert not any(alert.startswith(S.E.SEVEN_CONFIGURATION_ALERT) for alert in state['draftAlerts'])

    lines = deepcopy(S.E.DEFAULT_LINES)
    d2 = next(line for line in lines if line['id'] == 'D2')
    d2['standby'] = False
    d2['posts'][0]['name'] = '铁马入口'
    d2['posts'][1]['name'] = '铁马检票1'
    next(line for line in lines if line['id'] == 'D1')['posts'][0] = {'name': '熊出口'}
    with rotation.factory() as db, S.transaction(db):
        S.load_config(db, aid).lines_json = json.dumps(lines)
        S.save_roster(db, aid, roster, scope='day', file_name='六岗线路.xlsx', uploader_id=None, uploader_name='测试')
    with rotation.factory() as db:
        S.do_draft_action(db, aid, 'test', {'action': 'draft_generate', 'date': DAY})
        state = S.day_state(S.day_row(db, aid, DAY))
        assert list(state['plan']['seven']) == ['B2#1', 'C2#0', 'A2#1', 'D2#0', 'D2#1', 'D1#0']


def test_enabling_prestart_early_line_fills_only_new_slots_and_keeps_existing_assignments(rotation):
    from app.rotation import daily as D
    aid = rotation.attraction_id
    lines = [{'id': lid, 'standby': lid == 'D2', 'posts': [{'name': name} for name in names]}
             for lid, names in [('B2', ['迎宾']), ('C2', ['快迎1']), ('A2', ['小C']),
                                ('D2', ['铁马入口', '铁马检票1']), ('D1', ['熊出口'])]]
    people = {str(i): {'name': f'员工{i:02d}'} for i in range(1, 13)}
    shifts = {pid: '07:00-16:00' if int(pid) <= 6 else '07:15-16:00' for pid in people}
    with rotation.factory() as db, S.transaction(db):
        S.load_config(db, aid).lines_json = json.dumps(lines)
        S.save_roster(db, aid, {'people': people, 'days': {DAY: shifts}, 'hours': {}},
                      scope='day', file_name='开线.xlsx', uploader_id=None, uploader_name='测试')
    with rotation.factory() as db:
        S.do_draft_action(db, aid, 'test', {'action': 'draft_generate', 'date': DAY})
        row = S.day_row(db, aid, DAY)
        prior = S.day_state(row)
        assert len(prior['plan']['seven']) == 4
        D.edit(db, aid, 'test', DAY, {'action': 'draft_line', 'line': 'D2', 'active': True, 'revision': row.version})
        state = S.day_state(S.day_row(db, aid, DAY))
        assert D.seven_slot_order(state) == ['B2#0', 'C2#0', 'A2#0', 'D2#0', 'D2#1', 'D1#0']
        assert all(state['plan']['seven'][key] == pid for key, pid in prior['plan']['seven'].items())
        assert len(state['plan']['push7']) == 6
        assert all(p['state'] == 'notyet' for p in state['persons'].values())


def morning_relievers(current, *, second_ready=600):
    with current.factory() as db, S.transaction(db):
        aid = current.attraction_id
        row = S.day_row(db, aid, DAY)
        state = S.day_state(row)
        state['lines'][1]['active'] = False
        state['persons']['2'].update(start=420, flags=['7点岗'])
        state['persons']['6'] = dict(state['persons']['5'], pid='6', name='另一个接替人',
                                     forecastOrder='zz', readyAt=second_ready)
        eng, _ = S.engine_for(db, S.load_config(db, aid), row, state)
        F.plan(eng, 600)
        S.save_day(db, row, state)


def depart_body(current, pid):
    p = person(current, pid)
    return {'action': 'depart', 'pid': pid, 'expected_line': p['task']['line'],
            'expected_push7': p['task']['push7Route'], 'confirmation_token': p['confirmationTokens']['depart']}


def test_two_distinct_people_cannot_confirm_the_same_morning_target(current):
    morning_relievers(current)
    first, second = depart_body(current, '5'), depart_body(current, '6')
    assert first['expected_push7'] and second['expected_push7'] is None
    second['expected_push7'] = first['expected_push7']  # The other person's stale morning route.

    def submit(body):
        try:
            return act(current, body)
        except S.ActionError:
            return {}

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(submit, [first, second]))
    assert results[0]['executed'] and not results[1].get('executed')
    future = (date.fromisoformat(DAY) + timedelta(days=1)).isoformat()
    with current.factory() as db:
        assert S.completed_push7(db, current.attraction_id, future) == {'5': [1, DAY, 600]}
    assert person(current, '2')['state'] == 'pending'


def test_timed_out_manual_chain_retry_counts_once(current):
    morning_relievers(current, second_ready=602)
    old_body = depart_body(current, '5')
    aid = current.attraction_id
    future = (date.fromisoformat(DAY) + timedelta(days=1)).isoformat()
    with current.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, aid), DAY, 602, paused=True)
    S.tick_attraction(aid)
    assert person(current, '5')['exception']['assignment']['kind'] == 'push7'
    with pytest.raises(S.ActionError):
        act(current, old_body)
    with current.factory() as db:
        assert S.completed_push7(db, aid, future) == {}
    manual = {'action': 'place', 'pid': '5', 'line': 'A', 'i': 0, 'place_mode': 'push',
              'expected_snapshot': board(current)['forecastSnapshot']}
    assert act(current, manual)['executed']
    with pytest.raises(S.ConfirmationConflict):
        act(current, manual)
    assert person(current, '2')['state'] == 'pending'
    with current.factory() as db:
        assert S.completed_push7(db, aid, future) == {'5': [1, DAY, 602]}


def test_concurrent_manual_and_self_confirmation_only_credit_one_reliever(current):
    morning_relievers(current, second_ready=602)
    aid = current.attraction_id
    with current.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, aid), DAY, 602, paused=True)
    S.tick_attraction(aid)
    automatic = depart_body(current, '6')
    assert automatic['expected_push7']
    manual = {'action': 'place', 'pid': '5', 'line': 'A', 'i': 0, 'place_mode': 'push',
              'expected_snapshot': board(current)['forecastSnapshot']}
    barrier = Barrier(2)

    def submit(body):
        barrier.wait(timeout=5)
        try:
            return act(current, body)
        except S.ActionError:
            return {}

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(submit, [manual, automatic]))
    assert sum(bool(result.get('executed')) for result in results) == 1
    winner = '5' if results[0].get('executed') else '6'
    future = (date.fromisoformat(DAY) + timedelta(days=1)).isoformat()
    with current.factory() as db:
        assert S.completed_push7(db, aid, future) == {winner: [1, DAY, 602]}


def test_archived_correction_excludes_an_execution_without_a_completion_id(current):
    morning_relievers(current)
    aid = current.attraction_id
    future = (date.fromisoformat(DAY) + timedelta(days=1)).isoformat()
    assert act(current, depart_body(current, '5'))['executed']
    with current.factory() as db, S.transaction(db):
        row = S.day_row(db, aid, DAY)
        state = S.day_state(row)
        state['persons']['2'].pop('push7Completion')
        state['push7History'] = {'5': [1, DAY, 600]}
        S.save_day(db, row, state)
        execution = db.query(RotationEvent).filter_by(work_date=DAY, employee_no='5', event_type='depart').one()
        detail = json.loads(execution.detail_json)
        detail.pop('push7_execution')
        detail.pop('target')
        execution.detail_json = json.dumps(detail)
    with current.factory() as db:
        assert S.completed_push7(db, aid, future) == {'5': [1, DAY, 600]}
    with current.factory() as db, S.transaction(db):
        checkpoint = RotationEvent(attraction_id=aid, work_date=DAY, minute=600, line='A',
                                   event_type='workflow_checkpoint', actor_type='system', actor_name='测试',
                                   detail_json=json.dumps({'lines': ['A'], 'beforePeople': {
                                       '5': {'state': 'ready'}, '2': {'state': 'onpost'}}}))
        db.add(checkpoint)
        db.flush()
        db.add(RotationEvent(attraction_id=aid, work_date=DAY, minute=600, line='A',
                             event_type='workflow_restore', actor_type='system', actor_name='测试',
                             detail_json=json.dumps({'checkpoints': [checkpoint.id]})))
    with current.factory() as db:
        assert S.completed_push7(db, aid, future) == {}


def test_push7_counts_only_committed_executions_across_retries(current):
    aid = current.attraction_id
    previous = (date.fromisoformat(DAY) - timedelta(days=8)).isoformat()
    future = (date.fromisoformat(DAY) + timedelta(days=1)).isoformat()
    with current.factory() as db, S.transaction(db):
        db.add_all([
            RotationEvent(attraction_id=aid, work_date=previous, minute=435, event_type='push7',
                          employee_no='5', actor_type='system', actor_name='测试', detail_json='{"target":"2"}'),
            RotationEvent(attraction_id=aid, work_date=previous, minute=435, event_type='depart',
                          employee_no='5', actor_type='system', actor_name='测试', detail_json='{"task":"legacy"}'),
            RotationDuty(attraction_id=aid, work_date=previous, employee_no='5', kind='push7'),
        ])
        row = S.day_row(db, aid, DAY)
        state = S.day_state(row)
        state['persons']['2'].update(start=420, flags=['7点岗'])
        state.pop('push7History', None)
        S.save_day(db, row, state)
    with current.factory() as db:
        assert S.completed_push7(db, aid, future) == {'5': [1, previous, 435]}
    with current.factory() as db, S.transaction(db):
        row = S.day_row(db, aid, DAY)
        S.advance(db, S.load_config(db, aid), row, S.day_state(row), 600)
    p = person(current)
    assert p['assign']['kind'] == 'push7' and p['task']['push7Route']
    body = {'action': 'depart', 'pid': '5', 'expected_line': p['task']['line'],
            'expected_push7': p['task']['push7Route'], 'confirmation_token': p['confirmationTokens']['depart']}
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: act(current, body), range(2)))
    assert sum(bool(result.get('duplicate')) for result in results) == 1
    assert sum(bool(result.get('executed')) for result in results) == 1
    assert S.RUNTIME.draft_version == S.RUNTIME.version
    with current.factory() as db:
        assert S.completed_push7(db, aid, future) == {'5': [2, DAY, 600]}
        logs = db.query(RotationEvent).filter_by(work_date=DAY, employee_no='5', event_type='depart').all()
        assert len(logs) == 1 and json.loads(logs[0].detail_json)['purpose'] == 'push7'
        assert db.query(RotationDuty).filter_by(work_date=DAY, kind='push7').count() == 0


@pytest.mark.parametrize('end,now,expected', [(625,599+59/60,None),(625,600,'推下班'),(625,625,'推下班'),
                                           (1460,1434+59/60,None),(1460,1435,'推下班'),(1470,1445,'推下班')])
def test_preparing_shift_end_uses_shared_25_minute_boundary_and_workday_clock(current,end,now,expected):
    with current.factory() as db:
        row=S.day_row(db,current.attraction_id,DAY);state=S.day_state(row)
        add_later_shifts(state['persons'])
        eng,_=S.engine_for(db,S.load_config(db,current.attraction_id),row,state)
        p=eng.P['1'];p.update(start=430,end=end)
        from app.rotation.forecast_service import person_view
        assert person_view(eng,p,now)['preparing']==expected
        p['state']='pending'
        assert person_view(eng,p,now)['preparing'] is None


def test_prepare_boundary_notifies_even_without_available_relief_and_clears_after_removal(current):
    from app.rotation.forecast_service import person_view
    with current.factory() as db,S.transaction(db):
        cfg=S.load_config(db,current.attraction_id);row=S.day_row(db,current.attraction_id,DAY);state=S.day_state(row)
        add_later_shifts(state['persons'])
        eng,_=S.engine_for(db,cfg,row,state)
        state['lastTick']=599
        eng.P['1'].update(start=430,end=625)
        eng.P['5'].update(state='pending',assign=None,readyAt=None)
        F.plan(eng,599)
        S.save_day(db,row,state)
    with current.factory() as db,S.transaction(db):
        cfg=S.load_config(db,current.attraction_id);row=S.day_row(db,current.attraction_id,DAY);state=S.day_state(row)
        assert S.advance(db,cfg,row,state,600),'Crossing preparation time must notify all connected views'
        eng,_=S.engine_for(db,cfg,row,state)
        assert person_view(eng,eng.P['1'],600)['preparing']=='推下班'
        F.pool(eng,'1','pending',600,'test')
        assert person_view(eng,eng.P['1'],600)['preparing'] is None


@pytest.mark.parametrize('start', [620, 1450])
def test_upcoming_shift_forecasts_at_20_minutes_without_starting_a_task(current, start):
    aid = current.attraction_id
    with current.factory() as db, S.transaction(db):
        cfg = S.load_config(db, aid)
        row = S.day_row(db, aid, DAY)
        state = S.day_state(row)
        state['lastTick'] = start - 20 - 1 / 60
        for p in state['persons'].values():
            p['end'] = start + 120
        for key, pid in list(state['plan']['crew'].items()):
            if pid == '5':
                del state['plan']['crew'][key]
        state['persons']['5'].update(start=start, state='notyet', readyAt=None, assign=None, breakKind=None)
        S.set_sim_clock(cfg, DAY, state['lastTick'], paused=True)
        S.save_day(db, row, state)

    def move_clock(at):
        day_offset, minute = divmod(at, 1440)
        date_text = (date.fromisoformat(DAY) + timedelta(days=int(day_offset))).isoformat()
        with current.factory() as db, S.transaction(db):
            cfg = S.load_config(db, aid)
            row = S.day_row(db, aid, DAY)
            S.set_sim_clock(cfg, date_text, minute, paused=True)
            return S.advance(db, cfg, row, S.day_state(row), at)

    assert not person(current)['upcomingShift']
    assert move_clock(start - 20), 'The 20-minute boundary must refresh connected views'
    preview = person(current)
    assert preview['upcomingShift'] and preview['previewAssign']['line'] == 'A'
    assert preview['state'] == 'notyet' and preview['assign'] is None and preview['task'] is None
    assert preview['breakStart'] is None and not preview['canDepart'] and not preview['canArrive']
    assert preview['confirmationTokens'] == {}
    with current.factory() as db:
        screen = next(p for p in S.screen_payload(db, aid)['day']['persons'] if p['pid'] == '5')
        member = S.member_payload(db, aid, '5')['person']
        assert preview['previewAssign'] == screen['previewAssign'] == member['previewAssign']
        state = S.day_state(S.day_row(db, aid, DAY))
        eng, _ = S.engine_for(db, S.load_config(db, aid), S.day_row(db, aid, DAY), state)
        token = F.token(eng, eng.P['5'], 'depart')
    with pytest.raises(S.ActionError):
        act(current, {'action': 'depart', 'pid': '5', 'expected_line': 'A', 'confirmation_token': token})

    act(current, {'action': 'sort_time', 'line': 'B', 'time': '00:00:00'})
    assert person(current)['previewAssign']['line'] == 'B'
    move_clock(start - 1 / 60)
    waiting = person(current)
    assert waiting['state'] == 'notyet' and not waiting.get('exception')
    move_clock(start)
    arrived = person(current)
    assert arrived['state'] == 'ready' and arrived['canDepart'] and not arrived['canArrive']
    assert arrived['awaitingShiftEntry'] and not arrived['upcomingShift']
    assert arrived['readyAt'] == start and arrived['breakStart'] is None
    result = act(current, {'action': 'depart', 'pid': '5', 'expected_line': 'A',
                           'confirmation_token': arrived['confirmationTokens']['depart']})
    assert result['line_changed'] and person(current)['awaitingShiftEntry']
    result = act(current, {'action': 'depart', 'pid': '5', 'expected_line': result['line'],
                           'confirmation_token': arrived['confirmationTokens']['depart']})
    assert result['executed']
    assert person(current)['state'] == 'onpost' and not person(current)['awaitingShiftEntry']
    with current.factory() as db:
        assert db.query(RotationEvent).filter_by(work_date=DAY, employee_no='5', event_type='forecast_timeout').count() == 0


def test_preparing_keeps_sickness_priority_and_shift_change_recalculates(current):
    from app.rotation.forecast_service import person_view
    with current.factory() as db:
        row=S.day_row(db,current.attraction_id,DAY);state=S.day_state(row)
        add_later_shifts(state['persons'])
        eng,_=S.engine_for(db,S.load_config(db,current.attraction_id),row,state)
        p=eng.P['1'];p.update(start=430,end=625,requestedExit='out')
        assert person_view(eng,p,600)['preparing']=='推下班'
        p['requestedExit']='sick'
        assert person_view(eng,p,600)['preparing']=='推病假'
        p.pop('requestedExit');p['end']=700
        assert person_view(eng,p,600)['preparing'] is None


def test_new_day_is_v2_and_preview_never_rewrites_config_or_historical_snapshots(current):
    r = current
    with r.factory() as db:
        cfg = S.load_config(db, r.attraction_id)
        before = (cfg.lines_json, cfg.settings_json)
        snapshots = {x.id: x.payload for x in db.query(RotationSnapshot).all()}
    data = board(r)
    assert data['ruleVersion'] == 2 and data['taskWorkflow'] == 2
    assert person(r)['task']['status'] == 'forecast'
    with r.factory() as db:
        cfg = S.load_config(db, r.attraction_id)
        assert (cfg.lines_json, cfg.settings_json) == before
        assert all(db.get(RotationSnapshot, key).payload == value for key, value in snapshots.items())


def test_prearrange_at_0100_does_not_cut_off_live_overnight_day(current):
    from datetime import date,timedelta
    tomorrow=(date.fromisoformat(DAY)+timedelta(days=1)).isoformat()
    with current.factory() as db,S.transaction(db):
        cfg=S.load_config(db,current.attraction_id);row=S.day_row(db,current.attraction_id,DAY);state=S.day_state(row)
        for p in state['persons'].values():p['end']=1680
        state['lastTick']=1439
        S.save_day(db,row,state);S.set_sim_clock(cfg,tomorrow,60,paused=True)
        assert S.clock_now(cfg)==(DAY,1500)
    parsed = {'people': {'1': {'name': '次日员工'}}, 'days': {tomorrow: {'1': '07:15-16:15'}}, 'hours': {}}
    with current.factory() as db:
        S.save_roster(db, current.attraction_id, parsed, scope='day', file_name='次日班表.xlsx',
                      uploader_id=None, uploader_name='测试')
    S.tick_attraction(current.attraction_id)
    data=board(current)
    assert data['date']==DAY and data['status']=='live'
    with current.factory() as db:
        assert S.day_row(db, current.attraction_id, tomorrow) is None


def test_committed_confirmation_is_idempotent_and_recomputes_others(current):
    p = person(current)
    body = {'action': 'depart', 'pid': '5', 'confirmation_token': p['confirmationTokens']['depart'],
            'expected_line': p['assign']['line']}
    first = act(current, body)
    assert first['executed']
    after = board(current)
    assert act(current, body)['duplicate']
    assert board(current)['lines'] == after['lines']
    assert person(current)['state'] == 'onpost'


def test_line_change_requires_reconfirmation_but_does_not_reset_deadline(current):
    p = person(current)
    token = p['confirmationTokens']['depart']
    act(current, {'action': 'sort_time', 'line': 'B', 'time': '00:00:01'})
    result = act(current, {'action': 'depart', 'pid': '5', 'confirmation_token': token, 'expected_line': 'A'})
    assert result['line_changed'] and result['line'] == 'B'
    assert person(current)['state'] == 'rest' and person(current)['readyAt'] == 600
    assert act(current, {'action': 'depart', 'pid': '5', 'confirmation_token': token, 'expected_line': 'B'})['executed']


def test_two_simultaneous_clicks_execute_exactly_once(current):
    p = person(current)
    body = {'action': 'depart', 'pid': '5', 'confirmation_token': p['confirmationTokens']['depart'], 'expected_line': 'A'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: act(current, body), range(2)))
    assert sum(bool(x.get('executed')) for x in results) == 1
    assert sum(bool(x.get('duplicate')) for x in results) == 1


def test_timeout_excludes_person_screen_cannot_drag_and_manager_preserves_evidence(current):
    with current.factory() as db, S.transaction(db):
        cfg = S.load_config(db, current.attraction_id)
        S.set_sim_clock(cfg, DAY, 601, paused=True)
    S.tick_attraction(current.attraction_id)
    assert person(current)['state'] == 'exception' and person(current)['assign'] is None
    screen = SimpleNamespace(kind='screen', formal=False, adjustment=False, actor_id=None, name='大屏')
    body={'action': 'place', 'pid': '5', 'line': 'A', 'i': 0, 'place_mode': 'swap',
          'expected_snapshot': board(current)['forecastSnapshot']}
    with pytest.raises(S.ActionError,match='大屏只可'):act(current,body,screen)
    assert person(current)['state']=='exception'
    act(current,body,'主管')
    assert person(current)['state'] == 'onpost'
    with current.factory() as db:
        log = db.query(RotationEvent).filter_by(event_type='manual_forecast_complete').one()
        assert json.loads(log.detail_json)['timeout']['deadlineAt'] == 601


def test_all_close_is_rejected_and_individual_line_and_pool_controls_still_work(current):
    before = board(current)
    with pytest.raises(S.ActionError, match='不支持的操作'):
        act(current, {'action': 'all_close'})
    assert board(current)['lines'] == before['lines']
    for line in before['lines']:
        act(current, {'action': 'line', 'line': line['id'], 'active': False})
    data = board(current)
    assert not any(post['occ'] for L in data['lines'] for post in L['posts'])
    assert all(person(current, pid)['state'] == 'pending' for pid in ['1', '2', '3', '4'])
    assert person(current)['assign'] is None
    act(current, {'action': 'pool', 'pid': '1', 'pool': 'other'})
    assert person(current, '1')['state'] == 'other'
    act(current, {'action': 'pool', 'pid': '1', 'pool': 'rest'})
    assert person(current, '1')['readyAt'] == 615


def test_rest_duration_edits_refresh_and_validate(current):
    act(current, {'action': 'break_time', 'pid': '5', 'remaining': 25})
    assert person(current)['readyAt'] == 625 and not person(current)['canDepart']
    with pytest.raises(S.ActionError):
        act(current, {'action': 'break_time', 'pid': '5', 'remaining': -1})
    assert person(current)['readyAt'] == 625


def test_sick_waits_for_prefix_relief_and_does_not_reset_head_for_middle_target(current):
    act(current, {'action': 'sick', 'pid': '1'})
    assert person(current, '1')['state'] == 'onpost'
    p = person(current)
    assert p['assign']['kind'] == 'sick'
    act(current, {'action': 'depart', 'pid': '5', 'confirmation_token': p['confirmationTokens']['depart'], 'expected_line': 'A'})
    assert person(current, '1')['state'] == 'sick'
    assert board(current)['lines'][0]['sortAt'] == 435


def test_not_on_post_sick_clears_previous_pool_and_personal_task(current):
    from app.rotation.models import RotationNotice

    act(current, {'action': 'away', 'pid': '5'})
    assert person(current)['state'] == 'away'
    act(current, {'action': 'sick', 'pid': '5'})
    p = person(current)
    assert p['state'] == 'sick' and p['away'] is None and p['readyAt'] is None
    assert p['task'] is None and not p['canDepart'] and not p['canArrive']
    with current.factory() as db:
        screen = S.screen_payload(db, current.attraction_id)['day']
        assert next(p for p in screen['persons'] if p['pid'] == '5')['state'] == 'sick'
        assert not db.query(RotationNotice).filter_by(employee_no='5', status='open').first()


def test_temporary_person_can_have_same_name_without_creating_employee(current):
    from app.v2_models import Employee
    with current.factory() as db:
        count = db.query(Employee).count()
    for _ in range(2):
        act(current, {'action': 'add_person', 'temporary': True, 'name': '临时甲', 'start': '11:00', 'end': '00:30'})
    people = [p for p in board(current)['persons'] if p['name'] == '临时甲']
    assert len(people) == 2 and people[0]['pid'] != people[1]['pid']
    assert all(p['state'] == 'notyet' and p['end'] == 1470 for p in people)
    with current.factory() as db:
        assert db.query(Employee).count() == count


def test_service_overnight_clock_keeps_previous_day_until_real_end(current):
    with current.factory() as db, S.transaction(db):
        row = S.day_row(db, current.attraction_id, DAY)
        state = S.day_state(row)
        for p in state['persons'].values():
            p['end'] = 1500
        S.save_day(db, row, state)
        cfg = S.load_config(db, current.attraction_id)
        S.set_sim_clock(cfg, '2026-10-05', 10, paused=True)
    with current.factory() as db:
        assert S.clock_now(S.load_config(db, current.attraction_id)) == (DAY, 1450)
    S.tick_attraction(current.attraction_id)
    with current.factory() as db:
        assert S.day_row(db, current.attraction_id, DAY).status == 'live'


def test_commit_failure_does_not_publish_partial_positions(current, monkeypatch):
    p = person(current)
    before = board(current)
    with current.factory() as db:
        monkeypatch.setattr(db, 'commit', lambda: (_ for _ in ()).throw(RuntimeError('failed commit')))
        with pytest.raises(RuntimeError):
            S.do_live_action(db, current.attraction_id, 'test', {'action': 'depart', 'pid': '5',
                             'confirmation_token': p['confirmationTokens']['depart'], 'expected_line': 'A'})
    assert board(current)['lines'] == before['lines']


def test_screen_cannot_change_shift_and_member_cannot_operate_other_people(current):
    screen = SimpleNamespace(kind='screen', formal=False, adjustment=False, actor_id=None, name='大屏')
    with pytest.raises(S.ActionError):
        act(current, {'action': 'shift', 'pid': '5', 'start': '10:00', 'end': '20:00'}, screen)
    member = SimpleNamespace(kind='member', member_employee_no='1', formal=False, adjustment=False)
    with pytest.raises(S.ActionError):
        act(current, {'action': 'pool', 'pid': '5', 'pool': 'rest'}, member)


def test_head_seconds_and_overnight_offset_and_post_schedule_preserve_precision(current):
    assert board(current)['lines'][0]['previousSortAt'] is None
    edit = {'action': 'sort_time', 'line': 'A', 'time': '00:00:05', 'day_offset': 1}
    act(current, edit)
    act(current, edit)
    line = board(current)['lines'][0]
    assert line['sortAt'] == pytest.approx(1440 + 5/60)
    assert line['previousSortAt'] == 435
    act(current, {'action': 'post', 'line': 'A', 'i': 1, 'open': False})
    line = board(current)['lines'][0]
    assert line['sortAt'] == 600 and line['previousSortAt'] == pytest.approx(1440 + 5/60)
    with current.factory() as db:
        screen_line = S.screen_payload(db, current.attraction_id)['day']['lines'][0]
    assert screen_line['previousSortAt'] == line['previousSortAt']
    act(current, {'action': 'post', 'line': 'A', 'i': 1, 'open': True, 'openAt': '10:00:30'})
    with current.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, current.attraction_id), DAY, 600.5, paused=True)
    S.tick_attraction(current.attraction_id)
    assert board(current)['lines'][0]['posts'][1]['open']
    assert board(current)['lines'][0]['adding']
    assert board(current)['lines'][0]['previousSortAt'] == line['previousSortAt']


@pytest.mark.parametrize('enable_at', [629 + 59 / 60, 630, 631])
@pytest.mark.parametrize('scheduled_while_active', [False, True])
def test_scheduled_addition_only_executes_if_line_is_enabled_at_due_time(current, enable_at, scheduled_while_active):
    r = current
    act(r, {'action': 'line', 'line': 'B', 'active': False})
    if scheduled_while_active:
        act(r, {'action': 'post', 'line': 'A', 'i': 1, 'open': False})
    else:
        act(r, {'action': 'line', 'line': 'A', 'active': False})
    act(r, {'action': 'post', 'line': 'A', 'i': 1, 'open': True, 'openAt': '10:30:00'})
    if scheduled_while_active:
        act(r, {'action': 'line', 'line': 'A', 'active': False})
    act(r, {'action': 'sort_time', 'line': 'A', 'time': '08:38:00'})
    act(r, {'action': 'break_time', 'pid': '5', 'remaining': 30})
    with r.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, r.attraction_id), DAY, enable_at, paused=True)
    # Advance inside the enable action so the exact-time case uses the previous line state.
    act(r, {'action': 'line', 'line': 'A', 'active': True})
    if enable_at < 630:
        data = board(r)
        before = data['lines'][0]
        assert not before['posts'][1]['open'] and not before['posts'][1]['openExpired']
        act(r, {'action': 'place', 'pid': '1', 'line': 'A', 'i': 0, 'place_mode': 'swap',
                'expected_snapshot': data['forecastSnapshot']})
        with r.factory() as db, S.transaction(db):
            S.set_sim_clock(S.load_config(db, r.attraction_id), DAY, 630, paused=True)
        S.tick_attraction(r.attraction_id)
        opened = board(r)['lines'][0]
        assert opened['posts'][1]['open'] and opened['adding'] and opened['sortAt'] == 518
        assert person(r)['task']['kind'] == 'opening'
        assert act(r, {**depart_body(r, '5'), 'expected_kind': 'opening'})['executed']
        assert board(r)['lines'][0]['sortAt'] == 518 and not board(r)['lines'][0]['adding']
    else:
        expired = board(r)['lines'][0]
        assert expired['active'] and expired['posts'][0]['open']
        assert expired['posts'][1]['openExpired'] and not expired['posts'][1]['open']
        assert not expired['adding'] and expired['sortAt'] == 518
        assert (person(r)['assign'] or {}).get('kind') != 'opening'
        act(r, {'action': 'post', 'line': 'A', 'i': 1, 'open': True, 'openAt': '10:40:00'})
        rescheduled = board(r)['lines'][0]['posts'][1]
        assert not rescheduled['openExpired'] and not rescheduled['opened'] and not rescheduled['open']


def test_scheduling_for_the_current_second_does_not_enable_an_inactive_line(current):
    r = current
    act(r, {'action': 'line', 'line': 'A', 'active': False})
    act(r, {'action': 'post', 'line': 'A', 'i': 1, 'open': True, 'openAt': '10:00:00'})
    line = board(r)['lines'][0]
    assert not line['active'] and not line['posts'][1]['open'] and line['posts'][1]['openExpired']


@pytest.mark.parametrize('position,scheduled', [(0, False), (1, True), (2, False)])
def test_create_and_fill_new_post_at_selected_position(current, position, scheduled):
    r = current
    ready = 605 + 12 / 60 if scheduled else 600
    if scheduled:
        with r.factory() as db, S.transaction(db):
            row = S.day_row(db, r.attraction_id, DAY)
            state = S.day_state(row)
            state['persons']['5']['readyAt'] = ready
            eng, _ = S.engine_for(db, S.load_config(db, r.attraction_id), row, state)
            F.plan(eng, 600)
            S.save_day(db, row, state)
    before = board(r)
    prior = before['lines'][0]
    payload = {'action': 'post_create', 'line': 'A', 'i': position, 'name': '插入新岗',
               'expected_snapshot': before['forecastSnapshot']}
    if scheduled:
        payload['openAt'] = '10:05:12'
    assert act(r, payload)['executed']
    with pytest.raises(S.ConfirmationConflict):
        act(r, payload)
    line = board(r)['lines'][0]
    post = line['posts'][position]
    assert post['name'] == '插入新岗' and post['open'] == (not scheduled)
    assert [p for p in line['posts'] if p['key'] != post['key']] == prior['posts']
    assert line['sortAt'] == prior['sortAt']
    if scheduled:
        with r.factory() as db, S.transaction(db):
            S.set_sim_clock(S.load_config(db, r.attraction_id), DAY, ready, paused=True)
        S.tick_attraction(r.attraction_id)
    worker = person(r)
    assert worker['canDepart'] and worker['task']['kind'] == 'opening'
    assert act(r, depart_body(r, '5'))['executed']
    filled = board(r)['lines'][0]
    assert all(p['occ'] for p in filled['posts'])
    assert filled['sortAt'] == prior['sortAt']


@pytest.fixture
def prestart_rotation(rotation):
    with rotation.factory() as db:
        for action in ('draft_generate', 'publish'):
            S.do_draft_action(db, rotation.attraction_id, 'test', {'action': action, 'date': DAY})
        with S.transaction(db):
            cfg = S.load_config(db, rotation.attraction_id)
            row = S.day_row(db, rotation.attraction_id, DAY)
            S.set_sim_clock(cfg, DAY, 420, paused=True)
            S.advance(db, cfg, row, S.day_state(row), 420)
    return rotation


def test_new_post_preserves_check_in_of_original_worker(prestart_rotation):
    r = prestart_rotation
    day = board(r)
    original = day['lines'][0]['posts'][0]
    pid = original['occ']
    assert person(r, pid)['canBatchCheckIn']
    act(r, {'action': 'post_create', 'line': 'A', 'i': 0, 'name': '新入口',
            'expected_snapshot': day['forecastSnapshot']})
    token = person(r, pid)['confirmationTokens']['batch_check_in']
    assert act(r, {'action': 'batch_check_in', 'pid': pid, 'confirmation_token': token})['executed']
    assert board(r)['lines'][0]['posts'][1]['key'] == original['key']
    assert person(r, pid)['batchCheckedIn'] and not person(r, pid)['canBatchCheckIn']
    assert act(r, {'action': 'batch_check_in', 'pid': pid, 'confirmation_token': token})['duplicate']


@pytest.mark.parametrize('legacy_post', [False, True])
def test_created_spare_can_reopen_after_withdrawal_or_be_deleted(current, legacy_post):
    r = current
    act(r, {'action': 'post_create', 'line': 'A', 'i': 2, 'name': '备用',
            'expected_snapshot': board(r)['forecastSnapshot']})
    with r.factory() as db, S.transaction(db):
        row = S.day_row(db, r.attraction_id, DAY)
        state = S.day_state(row)
        post = state['lines'][0]['posts'][2]
        key = post['key']
        assert post['createdManually']
        if legacy_post:
            post.pop('createdManually')
            S.save_day(db, row, state)

    def set_open(value):
        act(r, {'action': 'post', 'line': 'A', 'i': 2, 'post_key': key, 'open': value,
                **({'close_mode': 'rest'} if not value else {}),
                'expected_snapshot': board(r)['forecastSnapshot']})
        post = board(r)['lines'][0]['posts'][2]
        assert post['key'] == key and post['open'] is value

    set_open(False)
    set_open(True)
    set_open(False)
    act(r, {'action': 'post_delete', 'line': 'A', 'i': 2, 'post_key': key,
            'expected_snapshot': board(r)['forecastSnapshot']})
    assert len(board(r)['lines'][0]['posts']) == 2


@pytest.mark.parametrize('name, opened', [('备用', False), ('机动引导', True)])
def test_delete_empty_middle_post_remaps_assignments(current, name, opened):
    r = current
    with r.factory() as db, S.transaction(db):
        row = S.day_row(db, r.attraction_id, DAY)
        state = S.day_state(row)
        line = state['lines'][0]
        added = S.E.add_line_post(state, line, 1, name)
        added.update(open=opened, opened=opened)
        prior_plan = S.E.post_plan_by_key(state)
        eng, _ = S.engine_for(db, S.load_config(db, r.attraction_id), row, state)
        F.plan(eng, 600)
        S.save_day(db, row, state)
    before = board(r)
    posts = before['lines'][0]['posts']
    assert posts[1]['canDeletePost'] and not posts[0]['canDeletePost']
    payload = {'action': 'post_delete', 'line': 'A', 'i': 1, 'post_key': posts[1]['key'],
               'expected_snapshot': before['forecastSnapshot']}
    with pytest.raises(S.ConfirmationConflict):
        act(r, {**payload, 'post_key': 'stale'})
    with pytest.raises(S.ActionError, match='只可删除'):
        act(r, {**payload, 'i': 0, 'post_key': posts[0]['key']})
    assert act(r, payload)['executed']
    assert [post['key'] for post in board(r)['lines'][0]['posts']] == [posts[0]['key'], posts[2]['key']]
    with r.factory() as db:
        assert S.E.post_plan_by_key(S.day_state(S.day_row(db, r.attraction_id, DAY))) == prior_plan


def test_delete_opening_vacancy_updates_pending_confirmation_route(current):
    r = current
    act(r, {'action': 'post_create', 'line': 'A', 'i': 1, 'name': '新入口',
            'expected_snapshot': board(r)['forecastSnapshot']})
    before = board(r)
    post = before['lines'][0]['posts'][1]
    task = person(r)['task']
    assert post['open'] and post['canDeletePost'] and task['kind'] == 'opening'
    pending = {**depart_body(r, '5'), 'expected_route': task['routeSignature'],
               'expected_opening': task['openingRoute']}
    act(r, {'action': 'post_delete', 'line': 'A', 'i': 1, 'post_key': post['key'],
            'expected_snapshot': before['forecastSnapshot']})

    after = board(r)
    assert after['lines'][0]['sortAt'] == before['lines'][0]['sortAt']
    assert not any(p['key'] == post['key'] for line in after['lines'] for p in line['posts'])
    result = act(r, pending)
    assert result['line_changed'] and not result.get('executed')
    assert person(r)['state'] == 'rest'


def test_delete_live_vacancy_with_a_past_seat_keeps_other_seats_and_config(current):
    r = current
    before = board(r)
    line = before['lines'][0]
    vacancy = line['posts'][0]
    with r.factory() as db:
        cfg_before = S.load_config(db, r.attraction_id).lines_json
        state = S.day_state(S.day_row(db, r.attraction_id, DAY))
        assert vacancy['key'] in S.E.post_plan_by_key(state)['crew']
        initial = state['initialDraft']

    act(r, {'action': 'pool', 'pid': vacancy['occ'], 'pool': 'rest'})
    vacant = board(r)
    assert vacant['lines'][0]['posts'][0]['canDeletePost']
    act(r, {'action': 'post_delete', 'line': 'A', 'i': 0, 'post_key': vacancy['key'],
            'expected_snapshot': vacant['forecastSnapshot']})
    remaining = board(r)
    assert remaining['lines'][0]['posts'][0]['key'] == line['posts'][1]['key']
    assert remaining['lines'][0]['posts'][0]['occ'] == line['posts'][1]['occ']
    assert remaining['lines'][0]['sortAt'] == line['sortAt']
    assert not remaining['lines'][0]['posts'][0]['canDeletePost']
    with r.factory() as db:
        assert S.load_config(db, r.attraction_id).lines_json == cfg_before
        assert S.day_state(S.day_row(db, r.attraction_id, DAY))['initialDraft'] == initial


def test_immediate_opening_reactivates_line_and_preserves_its_other_scheduled_addition(current):
    r = current
    act(r, {'action': 'post', 'line': 'A', 'i': 1, 'open': False})
    act(r, {'action': 'post', 'line': 'A', 'i': 1, 'open': True, 'openAt': '10:30:00'})
    act(r, {'action': 'line', 'line': 'A', 'active': False})
    act(r, {'action': 'sort_time', 'line': 'A', 'time': '08:38:00'})
    act(r, {'action': 'post', 'line': 'A', 'i': 0, 'open': True})
    before = board(r)['lines'][0]
    assert before['active'] and before['posts'][0]['open'] and not before['posts'][1]['open']
    with r.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, r.attraction_id), DAY, 630, paused=True)
    S.tick_attraction(r.attraction_id)
    after = board(r)['lines'][0]
    assert after['posts'][1]['open'] and not after['posts'][1]['openExpired'] and after['sortAt'] == 518


@pytest.mark.parametrize('stopped', [False, True])
def test_cancel_pending_opening_keeps_post_and_prevents_it_from_opening(current, stopped):
    r = current
    target = {'action': 'post', 'line': 'A', 'i': 1}
    act(r, {**target, 'open': False})
    act(r, {**target, 'open': True, 'openAt': '10:30:00'})
    act(r, {**target, 'open': False, 'closeAt': '10:45:00'})
    if stopped:
        act(r, {'action': 'line', 'line': 'A', 'active': False})
    day = board(r)
    before = day['lines'][0]
    assert before['posts'][1]['scheduledOpening']
    key = before['posts'][1]['key']
    cancel = {**target, 'post_key': key, 'open': False, 'cancel_opening': True}
    with pytest.raises(S.ConfirmationConflict):
        act(r, cancel)
    act(r, {**cancel, 'expected_snapshot': day['forecastSnapshot']})
    after = board(r)['lines'][0]
    post = after['posts'][1]
    assert post['key'] == key and not post['open'] and not post['scheduledOpening']
    assert post['openAt'] is None and post['closeAt'] is None
    assert after['sortAt'] == before['sortAt'] and after['previousSortAt'] == before['previousSortAt']
    assert after['posts'][0] == before['posts'][0]
    with pytest.raises(S.ConfirmationConflict, match='待加岗安排已变化'):
        act(r, {**cancel, 'expected_snapshot': board(r)['forecastSnapshot']})
    if stopped:
        act(r, {'action': 'line', 'line': 'A', 'active': True})
    with r.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, r.attraction_id), DAY, 630, paused=True)
        events = db.query(RotationEvent).filter_by(attraction_id=r.attraction_id, event_type='post_schedule').all()
        assert [json.loads(event.detail_json)['cancelled_open_at'] for event in events
                if 'cancelled_open_at' in json.loads(event.detail_json)] == [630]
    S.tick_attraction(r.attraction_id)
    assert not board(r)['lines'][0]['posts'][1]['open']
    act(r, {**target, 'open': True})
    assert board(r)['lines'][0]['posts'][1]['open']


def test_cancel_pending_opening_rejects_request_after_opening_time(current):
    r = current
    target = {'action': 'post', 'line': 'A', 'i': 1}
    act(r, {**target, 'open': False})
    act(r, {**target, 'open': True, 'openAt': '10:30:00'})
    day = board(r)
    cancel = {**target, 'open': False, 'cancel_opening': True,
              'post_key': day['lines'][0]['posts'][1]['key']}
    with r.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, r.attraction_id), DAY, 630, paused=True)
    with pytest.raises(S.ConfirmationConflict):
        act(r, {**cancel, 'expected_snapshot': day['forecastSnapshot']})
    S.tick_attraction(r.attraction_id)
    updated = board(r)
    with pytest.raises(S.ConfirmationConflict, match='待加岗安排已变化'):
        act(r, {**cancel, 'expected_snapshot': updated['forecastSnapshot']})
    assert board(r)['lines'][0]['posts'][1]['open']


@pytest.mark.parametrize('cold_cache', [False, True])
def test_personal_versions_only_change_for_affected_people(current, cold_cache):
    r = current
    if cold_cache:
        S.RUNTIME.personal_views.pop((r.attraction_id, DAY), None)
        S.RUNTIME.personal_versions.clear()
    before = dict(S.RUNTIME.personal_versions)
    act(r, {'action': 'rename_post', 'post_key': board(r)['lines'][0]['posts'][0]['key'],
            'name': '入口已更新'})
    assert S.RUNTIME.personal_versions['1'] > before.get('1', 0)
    assert S.RUNTIME.personal_versions.get('3', 0) == before.get('3', 0)


def test_route_preview_does_not_publish_an_unchanged_roster(current):
    r = current
    S.tick_attraction(r.attraction_id)
    p = person(r)
    version = S.RUNTIME.version
    result = act(r, {'action': 'depart', 'pid': p['pid'], 'expected_line': p['task']['line'],
                     'expected_route': 'outdated', 'confirmation_token': p['confirmationTokens']['depart']})
    assert result['line_changed'] and not result.get('executed')
    assert S.RUNTIME.version == version


def test_cancel_pending_opening_releases_a_prestart_reservation(prestart_rotation):
    r = prestart_rotation
    day = board(r)
    pid = day['lines'][0]['posts'][0]['occ']
    act(r, {'action': 'post_create', 'line': 'A', 'i': 2, 'name': '预排备用岗',
            'openAt': '07:14', 'expected_snapshot': day['forecastSnapshot']})
    act(r, {'action': 'plan_place', 'pid': pid, 'line': 'A', 'i': 2})
    day = board(r)
    post = day['lines'][0]['posts'][2]
    assert post['occ'] == pid and post['scheduledOpening']
    act(r, {'action': 'post', 'line': 'A', 'i': 2, 'post_key': post['key'], 'open': False,
            'cancel_opening': True, 'expected_snapshot': day['forecastSnapshot']})
    updated = board(r)['lines'][0]['posts'][2]
    assert updated['occ'] is None and not updated['open'] and not updated['scheduledOpening']
    assert person(r, pid)['state'] == 'notyet'


def test_daily_prestart_enable_expires_a_missed_addition_without_waiting_for_the_ticker(rotation):
    from app.rotation import daily as D
    r = rotation
    with r.factory() as db:
        S.do_draft_action(db, r.attraction_id, 'test', {'action': 'draft_generate', 'date': DAY})
        S.do_draft_action(db, r.attraction_id, 'test', {'action': 'publish', 'date': DAY})
    act(r, {'action': 'line', 'line': 'A', 'active': False})
    act(r, {'action': 'post', 'line': 'A', 'i': 1, 'open': True, 'openAt': '06:45:00'})
    with r.factory() as db:
        with S.transaction(db):
            S.set_sim_clock(S.load_config(db, r.attraction_id), DAY, 406, paused=True)
        row = S.day_row(db, r.attraction_id, DAY)
        D.edit(db, r.attraction_id, 'test', DAY, {'action': 'draft_line', 'line': 'A', 'active': True,
                                                'plan_revision': D.plan_revision(S.day_state(row))})
    S.tick_attraction(r.attraction_id)
    line = board(r)['lines'][0]
    assert line['active'] and not line['adding'] and line['sortAt'] == 0
    assert line['posts'][1]['openExpired'] and not line['posts'][1]['open']
    with r.factory() as db:
        state = S.day_state(S.day_row(db, r.attraction_id, DAY))
        assert state['lines'][0]['posts'][1]['draftClosed']


def test_stale_opening_confirmation_requires_reconfirmation_before_updating_header(current):
    r = current
    act(r, {'action': 'line', 'line': 'B', 'active': False})
    act(r, {'action': 'post', 'line': 'A', 'i': 1, 'open': False})
    act(r, {'action': 'sort_time', 'line': 'A', 'time': '08:38:00'})
    act(r, {'action': 'post', 'line': 'A', 'i': 1, 'open': True})
    p = person(r)
    assert p['task']['kind'] == 'opening'
    body = {**depart_body(r, '5'), 'expected_kind': 'opening'}
    act(r, {'action': 'add_person', 'temporary': True, 'name': '现场加岗支援', 'start': '07:15', 'end': '16:15'})
    replacement = next(p['pid'] for p in board(r)['persons'] if p['name'] == '现场加岗支援')
    act(r, {'action': 'pool', 'pid': replacement, 'pool': 'rest'})
    act(r, {'action': 'break_time', 'pid': replacement, 'remaining': 0})
    # Either employee may confirm the same line. The first consumes the addition.
    assert act(r, {**depart_body(r, replacement), 'expected_kind': 'opening'})['executed']
    line = board(r)['lines'][0]
    assert not line['adding'] and line['sortAt'] == 518
    updated = act(r, body)
    assert updated['line_changed'] and updated['task']['kind'] == 'push'
    assert board(r)['lines'][0]['sortAt'] == 518 and person(r)['state'] == 'rest'
    assert act(r, {**body, 'expected_kind': updated['task']['kind']})['executed']
    assert board(r)['lines'][0]['sortAt'] == 600


@pytest.mark.parametrize('change', ['target', 'route'])
def test_same_line_off_duty_change_requires_a_new_confirmation(current, change):
    r = current
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        row = S.day_row(db, r.attraction_id, DAY)
        state = S.day_state(row)
        state['persons']['1'].update(start=430, end=620 if change == 'target' else 1200, continuousStart=520)
        state['persons']['2'].update(start=430, end=620, continuousStart=570)
        cfg.settings_json = json.dumps({**S.settings_of(cfg), 'lateShiftsByDay': {DAY: []}})
        eng, _ = S.engine_for(db, cfg, row, state)
        F.plan(eng, 600)
        S.save_day(db, row, state)

    original = person(r)
    assert original['assign']['kind'] == 'off'
    old_target = '1' if change == 'target' else '2'
    assert original['assign']['target'] == old_target
    request = {**depart_body(r, '5'), 'expected_route': original['task']['routeSignature']}
    if change == 'target':
        with r.factory() as db, S.transaction(db):
            row = S.day_row(db, r.attraction_id, DAY)
            state = S.day_state(row)
            state['persons']['2']['continuousStart'] = 500
            S.save_day(db, row, state)
    else:
        act(r, {'action': 'pool', 'pid': '1', 'pool': 'rest'})

    before = board(r)['lines'][0]
    stale = act(r, request)
    assert stale['line_changed'] and stale['line'] == request['expected_line'] == 'A'
    assert stale['task']['kind'] == 'off' and stale['task']['routeSignature'] != request['expected_route']
    assert stale['task']['afterPosts'][1]['occ'] != '2'
    assert person(r)['state'] == 'rest' and board(r)['lines'][0] == before
    with r.factory() as db:
        assert not db.query(RotationEvent).filter_by(work_date=DAY, event_type='depart', employee_no='5').count()

    confirmed = {**request, 'expected_route': stale['task']['routeSignature']}
    assert act(r, confirmed)['executed'] and act(r, confirmed)['duplicate']
    assert person(r, '2')['state'] == 'done' and board(r)['lines'][0]['sortAt'] == 600


def test_old_day_opening_marker_can_be_manually_completed_with_current_snapshot(current):
    r = current
    with r.factory() as db, S.transaction(db):
        row = S.day_row(db, r.attraction_id, DAY)
        state = S.day_state(row)
        post = state['lines'][0]['posts'][0]
        post.update(occ=None, openRequest=True)
        state['persons']['1'].update(state='pending', line=None, lineStart=None)
        eng, _ = S.engine_for(db, S.load_config(db, r.attraction_id), row, state)
        F.plan(eng, 600)
        post.pop('openRequest')
        state['lines'][0]['adding'] = True
        S.save_day(db, row, state)
    data = board(r)
    assert data['lines'][0]['adding']
    assert act(r, {'action': 'place', 'pid': '5', 'line': 'A', 'i': 0, 'place_mode': 'push',
                   'update_sort_time': True, 'expected_snapshot': data['forecastSnapshot']})['executed']
    line = board(r)['lines'][0]
    assert line['posts'][0]['occ'] == '5' and line['sortAt'] == 435 and not line['adding']


def test_individual_line_cannot_close_until_its_post_hold_is_released(current):
    act(current, {'action': 'post_hold', 'pid': '1', 'line': 'A', 'i': 0, 'on': True, 'reason': '现场'})
    with pytest.raises(S.ActionError):
        act(current, {'action': 'pool', 'pid': '1', 'pool': 'rest'})
    with pytest.raises(S.ActionError, match='请先解除本线路的定岗'):
        act(current, {'action': 'line', 'line': 'A', 'active': False})
    assert person(current, '1')['state'] == 'onpost'
    act(current, {'action': 'post_hold', 'pid': '1', 'line': 'A', 'i': 0, 'on': False})
    act(current, {'action': 'line', 'line': 'A', 'active': False})
    data = board(current)
    assert not any(post['hold'] or post['occ'] for post in data['lines'][0]['posts'])
    assert data['lines'][1]['active']
    assert person(current, '1')['state'] == 'pending'
    act(current, {'action': 'line', 'line': 'A', 'active': True})
    assert all(post['open'] and not post['occ'] for post in board(current)['lines'][0]['posts'])


def test_stale_drag_snapshot_rejects_without_double_moving_people(current):
    data = board(current)
    body = {'action': 'place', 'pid': '5', 'line': 'A', 'i': 1, 'place_mode': 'swap',
            'expected_snapshot': data['forecastSnapshot']}
    act(current, body)
    after = board(current)
    with pytest.raises(S.ConfirmationConflict):
        act(current, body)
    assert board(current)['lines'] == after['lines']


def test_personal_meal_choice_and_rest_conversion_require_reserve(current):
    act(current, {'action': 'pool', 'pid': '5', 'pool': 'pending'})
    p = person(current)
    assert not p['mealOptions']['canChoose'] and not p['mealOptions']['forced']
    with pytest.raises(S.ActionError, match='储备不足'):
        act(current, {'action': 'arrive', 'pid': '5', 'confirmation_token': p['confirmationTokens']['arrive'], 'meal_choice': 'meal'})
    act(current, {'action': 'arrive', 'pid': '5', 'confirmation_token': p['confirmationTokens']['arrive'], 'meal_choice': 'rest'})
    assert person(current)['state'] == 'rest'
    with pytest.raises(S.ActionError, match='储备不足'):
        act(current, {'action': 'pool', 'pid': '5', 'pool': 'meal'})
    assert person(current)['readyAt'] == 615 and not person(current)['ate']
    act(current, {'action': 'pool', 'pid': '5', 'pool': 'pending'})
    act(current, {'action': 'pool', 'pid': '5', 'pool': 'meal'})
    assert person(current)['state'] == 'meal' and person(current)['ate']


def test_expired_scheduled_close_after_hold_cancel_preserves_non_tail_clock(current):
    act(current, {'action': 'post_hold', 'pid': '1', 'line': 'A', 'i': 0, 'on': True, 'reason': '现场'})
    with current.factory() as db, S.transaction(db):
        row = S.day_row(db, current.attraction_id, DAY)
        state = S.day_state(row)
        state['lines'][0]['posts'][0]['closeAt'] = '09:59'
        S.save_day(db, row, state)
    before = board(current)['lines'][0]
    act(current, {'action': 'post_hold', 'pid': '1', 'line': 'A', 'i': 0, 'on': False})
    data = board(current)
    line = data['lines'][0]
    assert not line['posts'][0]['open']
    assert (line['sortAt'], line.get('previousSortAt')) == (before['sortAt'], before.get('previousSortAt'))
    assert line['posts'][-1]['occ'] == before['posts'][-1]['occ']
    assert person(current, line['posts'][-1]['occ'])['state'] == 'onpost'
    assert person(current, '1')['state'] == 'pending'


def test_direct_withdrawal_waits_for_arrival_before_starting_rest(current):
    day = board(current)
    act(current, {'action': 'post', 'line': 'A', 'i': 0, 'open': False,
                  'close_mode': 'rest', 'expected_snapshot': day['forecastSnapshot']})
    worker = person(current, '1')
    assert worker['state'] == 'pending' and worker['canArrive']
    assert worker['readyAt'] is None and worker['walkbackSince'] == 600
    with current.factory() as db, S.transaction(db):
        events = db.query(RotationEvent).filter_by(work_date=DAY)
        assert not events.filter_by(event_type='pool_move', employee_no='1').count()
        closed = events.filter_by(event_type='post_close').one()
        assert json.loads(closed.detail_json)['workerOutcome'] == 'pending'
        assert closed.employee_no == '1'
        page = records.event_page(db, current.attraction_id, DAY, 'events', None, '1', None, 50)
        assert [r['id'] for r in page['items'] if r['type'] == 'post_close'] == [closed.id]
        cfg = S.load_config(db, current.attraction_id)
        row = S.day_row(db, current.attraction_id, DAY)
        S.set_sim_clock(cfg, DAY, 604, paused=True)
        S.advance(db, cfg, row, S.day_state(row), 604)
        duration = S.settings_of(cfg)['breakMin']
    worker = person(current, '1')
    assert worker['state'] == 'pending' and worker['readyAt'] is None
    act(current, {'action': 'arrive', 'pid': '1', 'meal_choice': 'rest',
                  'confirmation_token': worker['confirmationTokens']['arrive']})
    rested = person(current, '1')
    assert rested['state'] == 'rest' and rested['readyAt'] == 604 + duration


@pytest.mark.parametrize('request_kind', ['sick', 'away'])
@pytest.mark.parametrize('mode', ['rest', 'push', None])
@pytest.mark.parametrize('timed', [False, True])
def test_withdrawal_respects_current_exit_request(current, request_kind, mode, timed):
    pid = '2' if mode == 'push' else '1'
    body = dict(action='post', line='A', i=0, open=False, close_mode=mode)
    if timed:
        act(current, dict(body, closeAt='10:01', expected_snapshot=board(current)['forecastSnapshot']))
    act(current, dict(action=request_kind, pid=pid, reason='后台培训'))
    if timed:
        with current.factory() as db, S.transaction(db):
            cfg = S.load_config(db, current.attraction_id)
            row = S.day_row(db, current.attraction_id, DAY)
            S.set_sim_clock(cfg, DAY, 601, paused=True)
            S.advance(db, cfg, row, S.day_state(row), 601)
    else:
        day = board(current)
        if mode == 'push':
            preview = day['closurePreviews'][day['lines'][0]['posts'][0]['key']][mode]
            assert preview['outcome'] == request_kind
            body['expected_closure'] = preview['signature']
        act(current, dict(body, expected_snapshot=day['forecastSnapshot']))
    worker = person(current, pid)
    assert worker['state'] == request_kind and not worker['canArrive']
    assert worker['readyAt'] is None and 'arrive' not in worker['confirmationTokens']
    with current.factory() as db:
        row = S.day_row(db, current.attraction_id, DAY)
        saved = S.day_state(row, use_cache=False)['persons'][pid]
        assert not saved.get('requestedExit') and not saved.get('requestedSickId')
        if request_kind == 'away':
            assert saved['away']['manual']['reason'] == '后台培训'
            assert 'manual' not in worker['away']
        page = records.event_page(db, current.attraction_id, DAY, 'events', None, pid, None, 50)
        closed, = [r for r in page['items'] if r['type'] == 'post_close']
        assert closed['detail']['workerOutcome'] == request_kind
        assert closed['employee_no'] == pid


def test_withdrawal_refreshes_changed_exit_and_keeps_request_on_worker_still_on_line(current):
    act(current, dict(action='away', pid='1', reason='临时支援'))
    day = board(current)
    key = day['lines'][0]['posts'][0]['key']
    old = day['closurePreviews'][key]['push']
    act(current, dict(action='sick', pid='2'))
    day = board(current)
    body = dict(action='post', line='A', i=0, open=False, close_mode='push',
                expected_snapshot=day['forecastSnapshot'])
    with pytest.raises(S.ConfirmationConflict):
        act(current, dict(body, expected_closure=old['signature']))
    assert person(current, '2')['pendingSickRequest']
    act(current, dict(body, expected_closure=day['closurePreviews'][key]['push']['signature']))
    moved = person(current, '1')
    assert moved['state'] == 'onpost' and moved['postIndex'] == 1 and moved['pendingAwayRequest']
    assert person(current, '2')['state'] == 'sick'
    with current.factory() as db:
        for pid in ('1', '2'):
            page = records.event_page(db, current.attraction_id, DAY, 'all', None, pid, None, 50)
            closed, = [r for r in page['items'] if r['type'] == 'post_close']
            assert closed['employee_no'] == '2'
            assert closed['detail']['involved_people'] == ['1', '2']


def test_direct_withdrawal_finishes_worker_near_shift_end(current):
    with current.factory() as db, S.transaction(db):
        row = S.day_row(db, current.attraction_id, DAY)
        state = S.day_state(row)
        state['persons']['1']['end'] = 610
        cfg = S.load_config(db, current.attraction_id)
        cfg.settings_json = json.dumps({**S.settings_of(cfg), 'lateShiftsByDay': {DAY: []}})
        S.advance(db, cfg, row, state, 600)
    assert person(current, '1')['state'] == 'onpost'
    act(current, {'action': 'post', 'line': 'A', 'i': 0, 'open': False,
                  'close_mode': 'rest', 'expected_snapshot': board(current)['forecastSnapshot']})
    worker = person(current, '1')
    assert worker['state'] == 'done' and not worker['canArrive']


def test_immediate_withdrawal_checks_the_preview_and_applies_it_once(current):
    day = board(current)
    key = day['lines'][0]['posts'][0]['key']
    preview = day['closurePreviews'][key]['push_off']
    body = {'action': 'post', 'line': 'A', 'i': 0, 'post_key': key, 'open': False,
            'close_mode': 'push_off', 'expected_snapshot': day['forecastSnapshot']}
    with pytest.raises(S.ConfirmationConflict, match='顺推路线'):
        act(current, {**body, 'expected_closure': 'stale'})
    assert board(current)['lines'][0] == day['lines'][0]

    confirmed = {**body, 'expected_closure': preview['signature']}
    assert act(current, confirmed)['executed']
    with pytest.raises(S.ConfirmationConflict):
        act(current, confirmed)
    line = board(current)['lines'][0]
    assert [post['occ'] for post in line['posts']] == [None, '1']
    assert person(current, '2')['state'] == 'pending' and line['sortAt'] == 600
    assert line['previousSortAt'] == 435


def test_immediate_withdrawal_can_relieve_the_sick_tail(current):
    act(current, {'action': 'sick', 'pid': '2'})
    day = board(current)
    key = day['lines'][0]['posts'][0]['key']
    preview = day['closurePreviews'][key]['push_sick']
    assert preview['target'] == '2' and preview['outcome'] == 'sick' and preview['updateSortTime']
    act(current, {'action': 'post', 'line': 'A', 'i': 0, 'post_key': key, 'open': False,
                  'close_mode': 'push_sick', 'expected_snapshot': day['forecastSnapshot'],
                  'expected_closure': preview['signature']})
    line = board(current)['lines'][0]
    assert [post['occ'] for post in line['posts']] == [None, '1']
    assert person(current, '2')['state'] == 'sick' and line['sortAt'] == 600


@pytest.mark.parametrize('mode,closing_index', [('push_open', 0), ('push', 1), ('push_sick', 1)])
def test_simultaneous_same_line_opening_and_withdrawal_preserve_header(current, mode, closing_index):
    aid = current.attraction_id
    opening_index = 1 - closing_index
    day = board(current)
    act(current, {'action': 'post', 'line': 'A', 'i': opening_index, 'open': False,
                  'close_mode': 'rest', 'expected_snapshot': day['forecastSnapshot']})
    day = board(current)
    act(current, {'action': 'post', 'line': 'A', 'i': opening_index, 'open': True,
                  'openAt': '10:01', 'expected_snapshot': day['forecastSnapshot']})
    day = board(current)
    act(current, {'action': 'post', 'line': 'A', 'i': closing_index, 'open': False,
                  'closeAt': '10:01', 'close_mode': mode, 'expected_snapshot': day['forecastSnapshot']})
    with current.factory() as db, S.transaction(db):
        cfg = S.load_config(db, aid)
        row = S.day_row(db, aid, DAY)
        S.set_sim_clock(cfg, DAY, 601, paused=True)
        S.advance(db, cfg, row, S.day_state(row), 601)

    line = board(current)['lines'][0]
    assert not line['posts'][closing_index]['open'] and line['posts'][opening_index]['open']
    assert line['sortAt'] == 435
    if mode == 'push_open':
        assert line['posts'][opening_index]['occ'] == '1' and person(current, '1')['state'] == 'onpost'
    else:
        assert line['posts'][opening_index]['occ'] is None and person(current, '2')['state'] == 'pending'


@pytest.mark.parametrize('mode', ['push_off', 'rest'])
def test_timed_withdrawal_uses_the_saved_mode_and_actual_shift_status(current, mode):
    aid = current.attraction_id
    with current.factory() as db, S.transaction(db):
        cfg = S.load_config(db, aid)
        cfg.settings_json = json.dumps({**S.settings_of(cfg), 'lateShiftsByDay': {DAY: []}})
        row = S.day_row(db, aid, DAY)
        state = S.day_state(row)
        state['persons']['2']['end'] = 626
        S.save_day(db, row, state)

    day = board(current)
    key = day['lines'][0]['posts'][0]['key']
    assert day['closurePreviews'][key]['push_off']['target'] is None
    act(current, {'action': 'post', 'line': 'A', 'i': 0, 'open': False, 'closeAt': '10:01',
                  'close_mode': mode, 'post_key': key, 'expected_snapshot': day['forecastSnapshot']})
    line = board(current)['lines'][0]
    assert line['posts'][0]['occ'] == '1' and line['posts'][0]['closeMode'] == mode

    with current.factory() as db, S.transaction(db):
        cfg = S.load_config(db, aid)
        row = S.day_row(db, aid, DAY)
        S.set_sim_clock(cfg, DAY, 601, paused=True)
        S.advance(db, cfg, row, S.day_state(row), 601)

    line = board(current)['lines'][0]
    assert not line['posts'][0]['open']
    if mode == 'push_off':
        assert line['posts'][1]['occ'] == '1' and line['sortAt'] == 601
        assert person(current, '2')['state'] == 'done'
    else:
        assert line['posts'][1]['occ'] == '2' and line['sortAt'] == 435
        worker = person(current, '1')
        assert worker['state'] == 'pending' and worker['canArrive']
        assert worker['readyAt'] is None and worker['walkbackSince'] == 601


def test_stale_pool_drag_cannot_pull_someone_back_out_after_they_board(current):
    p = person(current)
    context = {'state': p['state'], 'readyAt': p['readyAt'], 'sequence': p.get('confirmationSequence', 0),
               'line': None, 'postIndex': None}
    act(current, {'action': 'depart', 'pid': '5', 'expected_line': p['assign']['line'],
                  'confirmation_token': p['confirmationTokens']['depart']})
    with pytest.raises(S.ConfirmationConflict):
        act(current, {'action': 'pool', 'pid': '5', 'pool': 'other', 'person_context': context})
    assert person(current)['state'] == 'onpost'


@pytest.mark.parametrize(('offset','role'), [(0,'member'), (4 + 59/60,'member'), (12,'member'), (12,'supervisor'), (12,'screen')])
def test_personal_exception_recovery_requires_reason_and_preserves_report(current, offset, role):
    r = current
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        row = S.day_row(db, r.attraction_id, DAY)
        state = S.day_state(row)
        S.advance(db, cfg, row, state, 602)
        S.set_sim_clock(cfg, DAY, 601 + offset, paused=True)
    p = person(r)
    assert p['state'] == 'exception'
    member = SimpleNamespace(kind='member', member_employee_no='5', name='本人', actor_id=None)
    assert p['canResolveException']
    token = p['confirmationTokens']['resolve_exception']
    payload = {'action':'resolve_exception','pid':'5','confirmation_token':token,'reason':'个人原因耽误'}
    with pytest.raises(S.ActionError, match='原因'):
        act(r, {**payload, 'reason': ' '}, member)
    resolver = SimpleNamespace(kind=role, member_employee_no='5' if role=='member' else '900', name='处理人', actor_id=None)
    result = act(r, payload, resolver)
    assert result['executed']
    assert act(r, payload, resolver)['duplicate']
    restored = person(r)
    assert restored['state'] in ('rest','ready') and not restored.get('exception')
    assert restored['canDepart'] and restored['assign']
    assert act(r, {'action':'depart','pid':'5','expected_line':restored['assign']['line'],
                   'confirmation_token':restored['confirmationTokens']['depart']},resolver)['executed']
    reports = board(r)['exceptionReports']
    assert len(reports) == 1 and reports[0]['reason'] == '个人原因耽误'
    assert reports[0]['status'] == ('self_resolved' if role=='member' else 'manager_resolved')
    with r.factory() as db:
        assert db.query(RotationEvent).filter_by(employee_no='5', event_type='forecast_timeout').count() == 1
        assert db.query(RotationEvent).filter_by(employee_no='5', event_type='exception_report').count() == 1


def test_shift_edit_rotates_confirmation_but_keeps_the_same_exception_editor(current):
    r = current
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        row = S.day_row(db, r.attraction_id, DAY)
        S.advance(db, cfg, row, S.day_state(row), 602)
        S.set_sim_clock(cfg, DAY, 602, paused=True)
    with r.factory() as db:
        before = S.member_payload(db, r.attraction_id, '5')['person']
    act(r, {'action': 'shift', 'pid': '5', 'start': '07:15', 'end': '17:01'})
    with r.factory() as db:
        after = S.committed_member_payload(db, r.attraction_id, '5')['person']
    assert before['exceptionId'] == after['exceptionId']
    assert before['confirmationTokens']['resolve_exception'] != after['confirmationTokens']['resolve_exception']


def test_reject_late_prestart_placement_and_keep_snapshot(prestart_rotation):
    r = prestart_rotation
    day = board(r)
    pid = day['lines'][0]['posts'][0]['occ']
    act(r, {'action': 'post_create', 'line': 'A', 'i': 2, 'name': '晚开备用',
            'openAt': '09:30', 'expected_snapshot': day['forecastSnapshot']})
    before = board(r)
    with pytest.raises(S.ActionError, match='加岗时间不能晚于'):
        act(r, {'action': 'plan_place', 'pid': pid, 'line': 'A', 'i': 2})
    assert board(r)['forecastSnapshot'] == before['forecastSnapshot']


@pytest.mark.parametrize('operation', ['sick', 'leave', 'away', 'other', 'pending', 'rest', 'meal', 'withdraw'])
def test_prestart_operations_keep_other_lines_editable(prestart_rotation, operation):
    r = prestart_rotation
    day = board(r)
    pid = day['lines'][0]['posts'][0]['occ']
    if operation == 'withdraw':
        body = dict(action='post', line='A', i=0, open=False, close_mode='rest')
    elif operation in ('away', 'sick', 'leave'):
        body = dict(action=operation, pid=pid)
    else:
        body = dict(action='pool', pid=pid, pool=operation)
    act(r, dict(body, expected_snapshot=day['forecastSnapshot']))
    day = board(r)
    assert day['prestartPlanRevision']
    assert day['lines'][0]['posts'][0]['occ'] is None
    assert person(r, pid)['state'] == 'notyet'
    with r.factory() as db:
        saved = S.day_state(S.day_row(db, r.attraction_id, DAY), use_cache=False)
    assert 'A#0' not in saved['plan']['crew']
    if operation not in ('other', 'withdraw'):
        assert saved['persons'][pid]['initialPool'] == ('sick' if operation == 'leave' else operation)
    worker = day['lines'][1]['posts'][0]['occ']
    act(r, dict(action='move', pid=worker, line='B', i=1, expected_snapshot=day['forecastSnapshot']))
    assert board(r)['lines'][1]['posts'][1]['occ'] == worker


def test_reschedule_keeps_withdrawal_and_explicit_cancel(prestart_rotation):
    r = prestart_rotation
    def send(**kw):
        act(r, dict(kw, expected_snapshot=board(r)['forecastSnapshot']))
    send(action='post_create', line='A', i=2, name='临时岗', openAt='07:10')
    post = dict(action='post', line='A', i=2, post_key=board(r)['lines'][0]['posts'][2]['key'])
    send(**post, open=False, closeAt='10:00')
    with pytest.raises(S.ActionError, match='早于撤岗'):
        send(**post, open=True, openAt='10:01')
    send(**post, open=True, openAt='07:12:30')
    assert board(r)['lines'][0]['posts'][2]['closeAt'] == '10:00'
    send(**post, open=False, cancel_close=True)
    result = board(r)['lines'][0]['posts'][2]
    assert result['openAt'] == '07:12:30' and result['closeAt'] is None


def test_prestart_timed_withdrawal_releases_reservation(prestart_rotation):
    r = prestart_rotation
    # Older plans may contain a withdrawal scheduled before this employee starts.
    with r.factory() as db, S.transaction(db):
        row = S.day_row(db, r.attraction_id, DAY)
        state = S.day_state(row)
        state['lines'][0]['posts'][0].update(closeAt='07:05', closedAuto=False)
        S.save_day(db, row, state)
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        S.set_sim_clock(cfg, DAY, 425, paused=True)
        row = S.day_row(db, r.attraction_id, DAY)
        S.advance(db, cfg, row, S.day_state(row), 425)
    day = board(r)
    assert not day['lines'][0]['posts'][0]['open']
    assert day['lines'][0]['posts'][0]['occ'] is None
    act(r, dict(action='move', pid=day['lines'][1]['posts'][0]['occ'], line='B', i=1,
                expected_snapshot=day['forecastSnapshot']))


def test_prestart_swap_does_not_move_intervening_hold(prestart_rotation):
    from app.rotation import daily
    r = prestart_rotation
    act(r, dict(action='post_create', line='A', i=2, name='新增岗', expected_snapshot=board(r)['forecastSnapshot']))
    revision = board(r)['prestartPlanRevision']
    with r.factory() as db:
        daily.edit(db, r.attraction_id, 'test', DAY, dict(action='draft_post', post='A#1',
                   change='hold', plan_revision=revision))
    before = board(r)
    posts = before['lines'][0]['posts']
    act(r, dict(action='post_order', line='A', i=0, target_line='A', target_i=2, swapMode='with_people',
                source_post_key=posts[0]['key'], target_post_key=posts[2]['key'], expected_snapshot=before['forecastSnapshot']))
    after = board(r)['lines'][0]['posts']
    assert after[1]['plannedHold'] and after[1]['occ'] == posts[1]['occ']
    assert after[2]['key'] == posts[0]['key']
    with pytest.raises(S.ActionError, match='定岗'):
        act(r, dict(action='post_order', line='A', i=1, target_i=2, swapMode='with_people',
                    expected_snapshot=board(r)['forecastSnapshot']))


def test_prestart_shift_reclassifies_and_rejects_stale_update(rotation):
    from app.rotation import daily
    r = rotation
    with r.factory() as db:
        S.do_draft_action(db, r.attraction_id, 'test', dict(action='draft_generate', date=DAY))
        with S.transaction(db):
            row = S.day_row(db, r.attraction_id, DAY)
            state = S.day_state(row)
            pid = state['plan']['crew'].pop('A#0')
            state['persons'][pid]['start'] = 420
            state['lines'][0]['posts'][0]['seven'] = 1
            state['plan']['seven']['A#0'] = pid
            S.save_day(db, row, state)
        S.do_draft_action(db, r.attraction_id, 'test', dict(action='publish', date=DAY))
    update = dict(action='shift', pid=pid, start='07:15', end='16:15')
    with pytest.raises(S.ConfirmationConflict):
        act(r, update)
    update['expected_snapshot'] = board(r)['forecastSnapshot']
    act(r, update)
    with pytest.raises(S.ConfirmationConflict):
        act(r, dict(update, start='08:30'))
    with r.factory() as db:
        state = S.day_state(S.day_row(db, r.attraction_id, DAY), use_cache=False)
    daily.validate_plan(state)
    assert state['persons'][pid]['start'] == 435
    assert state['plan']['crew']['A#0'] == pid and 'A#0' not in state['plan']['seven']
    act(r, dict(update, start='07:00', expected_snapshot=board(r)['forecastSnapshot']))
    with r.factory() as db:
        state = S.day_state(S.day_row(db, r.attraction_id, DAY), use_cache=False)
    daily.validate_plan(state)
    assert state['plan']['seven']['A#0'] == pid and 'A#0' not in state['plan']['crew']


@pytest.mark.parametrize('at', ['07:05', '07:15:00'])
def test_prestart_withdrawal_conflict_is_atomic(prestart_rotation, at):
    r = prestart_rotation
    before = board(r)
    with pytest.raises(S.ActionError, match='撤岗时间须晚于预排'):
        act(r, dict(action='post', line='A', i=0, open=False, closeAt=at, expected_snapshot=before['forecastSnapshot']))
    assert board(r)['forecastSnapshot'] == before['forecastSnapshot']
    act(r, dict(action='post', line='A', i=0, open=False, closeAt='07:15:01', expected_snapshot=before['forecastSnapshot']))
    before = board(r)
    with pytest.raises(S.ActionError, match='撤岗时间须晚于预排'):
        act(r, dict(action='shift', pid=before['lines'][0]['posts'][0]['occ'], start='08:00', end='16:15',
                    expected_snapshot=before['forecastSnapshot']))
    assert board(r)['forecastSnapshot'] == before['forecastSnapshot']


def test_prestart_post_swap_scheduled_reservation(prestart_rotation):
    r = prestart_rotation
    act(r, dict(action='post_create', line='A', i=2, name='稍后加岗', openAt='07:14',
                expected_snapshot=board(r)['forecastSnapshot']))
    day = board(r)
    first, _, last = day['lines'][0]['posts']
    act(r, dict(action='post_order', line='A', i=0, target_line='A', target_i=2, swapMode='posts',
                source_post_key=first['key'], target_post_key=last['key'], expected_snapshot=day['forecastSnapshot']))
    day = board(r)
    post = day['lines'][0]['posts'][0]
    assert post['key'] == last['key'] and post['occ'] == first['occ'] and not post['open']
    assert day['lines'][0]['posts'][2]['occ'] is None
    with r.factory() as db:
        state = S.day_state(S.day_row(db, r.attraction_id, DAY))
    assert state['lines'][0]['posts'][0]['occ'] is None
    assert state['plan']['crew']['A#0'] == first['occ']


def parity_edit(r, via_daily, live, draft):
    day = board(r)
    if via_daily:
        with r.factory() as db:
            D.edit(db, r.attraction_id, 'test', DAY, dict(draft, plan_revision=day['prestartPlanRevision']))
    else:
        act(r, dict(live, expected_snapshot=day['forecastSnapshot']))


def parity_advance(r, minute):
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        S.set_sim_clock(cfg, DAY, minute, paused=True)
        row = S.day_row(db, r.attraction_id, DAY)
        S.advance(db, cfg, row, S.day_state(row), minute)


@pytest.mark.parametrize('via_daily', [True, False])
@pytest.mark.parametrize('start', ['07:00', '07:15', '07:30'])
def test_prestart_shift_parity(prestart_rotation, via_daily, start):
    r = prestart_rotation
    post = board(r)['lines'][0]['posts'][0]
    pid = post['occ']
    assert post['planKind'] in ('seven', 'crew')
    token = person(r, pid)['confirmationTokens']['batch_check_in']
    act(r, dict(action='batch_check_in', pid=pid, confirmation_token=token))
    fields = dict(pid=pid, start=start, end='17:00')
    parity_edit(r, via_daily, dict(action='shift', **fields),
                dict(action='draft_person', operation='shift', **fields))
    for minute in (420, 421, 435):
        if minute > 420:
            parity_advance(r, minute)
        with r.factory() as db:
            state = S.day_state(S.day_row(db, r.attraction_id, DAY))
        p = state['persons'][pid]
        assert p['end'] == 1020
        if start == '07:00':
            assert (p['state'], p['line'], p['lineStart']) == ('onpost', 'A', 420)
            assert state['dailyOpening']['minute'] == 420
            assert state['lines'][0]['posts'][0]['occ'] == pid
        elif minute < 435:
            assert person(r, pid)['batchCheckedIn'] == (start == '07:15')
            assert p['state'] == 'notyet'
        if start != '07:15':
            assert not p.get('batchCheckedInFor')


@pytest.mark.parametrize('via_daily', [True, False])
def test_post_close_parity(prestart_rotation, via_daily):
    r = prestart_rotation
    act(r, dict(action='post_create', line='A', i=2, name='新增', expected_snapshot=board(r)['forecastSnapshot']))
    def schedule(time):
        parity_edit(r, via_daily, dict(action='post', line='A', i=2, open=False, closeAt=time),
                    dict(action='draft_post', post='A#2', change='close', time=time))
    with pytest.raises(S.ActionError):
        schedule('07:00')
    schedule('07:05')
    assert board(r)['lines'][0]['posts'][2]['closeAt'] == '07:05'
    parity_advance(r, 426)
    post = board(r)['lines'][0]['posts'][2]
    assert not post['open'] and not post['closeAt']
    with pytest.raises(S.ConfirmationConflict):
        parity_edit(r, via_daily, dict(action='post', line='A', i=2, open=False, cancel_close=True),
                    dict(action='draft_post', post='A#2', change='cancel_close'))
    parity_edit(r, via_daily, dict(action='post', line='A', i=2, open=True),
                dict(action='draft_post', post='A#2', change='open'))
    reopened = board(r)['lines'][0]['posts'][2]
    assert reopened['open'] and not reopened['closeAt']


@pytest.mark.parametrize('via_daily', [True, False])
def test_prestart_post_reservation_mirror(prestart_rotation, via_daily):
    r = prestart_rotation
    post = board(r)['lines'][0]['posts'][0]
    pid = post['occ']
    def change(time):
        parity_edit(r, via_daily, dict(action='post', line='A', i=0, open=True, openAt=time),
                    dict(action='draft_post', post='A#0', change='open', time=time))
        with r.factory() as db:
            raw = S.day_state(S.day_row(db, r.attraction_id, DAY))
        assert raw['lines'][0]['posts'][0]['occ'] == (None if time else pid)
        assert board(r)['lines'][0]['posts'][0]['occ'] == pid
    change('07:10')
    change('')
    change('07:12')
    act(r, dict(action='post', line='A', i=0, open=False, post_key=post['key'],
                cancel_opening=True, expected_snapshot=board(r)['forecastSnapshot']))
    assert not board(r)['lines'][0]['posts'][0]['occ']


def test_prestart_pool_checks_original_seat_with_new_snapshot(prestart_rotation):
    r = prestart_rotation
    post = board(r)['lines'][0]['posts'][0]
    pid = post['occ']
    p = person(r, pid)
    context = dict(state='notyet', readyAt=p.get('readyAt'), line=None, postIndex=None,
                   sequence=p.get('confirmationSequence', 0), plannedSeat=['A#0', post['key']])
    parity_edit(r, True, {}, dict(action='draft_swap_people', source='A#0', target='B#0'))
    with pytest.raises(S.ConfirmationConflict):
        act(r, dict(action='pool', pid=pid, pool='rest', person_context=context,
                    expected_snapshot=board(r)['forecastSnapshot']))
    assert board(r)['lines'][1]['posts'][0]['occ'] == pid


@pytest.mark.parametrize('via_daily', [True, False])
def test_prestart_op_cannot_move_pool(prestart_rotation, via_daily):
    r = prestart_rotation
    pid = board(r)['lines'][0]['posts'][0]['occ']
    parity_edit(r, True, {}, dict(action='draft_role', pid=pid, role='op'))
    with pytest.raises(S.ActionError, match='只能移动轮岗人员'):
        parity_edit(r, via_daily, dict(action='pool', pid=pid, pool='meal'),
                    dict(action='draft_person', operation='pool', pid=pid, pool='meal'))
    assert not person(r, pid).get('initialPool')


@pytest.mark.parametrize('via_daily', [True, False])
@pytest.mark.parametrize('at', ['07:00', '07:10'])
def test_scheduled_opening_materializes_prestart_occupant(prestart_rotation, via_daily, at):
    r = prestart_rotation
    pid = board(r)['lines'][0]['posts'][0]['occ']
    parity_edit(r, via_daily, dict(action='post', line='A', i=0, open=True, openAt=at),
                dict(action='draft_post', post='A#0', change='open', time=at))
    if at == '07:10':
        parity_advance(r, 430)
    with r.factory() as db:
        state = S.day_state(S.day_row(db, r.attraction_id, DAY))
    post = state['lines'][0]['posts'][0]
    assert post['open'] and post['occ'] == pid and post['since'] is None
    assert state['persons'][pid]['state'] == 'notyet'


@pytest.mark.parametrize('via_daily', [True, False])
def test_standby_line_accepts_prestart_close_without_enabling(prestart_rotation, via_daily):
    r = prestart_rotation
    parity_edit(r, True, {}, dict(action='draft_line', line='B', active=False))
    parity_edit(r, via_daily, dict(action='post', line='B', i=0, open=False, closeAt='10:30'),
                dict(action='draft_post', post='B#0', change='close', time='10:30'))
    line = board(r)['lines'][1]
    assert not line['active'] and line['posts'][0]['closeAt'] == '10:30'
    parity_edit(r, True, {}, dict(action='draft_line', line='B', active=True))
    post = board(r)['lines'][1]['posts'][0]
    assert post['open'] and post['closeAt'] == '10:30'


@pytest.mark.parametrize('via_daily', [True, False])
def test_immediate_prestart_reopen_does_not_request_push(prestart_rotation, via_daily):
    r = prestart_rotation
    for opened in (False, True):
        parity_edit(r, via_daily, dict(action='post', line='A', i=0, open=opened),
                    dict(action='draft_post', post='A#0', change='open' if opened else 'close'))
    post = board(r)['lines'][0]['posts'][0]
    assert post['open'] and not post.get('openRequest')
    parity_advance(r, 435)
    assert board(r)['lines'][0]['posts'][0]['open']


@pytest.mark.parametrize('standby', [True, False])
def test_reserved_transfer_followed_by_removal(prestart_rotation, standby):
    r = prestart_rotation

    def send(**body):
        parity_edit(r, False, body, {})

    if standby:
        send(action='line', line='B', active=False)
    post = board(r)['lines'][0]['posts'][0]
    send(action='rename_post', post_key=post['key'], expected_name=post['name'], name='单独岗')
    send(action='post_transfer', line='A', post_key=post['key'], target_line='B', target_i=0)
    if standby:
        send(action='post', line='B', i=0, open=False)
        send(action='line', line='B', active=True)
        assert not board(r)['lines'][1]['posts'][0]['open']
    else:
        parity_edit(r, True, {}, dict(action='draft_set', kind='crew', key='B#0', pid=''))
        parity_advance(r, 435)
        worker = person(r, post['occ'])
        assert worker['state'] == 'rest'
        assert not any(worker.get(k) for k in ('line', 'lastLine', 'visited'))


@pytest.mark.parametrize('via_daily', [True, False])
def test_other_pool_expires_at_start(prestart_rotation, via_daily):
    r = prestart_rotation
    pid = board(r)['lines'][0]['posts'][0]['occ']
    parity_edit(r, via_daily, dict(action='pool', pid=pid, pool='other'),
                dict(action='draft_person', operation='pool', pid=pid, pool='other'))
    assert person(r, pid)['plannedOther']
    parity_advance(r, 435)
    worker = person(r, pid)
    assert worker['state'] == 'rest' and not worker.get('plannedOther')


@pytest.mark.parametrize('via_daily', [True, False])
def test_excluded_cannot_keep_or_add_start_pool(prestart_rotation, via_daily):
    r = prestart_rotation
    pid = board(r)['lines'][0]['posts'][0]['occ']
    parity_edit(r, True, {}, dict(action='draft_person', operation='sick', pid=pid))
    parity_edit(r, True, {}, dict(action='draft_role', pid=pid, role='excluded'))
    assert not person(r, pid).get('initialPool')
    for operation in ('sick', 'away'):
        with pytest.raises(S.ActionError, match='不轮岗'):
            parity_edit(r, via_daily, dict(action=operation, pid=pid),
                        dict(action='draft_person', operation=operation, pid=pid))
