"""Authenticated formal V2 routes, screen restrictions and personal receipts."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime, timedelta
import json

from fastapi.testclient import TestClient
import pytest

from test_rotation_formal import (app, seed, formal_daytime_runtime, seed_today, login, ok,
                                 SessionLocal, Employee, RotationConfig, RotationEvent)
from app.rotation import service as S
from app.rotation.namespace import runtime_for, tables_for


@pytest.fixture
def today():
    return seed_today(rule_version=2)


def test_todo_count_and_personal_departure_share_availability(today, monkeypatch):
    # The wall clock is fixed, but a real ticker still replans assignments.
    # Compare all three readers on one commit, then drive a real tick below.
    tick = S.tick_attraction

    def controlled_tick(attraction_id, *, formal=False):
        if not formal or attraction_id != today:
            return tick(attraction_id, formal=formal)

    monkeypatch.setattr(S, 'tick_attraction', controlled_tick)
    work_date = date.today().isoformat()
    pid = '9710000'
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        base = S.day_state(S.day_row(db, today, work_date))
    now = base['lastTick']
    assert base['persons'][pid]['assign']

    cases = [
        ('rest', {}, {}, 1),
        ('meal', {}, {}, 1),
        ('ready', {}, {}, 1),
        ('rest', {'readyAt': now + 0.5}, {}, 0),
        ('rest', {}, {'notBefore': now + 0.5}, 0),
        ('ready', {'timeoutAt': now}, {}, 0),
        ('ready', {}, {'target': '已离开线路的员工'}, 0),
    ]
    with TestClient(app) as member:
        login(member, pid)
        for state_name, person_fields, assignment_fields, expected in cases:
            state = deepcopy(base)
            person = state['persons'][pid]
            person.update(state=state_name, timeoutAt=now + 0.5, timeoutWindowMinutes=1)
            person.update(person_fields)
            person['assign'].update(assignment_fields)
            with SessionLocal() as db, S.transaction(db):
                db.info['rotation_formal'] = True
                S.save_day(db, S.day_row(db, today, work_date), state)
            personal = ok(member.get('/api/rotation-board/me'))
            assert personal['person']['state'] == state_name
            assert personal['person']['canDepart'] is bool(expected)
            assert personal['rotation_todo_count'] == expected
            assert ok(member.get('/api/rotation-board/todo-count'))['rotation_todo_count'] == expected
            items = ok(member.get('/api/action-center'))['items']
            assert sum(item['count'] for item in items if item['type'] == 'rotation_step') == expected
            if 'notBefore' in assignment_fields:
                tick(today, formal=True)
                updated = ok(member.get('/api/rotation-board/me'))
                assert updated['rotation_todo_count'] == int(updated['person']['canDepart'])
                assert ok(member.get('/api/rotation-board/todo-count'))['rotation_todo_count'] == updated['rotation_todo_count']
                actions = ok(member.get('/api/action-center'))['items']
                assert sum(item['count'] for item in actions if item['type'] == 'rotation_step') == updated['rotation_todo_count']


def test_name_marks_are_display_only_and_shared_for_the_workday(today):
    board = '/api/rotation-board'
    work_date = date.today().isoformat()
    pid = '9710020'

    def stored_day():
        with SessionLocal() as db:
            db.info['rotation_formal'] = True
            row = S.day_row(db, today, work_date)
            tables = tables_for(db)
            counts = tuple(db.query(table).filter_by(attraction_id=today, work_date=work_date).count()
                           for table in (tables.RotationSnapshot, tables.RotationEvent, tables.RotationNotice))
            return json.loads(row.state_json), counts

    with TestClient(app) as tr, TestClient(app) as cm, TestClient(app) as screen:
        login(tr, '9710010')
        login(cm, '9710000')
        ok(screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
        before = ok(tr.get(board + '/board'))
        personal = ok(cm.get(board + '/me'))
        runtime = runtime_for(formal=True)
        personal_versions = dict(runtime.personal_versions)
        original = stored_day()
        meal = {'action': 'set_name_mark', 'pid': pid, 'date': work_date, 'mark': 'meal', 'visible': False}
        assert cm.post(board + '/act', json=meal).status_code == 403
        assert screen.post('/api/rotation-screen/act', json=meal).status_code == 403
        assert tr.post(board + '/act', json={**meal, 'date': '2000-01-01'}).status_code == 409
        assert tr.post(board + '/act', json={**meal, 'mark': 'sick'}).status_code == 400
        assert tr.post(board + '/act', json={**meal, 'mark': 'away', 'visible': True}).status_code == 400
        assert tr.post(board + '/act', json={**meal, 'visible': 'false'}).status_code == 400
        assert tr.post(board + '/act', json={**meal, 'pid': '9999000'}).status_code == 400
        with ThreadPoolExecutor(2) as workers:
            first = workers.submit(tr.post, board + '/act', json=meal)
            second = workers.submit(tr.post, board + '/act', json=meal)
            ok(first.result())
            ok(second.result())
        current = ok(cm.get(board + '/board'))
        assert current['version'] > before['version']
        assert current['day']['forecastSnapshot'] == before['day']['forecastSnapshot']
        expected = {pid: {'meal': False}}
        assert current['day']['personNameMarks'] == expected
        assert ok(screen.get('/api/rotation-screen/state'))['day']['personNameMarks'] == expected
        saved, counts = stored_day()
        assert saved.pop('personNameMarks') == expected
        assert (saved, counts) == original
        current_personal = ok(cm.get(board + '/me'))
        assert runtime.personal_versions == personal_versions
        assert current_personal['person'] == personal['person']
        assert current_personal['notices'] == personal['notices']
        ok(tr.post(board + '/act', json=meal))
        assert ok(tr.get(board + '/board'))['version'] == current['version']
        ok(tr.post(board + '/act', json={**meal, 'visible': True}))
        assert ok(screen.get('/api/rotation-screen/state'))['day']['personNameMarks'] == {
            pid: {'meal': True},
        }
        ok(tr.post(board + '/act', json={'action': 'pool', 'pid': pid, 'pool': 'meal'}))
        assert tr.post(board + '/act', json={**meal, 'visible': True}).status_code == 400
        view = next(p for p in ok(screen.get('/api/rotation-screen/state'))['day']['persons']
                    if p['pid'] == pid)
        assert view['ate'] and not view['canMarkUnclaimedMeal']


def test_manual_away_notice_uses_marker_after_relief_and_closes_on_return(today):
    board = '/api/rotation-board'
    with TestClient(app) as tr, TestClient(app) as leaving, TestClient(app) as relief, TestClient(app) as screen:
        login(tr, '9710010')
        login(leaving, '9710020')
        login(relief, '9710000')
        ok(screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
        mark = {'action': 'away', 'pid': '9710020', 'reason': '  临时支援 <A区>  '}
        def messages():
            return ok(screen.get('/api/rotation-screen/state'))['screenTicker']['items']

        assert messages() == []
        person = ok(leaving.get(board + '/me'))['person']
        context = {'date': date.today().isoformat(), 'state': person['state'],
                   'readyAt': person.get('readyAt'), 'sequence': person.get('confirmationSequence', 0),
                   'line': person['line'], 'postIndex': person['postIndex'], 'requestedExit': None}
        assert tr.post(board + '/act', json={**mark, 'person_context': {
            **context, 'date': '2000-01-01'}}).status_code == 409
        assert tr.post(board + '/act', json={**mark, 'reason': '长' * 501}).status_code == 400
        assert relief.post(board + '/act', json=mark).status_code == 403
        assert messages() == []
        ok(tr.post(board + '/act', json={**mark, 'person_context': context}))
        [waiting] = messages()
        assert (waiting['label'], waiting['text'], waiting['author']) == ('待接替出圈', '临时支援 <A区>', '正式模拟TR0')
        assert 'screenTicker' not in ok(relief.get(board + '/board'))
        assert tr.post(board + '/act', json={**mark, 'person_context': context}).status_code == 409
        pending = ok(leaving.get(board + '/me'))
        assert pending['person']['state'] == 'onpost'
        assert 'awayNotice' not in pending['person']
        assert 'requestedAway' not in pending['person']
        assert 'pendingAwayRequest' not in pending['person']

        def board_person():
            return next(p for p in ok(tr.get(board + '/board'))['day']['persons'] if p['pid'] == mark['pid'])

        cancel = {'action': 'cancel_pending_away', 'pid': mark['pid'],
                  'person_context': {**context, 'requestedExit': 'out'},
                  'expected_request': board_person()['pendingAwayRequest']}
        assert relief.post(board + '/act', json=cancel).status_code == 403
        assert leaving.post(board + '/me/act', json=cancel).status_code == 403
        assert screen.post('/api/rotation-screen/act', json=cancel).status_code == 403
        assert tr.post(board + '/act', json={**cancel, 'person_context': None}).status_code == 409
        assert ok(relief.get(board + '/me'))['person']['assign']['target'] == mark['pid']
        ok(tr.post(board + '/act', json=cancel))
        still_onpost = ok(leaving.get(board + '/me'))['person']
        assert messages() == []
        for key in ('state', 'line', 'postIndex', 'lineStart', 'continuousStart', 'confirmationSequence'):
            assert still_onpost.get(key) == person.get(key)
        assert still_onpost.get('requestedExit') is None
        assert 'pendingAwayRequest' not in board_person()
        updated = ok(relief.get(board + '/me'))['person']['assign']
        assert not updated or updated.get('target') != mark['pid']
        with SessionLocal() as db:
            db.info['rotation_formal'] = True
            row = S.day_row(db, today, date.today().isoformat())
            assert 'requestedAway' not in S.day_state(row)['persons'][mark['pid']]
            events = tables_for(db).RotationEvent
            assert db.query(events).filter_by(event_type='cancel_pending_away', employee_no=mark['pid']).count() == 1
        assert tr.post(board + '/act', json=cancel).status_code == 409
        ok(tr.post(board + '/act', json={**mark, 'person_context': context}))
        assert board_person()['pendingAwayRequest'] != cancel['expected_request']
        assert tr.post(board + '/act', json=cancel).status_code == 409
        [waiting] = messages()

        replacement = ok(relief.get(board + '/me'))['person']
        ok(relief.post(board + '/me/act', json={
            'action': 'depart', 'confirmation_token': replacement['confirmationTokens']['depart'],
            'expected_line': replacement['assign']['line'],
        }))
        out = ok(leaving.get(board + '/me'))
        assert tr.post(board + '/act', json=cancel).status_code == 409
        message = '正式模拟TR0将你推出圈：临时支援 <A区>'
        assert out['person']['state'] == 'away'
        assert out['person']['awayNotice'] == message
        assert messages() == [{**waiting, 'label': '已出圈'}]
        notice = next(n for n in out['notices'] if n['kind'] == 'reenter' and n['status'] == 'open')
        assert notice['body'] == message
        shared = next(p for p in ok(relief.get(board + '/board'))['day']['persons'] if p['pid'] == '9710020')
        assert shared['away'] == {'reason': '出圈', 'until': None}
        assert 'awayNotice' not in shared

        ok(leaving.post(board + '/me/act', json={
            'action': 'reenter', 'confirmation_token': out['person']['confirmationTokens']['reenter'],
            'meal_choice': 'meal' if out['person']['mealOptions']['forced'] else 'rest',
        }))
        returned = ok(leaving.get(board + '/me'))
        assert 'awayNotice' not in returned['person']
        assert messages() == []
        assert next(n for n in returned['notices'] if n['id'] == notice['id'])['status'] == 'done'

        ok(tr.post(board + '/act', json={'action': 'away', 'pid': '9710020'}))
        assert ok(leaving.get(board + '/me'))['person']['awayNotice'] == '正式模拟TR0将你推出圈'
        assert messages() == []
        ok(tr.post(board + '/act', json={
            'action': 'pool', 'pid': '9710020', 'pool': 'away', 'reason': '现场培训',
        }))
        assert ok(leaving.get(board + '/me'))['person']['awayNotice'] == '正式模拟TR0将你推出圈：现场培训'
        [moved] = messages()
        assert (moved['label'], moved['text']) == ('已出圈', '现场培训')


@pytest.mark.parametrize('legacy', [False, True])
def test_cancel_pending_sick_replans_without_moving_worker(today, legacy):
    board = '/api/rotation-board'
    pid = '9710020'
    day = date.today().isoformat()
    with TestClient(app) as tr, TestClient(app) as worker, TestClient(app) as relief, TestClient(app) as screen:
        login(tr, '9710010')
        login(worker, pid)
        login(relief, '9710000')
        ok(screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
        before = ok(worker.get(board + '/me'))['person']
        mark = {'action': 'sick', 'pid': pid}
        ok(tr.post(board + '/act', json=mark))
        if legacy:
            with SessionLocal() as db, S.transaction(db):
                db.info['rotation_formal'] = True
                row = S.day_row(db, today, day)
                state = S.day_state(row)
                state['persons'][pid].pop('requestedSickId')
                S.save_day(db, row, state)

        def pending_request():
            people = ok(tr.get(board + '/board'))['day']['persons']
            return next(p for p in people if p['pid'] == pid)['pendingSickRequest']

        context = {'date': day, 'state': 'onpost', 'readyAt': before.get('readyAt'),
                   'sequence': before.get('confirmationSequence', 0), 'line': before['line'],
                   'postIndex': before['postIndex'], 'requestedExit': 'sick'}
        cancel = {'action': 'cancel_pending_sick', 'pid': pid, 'person_context': context,
                  'expected_request': pending_request()}
        assert (cancel['expected_request'] == 'legacy') is legacy
        assert 'pendingSickRequest' not in ok(worker.get(board + '/me'))['person']
        assert relief.post(board + '/act', json=cancel).status_code == 403
        assert worker.post(board + '/me/act', json=cancel).status_code == 403
        assert screen.post('/api/rotation-screen/act', json=cancel).status_code == 403
        assert tr.post(board + '/act', json={**cancel, 'person_context': {**context, 'postIndex': -1}}).status_code == 409
        assert ok(relief.get(board + '/me'))['person']['assign']['target'] == pid
        ok(tr.post(board + '/act', json=cancel))

        unchanged = ok(worker.get(board + '/me'))['person']
        for key in ('state', 'line', 'postIndex', 'lineStart', 'continuousStart', 'confirmationSequence'):
            assert unchanged.get(key) == before.get(key)
        assert unchanged.get('requestedExit') is None
        updated = ok(relief.get(board + '/me'))['person'].get('assign') or {}
        assert updated.get('kind') != 'sick'

        ok(tr.post(board + '/act', json=mark))
        replacement = pending_request()
        assert replacement != cancel['expected_request']
        assert tr.post(board + '/act', json=cancel).status_code == 409
        assert pending_request() == replacement
        next_person = ok(relief.get(board + '/me'))['person']
        ok(relief.post(board + '/me/act', json={'action': 'depart',
            'confirmation_token': next_person['confirmationTokens']['depart'],
            'expected_line': next_person['assign']['line']}))
        assert ok(worker.get(board + '/me'))['person']['state'] == 'sick'
        assert tr.post(board + '/act', json={**cancel, 'expected_request': replacement}).status_code == 409
        with SessionLocal() as db:
            db.info['rotation_formal'] = True
            assert 'requestedSickId' not in S.day_state(S.day_row(db, today, day))['persons'][pid]
            events = tables_for(db).RotationEvent
            assert db.query(events).filter_by(event_type='cancel_pending_sick', employee_no=pid).count() == 1


def test_manager_can_set_four_late_shifts_for_current_workday(today):
    day = date.today().isoformat()
    config_path = '/api/rotation-board/config'
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        with S.transaction(db):
            row = S.day_row(db, today, day)
            state = S.day_state(row)
            state['lastTick'] = 720
            worker = next(p for p in state['persons'].values() if p['state'] == 'onpost')
            worker.update(start=480, end=735)
            template = state['persons']['9710000']
            for start, count in [(510, 2), (540, 2), (570, 1)]:
                for i in range(count):
                    pid = f'{start}{i:04}'
                    state['persons'][pid] = dict(template, pid=pid, state='other', start=start,
                                                 end=1200, assign=None)
            S.save_day(db, row, state)

    with TestClient(app) as manager, TestClient(app) as cm:
        login(manager, '9710020')
        login(cm, '9710000')
        initial = ok(manager.get(config_path))
        section = initial['late_shifts']
        records_url = '/api/rotation-board/records/events'
        params = {'date': day, 'scope': 'account', 'limit': 100}
        before = ok(manager.get(records_url, params=params))['items']
        previous_id = max((event['id'] for event in before), default=0)
        assert section['date'] == day and section['selected'] is None
        assert section['defaults'] == [start * 60 for start in (0, 510, 540)]
        assert [570 * 60, 1] in section['options']
        select = [start * 60 for start in (480, 510, 540, 570)]
        request = {'work_date': day, 'late_shifts': select}
        assert cm.put(config_path, json=request).status_code == 403
        assert manager.put(config_path, json={**request, 'work_date': '2000-01-01'}).status_code == 400
        for invalid in (select + [600 * 60], [select[0], select[0]], [1], [False]):
            assert manager.put(config_path, json={**request, 'late_shifts': invalid}).status_code == 400
        ok(manager.put(config_path, json=request))
        ok(manager.put(config_path, json={'settings': {'breakMin': 16, 'ignored': 'omit this value'},
                                         'lines': initial['lines']}))
        assert ok(manager.get(config_path))['late_shifts']['selected'] == select
        board = ok(manager.get('/api/rotation-board/board'))['day']
        assert next(p for p in board['persons'] if p['pid'] == worker['pid'])['preparing'] is None
        ok(manager.put(config_path, json={**request, 'late_shifts': None}))
        assert ok(manager.get(config_path))['late_shifts'] == section
        board = ok(manager.get('/api/rotation-board/board'))['day']
        assert next(p for p in board['persons'] if p['pid'] == worker['pid'])['preparing'] == '推下班'
        records = ok(manager.get(records_url, params=params))['items']
        saves = [event for event in records if event['id'] > previous_id and event['type'] == 'config_save']
        assert [event['detail'] for event in saves] == [
            {'rotation_actor_no': '9710020', 'late_shifts': None},
            {'rotation_actor_no': '9710020', 'setting_keys': ['breakMin'],
             'line_count': 1, 'post_count': 2},
            {'rotation_actor_no': '9710020', 'late_shifts': select},
        ]


@pytest.mark.parametrize('request_kind,expected', [(None, 'pending'), ('away', 'away'), ('sick', 'sick')])
def test_post_withdrawal_permissions_personal_notice_and_employee_record(today, request_kind, expected):
    url = '/api/rotation-board'
    pid = '9710020'
    with TestClient(app) as tr, TestClient(app) as cm, TestClient(app) as worker, TestClient(app) as screen:
        login(tr, '9710010')
        login(cm, '9710000')
        login(worker, pid)
        ok(screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
        if request_kind:
            ok(tr.post(url + '/act', json={'action': request_kind, 'pid': pid, 'reason': '临时支援'}))
        day = ok(tr.get(url + '/board'))['day']
        body = dict(action='post', line='A1', i=0, open=False, close_mode='rest',
                    expected_snapshot=day['forecastSnapshot'])
        assert cm.post(url + '/act', json=body).status_code == 403
        assert screen.post('/api/rotation-screen/act', json=body).status_code == 403
        assert ok(worker.get(url + '/me'))['person']['state'] == 'onpost'
        ok(tr.post(url + '/act', json=body))
        assert tr.post(url + '/act', json=body).status_code == 409
        personal = ok(worker.get(url + '/me'))['person']
        assert personal['state'] == expected and personal['readyAt'] is None
        assert personal['canArrive'] == (expected == 'pending')
        if expected == 'away':
            assert '临时支援' in personal['awayNotice']
        params = {'date': day['date'], 'employee_no': pid}
        assert tr.get(url + '/records/events', params=params).status_code == 403
        # The fixture's outgoing worker is a supervisor. TR can withdraw but cannot read records.
        items = ok(worker.get(url + '/records/events', params=params))['items']
        closed, = [item for item in items if item['type'] == 'post_close']
        assert closed['employee_no'] == pid and closed['name'] == personal['name']
        assert closed['detail']['workerOutcome'] == expected and '临时支援' not in str(closed['detail'])


def test_post_editing_allows_tr_but_rejects_member_and_screen(today):
    with TestClient(app) as tr, TestClient(app) as cm, TestClient(app) as screen:
        login(tr, '9710010'); login(cm, '9710000')
        ok(screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
        day = ok(tr.get('/api/rotation-board/board'))['day']; post = day['lines'][0]['posts'][0]
        body = {'action': 'rename_post', 'post_key': post['key'], 'expected_name': post['name'], 'name': '恢复改名'}
        assert cm.post('/api/rotation-board/act', json=body).status_code == 403
        assert screen.post('/api/rotation-screen/act', json=body).status_code == 403
        ok(tr.post('/api/rotation-board/act', json=body))
        day = ok(tr.get('/api/rotation-board/board'))['day']
        body = {'action': 'post_order', 'line': 'A1', 'i': 0, 'target_i': 1, 'swapMode': 'posts',
                'expected_snapshot': day['forecastSnapshot']}
        assert cm.post('/api/rotation-board/act', json=body).status_code == 403
        assert screen.post('/api/rotation-screen/act', json=body).status_code == 403
        ok(tr.post('/api/rotation-board/act', json=body))


def test_post_edit_rejects_stale_board_snapshot(today):
    with TestClient(app) as operator:
        login(operator, '9710010')
        board_url = '/api/rotation-board/board'
        action_url = '/api/rotation-board/act'
        before = ok(operator.get(board_url))['day']
        line = before['lines'][0]
        body = {'action': 'post_order', 'line': line['id'], 'i': 0, 'target_i': 1, 'swapMode': 'posts'}
        post = line['posts'][0]
        ok(operator.post(action_url, json={'action': 'rename_post', 'post_key': post['key'],
                                          'expected_name': post['name'], 'name': '现场改名'}))
        current = ok(operator.get(board_url))['day']
        assert operator.post(action_url, json={**body, 'expected_snapshot': before['forecastSnapshot']}).status_code == 409
        assert ok(operator.get(board_url))['day']['lines'] == current['lines']
        ok(operator.post(action_url, json={**body, 'expected_snapshot': current['forecastSnapshot']}))
        after = ok(operator.get(board_url))['day']['lines'][0]['posts']
        assert [post['name'] for post in after[:2]] == [line['posts'][1]['name'], '现场改名']


def test_cm_confirms_own_forecast_and_receipt_is_exactly_once(today):
    with TestClient(app) as cm, TestClient(app) as tr:
        login(cm, '9710000'); login(tr, '9710010')
        own = ok(cm.get('/api/rotation-board/me'))['person']
        assert own['task']['status'] == 'forecast' and own['canDepart']
        body = {'action': 'depart', 'confirmation_token': own['confirmationTokens']['depart'],
                'expected_line': own['assign']['line']}
        result = ok(cm.post('/api/rotation-board/me/act', json=body))
        assert result['executed'] and result['result']['line'] == 'A1'
        assert ok(cm.post('/api/rotation-board/me/act', json=body))['duplicate']
        assert ok(cm.get('/api/rotation-board/me'))['person']['state'] == 'onpost'
        assert cm.post('/api/rotation-board/act', json={'action': 'pool', 'pid': '9710010', 'pool': 'rest'}).status_code == 403
        board = ok(tr.get('/api/rotation-board/board'))['day']
        assert board['ruleVersion'] == 2 and board['lines'][0]['posts'][0]['occ'] == '9710000'


def test_personal_todo_reads_previous_commit_while_writer_holds_rotation_lock(today):
    day = date.today().isoformat()
    with TestClient(app) as cm, ThreadPoolExecutor(max_workers=1) as pool:
        login(cm, '9710000')
        before = ok(cm.get('/api/rotation-board/me'))['person']
        with SessionLocal() as db:
            db.info['rotation_formal'] = True
            with S.transaction(db):
                row = S.day_row(db, today, day)
                state = S.day_state(row)
                p = state['persons']['9710000']
                p.update(state='pending', assign=None, readyAt=None)
                S.save_day(db, row, state)
                db.flush()
                during = ok(pool.submit(cm.get, '/api/rotation-board/me').result(timeout=5))['person']
                assert during['state'] == before['state']
                assert during['task'] == before['task']
                assert not during['canArrive']
        after = ok(cm.get('/api/rotation-board/me'))['person']
        assert after['state'] == 'pending' and after['canArrive'] and after['task'] is None


def test_screen_cannot_drag_to_posts_or_modify_shift_or_sort_time(today):
    with TestClient(app) as screen:
        ok(screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
        day = ok(screen.get('/api/rotation-screen/state'))['day']
        assert day['ruleVersion'] == 2
        result = screen.post('/api/rotation-screen/act', json={'action': 'place', 'pid': '9710000',
                             'line': 'A1', 'i': 0, 'place_mode': 'swap', 'expected_snapshot': day['forecastSnapshot']})
        assert result.status_code==403
        after = ok(screen.get('/api/rotation-screen/state'))['day']
        assert after['lines']==day['lines']
        assert screen.post('/api/rotation-screen/act',json={'action':'pool','pid':'9710000','pool':'rest'}).status_code==403
        assert screen.post('/api/rotation-screen/act', json={'action': 'sort_time', 'line': 'A1', 'time': '00:00:00'}).status_code == 403
        assert screen.post('/api/rotation-screen/act', json={'action': 'shift', 'pid': '9710000', 'start': '08:00', 'end': '20:00'}).status_code == 403


@pytest.mark.parametrize(('changes', 'error'), [
    ({'start': 500}, '储备不足'),
    ({'start': 700}, '不满足吃饭条件'),
    ({'start': 500, 'end': 780}, '用餐工时要求'),
    ({'start': 375, 'end': 780}, '不满足吃饭条件'),
    ({'ate': True}, '今天已吃饭'),
    ({'readyAt': 720}, '本次休息已结束'),
    ({}, None),
])
def test_screen_rest_to_meal_validates_conditions_and_keeps_time_credit(today, changes, error):
    pid = '9710000'
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        with S.transaction(db):
            cfg = S.load_config(db, today)
            cfg.settings_json = '{"mealReserveMinPeople": 100}'
            row = S.day_row(db, today, date.today().isoformat())
            state = S.day_state(row)
            for line in state['lines']:
                for post in line['posts']:
                    if post.get('occ') == pid:
                        post.update(occ=None, since=None)
            p = state['persons'][pid]
            p.update(state='rest', breakKind='rest', breakStart=710, arriveAnchor=710, readyAt=725,
                     start=400, end=1150, ate=False, line=None, lineStart=None, continuousStart=None,
                     assign=None, timeoutAt=726)
            p.update(changes)
            S.save_day(db, row, state)

    with TestClient(app) as cm, TestClient(app) as screen:
        login(cm, pid)
        ok(screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
        day = ok(screen.get('/api/rotation-screen/state'))['day']
        p = next(p for p in day['persons'] if p['pid'] == pid)
        payload = {'action': 'rest_to_meal', 'pid': pid, 'confirmation_token': p['confirmationTokens']['rest_to_meal']}
        assert 'rest_to_meal' not in ok(cm.get('/api/rotation-board/me'))['person']['confirmationTokens']
        assert cm.post('/api/rotation-board/me/act', json=payload).status_code == 403
        assert cm.post('/api/rotation-screen/act', json=payload).status_code in (401, 403)
        assert screen.post('/api/rotation-screen/act', json={**payload, 'confirmation_token': '0' * 64}).status_code == 409
        request = {**payload, 'pool': 'away', 'repeat_meal': True}
        if error:
            moved = screen.post('/api/rotation-screen/act', json=request)
        else:
            with TestClient(app) as other_screen, ThreadPoolExecutor(2) as pool:
                ok(other_screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
                results = [ok(job.result()) for job in (
                    pool.submit(screen.post, '/api/rotation-screen/act', json=request),
                    pool.submit(other_screen.post, '/api/rotation-screen/act', json=request),
                )]
            assert sum(result.get('duplicate', False) for result in results) == 1
            assert results[0]['result'] == results[1]['result']
        after = ok(cm.get('/api/rotation-board/me'))['person']
        if error:
            assert moved.status_code == 400 and error in moved.json()['detail']
            assert (after['state'], after['readyAt'], after['ate']) == ('rest', p['readyAt'], p['ate'])
        else:
            receipt = results[0]['result']
            assert receipt['source'] == 'screen'
            assert (after['state'], after['breakStart'], after['readyAt'], after['ate']) == ('meal', 710, 755, True)
            assert ok(screen.post('/api/rotation-screen/act', json=payload))['duplicate']
            with SessionLocal() as db:
                db.info['rotation_formal'] = True
                event = tables_for(db).RotationEvent
                moves = db.query(event).filter_by(attraction_id=today, work_date=date.today().isoformat(),
                                                  employee_no=pid, event_type='pool_move', actor_type='screen').all()
                assert len(moves) == 1


def test_screen_concurrent_meal_moves_recheck_the_same_reserve(today):
    first, second = '9710000', '8991234'
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        with S.transaction(db):
            cfg = S.load_config(db, today)
            cfg.settings_json = '{"mealReserveMinPeople": 1, "mealReserveLeft": 20}'
            row = S.day_row(db, today, date.today().isoformat())
            state = S.day_state(row)
            for p in state['persons'].values():
                p['manualPaused'] = True
            for line in state['lines']:
                for post in line['posts']:
                    if post.get('occ') == first:
                        post.update(occ=None, since=None)
            p = state['persons'][first]
            p.update(state='rest', breakKind='rest', breakStart=710, arriveAnchor=710, readyAt=725,
                     start=500, end=1150, ate=False, line=None, lineStart=None, continuousStart=None,
                     assign=None, timeoutAt=726, manualPaused=False)
            state['persons'][second] = dict(p, pid=second, name='第二位休息人员')
            S.save_day(db, row, state)

    with TestClient(app) as screen, TestClient(app) as other_screen, ThreadPoolExecutor(2) as pool:
        for device in (screen, other_screen):
            ok(device.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
        everyone = {p['pid']: p for p in ok(screen.get('/api/rotation-screen/state'))['day']['persons']}
        jobs = []
        for device, pid in ((screen, first), (other_screen, second)):
            payload = {'action': 'rest_to_meal', 'pid': pid,
                       'confirmation_token': everyone[pid]['confirmationTokens']['rest_to_meal']}
            jobs.append(pool.submit(device.post, '/api/rotation-screen/act', json=payload))
        responses = sorted((job.result() for job in jobs), key=lambda r: r.status_code)
        assert [r.status_code for r in responses] == [200, 400]
        assert '储备不足' in responses[1].json()['detail']
        people = {p['pid']: p for p in ok(screen.get('/api/rotation-screen/state'))['day']['persons']}
        assert sorted((people[pid]['state'], people[pid]['readyAt']) for pid in (first, second)) == [
            ('meal', 755), ('rest', 725),
        ]


def test_tr_queries_across_circles_max_three_and_adds_temporary_record_only(today):
    with TestClient(app) as tr:
        login(tr, '9710010')
        matches = ok(tr.get('/api/rotation-board/people-search', params={'q': '97100'}))['people']
        assert 0 < len(matches) <= 3
        exact = ok(tr.get('/api/rotation-board/people-search', params={'q': '9710001'}))['people']
        assert exact[0]['pid'] == '9710001' and exact[0]['attraction'] == '矮人迷宫'
        with SessionLocal() as db:
            before = db.query(Employee).count()
        ok(tr.post('/api/rotation-board/act', json={'action': 'add_person', 'temporary': True, 'name': '现场伙伴',
                                                  'start': '00:00', 'end': '23:59'}))
        day = ok(tr.get('/api/rotation-board/board'))['day']
        p = next(p for p in day['persons'] if p['name'] == '现场伙伴')
        assert p['temporary'] and p['state'] == 'pending'
        assert p['pid'].startswith('temporary:')
        with SessionLocal() as db:
            assert db.query(Employee).count() == before


def test_live_add_numbered_person_uses_existing_login_or_creates_temporary(today, monkeypatch):
    from app.rotation.temporary import TemporaryMember
    from app.v2_models import UserAccount

    path = '/api/rotation-board/act'
    preview_path = '/api/rotation-board/people-preview'
    base = {'action': 'add_person', 'temporary': True, 'start': '09:00', 'end': '23:59'}
    new = {**base, 'pid': '09730151', 'name': '现场临时有工号'}
    with TestClient(app) as manager, TestClient(app) as worker, TestClient(app) as cross:
        login(manager, '9710020')
        draft = ok(manager.post(preview_path, json=new))
        assert draft['initial_pin'] and draft['identity']['temporary']
        add = {**new, 'expected_identity': draft['digest']}
        assert manager.post(path, json={**add, 'end': '23:58'}).status_code == 409

        sync_notices = S.sync_notices

        def fail_notice_sync(db, aid, state, eng, now):
            if '9730151' in eng.P:
                assert db.query(TemporaryMember).filter_by(employee_no='9730151').first() is not None
                raise S.ActionError('模拟待办保存失败')
            return sync_notices(db, aid, state, eng, now)

        with monkeypatch.context() as patch:
            patch.setattr(S, 'sync_notices', fail_notice_sync)
            assert manager.post(path, json=add).status_code == 400
        with SessionLocal() as db:
            assert db.query(TemporaryMember).filter_by(employee_no='9730151').first() is None

        ok(manager.post(path, json=add))
        assert manager.post(path, json=add).status_code == 409
        ok(worker.post('/api/login', json={'employee_no': '9730151', 'password': '0151'}))
        assert ok(worker.get('/api/me'))['rotation_temporary']
        mine = ok(worker.get('/api/rotation-board/me'))
        assert mine['person']['pid'] == '9730151' and mine['person']['canArrive']
        assert any(n['kind'] == 'arrive' and n['status'] == 'open' for n in mine['notices'])
        ok(worker.post('/api/rotation-board/me/act', json={'action': 'arrive',
            'confirmation_token': mine['person']['confirmationTokens']['arrive']}))

        existing = {**base, 'pid': '9710001', 'name': '现场输入姓名'}
        preview = ok(manager.post(preview_path, json=existing))
        assert preview['identity']['cross_circle'] and not preview['initial_pin']
        ok(manager.post(path, json={**existing, 'expected_identity': preview['digest']}))
        login(cross, '9710001')
        assert ok(cross.get('/api/me'))['attraction_id'] != today
        mine = ok(cross.get('/api/rotation-board/me'))
        assert mine['attraction_id'] == today and mine['person']['name'] == preview['identity']['name']
        assert any(n['kind'] == 'arrive' and n['status'] == 'open' for n in mine['notices'])
        with SessionLocal() as db:
            assert db.query(UserAccount).filter_by(login_account='9730151').first() is None
            assert db.query(TemporaryMember).filter_by(employee_no='9710001').first() is None


def test_live_add_reuses_temporary_credentials_and_confirms_disabled_account(today):
    from app.rotation.temporary import TemporaryMember
    from app.v2_crypto import hash_password
    from app.v2_models import UserAccount

    original_hash = hash_password('existing-rotation-password')
    with SessionLocal() as db:
        expired = datetime.fromisoformat(date.today().isoformat())
        db.add(TemporaryMember(employee_no='9730152', name='已登记临时人员', attraction_id=today,
                               password_hash=original_hash, valid_until=expired, enabled=True))
        db.query(UserAccount).filter_by(login_account='9710031').one().enabled = False
        db.commit()

    path = '/api/rotation-board/act'
    preview_path = '/api/rotation-board/people-preview'
    base = {'action': 'add_person', 'temporary': True, 'start': '09:00', 'end': '01:00'}
    with TestClient(app) as manager, TestClient(app) as temp, TestClient(app) as disabled:
        login(manager, '9710020')
        reuse = {**base, 'pid': '9730152', 'name': '已登记临时人员'}
        check = ok(manager.post(preview_path, json=reuse))
        assert check['reuse_account'] and not check['initial_pin']
        ok(manager.post(path, json={**reuse, 'expected_identity': check['digest']}))
        ok(temp.post('/api/login', json={'employee_no': '9730152', 'password': 'existing-rotation-password'}))
        assert ok(temp.get('/api/rotation-board/me'))['person']['canArrive']

        exception = {**base, 'pid': '9710031', 'name': '停用员工'}
        check = ok(manager.post(preview_path, json=exception))
        assert '账号停用' in check['identity']['issues'] and not check['initial_pin']
        add = {**exception, 'expected_identity': check['digest']}
        assert manager.post(path, json=add).status_code == 409
        ok(manager.post(path, json={**add, 'confirm_exceptions': True}))
        login(disabled, '9710031')
        assert ok(disabled.get('/api/me'))['rotation_temporary']
        assert ok(disabled.get('/api/rotation-board/me'))['person']['canArrive']
        with SessionLocal() as db:
            assert not db.query(UserAccount).filter_by(login_account='9710031').one().enabled
            member = db.query(TemporaryMember).filter_by(employee_no='9730152').one()
            assert member.password_hash == original_hash
            assert member.valid_until == expired + timedelta(days=1, hours=1)


def test_timeout_is_personal_and_manual_pool_move_does_not_claim_execution(today):
    with TestClient(app) as manager:
        login(manager, '9710020')
        ok(manager.post('/api/rotation-board/act', json={'action': 'pool', 'pid': '9710000', 'pool': 'rest'}))
        ok(manager.post('/api/rotation-board/act', json={'action': 'break_time', 'pid': '9710000', 'remaining': 0}))
        day = ok(manager.get('/api/rotation-board/board'))['day']
        p = next(p for p in day['persons'] if p['pid'] == '9710000')
        assert p['canDepart']
        ok(manager.post('/api/rotation-board/act', json={'action': 'pool', 'pid': '9710000', 'pool': 'away'}))
        day = ok(manager.get('/api/rotation-board/board'))['day']
        p = next(p for p in day['persons'] if p['pid'] == '9710000')
        assert p['state'] == 'away' and p['assign'] is None
        ok(manager.post('/api/rotation-board/act', json={'action': 'back', 'pid': '9710000'}))
        data = ok(manager.get('/api/rotation-board/board'))
        p = next(p for p in data['day']['persons'] if p['pid'] == '9710000')
        assert p['state'] == 'rest' and p['readyAt'] - data['clock']['minute'] == pytest.approx(15, abs=.05)


def test_batch_sign_in_is_shared_by_screen_and_personal_todo(today):
    day = date.today().isoformat()
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        with S.transaction(db):
            row = S.day_row(db, today, day)
            state = S.day_state(row)
            state['lastTick'] = 719
            p = state['persons']['9710000']
            p.update(state='notyet', start=735, readyAt=None, assign=None)
            for i in range(15):
                pid = f'8990{i:03}'
                state['persons'][pid] = dict(p, pid=pid, name=pid, forecastOrder=pid)
            S.save_day(db, row, state)

    with TestClient(app) as cm, TestClient(app) as screen:
        login(cm, '9710000')
        ok(screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
        S.tick_attraction(today, formal=True)
        mine = ok(cm.get('/api/rotation-board/me'))['person']
        assert any(item['type'] == 'rotation_step' for item in ok(cm.get('/api/action-center'))['items'])
        view = ok(screen.get('/api/rotation-screen/state'))['day']
        everyone = {p['pid']: p for p in view['persons']}
        assert everyone[mine['pid']]['canBatchCheckIn'] and mine['canBatchCheckIn']
        other = everyone['8990000']
        payload = {'action': 'batch_check_in', 'pid': other['pid'],
                   'confirmation_token': other['confirmationTokens']['batch_check_in']}
        assert cm.post('/api/rotation-board/me/act', json=payload).status_code == 403
        assert ok(screen.post('/api/rotation-screen/act', json=payload))['executed']
        own = {'action': 'batch_check_in', 'pid': mine['pid'],
               'confirmation_token': mine['confirmationTokens']['batch_check_in']}
        assert ok(cm.post('/api/rotation-board/me/act', json=own))['executed']
        assert ok(screen.post('/api/rotation-screen/act', json=own))['duplicate']
        assert ok(cm.get('/api/rotation-board/me'))['person']['batchCheckedIn']


def test_concurrent_personal_and_screen_check_ins_share_one_committed_batch(today, monkeypatch):
    from threading import Barrier
    from time import perf_counter

    day = date.today().isoformat()
    ids = ['9710000'] + [f'8970{i:03}' for i in range(29)]
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        with S.transaction(db):
            row = S.day_row(db, today, day)
            state = S.day_state(row)
            for index, pid in enumerate(ids):
                state['persons'][pid] = dict(state['persons'][ids[0]], pid=pid, name=pid, forecastOrder=str(index),
                                             state='notyet', start=735, readyAt=None, assign=None)
            S.save_day(db, row, state)

    with TestClient(app) as cm, TestClient(app) as screen:
        login(cm, ids[0])
        ok(screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))

        def people():
            return {p['pid']: p for p in ok(screen.get('/api/rotation-screen/state'))['day']['persons']}

        before = people()
        gate = Barrier(len(ids), timeout=20)

        def sign(pid):
            body = dict(action='batch_check_in', pid=pid,
                        confirmation_token=before[pid]['confirmationTokens']['batch_check_in'])
            gate.wait()
            if pid == ids[0]:
                return ok(cm.post('/api/rotation-board/me/act', json=body))
            return ok(screen.post('/api/rotation-screen/act', json=body))

        with ThreadPoolExecutor(len(ids)) as pool:
            start = perf_counter()
            replies = list(pool.map(sign, ids))
            print(f'authenticated concurrent check-ins: {(perf_counter()-start)*1000:.1f}ms')
        assert all(r['executed'] for r in replies)
        worker = runtime_for(formal=True).batch_previews
        with worker.condition:
            assert worker.condition.wait_for(lambda: not worker.running, timeout=10)
        signed = people()
        mine = ok(cm.get('/api/rotation-board/me'))['person']
        assert mine['batchPreview'] == signed[ids[0]]['batchPreview']
        assert all(signed[pid]['batchCheckedIn'] and signed[pid]['batchPreview'] for pid in ids)
        assert sum(bool(signed[pid]['batchPreview']['line']) for pid in ids) == 2
        monkeypatch.setattr(S, 'clock_now', lambda cfg: (day, 734))
        S.tick_attraction(today, formal=True)
        actual = people()
        for pid in ids:
            assert not actual[pid]['batchPreview']
            for key in ('line', 'postKey', 'restUntil'):
                assert signed[pid]['batchPreview'][key] == actual[pid]['batchResult'].get(key)


def test_overnight_personal_confirmation_receipt_uses_workday_not_calendar_date(today, monkeypatch):
    from app.rotation import forecast

    previous = (date.today() - timedelta(days=1)).isoformat()
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        with S.transaction(db):
            row = S.day_row(db, today, date.today().isoformat())
            state = S.day_state(row)
            state.update(date=previous, lastTick=1450, closeAt='00:30')
            for p in state['persons'].values():
                p['end'] = 1600
            state['persons']['9710000'].update(state='rest', readyAt=1450, timeoutAt=1453, assign=None)
            row.work_date = previous
            engine, _ = S.engine_for(db, S.load_config(db, today), row, state)
            forecast.plan(engine, 1450)
            S.save_day(db, row, state)
    monkeypatch.setattr(S, 'clock_now', lambda cfg: (previous, 1450))
    with TestClient(app) as cm:
        login(cm, '9710000')
        data = ok(cm.get('/api/rotation-board/me'))
        assert data['clock']['date'] == previous
        p = data['person']
        assert p['task']['deadlineAt'] == 1451
        # The same workday still accepts a handoff once the park closes.
        with SessionLocal() as db, S.transaction(db):
            db.info['rotation_formal'] = True
            row = S.day_row(db, today, previous)
            state = S.day_state(row)
            state['closeAt'] = '00:10'
            S.advance(db, S.load_config(db, today), row, state, 1450)
        p = ok(cm.get('/api/rotation-board/me'))['person']
        assert p['canDepart'] and p['task']['deadlineAt'] is None
        result = ok(cm.post('/api/rotation-board/me/act', json={
            'action': 'depart', 'expected_line': p['assign']['line'],
            'confirmation_token': p['confirmationTokens']['depart']}))
        assert result['executed']
        receipt = cm.get('/api/rotation-board/confirmation', params={
            'date': previous, 'token': p['confirmationTokens']['depart']})
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()['confirmed']
