"""HR previews, transactions and rollback order against isolated employee data."""
import pytest

from test_employee_types import app, setup, login, circle, SessionLocal, TestClient, hash_password
from app.rotation.namespace import FORMAL_TABLES
from app.services import employee_conversions as changes
from app.v2_models import AttendanceMonthlyScore, Employee, EmployeeNumberHistory, UserAccount, UserSession


PATH = '/api/hr/employee-account-changes'


@pytest.fixture
def client():
    with TestClient(app) as client:
        login(client)
        yield client


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def inputs(client, no, name, kind='Comp40'):
    return {'employee_no': no, 'name': name, 'role_code': 'CM', 'attraction_id': circle(client), 'employee_type': kind}


def open_account(client, payload):
    review = ok(client.post(PATH + '/review', json=payload))
    opened = ok(client.post('/api/hr/employees', json={**payload, 'identity_review': review['digest']}))
    return opened['employee']['id'], opened['account_change_id']


def plan(client, source, official, name, old_no, enabled=True):
    return {**inputs(client, official, name), 'employee_id': source, 'old_employee_no': old_no,
            'account_enabled': enabled, 'reason': '隔离测试转正单据'}


def preview(client, body):
    return ok(client.post(PATH + '/review', json=body))


def submit(client, body, digest):
    return client.post(PATH, json={**body, 'expected_digest': digest})


def undo(client, operation):
    return client.post(f'{PATH}/{operation}/undo', json={'reason': '隔离测试恢复'})


def test_same_name_requires_confirmation_and_can_undo_unused_creation(client):
    name = '开户同名两名员工'
    first, _ = open_account(client, inputs(client, '9781001', name))
    form = inputs(client, '09781002', name)
    assert client.post('/api/hr/employees', json=form).status_code == 409
    reviewed = preview(client, form)
    assert [row['id'] for row in reviewed['candidates']] == [first]
    with SessionLocal() as db:
        assert not db.query(Employee).filter_by(employee_no='9781002').first()
    second, operation = open_account(client, form)
    assert first != second
    assert ok(undo(client, operation))['undone']
    assert ok(undo(client, operation))['undone']
    with SessionLocal() as db:
        assert not db.get(Employee, first).account_deleted_at
        assert db.get(Employee, second).account_deleted_at
        assert not db.query(UserAccount).filter_by(employee_id=second).one().enabled
    third, _ = open_account(client, form)
    assert third not in {first, second}


def test_conversion_preserves_id_password_and_history_then_restores_previous_state(client):
    name = '保留档案转正'
    source, _ = open_account(client, {**inputs(client, '9781011', name, 'Intern'), 'internship_ends_on': '2000-01-01'})
    body = plan(client, source, '9781012', name, '09781011')
    with SessionLocal() as db:
        account = db.query(UserAccount).filter_by(employee_id=source).one()
        password_hash, disabled_at = account.password_hash, account.disabled_at
        db.add(AttendanceMonthlyScore(employee_id=source, attendance_month='2026-01'))
        db.commit()
    review = preview(client, body)
    assert not review['blockers']
    assert submit(client, {**body, 'account_enabled': False}, review['digest']).status_code == 409
    change = ok(submit(client, body, review['digest']))
    assert submit(client, body, review['digest']).status_code == 409
    with SessionLocal() as db:
        employee = db.get(Employee, source)
        account = db.query(UserAccount).filter_by(employee_id=source).one()
        assert (employee.employee_no, employee.employee_type, employee.internship_ends_on) == ('9781012', 'Comp40', None)
        assert account.enabled and account.login_account == '9781012' and account.password_hash == password_hash
        assert db.query(AttendanceMonthlyScore).filter_by(employee_id=source).count() == 1
        account.password_hash = new_hash = hash_password('synthetic-change-after-conversion')
        account.password_changed_at = account.last_login_at = changes.datetime.now()
        db.add(UserSession(account_id=account.id, token_hash='x' * 64, expires_at=changes.datetime.now()))
        db.commit()
    ok(undo(client, change['id']))
    with SessionLocal() as db:
        employee = db.get(Employee, source)
        account = db.query(UserAccount).filter_by(employee_id=source).one()
        assert (employee.employee_no, employee.employee_type, employee.internship_ends_on) == ('9781011', 'Intern', '2000-01-01')
        assert not account.enabled and account.disabled_at == disabled_at and account.password_hash == new_hash
        assert not db.query(UserSession).filter_by(account_id=account.id).first()
        assert [(item.old_employee_no, item.new_employee_no) for item in db.query(EmployeeNumberHistory)
                .filter_by(employee_id=source).order_by(EmployeeNumberHistory.id)] == [('9781011', '9781012'), ('9781012', '9781011')]


