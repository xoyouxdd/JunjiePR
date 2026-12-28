"""Standalone delivery, rotation priority, and recovery on isolated SQLite."""
import asyncio
import sqlite3
from threading import Event
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from test_announcements import client, login, ok, publish
from app import announcements, periodic_worker
from app.activity_priority import rotation_priority
from app.database.connection import SessionLocal, engine
from app.services import announcement_sync
from app.services.background_admission import BackgroundAdmission, wait_for_delivery
from app.v2_models import AnnouncementDelivery, AnnouncementNotification


def test_interactive_rotation_preempts_only_replayable_sync(client, monkeypatch):
    login(client)
    published = publish(client)
    attempts = []
    version = published['version_id']

    def reconcile(db):
        attempts.append(True)
        row = db.query(AnnouncementDelivery).filter_by(version_id=version).first()
        assert row.reason != '未提交'
        if len(attempts) == 1:
            row.reason = '未提交'
            db.flush()
            with rotation_priority(action=True):
                announcement_sync.check_rotation(db, 168)
                announcement_sync.check_rotation(db, 5000)
        row.reason = '恢复完成'

    monkeypatch.setattr(announcements, 'sync_current', reconcile)
    periodic_worker._deliver_announcements()
    assert len(attempts) == 2
    with SessionLocal() as db:
        assert db.query(AnnouncementDelivery).filter_by(version_id=version).first().reason == '恢复完成'
        with rotation_priority(action=True):
            announcement_sync.check_rotation(db)


def test_sync_error_has_recovery_message_and_rolls_back(client, monkeypatch):
    login(client)
    publish(client)
    original = announcements.sync_current

    def fail(db):
        db.query(AnnouncementDelivery).delete()
        raise RuntimeError('failure inside delivery')

    with SessionLocal() as db:
        count = db.query(AnnouncementDelivery).count()
    monkeypatch.setattr(announcements, 'sync_current', fail)
    response = client.get('/api/announcements/options?initial=true')
    assert response.status_code == 503 and '重新加载' in response.json()['detail']
    assert response.headers['retry-after'] == '2'
    with SessionLocal() as db:
        assert db.query(AnnouncementDelivery).count() == count > 0
    monkeypatch.setattr(announcements, 'sync_current', original)
    ok(client.get('/api/announcements/summary'))


def test_stale_read_to_write_upgrade_restarts_from_committed_data(client):
    login(client)
    version = publish(client)['version_id']
    states = []

    def scan(db):
        row = db.query(AnnouncementDelivery).filter_by(version_id=version).first()
        states.append(row.reason)
        if len(states) == 1:
            with SessionLocal() as other:
                other.get(AnnouncementDelivery, row.id).reason = '并发操作'
                other.commit()
        row.reason = '本轮同步'
        db.flush()

    with SessionLocal() as db:
        announcement_sync.standalone_sync(db, scan)
        assert len(states) == 2 and states[-1] == '并发操作'
        assert not db.in_transaction() and 'standalone_delivery' not in db.info


@pytest.mark.parametrize("source", ("action", "clock_retry", "queued"))
def test_confirmation_arriving_while_reserving_writer_gets_one_handoff(client, monkeypatch, source):
    from app import activity_priority as priority

    login(client)
    version = publish(client)['version_id']
    waits, scans = [], []

    def change_reason(value):
        with SessionLocal() as other:
            other.query(AnnouncementDelivery).filter_by(version_id=version).update({'reason': value})
            other.commit()

    def scan(db):
        row = db.query(AnnouncementDelivery).filter_by(version_id=version).first()
        scans.append(row.reason)
        if len(scans) == 1:
            change_reason('并发写入')  # Force a stale WAL snapshot on the first flush.
        row.reason = '补收完成'
        db.flush()

    with SessionLocal() as db:
        def before_writer(*, retry):
            assert not db.in_transaction()
            waits.append(retry)
            limit = 4 if source == "queued" else 3
            assert len(waits) <= limit
            if len(waits) == limit:
                change_reason('轮岗先行')

        monkeypatch.setattr(announcement_sync, 'yield_before_background_write', before_writer)
        monkeypatch.setattr(announcement_sync, 'rotation_action_pending', lambda: source == 'action')
        if source in ('clock_retry', 'queued'):
            monkeypatch.setattr(announcement_sync, 'queued_clock_retry', lambda started: source == 'queued')

            def check_unlocked(predicate, timeout):
                assert not db.in_transaction()
                assert not predicate() and timeout == .6
                return False

            # This test owns the pending retry. A real scheduler started by
            # TestClient can otherwise clear it at the next scope refresh.
            from app.rotation import service as rotation
            monkeypatch.setattr(rotation, 'set_clock_retry', lambda waiting: None)
            monkeypatch.setattr(priority, '_clock_released', False)
            monkeypatch.setattr(priority, '_clock_retry', True)
            monkeypatch.setattr(priority._guard, 'wait_for', check_unlocked)
        announcement_sync.standalone_sync(db, scan)
        assert waits == [False] + [True] * (3 if source == 'queued' else 2)
        assert len(scans) == 2 and scans[-1] == '轮岗先行'
        assert db.query(AnnouncementDelivery).filter_by(version_id=version).first().reason == '补收完成'


