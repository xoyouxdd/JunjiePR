"""Pending-material lookup and business-conflict response."""
from __future__ import annotations

from app.access_policy import MATERIAL_COLLABORATOR_CODES
from app.record_payloads import deduction_payload
from app.v2_auth import V2User
from app.v2_models import DeductionRecord
from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session


def pending_material_conflict(
    db: Session,
    *,
    employee_id: int,
    deduction_type_id: int,
    deduction_level_id: int,
    occurred_on: str,
) -> DeductionRecord | None:
    """Return the one unfinished declaration that must be completed before another is entered."""
    return (
        db.query(DeductionRecord)
        .filter(
            DeductionRecord.employee_id == employee_id,
            DeductionRecord.deduction_type_id == deduction_type_id,
            DeductionRecord.deduction_level_id == deduction_level_id,
            func.coalesce(DeductionRecord.incident_on, DeductionRecord.occurred_on) == occurred_on,
            DeductionRecord.status.in_({"pending_material", "material_failed"}),
        )
        .order_by(DeductionRecord.submitted_at.asc(), DeductionRecord.id.asc())
        .first()
    )


def can_supplement_deduction_material(user: V2User, row: DeductionRecord) -> bool:
    return (
        row.submitter_id == user.id
        or "SYSTEM_ADMIN" in user.permissions
        or user.role.code in MATERIAL_COLLABORATOR_CODES
    )


def raise_pending_material_conflict(row: DeductionRecord, user: V2User) -> None:
    can_supplement = can_supplement_deduction_material(user, row)
    raise HTTPException(
        409,
        detail={
            "code": "PENDING_MATERIAL_EXISTS",
            "message": (
                "该员工同日、同类型、同等级的声明已有待补材料记录。请先补齐原记录材料，再继续登记。"
                if can_supplement else
                "该员工同日、同类型、同等级的声明已有待补材料记录。请联系原登记人、该员工的主管或 GSM 补齐原记录材料，再继续登记。"
            ),
            "can_supplement_material": can_supplement,
            "record": deduction_payload(row),
        },
    )
