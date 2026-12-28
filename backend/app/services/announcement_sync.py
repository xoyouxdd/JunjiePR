"""Coordinate standalone delivery scans. No identities or receipts are shared."""
from contextlib import closing, contextmanager
import logging
import sqlite3
from time import monotonic, perf_counter
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.activity_priority import (
    due_before_delivery, handoff_reserved_writer, queued_clock_retry, recent_rotation_action,
    rotation_action_pending, signal_clock_release, yield_before_background_write,
)
from app.services.concurrent_reads import grouped_read

logger = logging.getLogger(__name__)
_LARGE_AUDIENCE = 1024
_LARGE_BACKLOG = 12000


class _YieldWriter(Exception):
    pass


@contextmanager
def _delivery_scan(db, *, replay=False):
    db.info["delivery_replay"] = replay
    db.info["standalone_delivery"] = True
    db.info["delivery_work"] = 0
    try:
        yield
    finally:
        db.info.pop("standalone_delivery", None)
        db.info.pop("delivery_work", None)
        db.info.pop("delivery_replay", None)
        db.info.pop("delivery_participants", None)
        db.info.pop("delivery_batch_rows", None)
        previous = db.info.pop("delivery_page_cache", None)
        if previous is not None:
            conn, size = previous
            if not conn.invalidated:
                conn.exec_driver_sql(f"PRAGMA cache_size={size}")


def bulk_page_cache(db, rows=0):
    # A single scan touching many employee indexes otherwise spills dirty
    # pages repeatedly. Limit this to the standalone writer and restore the
    # previous connection setting before commit/rollback returns it to the pool.
    if not db.info.get("standalone_delivery"):
        return
    if "delivery_page_cache" not in db.info:
        conn = db.connection()
        previous = conn.exec_driver_sql("PRAGMA cache_size").scalar_one()
        db.info["delivery_page_cache"] = conn, previous
        conn.exec_driver_sql("PRAGMA cache_size=-65536")
    # Only a six-figure backlog spills the employee indexes repeatedly.
    # This budget is per standalone scan, never per waiting reader.
    seen = db.info.get("delivery_batch_rows", 0)
    db.info["delivery_batch_rows"] = seen + rows
    if seen < 100_000 <= seen + rows:
        db.connection().exec_driver_sql("PRAGMA cache_size=-131072")


def check_rotation(db, recipients=0, changes=0):
    # Only a replayable standalone scan may give up the writer. A receipt,
    # publication or other business transaction must never be replayed here.
    if not db.info.get("standalone_delivery"):
        return
    # Repeatedly restarting a small scan during consecutive confirmations
    # costs more than finishing it. Interrupt large audiences immediately, or
    # many small audiences once the cumulative work reaches the same scale.
    # Count actual inserts/updates, not the entire list of existing receipts.
    work = db.info["delivery_work"] + changes
    db.info["delivery_work"] = _LARGE_BACKLOG if recipients >= _LARGE_AUDIENCE else work
    # A large standalone scan can otherwise start its multi-second insert
    # right between confirmation, display refresh and the next action. Offer
    # this extra handoff only once and only before the first large batch.
    if (changes >= _LARGE_AUDIENCE and not db.info.get("delivery_replay")
            and "delivery_batch_rows" not in db.info and (recent_rotation_action() or due_before_delivery())):
        raise _YieldWriter
    if db.info["delivery_work"] >= _LARGE_BACKLOG and rotation_action_pending():
        raise _YieldWriter


def _coordinated(database, run):
    if not database or database == ":memory:":
        return run()
    # Separate SQLite file: its writer is a crash-released mutex, never the
    # business writer. It contains only a completed-scan counter. A reader may
    # have arrived during an older scan, so it takes TWO completions since
    # arrival to prove that a full successful scan started after that arrival.
    started = False
    try:
        with closing(sqlite3.connect(database + ".announcement-sync", timeout=30)) as gate:
            def completed():
                return gate.execute("PRAGMA user_version").fetchone()[0]

            seen = completed()
            gate.execute("BEGIN IMMEDIATE")
            latest = completed()
            if latest >= seen + 2:
                return
            started = True
            run()
            gate.execute(f"PRAGMA user_version = {(latest + 1) % 2147483648}")
            gate.commit()
    except sqlite3.Error:
        if started:
            raise
        # Coordination is optional. The normal transaction still serializes
        # writers if the sidecar cannot be opened.
        logger.warning("Announcement coordination unavailable, using normal reconciliation")
        run()


def standalone_sync(db, reconcile):
    db.rollback()
    engine = db.get_bind()

    def run():
        deadline = monotonic() + 20
        reserve = False
        interrupted = False
        yielded_at_lock = False
        queued_handoff = clock_handoff = True
        last_attempt = False
        while True:
            if last_attempt:
                yield_before_background_write(retry=True, last_attempt=True)
            elif interrupted:
                yield_before_background_write(retry=True, bulk_delivery=True)
            else:
                yield_before_background_write(retry=reserve)
            try:
                # A settled scan is read-only. Pin its snapshot without
                # excluding rotation. Never upgrade an obsolete WAL snapshot.
                started = perf_counter()
                db.execute(text("BEGIN IMMEDIATE" if reserve else "BEGIN"))
                # A confirmation can arrive while SQLite waits for the writer.
                # Give it the lock before loading the audience. Bound this extra
                # handoff so a stream of actions cannot starve a small scan.
                if (reserve and (clock_handoff or (queued_handoff and queued_clock_retry(started)))
                        and handoff_reserved_writer(db)):
                    if not clock_handoff:
                        queued_handoff = False
                    clock_handoff = False
                    continue
                if reserve and not yielded_at_lock and rotation_action_pending():
                    yielded_at_lock = True
                    db.rollback()
                    continue
                prior_changes = db.connection().connection.driver_connection.total_changes
                with _delivery_scan(db, replay=interrupted):
                    reconcile(db)
                wrote = reserve or db.connection().connection.driver_connection.total_changes != prior_changes
                db.commit()
                if wrote:
                    signal_clock_release()
                return
            except _YieldWriter:
                db.rollback()
                signal_clock_release()
                interrupted = True
                # A long wait for a concurrent close can consume the whole
                # retry window before the first handoff. Allow one final
                # fresh reconciliation, never retry a receipt or a real error.
                if last_attempt:
                    raise
                last_attempt = monotonic() >= deadline
            except OperationalError as exc:
                db.rollback()
                if reserve or getattr(exc.orig, "sqlite_errorcode", 0) & 255 != sqlite3.SQLITE_BUSY:
                    raise
                reserve = True
            except BaseException:
                db.rollback()
                raise

    grouped_read((engine, "announcement-sync"), lambda: _coordinated(engine.url.database, run))
