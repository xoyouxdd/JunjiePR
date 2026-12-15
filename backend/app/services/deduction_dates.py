"""Effective-date selection and correction for independently registered deductions."""
from __future__ import annotations

import json
from datetime import date

from fastapi import HTTPException
from sqlalchemy import or_

from app.date_utils import parse_iso_date
from app.deduction_policy import DEDUCTION_LEVEL_ORDER, deduction_counts_for_score
from app.idempotency import submission_payload_digest
from app.month_closure import employee_score_month_circles, ensure_employee_score_months_open
from app.services.attendance import loa_excludes_month
from app.services.original_deduction_upgrade import can_upgrade_original
from app.v2_auth import can_correct_archived_scores
from app.v2_models import (
    AuditLog, DeductionLevel, DeductionOriginalUpgrade, DeductionUpgradeRequest, DeductionWarningEscalation, Employee,
    EmployeeMonthOrganizationSnapshot, MonthClosure, SickLeaveRecord,
)


DATE_CORRECTION_ACTION = "更正扣分日期"
EDITABLE_STATUSES = {"active", "pending_material", "material_processing", "material_failed"}


def selectable_deduction_levels(db, user) -> tuple[str, ...]:
    if can_upgrade_original(db, user):
        return tuple(DEDUCTION_LEVEL_ORDER)
    if (user.role.code == user.base_role.code == "SUPERVISOR" and "DEDUCTION_DIRECT" in user.permissions
            and not user.rotation_temporary and not user.rotation_identity_temporary):
        return ("STATEMENT",)
    return ()


def checked_effective_date(value: str, incident: str, today: date) -> str:
    effective = parse_iso_date(value, "扣分生效日")
    if effective.isoformat() != value:
        raise HTTPException(400, "扣分生效日格式必须为YYYY-MM-DD")
    if effective < parse_iso_date(incident, "原事件日期") or effective > today:
        raise HTTPException(400, "扣分生效日须在原事件日期至今天之间")
    return value


def _correction_mode(user, row, level_code, levels, admin) -> str:
    if row.employee_id == user.id or level_code not in DEDUCTION_LEVEL_ORDER:
        return ""
    if admin:
        return "admin"
    return "self" if row.submitter_id == user.id and level_code in levels else ""


def _independent(row) -> bool:
    return not (row.upgrade_request_id or row.upgrade_role) and row.status in EDITABLE_STATUSES


def _linked_ids(db, ids):
    work = DeductionUpgradeRequest
    pairs = db.query(work.first_deduction_id, work.second_deduction_id, work.result_deduction_id).filter(or_(
        work.first_deduction_id.in_(ids), work.second_deduction_id.in_(ids), work.result_deduction_id.in_(ids),
    )).all()
    linked = {i for pair in pairs for i in pair if i in ids}
    linked.update(i for (i,) in db.query(DeductionOriginalUpgrade.record_id).filter(DeductionOriginalUpgrade.record_id.in_(ids)))
    linked.update(i for (i,) in db.query(DeductionWarningEscalation.prior_record_id)
                  .filter(DeductionWarningEscalation.prior_record_id.in_(ids)))
    linked.update(i for (i,) in db.query(SickLeaveRecord.violation_deduction_id).filter(SickLeaveRecord.violation_deduction_id.in_(ids)))
    return linked


