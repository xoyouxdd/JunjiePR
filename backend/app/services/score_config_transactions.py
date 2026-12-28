"""The workbench and legacy role editor share one optimistic write boundary."""
from fastapi import HTTPException
from app.activity_priority import (
    handoff_reserved_writer, pending_score_writer, signal_clock_release, yield_before_background_write,
)
from app.database.connection import read_transaction, reserve_writer
from app.services import scoring_policies
from app.v2_auth import revalidate_user


def begin_edit(db, request, expected):
    # A request queued behind a save commonly carries the previous revision.
    # Refuse it on a fresh, authenticated WAL snapshot without ever blocking
    # rotation writers. A successful read cannot authorize any mutation.
    db.rollback()
    if getattr(request, "scope", {}).get("score_edit_queued"):
        with read_transaction(db):
            _check_edit(db, request, expected)
    # Stale queued edits only need a WAL read. Always yield before an
    # actual reservation, including when a queued edit is still current.
    with pending_score_writer():
        yield_before_background_write(score_edit=True)
        reserve_writer(db)
    # The wait for SQLite can outlive the check above. This reservation
    # contains no business changes. Revalidate only under the final lock.
    # A check-in may have arrived while this edit queued behind another
    # writer. The single retry is shared with the automatic clock handoff.
    if handoff_reserved_writer(db, include_action=True):
        yield_before_background_write(score_edit=True)
        reserve_writer(db)
    try:
        return _check_edit(db, request, expected)
    except Exception:
        db.rollback()
        signal_clock_release()
        raise


def _check_edit(db, request, expected):
    user = revalidate_user(db, request)
    if 'HR_MANAGE' not in user.permissions or not (
            user.role.code == 'SYSTEM_ADMIN' or user.delegated('score_edit')):
        raise HTTPException(403, '没有权限修改计分规则')
    if not expected or expected != scoring_policies.revision(db):
        raise HTTPException(409, '计分规则已变化，请刷新后重新核对')
    return user


def commit_edit(db):
    # Flush includes the audit. The revision must describe our own changes
    # while SQLite still excludes the next writer. Never acknowledge a failed commit.
    db.flush()
    revision = scoring_policies.revision(db)
    db.commit()
    signal_clock_release()
    return revision
