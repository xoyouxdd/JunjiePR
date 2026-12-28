"""Recoverable periodic draw/auction settlement, safe across processes."""
import logging
from threading import Lock
from app.database.connection import SessionLocal
from app.activity_priority import activity_write, yield_between_lots
from app.activities_models import Activity, ActivityLot, ActivityClearance
from app.services.activities import now, settle_lot


_sweep = Lock()


def process_due():
    # Concurrent refreshes wait without a DB session, then rescan for newly
    # expired lots. Never replay a stale list of writer reservations.
    # Wait in parallel without holding either the sweep lock or a
    # connection. Scan in order, rechecking actual writes per lot.
    yield_between_lots(before_scan=True)
    with _sweep:
        _settle_due()


def _settle_due():
    with SessionLocal() as db:
        openings = [r[0] for r in db.query(Activity.id).join(ActivityClearance).filter(
            Activity.state == 'published', Activity.starts_at <= now(), ActivityClearance.captured_at.is_(None))]
        ids = [row[0] for row in db.query(ActivityLot.id).join(Activity, Activity.id == ActivityLot.activity_id).filter(
            ActivityLot.state == 'open', Activity.state == 'published', ActivityLot.ends_at <= now())]
    for event_id in openings:
        from app.services.activity_clearance import capture_opening
        with SessionLocal() as db:
            try:
                with activity_write(db):
                    capture_opening(db, db.get(Activity, event_id))
                    db.commit()
            except Exception:
                logging.getLogger(__name__).exception('清仓活动%s开场统计失败，将重试', event_id)
    for lot_id in ids:
        with SessionLocal() as db:
            try:
                with activity_write(db):
                    lot = db.get(ActivityLot, lot_id)
                    settle_lot(db, lot, db.get(Activity, lot.activity_id))
                    db.commit()
            except Exception:
                logging.getLogger(__name__).exception('奖池/拍品%s结算失败，将重试', lot_id)