def correction_controls(db, user, rows) -> dict:
    """Batch controls for list rows, including the original score month's lock."""
    admin = can_correct_archived_scores(user)
    levels = () if admin else selectable_deduction_levels(db, user)
    if not (admin or levels) or not rows:
        return {}
    level_codes = dict(db.query(DeductionLevel.id, DeductionLevel.code).all())
    eligible = {}
    for row in rows:
        mode = _correction_mode(user, row, level_codes.get(row.deduction_level_id), levels, admin)
        if mode and _independent(row):
            eligible[row.id] = (row, mode)
    if not eligible:
        return {}
    linked = _linked_ids(db, set(eligible))
    for record_id in linked:
        eligible.pop(record_id, None)
    people = {row.employee_id for row, _ in eligible.values()}
    months = {row.deduction_month for row, _ in eligible.values()}
    if not people:
        return {}
    circles = dict(db.query(Employee.id, Employee.attraction_id).filter(Employee.id.in_(people)).all())
    snapshots = {(employee_id, month): circle for employee_id, month, circle in db.query(
        EmployeeMonthOrganizationSnapshot.employee_id, EmployeeMonthOrganizationSnapshot.score_month,
        EmployeeMonthOrganizationSnapshot.attraction_id,
    ).filter(EmployeeMonthOrganizationSnapshot.employee_id.in_(people), EmployeeMonthOrganizationSnapshot.score_month.in_(months))}
    closed = set(db.query(MonthClosure.closure_month, MonthClosure.attraction_id).filter(
        MonthClosure.status == "closed", MonthClosure.closure_month.in_(months),
    ).all())
    controls = {}
    for row, mode in eligible.values():
        month = row.deduction_month
        current = circles.get(row.employee_id)
        scopes = employee_score_month_circles(row.attraction_id_snapshot, current, snapshots.get((row.employee_id, month), current))
        locked = (month, None) in closed or any((month, circle) in closed for circle in scopes)
        controls[row.id] = {"mode": mode, "locked": locked}
    return controls


def correction_plan(db, user, row, proposed: str | None, today: date, *, include_history=False) -> dict:
    level = db.get(DeductionLevel, row.deduction_level_id)
    admin = can_correct_archived_scores(user)
    mode = _correction_mode(user, row, level.code if level else None,
                            () if admin else selectable_deduction_levels(db, user), admin)
    if not mode:
        raise HTTPException(403, "只有符合权限的原登记人或最高管理员可以更正扣分日期")
    if not _independent(row) or _linked_ids(db, {row.id}):
        raise HTTPException(409, "这条记录当前不可独立更正扣分日期")
    effective = checked_effective_date(proposed, row.incident_date, today) if proposed is not None else row.occurred_on
    if proposed == row.occurred_on:
        raise HTTPException(400, "请选择与当前生效日不同的日期")
    old_month = row.deduction_month
    new_month = old_month if proposed is None else effective[:7]
    ensure_employee_score_months_open(db, row.employee_id, row.attraction_id_snapshot, (old_month,), "更正原计分月份的扣分日期")
    if new_month != old_month:
        ensure_employee_score_months_open(db, row.employee_id, row.attraction_id_snapshot, (new_month,), "将扣分移入目标计分月份")
    points = float(row.points) if deduction_counts_for_score(row) else 0.0
    old_points = 0.0 if loa_excludes_month(db, row.employee_id, old_month) else points
    new_points = 0.0 if loa_excludes_month(db, row.employee_id, new_month) else points
    audit_query = db.query(AuditLog).filter_by(entity_type="deduction", entity_id=str(row.id), action=DATE_CORRECTION_ACTION)
    audits = audit_query.order_by(AuditLog.id.desc()).limit(10 if include_history else 1).all()
    result = {
        "id": row.id, "mode": mode, "employee_name": row.employee_name, "employee_no": row.employee_no,
        "level_name": row.deduction_level_name, "incident_on": row.incident_date,
        "submitted_at": row.submitted_at.isoformat(), "current_effective_on": row.occurred_on,
        "effective_on": effective, "old_month": old_month, "new_month": new_month,
        "old_points": old_points, "new_points": new_points, "status": row.status, "today": today.isoformat(),
    }
    result["revision"] = submission_payload_digest([
        row.id, mode, row.incident_date, row.occurred_on, old_month, old_points, row.status,
        row.deduction_level_id, row.deduction_type_id, row.material_revision, float(row.points),
        audits[0].id if audits else None,
    ])
    result["confirmation"] = submission_payload_digest([user.id, result])
    if include_history:
        result["history"] = [{
            "old_date": json.loads(audit.before_json)["effective_on"],
            "new_date": json.loads(audit.after_json)["effective_on"],
            "operator": audit.operator_name, "reason": audit.reason,
            "created_at": audit.created_at.isoformat(),
        } for audit in audits]
    return result
