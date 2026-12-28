"""Contracts for concurrent score reads and in-transaction receipt reconciliation."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from threading import Barrier

from fastapi.testclient import TestClient

from test_announcements import app, client, login, ok, publish
from test_phase7_loading import original_revision
from app import announcements
from app.database.connection import SessionLocal
from app.services.scoring_policies import revision
from app.v2_models import AnnouncementDelivery, AnnouncementNotification, ScoringPolicy


def test_revision_preserves_raw_escaping_and_transaction_visibility(client):
    with SessionLocal() as db:
        initial = original_revision(db)
        # Raw legacy values are strings, not canonicalised JSON documents.
        for i, value in enumerate(['', '  { "b": 1, "a": "中文🌟" } ', '"\\/\r\n\t',
                                   ''.join(map(chr, range(32))), 'x\u2028y\u2029z', '汉字' * 4000]):
            db.add(ScoringPolicy(kind='recognition', scope='frontline', code=f'R8-{i}',
                                 effective_date='2024-01-01', policy_json=value))
        db.flush()
        changed = revision(db)
        assert changed == original_revision(db) != initial
        with SessionLocal() as reader:
            assert revision(reader) == initial
        db.rollback()
        assert revision(db) == initial


def test_simultaneous_saves_recheck_the_same_revision(client):
    url = '/api/hr/scoring-config'
    login(client, 'HR01')
    original = ok(client.get(url))['revision']
    barrier = Barrier(2)

    def change(score):
        admin = TestClient(app)
        try:
            login(admin, 'HR01')
            barrier.wait(timeout=90)
            return admin.post(url, json=dict(revision=original, kind='role', scope='frontline',
                                             code='GSM', effective_date=date.today().isoformat(),
                                             policy={'score': score}))
        finally:
            admin.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(change, [2, 3]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    saved = next(r.json()['revision'] for r in responses if r.status_code == 200)
    assert ok(client.get(url))['revision'] == saved != original


def test_matching_receipts_require_exact_members_and_consistent_status(client):
    login(client)
    publish(client, confirmation_level=1)
    with SessionLocal() as db:
        rows = db.query(AnnouncementDelivery).all()
        version = rows[0].version_id
        members = {r.employee_id for r in rows}
        targets = {version: members}
        assert announcements._settled_versions(db, targets, set()) == {version}
        row = rows[0]
        swapped = (members - {row.employee_id}) | {max(members) + 1}
        assert not announcements._settled_versions(db, {version: swapped}, set())
        assert not announcements._settled_versions(db, targets, {row.employee_id})
        row.confirmed_at = datetime.now()
        db.flush()
        assert not announcements._settled_versions(db, targets, set())
        row.status = 'completed'
        db.flush()
        assert announcements._settled_versions(db, targets, set()) == {version}
        for status, reason in [('suspended', 'LOA暂缓'), ('exited', '退出范围'), ('completed', 'LOA暂缓')]:
            row.status, row.reason = status, reason
            db.flush()
            assert not announcements._settled_versions(db, targets, set())
        db.rollback()


def test_mixed_batch_and_scope_reuse_never_skip_missing_recipient(client, monkeypatch):
    login(client)
    for i in range(3):
        publish(client, title=f'同范围 {i}', confirmation_level=1)
    with SessionLocal() as db:
        row = db.query(AnnouncementDelivery).first()
        version, employee = row.version_id, row.employee_id
        count = db.query(AnnouncementNotification).count()
        db.delete(row)
        db.flush()
        calls, changed = [], []
        intended, reconcile = announcements.intended, announcements._sync_recipients

        def observe(*args):
            calls.append(args[-1].id)
            return intended(*args)

        def sync(*args):
            changed.append(args[2].id)
            return reconcile(*args)

        monkeypatch.setattr(announcements, 'intended', observe)
        monkeypatch.setattr(announcements, '_sync_recipients', sync)
        announcements.sync_current(db)
        assert len(calls) == 1 and changed == [version]
        assert db.query(AnnouncementDelivery).filter_by(version_id=version, employee_id=employee).count() == 1
        announcements.sync_current(db)
        assert len(calls) == 2 and changed == [version]
        assert db.query(AnnouncementNotification).count() == count
        db.rollback()