def test_duplicate_release_and_restore_are_both_atomic_and_follow_order(client, monkeypatch):
    name = '误建档案顺序'
    source, _ = open_account(client, inputs(client, '9781021', name, 'Intern'))
    duplicate, duplicate_operation = open_account(client, inputs(client, '9781022', name))
    body = plan(client, source, '9781022', name, '9781021')
    review = preview(client, body)
    assert review['duplicate']['id'] == duplicate
    assert not review['blockers']
    original = changes.save_change

    def fail_after_number_assignment(*args, **kwargs):
        raise RuntimeError('forced failure after flush')

    with monkeypatch.context() as patch:
        patch.setattr(changes, 'save_change', fail_after_number_assignment)
        with pytest.raises(RuntimeError, match='forced failure'):
            submit(client, body, review['digest'])
    with SessionLocal() as db:
        assert db.get(Employee, source).employee_no == '9781021'
        assert db.get(Employee, duplicate).employee_no == '9781022'
        assert not db.get(Employee, duplicate).account_deleted_at
    assert changes.save_change is original
    converted = ok(submit(client, body, review['digest']))
    assert undo(client, duplicate_operation).status_code == 409
    with SessionLocal() as db:
        assert db.get(Employee, source).employee_no == '9781022'
        assert db.get(Employee, duplicate).account_deleted_at
    restore = changes.restore

    def fail_restoring_duplicate(employee, *args):
        if employee.id == duplicate:
            raise RuntimeError('forced failure restoring duplicate')
        return restore(employee, *args)

    with monkeypatch.context() as patch:
        patch.setattr(changes, 'restore', fail_restoring_duplicate)
        with pytest.raises(RuntimeError, match='forced failure restoring duplicate'):
            undo(client, converted['id'])
    with SessionLocal() as db:
        assert db.get(Employee, source).employee_no == '9781022'
        assert db.get(Employee, duplicate).account_deleted_at
    ok(undo(client, converted['id']))
    with SessionLocal() as db:
        assert db.get(Employee, source).employee_no == '9781021'
        assert db.get(Employee, duplicate).employee_no == '9781022'
        assert db.query(UserAccount).filter_by(employee_id=duplicate).one().enabled
    ok(undo(client, duplicate_operation))


def test_populated_duplicate_requires_review_without_writing(client):
    name = '双档案同月数据'
    source, _ = open_account(client, inputs(client, '9781031', name, 'Intern'))
    duplicate, _ = open_account(client, inputs(client, '9781032', name))
    body = plan(client, source, '9781032', name, '9781031')
    clean_review = preview(client, body)
    with SessionLocal() as db:
        db.add_all(AttendanceMonthlyScore(employee_id=row, attendance_month='2026-02') for row in (source, duplicate))
        db.commit()
    assert submit(client, body, clean_review['digest']).status_code == 409
    current = preview(client, body)
    assert current['source_records'] == current['duplicate_records'] == [{'label': '出勤月分', 'count': 1}]
    assert current['overlaps'] == [{'label': '同月出勤分', 'values': ['2026-02']}]
    assert current['blockers'] and submit(client, body, current['digest']).status_code == 409
    with SessionLocal() as db:
        assert db.get(Employee, source).employee_no == '9781031'
        assert db.get(Employee, duplicate).employee_no == '9781032'
        assert db.query(AttendanceMonthlyScore).filter(AttendanceMonthlyScore.employee_id.in_((source, duplicate))).count() == 2


