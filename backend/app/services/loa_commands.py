"""Shared LOA mutations; the caller owns permissions, audit and transaction.

Both registration screens use the same date conflict and score-month policy.
Month gates are supplied by the HTTP layer so this service does not import a
router.  No command commits: employee edits and LOA changes remain atomic.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.quarterly_efficiency_models import EFFICIENCY_SOURCE
from app.services.quarterly_efficiency_points import reconcile_loa_change
from app.score_policy import SCORE_EXCLUSION_MODELS
from app.v2_models import AttendanceMonthlyScore, Employee, EmployeeScoreExclusionPeriod, EmployeeMonthOrganizationSnapshot, RecognitionRecord
from app.services.attendance import recalculate_attendance


MonthGate = Callable[[Session, str, int | None, str], None]


@dataclass(frozen=True)
class LOAChange:
    period: EmployeeScoreExclusionPeriod
    excluded_months: tuple[str, ...]
    changed_months: tuple[str, ...]


def excluded_months(starts_on: date, ends_on: date | None, horizon: date) -> set[str]:
    finish = ends_on or horizon
    year, month = starts_on.year, starts_on.month
    result = set()
    while (year, month) <= (finish.year, finish.month):
        result.add(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return result


def open_horizon(db: Session, employee_id: int, starts_on: date, today: date, *extra_dates: date) -> date:
    """Include today, the requested interval and every stored attendance month.

    The LOA remains open beyond this finite recalculation horizon; score reads
    still exclude later months directly from the period's unbounded end date.
    """
    latest_month = (
        db.query(func.max(AttendanceMonthlyScore.attendance_month))
        .filter(AttendanceMonthlyScore.employee_id == employee_id)
        .scalar()
    )
    candidates = [starts_on, today, *extra_dates]
    latest_efficiency_month = db.query(func.max(RecognitionRecord.recognition_month)).filter(
        RecognitionRecord.employee_id == employee_id, RecognitionRecord.source == EFFICIENCY_SOURCE,
        RecognitionRecord.status == "confirmed").scalar()
    for month in (latest_month, latest_efficiency_month):
        if month:
            candidates.append(date.fromisoformat(f"{month}-01"))
    return max(candidates).replace(day=1)


def current_open_period(db: Session, employee_id: int, period_type: str = "LOA") -> EmployeeScoreExclusionPeriod | None:
    period = SCORE_EXCLUSION_MODELS[period_type]
    return (
        db.query(period)
        .filter(
            period.employee_id == employee_id,
            period.status == "active",
            period.ends_on.is_(None),
        )
        .order_by(period.starts_on.desc(), period.id.desc())
        .first()
    )


def _ensure_no_overlap(
    db: Session, employee_id: int, starts_on: date, ends_on: date | None, period_type: str, ignore_id: int | None = None,
) -> None:
    period = SCORE_EXCLUSION_MODELS[period_type]
    query = db.query(period).filter(
        period.employee_id == employee_id,
        period.status != "cancelled",
        or_(period.ends_on.is_(None), period.ends_on >= starts_on.isoformat()),
    )
    # None is an unbounded future, not the start date.  This also catches a
    # previously completed period that starts after the new open LOA.
    if ends_on is not None:
        query = query.filter(period.starts_on <= ends_on.isoformat())
    if ignore_id is not None:
        query = query.filter(period.id != ignore_id)
    if query.first():
        raise HTTPException(409, f"该员工在所选日期内已有{period_type}记录，请先修改或撤销原记录")


def _changed_months(
    db: Session, employee_id: int, horizon: date, before: set[str], after: set[str],
    changed_period: EmployeeScoreExclusionPeriod | None = None,
) -> tuple[str, ...]:
    # Two disjoint date ranges can still exclude the same score month.  Only
    # a change to the employee's combined exclusion requires reopening it.
    others: set[str] = set()
    for model in SCORE_EXCLUSION_MODELS.values():
        query = db.query(model).filter(model.employee_id == employee_id, model.status != "cancelled")
        if isinstance(changed_period, model):
            query = query.filter(model.id != changed_period.id)
        for period in query:
            others |= excluded_months(
                date.fromisoformat(period.starts_on),
                date.fromisoformat(period.ends_on) if period.ends_on else None,
                horizon,
            )
    return tuple(sorted((before | others) ^ (after | others)))


def _check_months(db: Session, employee: Employee, months: tuple[str, ...], operation: str, gate: MonthGate) -> None:
    snapshot_scopes = {
        row.score_month: row.attraction_id
        for row in db.query(EmployeeMonthOrganizationSnapshot).filter(
            EmployeeMonthOrganizationSnapshot.employee_id == employee.id,
            EmployeeMonthOrganizationSnapshot.score_month.in_(months),
        ).all()
    } if months else {}
    efficiency_scopes = db.query(RecognitionRecord.recognition_month, RecognitionRecord.home_attraction_id).filter(
        RecognitionRecord.employee_id == employee.id, RecognitionRecord.recognition_month.in_(months),
        RecognitionRecord.source == EFFICIENCY_SOURCE, RecognitionRecord.status == "confirmed").distinct().all() if months else []
    for month in months:
        gate(db, month, employee.attraction_id, operation)
        if month in snapshot_scopes and snapshot_scopes[month] != employee.attraction_id:
            gate(db, month, snapshot_scopes[month], operation)
    for month, attraction in efficiency_scopes:
        if attraction not in (employee.attraction_id, snapshot_scopes.get(month, employee.attraction_id)):
            gate(db, month, attraction, operation)


def create_period(
    db: Session, employee: Employee, starts_on: date, ends_on: date | None, *,
    actor_id: int, actor_name: str, note: str | None, today: date, gate: MonthGate, operation: str = "登记LOA",
    period_type: str = "LOA",
) -> LOAChange:
    if ends_on is not None and ends_on < starts_on:
        raise HTTPException(400, f"{period_type}结束日期不能早于进入日期")
    _ensure_no_overlap(db, employee.id, starts_on, ends_on, period_type)
    horizon = open_horizon(db, employee.id, starts_on, today, ends_on or starts_on)
    excluded = excluded_months(starts_on, ends_on, horizon)
    changed = _changed_months(db, employee.id, horizon, set(), excluded)
    _check_months(db, employee, changed, operation, gate)
    period = SCORE_EXCLUSION_MODELS[period_type](
        employee_id=employee.id, starts_on=starts_on.isoformat(), ends_on=ends_on.isoformat() if ends_on else None,
        status="active", note=note, created_by=actor_id, created_by_name=actor_name,
    )
    db.add(period)
    return LOAChange(period, tuple(sorted(excluded)), changed)


def close_period(
    db: Session, employee: Employee, period: EmployeeScoreExclusionPeriod, ends_on: date, *,
    actor_id: int, actor_name: str, today: date, gate: MonthGate, operation: str = "登记LOA结束",
    note: str | None = None, status: str = "active", cancel_if_before_start: bool = False,
) -> LOAChange:
    starts_on = date.fromisoformat(period.starts_on)
    cancelled = ends_on < starts_on and cancel_if_before_start
    if ends_on < starts_on and not cancelled:
        raise HTTPException(400, f"{period.period_type}结束日期不能早于进入日期")
    if not cancelled:
        _ensure_no_overlap(db, employee.id, starts_on, ends_on, period.period_type, period.id)
    horizon = open_horizon(db, employee.id, starts_on, today, ends_on)
    before = excluded_months(starts_on, date.fromisoformat(period.ends_on) if period.ends_on else None, horizon)
    after = set() if cancelled else excluded_months(starts_on, ends_on, horizon)
    changed = _changed_months(db, employee.id, horizon, before, after, period)
    _check_months(db, employee, changed, operation, gate)
    period.status = "cancelled" if cancelled else status
    period.ends_on = starts_on.isoformat() if cancelled else ends_on.isoformat()
    period.ended_by = actor_id
    period.ended_by_name = actor_name
    period.ended_at = datetime.now()
    if note:
        period.note = note
    return LOAChange(period, tuple(sorted(after)), changed)


def cancel_period(
    db: Session, employee: Employee, period: EmployeeScoreExclusionPeriod, *,
    today: date, gate: MonthGate, reason: str, operation: str = "撤销LOA",
) -> LOAChange:
    starts_on = date.fromisoformat(period.starts_on)
    ends_on = date.fromisoformat(period.ends_on) if period.ends_on else None
    horizon = open_horizon(db, employee.id, starts_on, today, ends_on or starts_on)
    before = excluded_months(starts_on, ends_on, horizon)
    changed = _changed_months(db, employee.id, horizon, before, set(), period)
    _check_months(db, employee, changed, operation, gate)
    period.status = "cancelled"
    period.note = f"{period.note or ''}\n撤销原因：{reason}".strip()
    return LOAChange(period, (), changed)


def recalculate_changed_months(db: Session, employee: Employee, months: tuple[str, ...] | set[str]) -> None:
    # SessionLocal has autoflush disabled; score queries must see the mutation.
    db.flush()
    for month in sorted(months):
        recalculate_attendance(db, employee, month)
    reconcile_loa_change(db, employee.id, months)
