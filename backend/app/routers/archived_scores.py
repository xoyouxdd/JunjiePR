"""Explicit, audited corrections. These routes never run at startup."""
from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.data_cache import invalidate_data_caches
from app.database.connection import get_db, write_transaction
from app.http_utils import client_ip
from app.json_digest import json_digest
from app.month_closure import ensure_employee_score_months_open
from app.quarterly_efficiency_models import EFFICIENCY_SOURCE
from app.recognition_policy import effective_recognition_credit
from app.routers.recognitions import apply_monthly_category_cap, poc_amount
from app.services.attendance import loa_excludes_month
from app.services.audit import write_audit
from app.services.original_deduction_upgrade import ensure_deduction_months_open
from app.services.scoring_policies import number
from app.v2_auth import V2User, archived_score_admin, revalidate_user
from app.v2_models import DeductionRecord, DeductionUpgradeRequest, RecognitionRecord, RecognitionType


router = APIRouter(prefix="/archived-scores")


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=500)
    confirmation: str = Field(min_length=64, max_length=64)


class AwardConfirmation(Confirmation):
    score: Decimal = Field(ge=0, max_digits=10, decimal_places=2)


def confirmed(plan, user, command=None):
    token = json_digest([user.id, plan])
    if command is not None and command.confirmation != token:
        raise HTTPException(409, "记录或计分结果已变化，请重新预览")
    return {**plan, "confirmation": token}


def upgrade_month_plan(db, work_id):
    work = db.get(DeductionUpgradeRequest, work_id)
    if not work:
        raise HTTPException(404, "升级工单不存在")
    if work.status != "approved" or not work.resolved_at or not work.result_deduction_id:
        raise HTTPException(409, "此工单没有已确认的升级结果")
    result = db.get(DeductionRecord, work.result_deduction_id)
    if (not result or result.employee_id != work.employee_id or result.status != "active"
            or result.id in (work.first_deduction_id, work.second_deduction_id)
            or result.upgrade_role not in (None, "result")
            or result.deduction_level_id != work.result_level_id
            or result.deduction_type_id != work.deduction_type_id):
        raise HTTPException(409, "升级结果与原工单不一致，请核对原记录")
    old, new = result.deduction_month, work.resolved_at.strftime("%Y-%m")
    if old == new:
        raise HTTPException(409, "已按原审核确认月计分，无需更正")
    ensure_deduction_months_open(db, result, (old, new), "更正已入档升级工单计分月份")
    return result, {
        "work_id": work.id, "record_id": result.id, "employee_id": work.employee_id,
        "employee_name": result.employee_name, "resolved_at": work.resolved_at.isoformat(),
        "incident_on": result.incident_on or result.occurred_on,
        "effective_on": work.resolved_at.date().isoformat(),
        "old_month": old, "new_month": new, "points": float(result.points),
        "old_deduction": 0 if loa_excludes_month(db, work.employee_id, old) else float(result.points),
        "new_deduction": 0 if loa_excludes_month(db, work.employee_id, new) else float(result.points),
    }


@router.get("/upgrades/{work_id}/month")
def preview_upgrade_month(work_id: int, db: Session = Depends(get_db), user: V2User = Depends(archived_score_admin)):
    _, plan = upgrade_month_plan(db, work_id)
    return confirmed(plan, user)


@router.post("/upgrades/{work_id}/month")
def correct_upgrade_month(work_id: int, command: Confirmation, request: Request, db: Session = Depends(get_db),
                          user: V2User = Depends(archived_score_admin)):
    with write_transaction(db):
        user = archived_score_admin(revalidate_user(db, request))
        result, plan = upgrade_month_plan(db, work_id)
        confirmed(plan, user, command)
        before = {"result_id": result.id, "deduction_month": result.deduction_month,
                  "occurred_on": result.occurred_on, "incident_on": result.incident_on}
        # Keep the incident date and use the same effective date as a newly approved
        # upgrade, including in rankings that support partial-month date ranges.
        result.incident_on = plan["incident_on"]
        result.occurred_on = plan["effective_on"]
        result.deduction_month = plan["new_month"]
        write_audit(db, user.employee, "更正升级工单计分月份", "deduction_upgrade", work_id,
                    before=before, after=plan, reason=command.reason, ip_address=client_ip(request))
        db.commit()
    invalidate_data_caches()
    return plan


def award_plan(db, record_id, score):
    row = db.get(RecognitionRecord, record_id)
    if not row:
        raise HTTPException(404, "认可记录不存在")
    if row.status != "confirmed" or row.source == EFFICIENCY_SOURCE:
        raise HTTPException(409, "仅可更正已确认认可，季度效率请从原名单覆盖")
    month = row.recognition_month
    ensure_employee_score_months_open(db, row.employee_id, row.home_attraction_id, (month,), "更正已入档认可分值")
    kind = db.get(RecognitionType, row.recognition_type_id)
    is_poc = bool(row.poc_period_type or kind.code == "POC")
    proposed = poc_amount(score) if is_poc else Decimal(str(number(score)))
    if proposed == row.fraction:
        raise HTTPException(409, "分值与原记录一致")
    before = float(effective_recognition_credit(row))
    # A transient copy lets the preview use the same historical cap calculation
    # without changing the persistent record, including on an autoflush.
    projected = RecognitionRecord(id=row.id, employee_id=row.employee_id, recognition_type_id=row.recognition_type_id,
        recognition_date=row.recognition_date, recognition_month=month, scoring_policy_json=row.scoring_policy_json,
        fraction=proposed)
    if is_poc:
        projected.credited_fraction = proposed
    else:
        apply_monthly_category_cap(db, projected, kind, already_counted=before > 0)
    excluded = loa_excludes_month(db, row.employee_id, month)
    plan = {"record_id": row.id, "employee_id": row.employee_id, "employee_name": row.employee_name,
            "month": month, "old_score": float(row.fraction), "new_score": float(proposed),
            "old_credit": 0 if excluded else before, "new_credit": 0 if excluded else float(effective_recognition_credit(projected)),
            "stored_credit": float(projected.credited_fraction), "loa_excluded": excluded, "activity_points_delta": 0,
            "is_poc": is_poc}
    return row, projected, plan


@router.get("/recognitions/{record_id}")
def preview_award(record_id: int, score: Decimal, db: Session = Depends(get_db), user: V2User = Depends(archived_score_admin)):
    _, _, plan = award_plan(db, record_id, score)
    return confirmed(plan, user)


@router.post("/recognitions/{record_id}")
def correct_award(record_id: int, command: AwardConfirmation, request: Request, db: Session = Depends(get_db),
                  user: V2User = Depends(archived_score_admin)):
    with write_transaction(db):
        user = archived_score_admin(revalidate_user(db, request))
        row, projected, plan = award_plan(db, record_id, command.score)
        confirmed(plan, user, command)
        fields = ["fraction", "credited_fraction"]
        if not plan["is_poc"]:
            fields.extend(("monthly_cap_rule_code", "monthly_cap_status", "monthly_cap_limit",
                           "monthly_cap_confirmed_before", "monthly_cap_reason", "monthly_cap_evaluated_at"))
        before = {field: getattr(row, field) for field in fields}
        for field in fields:
            setattr(row, field, getattr(projected, field))
        # Ordinary and POC activity points depend on signer/recipient roles and status.
        # A PR-only correction changes none of these and must not backfill old ledgers.
        write_audit(db, user.employee, "更正已入档认可分值", "recognition", row.id,
                    before=before, after=plan, reason=command.reason, ip_address=client_ip(request))
        db.commit()
    invalidate_data_caches()
    return plan
