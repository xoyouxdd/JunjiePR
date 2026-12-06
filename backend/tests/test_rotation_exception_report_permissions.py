"""Formal HTTP boundary: private reports are management-only on every refresh."""
from datetime import date
import pytest
from fastapi.testclient import TestClient

from test_rotation_formal import seed, formal_daytime_runtime, seed_today, app, SessionLocal, S, login, ok

SECRET = 'private-exception-reason-for-managers'


def private_day():
    aid = seed_today()
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        with S.transaction(db):
            row = S.day_row(db, aid, date.today().isoformat())
            state = S.day_state(row)
            state['exceptionReports'] = [{'pid': '9710000', 'name': 'employee', 'at': 700,
                                         'line': 'A1', 'status': 'reported', 'reason': SECRET}]
            S.save_day(db, row, state)
    return aid


@pytest.mark.parametrize('index', range(6))
def test_private_report_role_boundary_on_initial_and_repeated_board_reads(index):
    private_day()
    with TestClient(app) as manager, TestClient(app) as viewer:
        login(manager, '9710040')
        assert SECRET in manager.get('/api/rotation-board/board').text  # Warm shared cache as GSM.
        login(viewer, f'97100{index}0')
        for _ in range(2):  # SSE only signals version; polling uses this same endpoint.
            response = viewer.get('/api/rotation-board/board')
            data = ok(response)
            if index >= 2:
                assert data['day']['exceptionReports'][0]['reason'] == SECRET
            else:
                assert 'exceptionReports' not in data['day']
                assert SECRET not in response.text
        assert SECRET in manager.get('/api/rotation-board/board').text  # Redaction never poisons cached management data.
        assert SECRET not in viewer.get('/api/rotation-board/me').text


def test_screen_device_cannot_read_private_reports_but_managers_still_can():
    private_day()
    with TestClient(app) as screen, TestClient(app) as manager:
        ok(screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
        for _ in range(2):
            response = screen.get('/api/rotation-screen/state')
            assert 'exceptionReports' not in ok(response)['day']
            assert SECRET not in response.text
        login(manager, '9710020')
        assert SECRET in manager.get('/api/rotation-board/board').text


def seed_incident(*, eligible=True):
    aid = seed_today()
    with SessionLocal() as db:
        db.info['rotation_formal'] = True
        with S.transaction(db):
            clock = S.clock_now(S.load_config(db, aid))
            day, minute = clock
            row = S.day_row(db, aid, day)
            state = S.day_state(row)
            p = state['persons']['9710000']
            p.update(state='exception', readyAt=None, assign=None,
                     exception={'at': minute - 1, 'allowedAt': minute - 2, 'assignment': {'line': 'A1'}})
            if not eligible:
                p['absences'] = [{'start': minute - 5, 'end': minute + 10, 'label': '培训'}]
            S.save_day(db, row, state)


@pytest.mark.parametrize('eligible', [True, False])
def test_screen_submits_current_reason_and_shared_board_only_grants_own_action(eligible):
    seed_incident(eligible=eligible)
    with TestClient(app) as screen, TestClient(app) as member, TestClient(app) as manager:
        ok(screen.post('/api/login', json={'employee_no': '6666666', 'password': '1243'}))
        login(member, '9710000')
        login(manager, '9710020')
        day = ok(member.get('/api/rotation-board/board'))['day']
        own = next(p for p in day['persons'] if p['pid'] == '9710000')
        assert set(own['confirmationTokens']) == {'resolve_exception'}
        assert all('confirmationTokens' not in p for p in day['persons'] if p != own)
        endpoint = '/api/rotation-screen/act'
        payload = dict(action='resolve_exception', pid=own['pid'], reason=SECRET,
                       confirmation_token=own['confirmationTokens']['resolve_exception'], expected_recovery=eligible)
        assert screen.post(endpoint, json={**payload, 'expected_recovery': not eligible}).status_code == 409
        assert screen.post(endpoint, json={**payload, 'reason': '  '}).status_code == 400
        result = ok(screen.post(endpoint, json=payload))
        assert result['recovered'] is eligible and result['result']['source'] == 'screen'
        assert ok(screen.post(endpoint, json=payload))['duplicate']
        current = ok(manager.get('/api/rotation-board/board'))['day']
        report = next(r for r in current['exceptionReports'] if r['pid'] == own['pid'])
        assert report['reason'] == SECRET
        assert report['status'] == ('manager_resolved' if eligible else 'reported')
        assert (ok(member.get('/api/rotation-board/me'))['person']['state'] != 'exception') is eligible
        assert SECRET not in screen.get('/api/rotation-screen/state').text
        assert SECRET not in member.get('/api/rotation-board/board').text
