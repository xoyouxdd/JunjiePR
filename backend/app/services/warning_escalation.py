"""Eligibility for escalating an approved first warning in its original work order."""

from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import func, select

from app.date_utils import parse_iso_date, subtract_calendar_months
from app.month_closure import ensure_employee_score_months_open
from app.score_policy import loa_month_exclusion
from app.v2_auth import can_correct_archived_scores
from app.v2_models import DeductionLevel, DeductionRecord, DeductionUpgradeRequest, DeductionWarningEscalation, DeductionWarningWithdrawal


PRIOR_WARNING_POINTS = Decimal("5.00")
SECOND_WARNING_POINTS = Decimal("10.00")


def can_escalate_warning(user):
    return (can_correct_archived_scores(user) and user.role.code == "SYSTEM_ADMIN"
            and "SYSTEM_ADMIN" in user.permissions)


def used_as_prior_warning(db, record_id):
    return db.query(DeductionWarningEscalation.work_id).filter_by(prior_record_id=record_id).first() is not None


def find_prior_warning(db, result):
    day = parse_iso_date(result.occurred_on, "一级警告生效日")
    record = DeductionRecord
    return db.query(record).filter(
        record.employee_id == result.employee_id,
        record.deduction_level_id == result.deduction_level_id,
        record.occurred_on >= subtract_calendar_months(day, 12).isoformat(),
        record.occurred_on < result.occurred_on,
        record.points == PRIOR_WARNING_POINTS,
        record.status == "active",
        record.upgrade_role.is_distinct_from("source_second"),
        func.lower(func.trim(func.coalesce(record.employee_type_snapshot, ""))) != "intern",
        ~loa_month_exclusion(record.employee_id, record.deduction_month),
        record.id.not_in(select(DeductionWarningEscalation.prior_record_id)),
    ).order_by(record.occurred_on.desc(), record.id.desc()).first()


def warning_escalation_reminders(db):
    levels = {level.code: level for level in db.query(DeductionLevel).filter(
        DeductionLevel.code.in_(("WARNING_1", "WARNING_2")),
    )}
    if "WARNING_1" not in levels or "WARNING_2" not in levels or not levels["WARNING_2"].active:
        return []
    work, result = DeductionUpgradeRequest, DeductionRecord
    active_prior_ids = select(DeductionWarningEscalation.prior_record_id)
    attempted_work_ids = select(DeductionWarningWithdrawal.work_id)
    candidates = db.query(work, result).join(result, result.id == work.result_deduction_id).filter(
        work.status == "approved", work.resolved_at.is_not(None),
        work.result_level_id == result.deduction_level_id, work.deduction_type_id == result.deduction_type_id,
        work.employee_id == result.employee_id,
        result.id != work.first_deduction_id, result.id != work.second_deduction_id,
        result.status == "active", result.deduction_level_id == levels["WARNING_1"].id,
        (result.upgrade_role.is_(None) | (result.upgrade_role == "result")),
        func.lower(func.trim(func.coalesce(result.employee_type_snapshot, ""))) != "intern",
        ~loa_month_exclusion(result.employee_id, result.deduction_month),
        result.id.not_in(active_prior_ids), work.id.not_in(attempted_work_ids),
    ).order_by(work.resolved_at.desc(), work.id.desc()).all()
    released_at = dict(db.query(DeductionWarningWithdrawal.prior_record_id,
                                func.max(DeductionWarningWithdrawal.withdrawn_at))
                       .group_by(DeductionWarningWithdrawal.prior_record_id))
    items = []
    for work_row, result_row in candidates:
        prior = find_prior_warning(db, result_row)
        if not prior or (prior.id in released_at and work_row.resolved_at <= released_at[prior.id]):
            continue
        try:
            ensure_employee_score_months_open(db, result_row.employee_id, result_row.attraction_id_snapshot,
                                              (result_row.deduction_month,), "升级原工单为二级警告")
        except HTTPException as exc:
            if exc.status_code != 423:
                raise
            continue
        items.append({"work_id": work_row.id, "record_id": result_row.id, "employee_name": result_row.employee_name,
                      "month": result_row.deduction_month, "prior_record_id": prior.id})
    return items
