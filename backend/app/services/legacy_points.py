"""Single-employee point grants. The caller owns the write transaction."""
from datetime import date, datetime
import json

from fastapi import HTTPException
from sqlalchemy import or_

from app.activity_points_models import ActivityPointsEntry, LegacyPointsBalance
from app.employee_numbers import employee_number
from app.idempotency import existing_submission, remember_submission, submission_payload_digest
from app.search_utils import like_escaped_pattern
from app.services.activity_points import LEVELS
from app.services.identity import base_role_at
from app.v2_models import AuditLog, Employee


LIMIT = 1_000_000
OPERATION = "activity_points_manual_grant"


def eligible_role(db, employee):
    role = base_role_at(db, employee.id, employee.terminated_on or date.today().isoformat())
    return role if role and role.code in LEVELS else None


def search_targets(db, keyword, attraction_id, limit):
    value = employee_number(keyword)
    if not value:
        return {"items": [], "total": 0}
    pattern = like_escaped_pattern(value)
    candidates = db.query(Employee).filter(or_(
        Employee.employee_no.like(pattern, escape="\\"), Employee.name.like(pattern, escape="\\"),
    ))
    if attraction_id is not None:
        candidates = candidates.filter_by(attraction_id=attraction_id)
    rows = []
    for employee in candidates.order_by(Employee.name, Employee.employee_no):
        role = eligible_role(db, employee)
        if role is None:
            continue
        rows.append({
            "id": employee.id, "employee_no": employee.employee_no, "name": employee.name,
            "role_name": role.name if employee.is_active and not employee.account_deleted_at else f"{role.name} · 已归档",
            "attraction_id": employee.attraction_id,
            "attraction_name": employee.attraction.name if employee.attraction else "未分配景点圈",
        })
    return {"items": rows[:limit], "total": len(rows)}


def grant(db, user, employee_id, amount, note, request_key):
    values = {"employee_id": employee_id, "points": amount, "note": note}
    fingerprint = submission_payload_digest(values)
    previous_entry = existing_submission(db, user.id, OPERATION, request_key, ActivityPointsEntry, fingerprint)
    if previous_entry:
        detail = json.loads(previous_entry.detail_json)
        return {"entry_id": previous_entry.id, "points": previous_entry.delta, "total": detail["total"]}

    employee = db.get(Employee, employee_id)
    if not employee or not eligible_role(db, employee):
        raise HTTPException(404, "未找到可补录积点的员工")

    now = datetime.now()
    balance = db.get(LegacyPointsBalance, employee.id)
    if balance is None:
        balance = LegacyPointsBalance(employee_id=employee.id, total=0, revision=0)
        db.add(balance)
    previous = balance.total
    balance.total += amount
    balance.revision += 1
    balance.updated_by = user.id
    balance.updated_at = now

    entry = ActivityPointsEntry(
        employee_id=employee.id, revision=balance.revision, delta=amount, kind="legacy_import",
        origin="legacy_import", business_date=now.date().isoformat(), created_at=now,
        detail_json=json.dumps({"category": "积点补录", "signer_name": user.name, "note": note,
                                "previous": previous, "total": balance.total}, ensure_ascii=False),
    )
    db.add(entry)
    db.flush()
    db.add(AuditLog(
        operator_id=user.id, operator_name=user.name, action="单人积点补录", entity_type="activity_points",
        entity_id=str(entry.id), attraction_id=employee.attraction_id, reason=note,
        before_json=json.dumps({"total": previous}),
        after_json=json.dumps({**values, "employee_no": employee.employee_no, "name": employee.name,
                               "total": balance.total}, ensure_ascii=False),
    ))
    remember_submission(db, user.id, OPERATION, request_key, entry.id, fingerprint)
    return {"entry_id": entry.id, "points": amount, "total": balance.total}
