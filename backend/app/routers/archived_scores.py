"""Explicit, audited corrections. These routes never run at startup."""
from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.data_cache import invalidate_data_caches
from app.database.connection import get_db, write_transaction
from app.deduction_policy import is_intern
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
from app.services.warning_escalation import (
    PRIOR_WARNING_POINTS, SECOND_WARNING_POINTS, can_escalate_warning, find_prior_warning, used_as_prior_warning,
)
from app.v2_auth import V2User, archived_score_admin, current_user, revalidate_user
from app.v2_models import (
    DeductionLevel, DeductionRecord, DeductionUpgradeRequest, DeductionWarningEscalation, DeductionWarningWithdrawal,
    RecognitionRecord, RecognitionType,
)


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


def approved_deduction_result(db, work_id):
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
    return work, result


def upgrade_month_plan(db, work_id):
    work, result = approved_deduction_result(db, work_id)
    if db.get(DeductionWarningEscalation, work.id) or used_as_prior_warning(db, result.id):
        raise HTTPException(409, "该警告已关联二级警告升级，不能单独更正计分月份")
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


def warning_escalation_admin(user: V2User = Depends(current_user)) -> V2User:
    if not can_escalate_warning(user):
        raise HTTPException(403, "仅最高管理员可确认或撤回二级警告升级")
    return user


def warning_escalation_plan(db, work_id):
    work, result = approved_deduction_result(db, work_id)
    if db.get(DeductionWarningEscalation, work.id):
        raise HTTPException(409, "该工单已升级为二级警告")
    level = db.get(DeductionLevel, result.deduction_level_id)
    if not level or level.code != "WARNING_1" or is_intern(result.employee_type_snapshot):
        raise HTTPException(409, "仅可升级两张声明合并生成的一级警告")
    if used_as_prior_warning(db, result.id):
        raise HTTPException(409, "该警告已作为其他二级警告的历史依据")
    ensure_deduction_months_open(db, result, (result.deduction_month,), "升级原工单为二级警告")
    if loa_excludes_month(db, result.employee_id, result.deduction_month):
        raise HTTPException(409, "本条一级警告所属月份不计绩效扣分，不能按本流程升级")
    target = db.query(DeductionLevel).filter_by(code="WARNING_2", active=True).first()
    if not target:
        raise HTTPException(409, "二级警告等级未启用")
    prior = find_prior_warning(db, result)
    if not prior:
        raise HTTPException(409, "未找到过去12个月内已扣5分且未使用的历史一级警告")
    last_withdrawal = db.query(DeductionWarningWithdrawal.id).filter(or_(
        DeductionWarningWithdrawal.work_id == work.id, DeductionWarningWithdrawal.prior_record_id == prior.id,
    )).order_by(DeductionWarningWithdrawal.id.desc()).first()
    return work, result, target, {
        "work_id": work.id, "record_id": result.id, "employee_name": result.employee_name,
        "month": result.deduction_month, "effective_on": result.occurred_on,
        "old_points": float(result.points), "new_points": float(SECOND_WARNING_POINTS),
        "prior_record_id": prior.id, "prior_effective_on": prior.occurred_on, "prior_month": prior.deduction_month,
        "prior_type_name": prior.deduction_type_name, "prior_points": float(PRIOR_WARNING_POINTS),
        "total_points": float(PRIOR_WARNING_POINTS + SECOND_WARNING_POINTS), "target_level_id": target.id,
        "last_withdrawal_id": last_withdrawal.id if last_withdrawal else None,
    }


@router.get("/upgrades/{work_id}/warning-escalation")
def preview_warning_escalation(work_id: int, db: Session = Depends(get_db),
                               user: V2User = Depends(warning_escalation_admin)):
    *_, plan = warning_escalation_plan(db, work_id)
    return confirmed(plan, user)


@router.post("/upgrades/{work_id}/warning-escalation")
def escalate_warning(work_id: int, command: Confirmation, request: Request, db: Session = Depends(get_db),
                     user: V2User = Depends(warning_escalation_admin)):
    with write_transaction(db):
        user = warning_escalation_admin(revalidate_user(db, request))
        work, result, target, plan = warning_escalation_plan(db, work_id)
        confirmed(plan, user, command)
        before = {"result_level_id": result.deduction_level_id, "points": plan["old_points"]}
        work.result_level_id = result.deduction_level_id = target.id
        result.deduction_level_name = target.name
        result.points = SECOND_WARNING_POINTS
        db.add(DeductionWarningEscalation(work_id=work.id, prior_record_id=plan["prior_record_id"],
                                          operator_id=user.id, operator_name=user.name, reason=command.reason))
        write_audit(db, user.employee, "原工单升级二级警告", "deduction_upgrade", work_id, before=before,
                    after=plan, reason=command.reason, ip_address=client_ip(request))
        db.commit()
    invalidate_data_caches()
    return plan


def warning_withdrawal_plan(db, work_id):
    work, result = approved_deduction_result(db, work_id)
    escalation = db.get(DeductionWarningEscalation, work.id)
    level = db.get(DeductionLevel, result.deduction_level_id)
    if not escalation or not level or level.code != "WARNING_2":
        raise HTTPException(409, "此工单没有可撤回的二级警告升级")
    ensure_deduction_months_open(db, result, (result.deduction_month,), "撤回二级警告升级")
    target = db.query(DeductionLevel).filter_by(code="WARNING_1").first()
    if not target:
        raise HTTPException(409, "缺少原一级警告等级，请核对等级配置")
    excluded = loa_excludes_month(db, result.employee_id, result.deduction_month)
    return work, result, target, escalation, {
        "work_id": work.id, "record_id": result.id, "employee_name": result.employee_name,
        "month": result.deduction_month, "effective_on": result.occurred_on,
        "old_points": float(result.points), "new_points": float(PRIOR_WARNING_POINTS),
        "old_actual_points": 0 if excluded else float(result.points),
        "new_actual_points": 0 if excluded else float(PRIOR_WARNING_POINTS),
        "prior_record_id": escalation.prior_record_id, "escalated_at": escalation.confirmed_at.isoformat(),
        "target_level_id": target.id,
    }


@router.get("/upgrades/{work_id}/warning-escalation/withdrawal")
def preview_warning_withdrawal(work_id: int, db: Session = Depends(get_db),
                               user: V2User = Depends(warning_escalation_admin)):
    *_, plan = warning_withdrawal_plan(db, work_id)
    return confirmed(plan, user)


@router.post("/upgrades/{work_id}/warning-escalation/withdrawal")
def withdraw_warning_escalation(work_id: int, command: Confirmation, request: Request, db: Session = Depends(get_db),
                                user: V2User = Depends(warning_escalation_admin)):
    with write_transaction(db):
        user = warning_escalation_admin(revalidate_user(db, request))
        work, result, target, escalation, plan = warning_withdrawal_plan(db, work_id)
        confirmed(plan, user, command)
        before = {"result_level_id": result.deduction_level_id, "points": plan["old_points"]}
        work.result_level_id = result.deduction_level_id = target.id
        result.deduction_level_name = target.name
        result.points = PRIOR_WARNING_POINTS
        db.add(DeductionWarningWithdrawal(work_id=work.id, prior_record_id=escalation.prior_record_id,
                                          escalation_reason=escalation.reason, operator_id=user.id,
                                          operator_name=user.name, reason=command.reason))
        db.delete(escalation)
        write_audit(db, user.employee, "撤回二级警告升级", "deduction_upgrade", work_id, before=before,
                    after=plan, reason=command.reason, ip_address=client_ip(request))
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