def test_undo_checks_new_actions_and_formal_rotation_on_both_numbers(client):
    name = '工号与轮岗待办'
    source, _ = open_account(client, inputs(client, '9781041', name, 'Intern'))
    body = plan(client, source, '9781042', name, '9781041')
    clean = preview(client, body)
    with SessionLocal() as db:
        db.add(FORMAL_TABLES.RotationNotice(attraction_id=body['attraction_id'], work_date='2000-01-01',
                                         employee_no='9781041', slot='step', kind='step', title='隔离测试'))
        db.commit()
    assert any('轮岗' in blocker for blocker in preview(client, body)['blockers'])
    assert submit(client, body, clean['digest']).status_code == 409
    with SessionLocal() as db:
        db.query(FORMAL_TABLES.RotationNotice).filter_by(employee_no='9781041').delete()
        account = db.query(UserAccount).filter_by(employee_id=source).one()
        db.add(UserSession(account_id=account.id, token_hash='z' * 64, expires_at=changes.datetime.now()))
        db.commit()
    converted = ok(submit(client, body, preview(client, body)['digest']))
    with SessionLocal() as db:
        account = db.query(UserAccount).filter_by(employee_id=source).one()
        assert not db.query(UserSession).filter_by(account_id=account.id).first()
        db.add(FORMAL_TABLES.RotationNotice(attraction_id=body['attraction_id'], work_date='2099-01-01',
                                         employee_no='9781042', slot='step', kind='step', title='隔离测试'))
        db.commit()
    assert '轮岗' in undo(client, converted['id']).json()['detail']
    with SessionLocal() as db:
        db.query(FORMAL_TABLES.RotationNotice).filter_by(employee_no='9781042').delete()
        db.add(AttendanceMonthlyScore(employee_id=source, attendance_month='2026-02'))
        db.commit()
    result = undo(client, converted['id'])
    assert result.status_code == 409 and '业务关联' in result.json()['detail']


def test_undo_unwinds_conversion_before_original_opening(client):
    name = '开户再转正顺序'
    source, opened = open_account(client, inputs(client, '9781051', name, 'Intern'))
    body = plan(client, source, '9781052', name, '9781051')
    converted = ok(submit(client, body, preview(client, body)['digest']))
    assert '后发生' in undo(client, opened).json()['detail']
    ok(undo(client, converted['id']))
    ok(undo(client, opened))
    with SessionLocal() as db:
        assert db.get(Employee, source).account_deleted_at
        assert db.query(EmployeeNumberHistory).filter_by(employee_id=source).count() == 2


def test_same_number_updates_type_without_writing_number_history(client):
    name = '原工号直接转正'
    number = '9781071'
    payload = inputs(client, number, name, 'Intern')
    source, _ = open_account(client, payload)
    initial = preview(client, payload)
    assert not initial['can_create'] and initial['candidates'][0]['id'] == source
    body = plan(client, source, number, name, number)
    converted = ok(submit(client, body, preview(client, body)['digest']))
    assert converted['new_no'] == converted['old_no'] == number
    ok(undo(client, converted['id']))
    with SessionLocal() as db:
        assert db.get(Employee, source).employee_type == 'Intern'
        assert db.query(EmployeeNumberHistory).filter_by(employee_id=source).count() == 0


def test_other_circle_hr_cannot_see_candidates_or_replay_conversion(client):
    name = '景点圈权限测试'
    source, _ = open_account(client, inputs(client, '9781061', name, 'Intern'))
    body = plan(client, source, '9781062', name, '9781061')
    review = preview(client, body)
    with TestClient(app) as dwarf:
        login(dwarf, no='HR-DWARF')
        dwarf_circle = next(item['id'] for item in dwarf.get('/api/options').json()['employee_circles'] if item['name'] == '矮人迷宫')
        own_circle = {**body, 'attraction_id': dwarf_circle}
        new_form = {key: value for key, value in own_circle.items() if key != 'employee_id'}
        assert not preview(dwarf, new_form)['candidates']
        assert submit(dwarf, body, review['digest']).status_code == 403
        assert submit(dwarf, own_circle, review['digest']).status_code == 409
        converted = ok(submit(client, body, review['digest']))
        assert undo(dwarf, converted['id']).status_code == 404
        assert converted['id'] not in [row['id'] for row in ok(dwarf.get(PATH))['items']]
