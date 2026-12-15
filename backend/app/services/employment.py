"""Employment cycles retain identity and historical evidence across re-registration."""
from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from app.v2_models import AuditLog, Employee, EmployeeRoleAssignment, EmployeeActingDuty, GroupMembership, GroupLeaderAssignment, ManagementScope, MonthClosure, TemporaryRecognitionQualification


def employment_history(employee) -> list[dict]:
    return json.loads(getattr(employee, "employment_history", None) or "[]")


def retain_deleted_employment(employee, *, disabled_at: datetime | None = None) -> None:
    if not employee.account_deleted_at:
        return
    history = employment_history(employee)
    deleted_at = employee.account_deleted_at.isoformat()
    if any(period.get("deleted_at") == deleted_at for period in history):
        return
    period = {"hired_on": employee.hired_on, "terminated_on": employee.terminated_on or employee.account_deleted_at.date().isoformat(),
              "deleted_at": deleted_at, "deleted_by_name": employee.account_deleted_by_name or "",
              "employee_no": employee.employee_no, "name": employee.name, "attraction_id": employee.attraction_id}
    if disabled_at:
        period["disabled_at"] = disabled_at.isoformat()
    history.append(period)
    employee.employment_history = json.dumps(history, ensure_ascii=False)


def _archive_timestamp(value):
    try:
        return datetime.fromisoformat(value).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def archived_statistics_periods(db, employees):
    """Resolve each archive's continuous suspension. Old archives use their original audit."""
    periods = {}
    legacy_ids = set()
    for employee in employees:
        if not employee.account_deleted_at and employee.employment_history in (None, "", "[]"):
            continue
        cycles = employment_history(employee)
        if employee.account_deleted_at and not any(
            _archive_timestamp(cycle.get("deleted_at")) == employee.account_deleted_at for cycle in cycles
        ):
            cycles.append({"deleted_at": employee.account_deleted_at.isoformat(), "terminated_on": employee.terminated_on})
        periods[employee.id] = cycles
        if any(cycle.get("deleted_at") and not cycle.get("disabled_at") for cycle in cycles):
            legacy_ids.add(str(employee.id))

    audit_by_employee = {}
    if legacy_ids:
        for employee_id, timestamp, before in db.query(AuditLog.entity_id, AuditLog.created_at, AuditLog.before_json).filter(
            AuditLog.entity_type == "employee_login_archive", AuditLog.entity_id.in_(legacy_ids)
        ):
            try:
                disabled_at = _archive_timestamp((json.loads(before or "{}") or {}).get("account_disabled_at"))
            except (ValueError, AttributeError):
                continue
            if disabled_at:
                audit_by_employee.setdefault(employee_id, []).append((timestamp, disabled_at))

    result = {}
    for employee_id, cycles in periods.items():
        for cycle in cycles:
            deleted = _archive_timestamp(cycle.get("deleted_at"))
            if not deleted:
                continue
            disabled = _archive_timestamp(cycle.get("disabled_at"))
            if not disabled:
                matched = [(stamp, stopped) for stamp, stopped in audit_by_employee.get(str(employee_id), [])
                           if abs(stamp - deleted) < timedelta(days=1) and stopped <= deleted]
                if matched:
                    disabled = min(matched, key=lambda item: abs(item[0] - deleted))[1]
            start = disabled if disabled and disabled <= deleted else min(_archive_timestamp(cycle.get("terminated_on")) or deleted, deleted)
            result.setdefault(employee_id, []).append((start.date().isoformat(), deleted, cycle.get("rehired_on")))
    return result


def monthly_archive_cutoffs(
    db: Session, month_end: str, employees_with_circles: Iterable[tuple[Employee, int | None]],
) -> dict[int, str]:
    """Return the suspension date for employees excluded from this month's aggregates."""
    employees_with_circles = list(employees_with_circles)
    periods = archived_statistics_periods(db, [employee for employee, _ in employees_with_circles])
    if not periods:
        return {}
    month = month_end[:7]
    closures = {
        row.attraction_id: row
        for row in db.query(MonthClosure).filter_by(closure_month=month, status="closed")
    }
    cutoffs = {}
    for employee, circle_id in employees_with_circles:
        cutoff = max(
            ((disabled, deleted) for disabled, deleted, rehired in periods.get(employee.id, [])
             if disabled <= month_end and (not rehired or rehired > month_end)),
            default=None,
        )
        if not cutoff:
            continue
        disabled, deleted = cutoff
        applicable = (closures[key] for key in {None, circle_id} if key in closures)
        if any(not row.uses_archive_statistics or not row.closed_at or row.closed_at < deleted for row in applicable):
            continue
        cutoffs[employee.id] = disabled
    return cutoffs


def restart_employment(db, employee, attraction_id: int | None, starts_on: str, *, actor_id: int | None = None) -> list[str]:
    retain_deleted_employment(employee)  # Also supports archives made before cycle tracking existed.
    history = employment_history(employee)
    history[-1]["rehired_on"] = starts_on
    employee.employment_history = json.dumps(history, ensure_ascii=False)
    last_day = (date.fromisoformat(starts_on) - timedelta(days=1)).isoformat()
    # Date-bound former organization/identities; never delete historical rows.
    for model, owner in ((EmployeeRoleAssignment, "employee_id"), (EmployeeActingDuty, "employee_id"),
                         (GroupMembership, "employee_id"), (GroupLeaderAssignment, "leader_employee_id")):
        rows = db.query(model).filter(getattr(model, owner) == employee.id, model.status != "cancelled",
                                     (model.ends_on.is_(None) | (model.ends_on >= starts_on))).all()
        for row in rows:
            if row.starts_on >= starts_on:
                row.status = "cancelled"
            else:
                row.ends_on = last_day
    for scope in db.query(ManagementScope).filter(ManagementScope.employee_id == employee.id,
            ManagementScope.ends_on.is_(None) | (ManagementScope.ends_on >= starts_on)).all():
        if scope.starts_on >= starts_on:
            db.delete(scope)  # Scheduled access never became historical employment.
        else:
            scope.ends_on = last_day
    cancelled_qualifications = []
    for qualification in db.query(TemporaryRecognitionQualification).filter(
        TemporaryRecognitionQualification.employee_id == employee.id,
        TemporaryRecognitionQualification.status == "active",
        TemporaryRecognitionQualification.qualified_on >= starts_on,
    ).all():
        qualification.status = "cancelled"
        qualification.updated_at = datetime.now()
        if actor_id is not None:
            qualification.updated_by = actor_id
        qualification.reason += "；重新入职，旧资格自动取消"
        cancelled_qualifications.append(qualification.qualified_on)
    employee.attraction_id = attraction_id
    employee.hired_on = starts_on
    employee.terminated_on = None
    employee.is_active = True
    employee.account_deleted_at = None
    employee.account_deleted_by_name = None
    return sorted(cancelled_qualifications)


def previously_employed_on(employee, on_date: str) -> bool:
    return any((not period.get("hired_on") or period["hired_on"] <= on_date)
               and period.get("terminated_on") and on_date < period["terminated_on"]
               for period in employment_history(employee))
