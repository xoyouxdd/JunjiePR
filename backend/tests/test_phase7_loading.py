"""Phase 7: compare the old revision serialization and exercise atomic receipt batches."""
from datetime import date, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from sqlalchemy import event

from test_announcements import client, form, login, ok
from app import announcements
from app.database.connection import SessionLocal
from app.services import scoring_policies as policies
from app.v2_models import (
    AnnouncementDelivery, AnnouncementNotification, AnnouncementVersion, DeductionLevel,
    DeductionType, Employee, EmployeeRoleAssignment, RecognitionScoreRule, RecognitionType,
    Role, ScoringPolicy, UserAccount,
)


def original_revision(db):
    items = [(r.id, r.version, r.policy_json) for r in db.query(ScoringPolicy).order_by(ScoringPolicy.id)]
    items.extend((r.id, str(r.score), r.effective_date, r.active)
                 for r in db.query(RecognitionScoreRule).order_by(RecognitionScoreRule.id))
    items.extend(('level', r.id, str(r.points), r.active)
                 for r in db.query(DeductionLevel).order_by(DeductionLevel.id))
    for kind, model in [('recognition', RecognitionType), ('deduction', DeductionType)]:
        items.extend((kind, r.id, r.code, r.name, r.active) for r in db.query(model).order_by(model.id))
    return sha256(policies.dump(items).encode()).hexdigest()


def test_revision_history_projection_is_byte_compatible(client):
    with SessionLocal() as db:
        assert policies.revision(db) == original_revision(db)
        for i in range(513):
            db.add(ScoringPolicy(kind='recognition', scope='frontline', code='TEST7',
                                 effective_date=(date(2018, 1, 1) + timedelta(days=i)).isoformat(),
                                 policy_json=' { "name": "分值规则", "score": %d } ' % (i % 3)))
        db.flush()
        expected = original_revision(db)
        db.expunge_all()
        loaded = []
        event.listen(db, 'loaded_as_persistent', lambda session, obj: loaded.append(type(obj)))
        assert policies.revision(db) == expected
        assert ScoringPolicy not in loaded
        old = db.query(ScoringPolicy).filter_by(code='TEST7').order_by(ScoringPolicy.id).first()
        old.policy_json = '{"active":false}'
        old.version += 1
        db.flush()
        assert policies.revision(db) == original_revision(db) != expected
        db.rollback()


def test_bulk_sync_rollback_retry_revision_and_noop(client):
    login(client)
    values = form(client, confirmation_level=1)
    published = ok(client.post('/api/announcements', json=values))
    with SessionLocal() as db:
        first = db.query(AnnouncementDelivery).count()
        notifications = db.query(AnnouncementNotification).count()
        role = db.query(Role).filter_by(code='CM').one()
        entries = [Employee(employee_no='NOTICE-' + uuid4().hex[:12], name='补收测试',
                            attraction_id=values['attraction_ids'][0], hired_on=date.today().isoformat())
                   for _ in range(407)]
        db.add_all(entries)
        db.flush()
        for emp in entries:
            db.add(UserAccount(employee_id=emp.id, login_account=emp.employee_no,
                               password_hash='no-login', enabled=True))
            db.add(EmployeeRoleAssignment(employee_id=emp.id, role_id=role.id, starts_on='2020-01-01'))
        added = {e.id for e in entries}
        db.commit()

    # Fail after all deliveries and the first notification batch. No intermediate
    # commits may survive a rollback, including previously successful chunks.
    batches = []
    with SessionLocal() as db:
        def interrupt(conn, cursor, sql, params, context, many):
            if sql.startswith('INSERT INTO announcement_notifications'):
                batches.append(len(params))
                if len(batches) == 2:
                    raise RuntimeError('interrupted batch')

        conn = db.connection()
        event.listen(conn, 'before_cursor_execute', interrupt)
        with pytest.raises(RuntimeError, match='interrupted batch'):
            announcements.sync_current(db)
        db.rollback()
        assert sum(batches) == len(added)
        assert db.query(AnnouncementDelivery).count() == first
        assert db.query(AnnouncementNotification).count() == notifications
        announcements.sync_current(db)
        db.commit()

    with SessionLocal() as db:
        receipts = db.query(AnnouncementDelivery).filter(AnnouncementDelivery.employee_id.in_(added)).all()
        assert len(receipts) == len(added) and all(r.reason == '适用公告补收' for r in receipts)
        assert db.query(AnnouncementNotification).count() == notifications + len(added)
        db.expunge_all()
        loaded, dirty = [], []
        event.listen(db, 'loaded_as_persistent', lambda session, obj: loaded.append(type(obj)))
        event.listen(db, 'before_flush', lambda session, *_: dirty.extend(type(o) for o in session.dirty))
        announcements.sync_current(db)
        assert AnnouncementDelivery not in loaded + dirty
        db.commit()

    revision = dict(values, expected_version=1, request_key=uuid4().hex, body='新版接收内容', change_summary='更新')
    ok(client.post(f"/api/announcements/{published['id']}/versions", json=revision))
    with SessionLocal() as db:
        version = db.query(AnnouncementVersion).filter_by(announcement_id=published['id'], number=2).one()
        current = db.query(AnnouncementDelivery).filter_by(version_id=version.id).all()
        assert len(current) == first + len(added)
        assert all(r.reason == '版本更新' for r in current)
        assert db.query(AnnouncementNotification).filter_by(event_key=f'updated:{version.id}').count() == len(current)
        # The changed set also crosses the update batch boundary.
        db.query(UserAccount).filter(UserAccount.employee_id.in_(added)).update(
            {'enabled': False}, synchronize_session=False)
        announcements.sync_current(db)
        assert all(r.status == 'exited' for r in current if r.employee_id in added)
        db.rollback()