def test_large_delivery_rolls_back_both_sets_and_restores_cache(client):
    login(client)
    a = publish(client)

    def counts():
        with SessionLocal() as db:
            return db.query(AnnouncementDelivery).count(), db.query(AnnouncementNotification).count()

    before = counts()
    sizes = []

    def fail_after_delivery(conn, cursor, sql, params, ctx, many):
        if sql.lstrip().startswith('INSERT INTO announcement_notifications'):
            raise RuntimeError('injected failure')

    def replay(db):
        d = db.query(AnnouncementDelivery).filter_by(version_id=a['version_id']).first()
        person = d.employee_id
        db.delete(d)
        db.flush()
        version = db.get(announcements.AnnouncementVersion, a['version_id'])
        context = {person: {'role_label':'测试'}}
        sizes.append(db.connection().exec_driver_sql('PRAGMA cache_size').scalar_one())
        announcement_sync.bulk_page_cache(db)
        assert db.connection().exec_driver_sql('PRAGMA cache_size').scalar_one() == -65536
        announcement_sync.bulk_page_cache(db, 99_999)
        assert db.connection().exec_driver_sql('PRAGMA cache_size').scalar_one() == -65536
        announcement_sync.bulk_page_cache(db, 1)
        assert db.connection().exec_driver_sql('PRAGMA cache_size').scalar_one() == -131072
        announcements._bulk_supplements(db, db.get(announcements.Announcement, a['id']), version, [person], context, None)

    with SessionLocal() as db:
        event.listen(engine, 'before_cursor_execute', fail_after_delivery)
        try:
            with pytest.raises(RuntimeError, match='injected failure'):
                announcement_sync.standalone_sync(db, replay)
        finally:
            event.remove(engine, 'before_cursor_execute', fail_after_delivery)
        assert db.connection().exec_driver_sql('PRAGMA cache_size').scalar_one() == sizes[0]
        assert 'delivery_page_cache' not in db.info and 'delivery_batch_rows' not in db.info
        assert 'delivery_participants' not in db.info
    assert counts() == before


def test_recent_action_yields_once_before_large_delivery_without_starving_replay(monkeypatch):
    db = SimpleNamespace(info={})
    monkeypatch.setattr(announcement_sync, "recent_rotation_action", lambda: True)
    monkeypatch.setattr(announcement_sync, "rotation_action_pending", lambda: False)
    # A small scan, a settled audience and a caller-owned business
    # transaction cannot be delayed just because a confirmation ended.
    announcement_sync.check_rotation(db, 5000, 5000)
    with pytest.raises(announcement_sync._YieldWriter):
        with announcement_sync._delivery_scan(db):
            announcement_sync.check_rotation(db, 5000, 0)
            announcement_sync.check_rotation(db, 5000, 2)
            announcement_sync.check_rotation(db, 5000, 5000)
    assert not db.info
    with announcement_sync._delivery_scan(db, replay=True):
        announcement_sync.check_rotation(db, 5000, 5000)
        monkeypatch.setattr(announcement_sync, "rotation_action_pending", lambda: True)
        with pytest.raises(announcement_sync._YieldWriter):
            announcement_sync.check_rotation(db)
    assert not db.info


def test_failed_scan_does_not_publish_success(tmp_path):
    path = str(tmp_path / 'test.db')

    def fail():
        raise RuntimeError('interrupted')

    with pytest.raises(RuntimeError):
        announcement_sync._coordinated(path, fail)
    announcement_sync._coordinated(path, lambda: None)
    conn = sqlite3.connect(path + '.announcement-sync')
    try:
        assert conn.execute('PRAGMA user_version').fetchone() == (1,)
    finally:
        conn.close()


def test_cancelled_reader_does_not_cancel_shared_scan_or_leak_slots():
    async def exercise():
        first, release = Event(), Event()
        joined = asyncio.Event()
        calls, received = [], []
        db = SimpleNamespace(get_bind=lambda: engine, rollback=lambda: None)

        def scan(bind):
            calls.append(bind)
            if len(calls) == 1:
                first.set()
                assert release.wait(5)

        async def handler(scope, receive, send):
            received.append(True)
            if len(received) == 10:
                joined.set()
            await wait_for_delivery(SimpleNamespace(scope=scope), db, scan)

        gate = BackgroundAdmission(handler)

        async def visit():
            await gate(dict(type='http', path='/api/announcements/summary', method='GET'), None, None)

        leader = asyncio.create_task(visit())
        try:
            assert await asyncio.to_thread(first.wait, 3)
            waiting = [asyncio.create_task(visit()) for _ in range(9)]
            # The first request still runs, and the other nine can authenticate
            # with only four slots, without queuing extra sync worker threads.
            await asyncio.wait_for(joined.wait(), 3)
            leader.cancel()
            await asyncio.gather(leader, return_exceptions=True)
            assert len(calls) == 1
        finally:
            release.set()
        await asyncio.wait_for(asyncio.gather(*waiting), 5)
        assert calls == [engine, engine]
        await asyncio.wait_for(visit(), 2)
        assert len(calls) == 3

    asyncio.run(exercise())


@pytest.mark.parametrize("always_busy", [False, True])
def test_late_rotation_handoff_retries_once_after_rollback(client, monkeypatch, always_busy):
    login(client)
    version = publish(client)["version_id"]
    waits = []
    times = iter([0, 21])
    monkeypatch.setattr(announcement_sync, "monotonic", lambda: next(times))
    with SessionLocal() as db:
        def before_writer(**options):
            assert not db.in_transaction()
            waits.append(bool(options.get("last_attempt")))

        def rescan(session):
            row = session.query(AnnouncementDelivery).filter_by(version_id=version).first()
            assert row.reason != "未提交"
            if len(waits) == 1 or always_busy:
                row.reason = "未提交"
                session.flush()
                with rotation_priority(action=True):
                    announcement_sync.check_rotation(session, 5000)
            row.reason = "最终补收"

        monkeypatch.setattr(announcement_sync, "yield_before_background_write", before_writer)
        if always_busy:
            with pytest.raises(announcement_sync._YieldWriter):
                announcement_sync.standalone_sync(db, rescan)
        else:
            announcement_sync.standalone_sync(db, rescan)
        assert waits == [False, True]
        row = db.query(AnnouncementDelivery).filter_by(version_id=version).first()
        assert row.reason != "未提交"
        assert (row.reason == "最终补收") == (not always_busy)


def test_imminent_tick_only_preempts_first_large_unstarted_scan(monkeypatch):
    db = SimpleNamespace(info={})
    monkeypatch.setattr(announcement_sync, 'recent_rotation_action', lambda: False)
    monkeypatch.setattr(announcement_sync, 'rotation_action_pending', lambda: False)
    monkeypatch.setattr(announcement_sync, 'due_before_delivery', lambda: True)
    announcement_sync.check_rotation(db, 5000, 5000)
    with announcement_sync._delivery_scan(db):
        announcement_sync.check_rotation(db, 5000, 100)
        with pytest.raises(announcement_sync._YieldWriter):
            announcement_sync.check_rotation(db, 5000, 5000)
        db.info['delivery_batch_rows'] = 1
        announcement_sync.check_rotation(db, 5000, 5000)
    with announcement_sync._delivery_scan(db, replay=True):
        announcement_sync.check_rotation(db, 5000, 5000)
    assert not db.info
