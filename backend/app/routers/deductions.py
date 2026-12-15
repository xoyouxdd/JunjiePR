"""Deduction entry, upgrade and target endpoints."""
from __future__ import annotations
from app.database.connection import reserve_writer, write_transaction
from app.services import scoring_policies as scoring_config
from app.services.upgrade_recovery import reviewer_available, can_recover, can_recover_legacy, upgrade_waits_for_reviewer, upgrade_work_status_name

import json
import secrets
from datetime import datetime
from decimal import Decimal
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from sqlalchemy import or_, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field
from app.v2_auth import V2User, current_user, load_user_identity, require_permissions, revalidate_user
from app.deduction_policy import (
    lead_statement_filter, require_lead_statement,
    ACTING_GSM_DEDUCTION_SCOPE, SUPERVISOR_DEDUCTION_SCOPE, can_review_statement_upgrade, checked_upgrade_reviewer,
)
from app.role_constants import FRONTLINE_CODES
from app.database.connection import FILE_DIR, get_db
from app.v2_models import Attraction, DeductionLevel, DeductionFollowUp, DeductionMaterialJob, DeductionOriginalUpgrade, DeductionUpgradeNoticeDismissal, DeductionUpgradeRequest, DeductionUpgradeTransfer, DeductionRecord, DeductionType, Employee, Role, StoredFile, UserAccount
from app.role_constants import LEADER_CODES
from app.services.organization import current_group_for_employee
from app.services.identity import duty_code_at, scoring_category
from app.upload_storage import remove_upload_file
from app.services.audit import DEDUCTION_MATERIAL_SUPPLEMENT_ACTION, DEDUCTION_RESTORE_ACTION, write_audit
from app.services.deduction_dates import DATE_CORRECTION_ACTION, checked_effective_date, correction_plan, selectable_deduction_levels
from app.services.original_deduction_upgrade import (
    can_upgrade_original, check_original_upgrade, checked_original_reference, deduction_event_check,
    ensure_deduction_months_open, event_record_summary, original_upgrade_preview, related_pair_work,
    reject_original_reference, require_gsm_standalone_correction, restore_event_check, verify_deduction_event_check,
)
from app.services.attendance import loa_excludes_month
from app.services.warning_escalation import used_as_prior_warning
from app.deduction_materials import (
    PDF_HIGH_QUALITY_OPTIMIZATION_THRESHOLD, create_pdf_placeholder, duplicate_deduction_material_id,
    queue_photo_material_job, stage_pdf_material, stage_photo_materials,
)
from app.date_utils import add_calendar_months, parse_iso_date, subtract_calendar_months
from app.deduction_policy import (
    DECISION_DATED_ISSUER_CODES,
    DECISION_DATED_LEVEL_CODES,
    DEDUCTION_LEVEL_ORDER,
    GSM_CORRECTION_LEVEL_CODES,
    REPEAT_CONTROLLED_DEDUCTION_CODES,
    direct_only_deduction_user,
    deduction_counts_for_score,
    deduction_level_label,
    is_intern,
    ensure_deduction_type_allowed,
    statement_upgrade_candidate,
    statement_upgrade_reviewer_options,
    upgrade_type_codes,
)
from app.access_policy import (
    FULL_DEDUCTION_PERMISSIONS,
    HR_PERFORMANCE_REGISTER,
    MATERIAL_COLLABORATOR_CODES,
    PERFORMANCE_DEDUCTION_PERMISSIONS,
    ensure_enabled_frontline_target,
    ensure_enabled_scored_target,
    ensure_operational_target_scope,
    ensure_supervisor_target_allowed,
    ensure_scoped_hr_employee,
    scoped_hr_attraction_ids,
    void_operator_snapshot,
)
from app.http_utils import client_ip
from app.record_payloads import lead_statement_payload, deduction_follow_up_payload, deduction_payload, deduction_payloads
from app.month_closure import ensure_employee_score_months_open, ensure_month_open
from app.idempotency import (
    existing_submission,
    normalize_request_key,
    remember_submission,
    submission_payload_digest,
)
from app.data_cache import invalidate_data_caches
from app.material_policy import can_supplement_deduction_material, pending_material_conflict, raise_pending_material_conflict
from app.organization_queries import search_employee_targets

router = APIRouter()
MAX_STATEMENT_REFERENCE = 10**18 - 1


class OriginalUpgradeSubmission(BaseModel):
    level_id: int = Field(gt=0, strict=True)
    confirmation: str = Field(min_length=64, max_length=64)
    mod_name: str = Field(max_length=100)
    mod_confirmed_on: str = Field(max_length=10)
    reason: str = Field(max_length=500)


class EffectiveDateCorrection(BaseModel):
    effective_on: str = Field(min_length=10, max_length=10)
    confirmation: str = Field(min_length=64, max_length=64)
    reason: str = Field(max_length=500)


def ensure_repeat_follow_up(
    db: Session,
    user: V2User,
    employee: Employee,
    deduction_type: DeductionType,
    occurred_on: str,
    repeat_context: dict,
) -> DeductionFollowUp | None:
    if not repeat_context.get("has_repeat") or user.role.code not in LEADER_CODES:
        return None
    row = db.query(DeductionFollowUp).filter_by(
        supervisor_id=user.id,
        employee_id=employee.id,
        deduction_type_id=deduction_type.id,
        occurred_on=occurred_on,
    ).first()
    if row:
        return row
    row = DeductionFollowUp(
        supervisor_id=user.id,
        supervisor_name=user.name,
        employee_id=employee.id,
        employee_no=employee.employee_no,
        employee_name=employee.name,
        deduction_type_id=deduction_type.id,
        deduction_type_name=scoring_config.category(db,'deduction','all',deduction_type.code,occurred_on).get('name',deduction_type.name),
        occurred_on=occurred_on,
        previous_record_ids=json.dumps([item["id"] for item in repeat_context["previous_records"]]),
        status="pending",
    )
    db.add(row)
    db.flush()
    write_audit(
        db,
        user.employee,
        "生成重复处分跟进",
        "deduction_follow_up",
        row.id,
        after=deduction_follow_up_payload(row),
    )
    return row


def attendance_repeat_context(db: Session, employee_id: int, deduction_type: DeductionType, occurred_on: str, user: V2User) -> dict:
    if not scoring_config.repeats(db, deduction_type, occurred_on):
        return {"has_repeat": False, "blocked": False, "requires_confirmation": False, "previous_records": []}
    event_date = parse_iso_date(occurred_on, "事件日期")
    window_start = subtract_calendar_months(event_date, 3).isoformat()
    window_end = add_calendar_months(event_date, 3).isoformat()
    rows = (
        db.query(DeductionRecord)
        .join(DeductionType, DeductionType.id == DeductionRecord.deduction_type_id)
        .filter(
            DeductionRecord.employee_id == employee_id,
            DeductionType.code.in_(scoring_config.repeat_codes(db, deduction_type, occurred_on)),
            DeductionRecord.status == "active",
            DeductionRecord.deduction_level_id.in_(db.query(DeductionLevel.id).filter(DeductionLevel.code == "STATEMENT")),
            DeductionRecord.upgrade_role.is_(None), DeductionRecord.upgrade_request_id.is_(None),
            or_(DeductionRecord.upgrade_state.is_(None), DeductionRecord.upgrade_state == "eligible"),
            DeductionRecord.legacy_upgrade_excluded.is_(False),
            DeductionRecord.incident_date >= window_start,
            DeductionRecord.incident_date <= window_end,
        )
        .order_by(DeductionRecord.incident_date.desc(), DeductionRecord.id.desc())
        .all()
    )
    if not rows:
        return {
            "has_repeat": False,
            "blocked": False,
            "requires_confirmation": False,
            "window_start": window_start,
            "window_end": window_end,
            "previous_records": [],
        }
    minimum_code = "MEMO"
    minimum_level = db.query(DeductionLevel).filter(DeductionLevel.code == minimum_code, DeductionLevel.active.is_(True)).one()
    direct_only = direct_only_deduction_user(user)
    history = [
        {
            "id": row.id,
            "occurred_on": row.incident_date,
            "deduction_type": row.deduction_type_name,
            "deduction_level": row.deduction_level_name,
            "points": float(row.points),
        }
        for row in rows
    ]
    category_name = "违规病假" if deduction_type.code == "SICK_LEAVE_VIOLATION" else "考勤"
    message = (
        f"此员工在3个月内已有未用于升级的同类{category_name}声明，请将两张声明提交升级工单，由经理确认实际开具的备忘录或一级警告。"
    )
    return {
        "has_repeat": True,
        "blocked": direct_only,
        "requires_confirmation": not direct_only,
        "window_start": window_start,
        "window_end": window_end,
        "message": message,
        "minimum_level_id": minimum_level.id,
        "minimum_level_code": minimum_level.code,
        "minimum_level_name": minimum_level.name,
        "previous_records": history,
    }


def deduction_upgrade_payload(db: Session, row: DeductionUpgradeRequest, *, include_details: bool = True) -> dict:
    first = db.get(DeductionRecord, row.first_deduction_id)
    second = db.get(DeductionRecord, row.second_deduction_id)
    result = db.get(DeductionRecord, row.result_deduction_id) if row.result_deduction_id else None
    transfer_rows = db.query(DeductionUpgradeTransfer).filter_by(request_id=row.id).order_by(DeductionUpgradeTransfer.created_at.asc()).all()
    awaiting_reviewer = upgrade_waits_for_reviewer(row, second)
    payload = {
        "id": row.id,
        "record_type": "deduction_upgrade",
        "employee_id": row.employee_id,
        "employee_name": first.employee_name if first else "",
        "employee_no": first.employee_no if first else "",
        "deduction_type": second.deduction_type_name if second else "",
        "second_type_id": second.deduction_type_id if second else None,
        "status": row.status,
        "status_name": upgrade_work_status_name(row, second),
        "awaiting_reviewer": awaiting_reviewer,
        "reviewer_id": row.reviewer_id,
        "reviewer_name": row.reviewer_name,
        "submitted_by": row.submitted_by_name,
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S"),
        "handling_note": row.handling_note or "",
        "resolved_by_name": row.resolved_by_name or "",
        "resolved_at": row.resolved_at.strftime("%Y-%m-%d %H:%M:%S") if row.resolved_at else "",
        "result_level": result.deduction_level_name if result else "",
        "is_intern": bool(second and is_intern(second.employee_type_snapshot)),
        "result_points": float(result.points) if result else 0,
        "transfers": [{"from_name": item.from_reviewer_name, "to_name": item.to_reviewer_name, "reason": item.reason, "created_at": item.created_at.strftime("%Y-%m-%d %H:%M:%S")} for item in transfer_rows],
    }
    if include_details:
        try:
            minimum = scoring_config.validate_statement_upgrade_pair(db, second, row.first_deduction_id) if second and row.status in {"pending","awaiting_material"} else None
            payload["minimum_level_id"] = minimum.id if minimum else None
            payload["minimum_level_name"] = minimum.name if minimum else ""
        except HTTPException as exc:
            payload["minimum_level_error"] = str(exc.detail)
        payload["reviewer_available"] = reviewer_available(db, row.reviewer_id)
        payload["first_record"] = deduction_payload(first) if first else None
        payload["second_record"] = deduction_payload(second) if second else None
    return payload


def lead_upgrade_receipt(db, work, second):
    source = {"id": second.id, "status": second.status, "material_status": second.material_status}
    if db.query(DeductionRecord.id).filter(DeductionRecord.id == second.id, lead_statement_filter()).first():
        source.update(deduction_month=second.deduction_month, document_url=deduction_payload(second)["document_url"])
    return {"id": work.id, "employee_name": second.employee_name, "employee_no": second.employee_no,
            "status": work.status, "status_name": upgrade_work_status_name(work, second),
            "second_record": source,
            "awaiting_reviewer": upgrade_waits_for_reviewer(work, second),
            "reviewer_available": reviewer_available(db, work.reviewer_id),
            "reviewer_id": work.reviewer_id, "reviewer_name": work.reviewer_name}


def resolve_deduction_target(db: Session, user: V2User, employee_id: int, occurred_on: str) -> tuple[Employee, Role, str]:
    """Validate the deduction target and return it with the permission scope label."""
    target, target_role = ensure_enabled_scored_target(db, employee_id, "扣分")
    if user.base_role.code == "ADMIN" or HR_PERFORMANCE_REGISTER not in user.permissions:
        ensure_scoped_hr_employee(db, user, target)
    if scoring_category(target_role) == "supervisor":
        ensure_supervisor_target_allowed(db, user, target, occurred_on, "扣分")
        return target, target_role, ACTING_GSM_DEDUCTION_SCOPE if user.has_role("AM") else SUPERVISOR_DEDUCTION_SCOPE
    ensure_operational_target_scope(user, target)
    if FULL_DEDUCTION_PERMISSIONS & user.permissions:
        return target, target_role, "所有CM/TR"
    if "DEDUCTION_DIRECT" in user.permissions:
        return target, target_role, "所有CM/TR（仅声明）"
    raise HTTPException(403, "没有扣分权限")


@router.get("/deductions/event-check")
def check_deduction_event(
    employee_id: int, occurred_on: str, original_statement_id: int | None = Query(None, gt=0, le=MAX_STATEMENT_REFERENCE),
    db: Session = Depends(get_db), user: V2User = Depends(require_permissions("DECLARATION_STATS_VIEW")),
):
    day = parse_iso_date(occurred_on, "事件日期")
    resolve_deduction_target(db, user, employee_id, day.isoformat())
    if original_statement_id is not None:
        row = checked_original_reference(db, employee_id, original_statement_id, user)
        return {"same_original": True, "records": [event_record_summary(row)]}
    return {"same_original": False, **deduction_event_check(db, employee_id, day.isoformat(), statements_only=user.role.code in LEADER_CODES)}


@router.get("/deduction-targets")
def deduction_targets(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    if not ({"DEDUCTION_ALL", "DEDUCTION_DIRECT"} & user.permissions):
        raise HTTPException(403, "没有扣分权限")
    allowed = scoped_hr_attraction_ids(db, user)
    return search_employee_targets(db, allowed_circles=allowed, limit=500)["items"]


@router.get("/deductions/attendance-repeat-check")
def check_attendance_repeat(
    employee_id: int,
    deduction_type_id: int,
    occurred_on: str,
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    parse_iso_date(occurred_on, "事件日期")
    target, target_role, _scope = resolve_deduction_target(db, user, employee_id, occurred_on)
    target_circle = db.get(Attraction, target.attraction_id) if target.attraction_id else None
    if not target_circle or not target_circle.active or not target_circle.employee_circle:
        raise HTTPException(400, "被扣分员工未配置有效景点圈")
    ensure_month_open(db, occurred_on[:7], target_circle.id, "生成重复处分跟进")
    deduction_type = db.get(DeductionType, deduction_type_id)
    if not deduction_type or not deduction_type.active:
        raise HTTPException(400, "扣分类型无效")
    ensure_deduction_type_allowed(user, deduction_type, db, occurred_on)
    result = attendance_repeat_context(db, employee_id, deduction_type, occurred_on, user)
    if result["has_repeat"] and user.role.code in LEADER_CODES:
        follow_up = ensure_repeat_follow_up(db, user, target, deduction_type, occurred_on, result)
        db.commit()
        result["follow_up_id"] = follow_up.id if follow_up else None
    result.update({"employee_id": target.id, "employee_name": target.name, "deduction_type_id": deduction_type.id, "deduction_type_name": deduction_type.name})
    return result


def _deduction_entry_details(db, user, employee_id, deduction_type_id, deduction_level_id, occurred_on, original_statement_id=None):
    target, target_role, scope = resolve_deduction_target(db, user, employee_id, occurred_on)
    reject_original_reference(db, target.id, original_statement_id, user)
    circle = db.get(Attraction, target.attraction_id) if target.attraction_id else None
    if not circle or not circle.active or not circle.employee_circle:
        raise HTTPException(400, "被扣分员工未配置有效景点圈")
    level = db.get(DeductionLevel, deduction_level_id)
    deduction_type = db.get(DeductionType, deduction_type_id)
    if not level or not level.active or not deduction_type or not deduction_type.active:
        raise HTTPException(400, "扣分类型或等级无效")
    ensure_deduction_type_allowed(user, deduction_type, db, occurred_on)
    if direct_only_deduction_user(user) and level.code != "STATEMENT":
        raise HTTPException(403, "TA主管、主管只能登记声明1分")
    return target, target_role, scope, circle, level, deduction_type


def _select_entry_effective_date(db, user, target, level, incident, effective_on, registered_day):
    if level.code not in selectable_deduction_levels(db, user):
        raise HTTPException(403, "当前账号不能选择此处分等级的扣分生效日")
    effective = checked_effective_date(effective_on, incident, registered_day)
    ensure_employee_score_months_open(db, target.id, target.attraction_id, (effective[:7],), "新增扣分")
    return effective


def _entry_effective_date_preview(db, user, target, level, deduction_type, incident, effective, policy, points):
    month = effective[:7]
    excluded = loa_excludes_month(db, target.id, month)
    preview = {"effective_on": effective, "month": month, "points": 0.0 if excluded else float(points),
               "loa_excluded": excluded}
    confirmation = submission_payload_digest([
        user.id, target.id, target.attraction_id, target.employee_type, level.id, deduction_type.id,
        incident, policy, str(points), preview,
    ])
    return {**preview, "confirmation": confirmation}


def _entry_preview_changed():
    return HTTPException(409, detail={"code": "DEDUCTION_ENTRY_PREVIEW_CHANGED",
                                      "message": "计分预览已变化，请重新核对并确认提交。"})


@router.get("/deductions/effective-date-preview")
def preview_deduction_entry_date(
    employee_id: int, deduction_type_id: int, deduction_level_id: int, occurred_on: str, effective_on: str,
    db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    incident = parse_iso_date(occurred_on, "事件日期").isoformat()
    target, _, _, _, level, deduction_type = _deduction_entry_details(db, user, employee_id, deduction_type_id, deduction_level_id, incident)
    effective = _select_entry_effective_date(db, user, target, level, incident, effective_on, datetime.now().date())
    policy = scoring_config.deduction_snapshot(db, deduction_type, incident)
    points = scoring_config.deduction_points(db, deduction_type, level, incident, policy)
    return _entry_effective_date_preview(db, user, target, level, deduction_type, incident, effective, policy, points)


@router.post("/deductions")
async def create_deduction(
    request: Request,
    employee_id: int = Form(...),
    deduction_type_id: int = Form(...),
    deduction_level_id: int = Form(...),
    occurred_on: str = Form(...),
    description: str = Form(...),
    effective_on: str | None = Form(None, max_length=10),
    effective_date_confirmation: str | None = Form(None, min_length=64, max_length=64),
    repeat_confirmed: bool = Form(False),
    original_statement_id: int | None = Form(None, gt=0, le=MAX_STATEMENT_REFERENCE),
    different_event_reason: str = Form("", max_length=500),
    event_confirmation: str | None = Form(None, min_length=64, max_length=64),
    idempotency_key: str | None = Form(None),
    document: UploadFile | None = File(None),
    document_images: list[UploadFile] | None = File(None),
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    different_event_reason = different_event_reason.strip()
    request_key = normalize_request_key(idempotency_key)
    payload_digest = submission_payload_digest(
        {
            "employee_id": int(employee_id),
            "deduction_type_id": int(deduction_type_id),
            "deduction_level_id": int(deduction_level_id),
            "occurred_on": occurred_on.strip(),
            "description": description.strip(),
            "repeat_confirmed": bool(repeat_confirmed),
            **({"effective_on": effective_on} if effective_on is not None else {}),
            **({"original_statement_id": original_statement_id} if original_statement_id is not None else {}),
            **({"different_event_reason": different_event_reason} if different_event_reason else {}),
        }
    )
    duplicate_row = existing_submission(db, user.id, "deduction", request_key, DeductionRecord, payload_digest)
    if duplicate_row:
        require_lead_statement(db, user, duplicate_row)
        record = deduction_payload(duplicate_row)
        return {"ok": True, "record": lead_statement_payload(record) if user.role.code in LEADER_CODES else record, "duplicate": True}
    occurred_on = parse_iso_date(occurred_on, "事件日期").isoformat()
    target, target_role, scope, target_circle, level, deduction_type = _deduction_entry_details(
        db, user, employee_id, deduction_type_id, deduction_level_id, occurred_on, original_statement_id,
    )
    uses_registration_date = level.code in DECISION_DATED_LEVEL_CODES and (
        user.role.code in DECISION_DATED_ISSUER_CODES or HR_PERFORMANCE_REGISTER in user.permissions
    )
    explicit_date = effective_on is not None
    registered_at = datetime.now() if uses_registration_date or explicit_date else None
    if explicit_date:
        effective_on = _select_entry_effective_date(db, user, target, level, occurred_on, effective_on, registered_at.date())
        if not effective_date_confirmation:
            raise _entry_preview_changed()
    else:
        effective_on = registered_at.date().isoformat() if registered_at else occurred_on
        ensure_month_open(db, effective_on[:7], target_circle.id, "新增扣分")
    deduction_month = effective_on[:7]
    existing_pending_material = pending_material_conflict(
        db,
        employee_id=target.id,
        deduction_type_id=deduction_type.id,
        deduction_level_id=level.id,
        occurred_on=occurred_on,
    )
    if existing_pending_material:
        raise_pending_material_conflict(existing_pending_material, user)
    photo_mode = bool([item for item in (document_images or []) if item and item.filename])
    pdf_mode = bool(document and document.filename)
    repeat_context = {"has_repeat": False, "blocked": False, "requires_confirmation": False, "previous_records": []}
    if target_role.code in FRONTLINE_CODES and level.code == "STATEMENT" and (photo_mode or pdf_mode):
        if scoring_config.repeats(db, deduction_type, occurred_on):
            if statement_upgrade_candidate(db, employee_id, deduction_type.id, occurred_on):
                raise HTTPException(409, "三个月内已有可升级同类声明，请通过声明升级工单提交")
        else:
            repeat_context = attendance_repeat_context(db, employee_id, deduction_type, occurred_on, user)
    if repeat_context["has_repeat"]:
        if repeat_context["blocked"]:
            raise HTTPException(409, detail={"code": "ATTENDANCE_REPEAT_BLOCKED", **repeat_context})
        if not repeat_confirmed:
            raise HTTPException(409, detail={"code": "ATTENDANCE_REPEAT_CONFIRMATION_REQUIRED", **repeat_context})
        minimum_rank = DEDUCTION_LEVEL_ORDER.get(repeat_context["minimum_level_code"], 0)
        if DEDUCTION_LEVEL_ORDER.get(level.code, 0) < minimum_rank:
            raise HTTPException(400, f"3个月内已有同类型处分，本次最低必须选择{repeat_context['minimum_level_name']}")
    description = description.strip()
    if not description:
        raise HTTPException(400, "事件说明必填")
    file_row = None
    source_rows: list[StoredFile] = []
    needs_pdf_processing = False
    if pdf_mode and photo_mode:
        raise HTTPException(400, "请在上传PDF和照片材料中选择一种方式")
    # A record without materials is a collaboration draft: it is visible in
    # supervisor to-dos but deliberately has no score and no repeat/escalation
    # effect until the material is supplied successfully.
    if not pdf_mode and not photo_mode:
        repeat_context = {"has_repeat": False, "blocked": False, "requires_confirmation": False, "previous_records": []}
    try:
        if photo_mode:
            source_rows = await stage_photo_materials(db, list(document_images or []), user.id)
            file_row = create_pdf_placeholder(db, user.id)
        elif pdf_mode:
            file_row = await stage_pdf_material(db, document, user.id)
            needs_pdf_processing = file_row.file_size > PDF_HIGH_QUALITY_OPTIMIZATION_THRESHOLD
            if needs_pdf_processing:
                file_row.status = "processing_source"
                source_rows = [file_row]
                file_row = create_pdf_placeholder(db, user.id)
            else:
                # A small, validated PDF is immediately usable.  Keep its
                # source row active instead of leaving an inaccessible
                # processing-source file behind.
                file_row.status = "active"
        else:
            file_row = create_pdf_placeholder(db, user.id)
            file_row.original_filename = "待补充声明材料.pdf"
            file_row.status = "pending_material"
        # Staging has acquired SQLite's write lock. Recheck in the same transaction as the deduction.
        if explicit_date:
            user = revalidate_user(db, request)
            db.refresh(target)
            db.refresh(level)
            db.refresh(deduction_type)
            target, target_role, scope, _, level, deduction_type = _deduction_entry_details(
                db, user, employee_id, deduction_type_id, deduction_level_id, occurred_on, original_statement_id,
            )
            _select_entry_effective_date(db, user, target, level, occurred_on, effective_on, registered_at.date())
        policy = scoring_config.deduction_snapshot(db, deduction_type, occurred_on)
        points = scoring_config.deduction_points(db, deduction_type, level, occurred_on, policy)
        if explicit_date:
            preview = _entry_effective_date_preview(db, user, target, level, deduction_type, occurred_on, effective_on, policy, points)
            if effective_date_confirmation != preview["confirmation"]:
                raise _entry_preview_changed()
        verify_deduction_event_check(db, target.id, occurred_on, event_confirmation, different_event_reason, statements_only=user.role.code in LEADER_CODES)
        group = current_group_for_employee(db, target.id)
        row = DeductionRecord(
            employee_id=target.id,
            employee_no=target.employee_no,
            employee_name=target.name,
            employee_role_snapshot=target_role.name,
            employee_type_snapshot=target.employee_type,
            employee_group_id_snapshot=group.id if group else None,
            attraction_id_snapshot=target.attraction_id,
            deduction_type_id=deduction_type.id,
            deduction_type_name=policy.get("name", deduction_type.name),
            deduction_level_id=level.id,
            deduction_level_name=deduction_level_label(level, target.employee_type),
            points=points,
            scoring_policy_json=scoring_config.dump(policy),
            occurred_on=effective_on,
            incident_on=occurred_on if uses_registration_date or explicit_date else None,
            deduction_month=deduction_month,
            submitted_at=registered_at,
            description=description,
            document_file_id=file_row.id,
            submitter_id=user.id,
            submitter_name=user.name,
            submitter_role_snapshot=user.role.name,
            submitter_role_code_snapshot=user.role.code,
            submitter_base_role_code_snapshot=user.base_role.code,
            employee_acting_duty_code=duty_code_at(db, target.id, occurred_on),
            permission_scope_snapshot=scope,
            status="material_processing" if (photo_mode or needs_pdf_processing) else ("active" if pdf_mode else "pending_material"),
            material_status="processing" if (photo_mode or needs_pdf_processing) else ("ready" if pdf_mode else "missing"),
            material_source_type="photos" if photo_mode else ("pdf" if pdf_mode else "later"),
        )
        db.add(row)
        db.flush()
        if row.status == "active":
            duplicate_id = duplicate_deduction_material_id(db, row, file_row, active_restored_only=True)
            if duplicate_id is not None:
                existing = db.get(DeductionRecord, duplicate_id)
                raise HTTPException(409, {
                    "code": "SAME_DEDUCTION_EVENT",
                    "message": "同一份材料已用于还原后的有效记录，请打开原单处理。",
                    "record": event_record_summary(existing),
                })
            if scoring_config.validate_material_repeat(db, row) and not repeat_confirmed:
                raise HTTPException(409, "同类处分记录已变化，请刷新后确认重复处分及升级级别")
        if photo_mode or needs_pdf_processing:
            queue_photo_material_job(db, row, file_row, source_rows, mode="pdf_compress" if needs_pdf_processing else "deduction")
        elif level.code != "STATEMENT" and row.status == "active":
            follow_ups = db.query(DeductionFollowUp).filter_by(
                employee_id=target.id,
                deduction_type_id=deduction_type.id,
                occurred_on=occurred_on,
                status="pending",
            ).all()
            for follow_up in follow_ups:
                follow_up.status = "issued"
                follow_up.issued_deduction_id = row.id
                follow_up.issued_by = user.id
                follow_up.issued_by_name = user.name
                follow_up.issued_at = datetime.now()
        remember_submission(db, user.id, "deduction", request_key, row.id, payload_digest)
        audit_after = deduction_payload(row)
        if different_event_reason:
            audit_after["different_event_reason"] = different_event_reason
        if repeat_context["has_repeat"]:
            audit_after["repeat_warning_acknowledged"] = True
            audit_after["repeat_reference_ids"] = [item["id"] for item in repeat_context["previous_records"]]
            audit_after["minimum_level_name"] = repeat_context["minimum_level_name"]
        write_audit(db, user.employee, "登记扣分", "deduction", row.id, after=audit_after, ip_address=client_ip(request))
        db.commit()
    except IntegrityError:
        db.rollback()
        remove_upload_file(file_row)
        for source_row in source_rows:
            remove_upload_file(source_row)
        duplicate_row = existing_submission(db, user.id, "deduction", request_key, DeductionRecord, payload_digest)
        if duplicate_row:
            require_lead_statement(db, user, duplicate_row)
            record = deduction_payload(duplicate_row)
            return {"ok": True, "record": lead_statement_payload(record) if user.role.code in LEADER_CODES else record, "duplicate": True}
        raise
    except Exception:
        db.rollback()
        remove_upload_file(file_row)
        for source_row in source_rows:
            remove_upload_file(source_row)
        raise
    invalidate_data_caches()
    return {"ok": True, "record": deduction_payload(row)}


@router.get("/deduction-upgrades/preview")
def deduction_upgrade_preview(employee_id: int, deduction_type_id: int, occurred_on: str, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    if not (PERFORMANCE_DEDUCTION_PERMISSIONS & user.permissions):
        raise HTTPException(403, "没有声明升级登记权限")
    parse_iso_date(occurred_on, "事件日期")
    target, _role = ensure_enabled_frontline_target(db, employee_id, "扣分")
    deduction_type = db.get(DeductionType, deduction_type_id)
    statement = db.query(DeductionLevel).filter_by(code="STATEMENT", active=True).first()
    if deduction_type and statement:
        existing_pending_material = pending_material_conflict(
            db,
            employee_id=target.id,
            deduction_type_id=deduction_type.id,
            deduction_level_id=statement.id,
            occurred_on=occurred_on,
        )
        if existing_pending_material:
            raise_pending_material_conflict(existing_pending_material, user)
    if not deduction_type or not deduction_type.active or not scoring_config.repeats(db, deduction_type, occurred_on):
        return {"eligible": False}
    first = statement_upgrade_candidate(db, target.id, deduction_type.id, occurred_on)
    if not first:
        return {"eligible": False}
    probe = DeductionRecord(employee_id=target.id, deduction_type_id=deduction_type.id, occurred_on=occurred_on,
        scoring_policy_json=scoring_config.dump(scoring_config.deduction_snapshot(db, deduction_type, occurred_on)))
    minimum = scoring_config.validate_statement_upgrade_pair(db, probe, first.id)
    reviewers = statement_upgrade_reviewer_options(db)
    return {"eligible": True, "first_record": deduction_payload(first), "reviewers": reviewers,
            "minimum_level_id": minimum.id, "minimum_level_name": minimum.name,
            "default_reviewer_id": user.id if any(r["id"] == user.id for r in reviewers) else None}


@router.post("/deduction-upgrades")
async def create_deduction_upgrade(
    request: Request,
    employee_id: int = Form(...),
    deduction_type_id: int = Form(...),
    occurred_on: str = Form(...),
    description: str = Form(...),
    reviewer_id: int = Form(...),
    original_statement_id: int | None = Form(None, gt=0, le=MAX_STATEMENT_REFERENCE),
    different_event_reason: str = Form("", max_length=500),
    event_confirmation: str | None = Form(None, min_length=64, max_length=64),
    document: UploadFile | None = File(None),
    document_images: list[UploadFile] | None = File(None),
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    if not (PERFORMANCE_DEDUCTION_PERMISSIONS & user.permissions):
        raise HTTPException(403, "没有声明升级登记权限")
    parse_iso_date(occurred_on, "事件日期")
    description = description.strip()
    if not description:
        raise HTTPException(400, "事件说明必填")
    target, target_role = ensure_enabled_frontline_target(db, employee_id, "扣分")
    if user.base_role.code == "ADMIN" or HR_PERFORMANCE_REGISTER not in user.permissions:
        ensure_scoped_hr_employee(db, user, target)
    reject_original_reference(db, target.id, original_statement_id, user)
    different_event_reason = different_event_reason.strip()
    event_context = {"different_event_reason": different_event_reason} if different_event_reason else {}
    target_circle = db.get(Attraction, target.attraction_id) if target.attraction_id else None
    if not target_circle or not target_circle.active or not target_circle.employee_circle:
        raise HTTPException(400, "被扣分员工未配置有效景点圈")
    ensure_month_open(db, occurred_on[:7], target_circle.id, "提交声明升级工单")
    deduction_type = db.get(DeductionType, deduction_type_id)
    statement = db.query(DeductionLevel).filter_by(code="STATEMENT", active=True).first()
    if not deduction_type or not scoring_config.repeats(db, deduction_type, occurred_on) or not statement:
        raise HTTPException(400, "该扣分类型不支持声明升级")
    ensure_deduction_type_allowed(user, deduction_type, db, occurred_on)
    existing_pending_material = pending_material_conflict(
        db,
        employee_id=target.id,
        deduction_type_id=deduction_type.id,
        deduction_level_id=statement.id,
        occurred_on=occurred_on,
    )
    if existing_pending_material:
        raise_pending_material_conflict(existing_pending_material, user)
    checked_upgrade_reviewer(db, reviewer_id)
    photo_mode = bool([item for item in (document_images or []) if item and item.filename])
    pdf_mode = bool(document and document.filename)
    if pdf_mode and photo_mode:
        raise HTTPException(400, "请在上传PDF和照片材料中选择一种方式")
    if not pdf_mode and not photo_mode:
        raise HTTPException(400, "请上传PDF，或拍照/从相册选择声明材料")
    first = statement_upgrade_candidate(db, target.id, deduction_type.id, occurred_on)
    if not first:
        raise HTTPException(409, "三个月内不存在可升级的同类声明，请按普通声明登记")
    claimed = db.execute(
        update(DeductionRecord)
        .where(DeductionRecord.id == first.id, DeductionRecord.status == "active",
               DeductionRecord.deduction_level_id == statement.id,
               or_(DeductionRecord.upgrade_state.is_(None), DeductionRecord.upgrade_state == "eligible"))
        .values(upgrade_state="material_processing" if photo_mode else "pending", upgrade_role="source_first")
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "该历史声明已被其他工单使用，请刷新后重试")
    try:
        verify_deduction_event_check(db, target.id, occurred_on, event_confirmation, different_event_reason, statements_only=user.role.code in LEADER_CODES)
        reviewer = checked_upgrade_reviewer(db, reviewer_id)
        probe = DeductionRecord(employee_id=target.id, deduction_type_id=deduction_type.id, occurred_on=occurred_on,
            scoring_policy_json=scoring_config.dump(scoring_config.deduction_snapshot(db, deduction_type, occurred_on)))
        scoring_config.validate_statement_upgrade_pair(db, probe, first.id)
    except Exception:
        db.rollback()
        raise
    file_row = None
    source_rows: list[StoredFile] = []
    needs_pdf_processing = False
    try:
        if photo_mode:
            source_rows = await stage_photo_materials(db, list(document_images or []), user.id)
            file_row = create_pdf_placeholder(db, user.id)
        else:
            file_row = await stage_pdf_material(db, document, user.id)
            needs_pdf_processing = file_row.file_size > PDF_HIGH_QUALITY_OPTIMIZATION_THRESHOLD
            if needs_pdf_processing:
                file_row.status = "processing_source"
                source_rows = [file_row]
                file_row = create_pdf_placeholder(db, user.id)
            else:
                file_row.status = "active"
        group = current_group_for_employee(db, target.id)
        second = DeductionRecord(
        employee_id=target.id, employee_no=target.employee_no, employee_name=target.name,
        employee_role_snapshot=target_role.name, employee_type_snapshot=target.employee_type,
        employee_group_id_snapshot=group.id if group else None,
        attraction_id_snapshot=target.attraction_id, deduction_type_id=deduction_type.id,
        deduction_type_name=scoring_config.category(db,'deduction','all',deduction_type.code,occurred_on).get('name',deduction_type.name), deduction_level_id=statement.id,
        deduction_level_name=statement.name, points=Decimal("0"), scoring_policy_json=scoring_config.dump(scoring_config.deduction_snapshot(db, deduction_type, occurred_on)), occurred_on=occurred_on,
        deduction_month=occurred_on[:7], description=description, document_file_id=file_row.id,
        submitter_id=user.id, submitter_name=user.name, submitter_role_snapshot=user.role.name,
        permission_scope_snapshot="所有CM/TR（声明升级待审核）", status="material_processing" if (photo_mode or needs_pdf_processing) else "pending_upgrade",
        material_status="processing" if (photo_mode or needs_pdf_processing) else "ready", material_source_type="photos" if photo_mode else "pdf",
        upgrade_role="source_second", upgrade_state="material_processing" if (photo_mode or needs_pdf_processing) else "pending",
        )
        db.add(second)
        db.flush()
        if photo_mode or needs_pdf_processing:
            work = DeductionUpgradeRequest(employee_id=target.id, deduction_type_id=deduction_type.id,
                first_deduction_id=first.id, second_deduction_id=second.id,
                reviewer_id=reviewer.id, reviewer_name=reviewer.name,
                submitted_by=user.id, submitted_by_name=user.name, status="awaiting_material")
            db.add(work); db.flush()
            first.upgrade_request_id = second.upgrade_request_id = work.id
            queue_photo_material_job(db, second, file_row, source_rows, mode="upgrade_pdf_compress" if needs_pdf_processing else "upgrade", reviewer_id=reviewer.id, first_deduction_id=first.id)
            write_audit(db, user.employee, "提交声明升级材料", "deduction", second.id, after={"first_deduction_id": first.id, "reviewer": reviewer.name, "material_status": "processing", **event_context}, ip_address=client_ip(request))
            db.commit()
            invalidate_data_caches()
            return {"ok": True, "processing": True, "record": deduction_payload(second)}
        row = DeductionUpgradeRequest(
            employee_id=target.id, deduction_type_id=deduction_type.id, first_deduction_id=first.id,
            second_deduction_id=second.id, reviewer_id=reviewer.id, reviewer_name=reviewer.name,
            submitted_by=user.id, submitted_by_name=user.name, status="pending",
        )
        db.add(row)
        db.flush()
        first.upgrade_request_id = row.id
        second.upgrade_request_id = row.id
        write_audit(db, user.employee, "提交声明升级工单", "deduction_upgrade", row.id, after={"first_deduction_id": first.id, "second_deduction_id": second.id, "reviewer": reviewer.name, **event_context}, ip_address=client_ip(request))
        db.commit()
        invalidate_data_caches()
        return {"ok": True, "request": lead_upgrade_receipt(db, row, second) if user.role.code in LEADER_CODES else deduction_upgrade_payload(db, row)}
    except Exception:
        db.rollback()
        remove_upload_file(file_row)
        for source_row in source_rows:
            remove_upload_file(source_row)
        raise


def lock_upgrade_write(db: Session, user: V2User) -> V2User:
    actor_id, account_id = user.id, user.account.id
    reserve_writer(db)
    return reload_upgrade_operator(db, actor_id, account_id)


def reload_upgrade_operator(db: Session, actor_id: int, account_id: int) -> V2User:
    """Read the operator's current authority inside the write transaction."""
    account = db.get(UserAccount, account_id, populate_existing=True)
    employee = db.get(Employee, actor_id, populate_existing=True)
    if not account or not account.enabled or account.employee_id != actor_id or not employee or not employee.is_active:
        raise HTTPException(401, "账号不可用")
    # The operator's role or permissions can change while this write waits.
    return load_user_identity(db, employee, account)


def require_upgrade_reviewer(db: Session, user: V2User) -> None:
    if not can_review_statement_upgrade(user) or not reviewer_available(db, user.id):
        raise HTTPException(403, "仅有声明审核权限的在职GSM可处理升级工单")


def upgrade_outcome(db: Session, row: DeductionUpgradeRequest) -> dict:
    result = db.get(DeductionRecord, row.result_deduction_id) if row.result_deduction_id else None
    return {"id": row.id, "status": row.status, "resolved_by_name": row.resolved_by_name or "",
            "resolved_at": row.resolved_at.strftime("%Y-%m-%d %H:%M:%S") if row.resolved_at else "",
            "result_level": result.deduction_level_name if result else ""}


def assisted_upgrade_notices(db: Session, user: V2User):
    return db.query(DeductionUpgradeRequest).filter(
        DeductionUpgradeRequest.reviewer_id == user.id,
        DeductionUpgradeRequest.status.in_(("approved", "rejected", "reclassified")),
        DeductionUpgradeRequest.resolved_by != DeductionUpgradeRequest.reviewer_id,
    )


@router.get("/deduction-upgrades/pending")
def pending_deduction_upgrades(db: Session = Depends(get_db), user: V2User = Depends(current_user), mine_only: bool = False):
    require_upgrade_reviewer(db, user)
    pending = db.query(DeductionUpgradeRequest).filter(
        DeductionUpgradeRequest.status == "pending", DeductionUpgradeRequest.employee_id != user.id,
    )
    if mine_only:
        pending = pending.filter_by(reviewer_id=user.id)
    rows = pending.order_by(DeductionUpgradeRequest.created_at.desc()).all()
    notices = (assisted_upgrade_notices(db, user)
               .outerjoin(DeductionUpgradeNoticeDismissal, DeductionUpgradeNoticeDismissal.request_id == DeductionUpgradeRequest.id)
               .filter(DeductionUpgradeNoticeDismissal.request_id.is_(None))
               .order_by(DeductionUpgradeRequest.resolved_at.desc(), DeductionUpgradeRequest.id.desc()).all())
    return {"items": [deduction_upgrade_payload(db, row, include_details=not mine_only) for row in rows],
            "notices": [{**upgrade_outcome(db, row), "employee_name": db.get(Employee, row.employee_id).name} for row in notices]}


@router.post("/deduction-upgrades/{request_id}/dismiss-notice")
def dismiss_deduction_upgrade_notice(request_id: int, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    try:
        user = lock_upgrade_write(db, user)
        require_upgrade_reviewer(db, user)
        if not assisted_upgrade_notices(db, user).filter(DeductionUpgradeRequest.id == request_id).first():
            raise HTTPException(404, "协助处理提醒不存在")
        if not db.get(DeductionUpgradeNoticeDismissal, request_id):
            db.add(DeductionUpgradeNoticeDismissal(request_id=request_id))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"ok": True}


@router.get("/deduction-upgrades/recovery")
def upgrade_recovery_tasks(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    items = []
    if not ((PERFORMANCE_DEDUCTION_PERMISSIONS | {"SYSTEM_ADMIN"}) & user.permissions):
        return {"items": [], "reviewers": []}
    query = db.query(DeductionUpgradeRequest).join(DeductionRecord, DeductionRecord.id == DeductionUpgradeRequest.second_deduction_id).filter(
        DeductionUpgradeRequest.status.in_({"pending","awaiting_material"}))
    if user.role.code == "TA_GSM":
        query = query.filter(DeductionUpgradeRequest.status == "awaiting_material")
    if "SYSTEM_ADMIN" not in user.permissions:
        query = query.filter(or_(DeductionUpgradeRequest.submitted_by == user.id, DeductionRecord.submitter_id == user.id))
    for work in query.all():
        second = db.get(DeductionRecord, work.second_deduction_id)
        if can_recover(db, user, work, second) and (
            upgrade_waits_for_reviewer(work, second) or not reviewer_available(db, work.reviewer_id)
        ):
            if user.role.code in LEADER_CODES:
                items.append(lead_upgrade_receipt(db, work, second))
            else:
                items.append(deduction_upgrade_payload(db, work))
    return {"items": items, "reviewers": statement_upgrade_reviewer_options(db) if items else []}


@router.post("/deduction-upgrades/{request_id}/recover")
def recover_upgrade_reviewer(request_id: int, payload: dict, request: Request,
                             db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    try:
        user = lock_upgrade_write(db, user)
        work = db.get(DeductionUpgradeRequest, request_id, populate_existing=True)
        second = db.get(DeductionRecord, work.second_deduction_id) if work else None
        if not work or not can_recover(db, user, work, second):
            if user.role.code == "TA_GSM":
                raise HTTPException(403, "TA GSM仅可重新指派本人登记或发起的待材料工单")
            raise HTTPException(403, "仅原发起人、原声明登记人或系统管理员可以恢复此工单")
        awaiting_reviewer = upgrade_waits_for_reviewer(work, second)
        if work.status not in {"pending","awaiting_material"} or (not awaiting_reviewer and reviewer_available(db, work.reviewer_id)):
            raise HTTPException(409, "工单已处理或原审核经理仍有效，请刷新待办")
        if payload.get("expected_reviewer_id") != work.reviewer_id or payload.get("expected_status") != work.status:
            raise HTTPException(409, "工单状态或审核经理已变化，请刷新后重试")
        ensure_month_open(db, second.deduction_month, second.attraction_id_snapshot, "重新指派升级审核经理")
        reason = str(payload.get("reason") or "").strip()
        if not reason:
            raise HTTPException(400, "重新指派原因必填")
        try:
            target_id = int(payload.get("reviewer_id") or 0)
        except (TypeError, ValueError):
            raise HTTPException(400, "请选择有效审核经理")
        target = checked_upgrade_reviewer(db, target_id)
        old_id, old_name = work.reviewer_id, work.reviewer_name
        work.reviewer_id, work.reviewer_name = target.id, target.name
        if awaiting_reviewer:
            work.status = "pending"
            second.upgrade_state = "pending"
        # Keep the queued/failed conversion on the same declaration and work order.
        if second.material_job_id:
            job = db.get(DeductionMaterialJob, second.material_job_id)
            if job and job.mode in {"upgrade","upgrade_pdf_compress"}:
                job.reviewer_id = target.id
        db.add(DeductionUpgradeTransfer(request_id=work.id, from_reviewer_id=old_id, from_reviewer_name=old_name,
            to_reviewer_id=target.id, to_reviewer_name=target.name, reason="审核经理失效后重新指派："+reason))
        write_audit(db, user.employee, "重新指派失效升级审核经理", "deduction_upgrade", work.id,
            before={"reviewer_id":old_id,"reviewer_name":old_name},
            after={"reviewer_id":target.id,"reviewer_name":target.name,"reason":reason}, ip_address=client_ip(request))
        db.commit()
    except Exception:
        db.rollback(); raise
    invalidate_data_caches()
    return {"ok": True}


def pending_upgrade_for_review(db, user, request_id, payload, *, require_snapshot=False):
    require_upgrade_reviewer(db, user)
    row = db.get(DeductionUpgradeRequest, request_id, populate_existing=True)
    if row and row.employee_id == user.id:
        raise HTTPException(403, "不能处理本人的声明升级工单")
    if row and row.status in {"approved", "rejected", "reclassified"}:
        outcome = upgrade_outcome(db, row)
        conclusion = "审核通过" if row.status == "approved" else upgrade_work_status_name(row, None)
        if outcome["result_level"]:
            conclusion += f"，已开具{outcome['result_level']}"
        raise HTTPException(409, {"code": "UPGRADE_ALREADY_RESOLVED",
                                  "message": f"已由{outcome['resolved_by_name'] or '经理'}处理：{conclusion}", **outcome})
    if not row or row.status != "pending":
        raise HTTPException(404, "待审核工单不存在")
    # Older review screens have no pair snapshot. After a type correction they must refresh.
    if require_snapshot or row.handling_note or "expected_type_id" in payload or "expected_first_id" in payload:
        if (payload.get("expected_type_id") != row.deduction_type_id
                or payload.get("expected_first_id") != row.first_deduction_id):
            raise HTTPException(409, {"code": "UPGRADE_PAIR_CHANGED", "message": "声明类型或配对已变化，请重新核对工单"})
    return row


def check_upgrade_scoring_material(db, second):
    material = db.get(StoredFile, second.document_file_id)
    duplicate_id = duplicate_deduction_material_id(db, second, material, active_restored_only=True)
    if duplicate_id is not None:
        raise HTTPException(409, {
            "code": "UPGRADE_DUPLICATE_RESTORED_MATERIAL",
            "message": f"第二张声明材料已用于还原后的有效记录 #{duplicate_id}，不能再次计分",
            "record_id": duplicate_id,
        })


@router.patch("/deduction-upgrades/{request_id}/type")
def correct_upgrade_type(request_id: int, payload: dict, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    try:
        user = lock_upgrade_write(db, user)
        work = pending_upgrade_for_review(db, user, request_id, payload, require_snapshot=True)
        first = db.get(DeductionRecord, work.first_deduction_id)
        second = db.get(DeductionRecord, work.second_deduction_id)
        if (not first or not second or first.upgrade_request_id != work.id or second.upgrade_request_id != work.id
                or first.employee_id != work.employee_id or second.employee_id != work.employee_id
                or first.status != "active" or first.upgrade_role != "source_first"
                or second.upgrade_role != "source_second" or second.status != "pending_upgrade" or second.material_status != "ready"
                or second.deduction_type_id != work.deduction_type_id):
            raise HTTPException(409, "来源声明已变化，请刷新后核对")
        reason = _correction_reason(payload)
        type_id = payload.get("type_id")
        target = db.get(DeductionType, type_id) if type(type_id) is int else None
        if not target or not target.active or target.id == second.deduction_type_id:
            raise HTTPException(400, "请选择不同的有效处分类型")
        ensure_deduction_months_open(db, second, (second.deduction_month,), "修改升级声明类型")
        ensure_deduction_type_allowed(user, target, db, second.occurred_on)
        before = {"first_deduction_id": first.id, "type_id": second.deduction_type_id, "type_name": second.deduction_type_name}
        scoring_config.apply_corrected_deduction_type(db, second, target)
        first.upgrade_request_id, first.upgrade_role, first.upgrade_state = None, None, "eligible"
        db.flush()  # Include the released first statement in the normal pairing query.
        candidate = scoring_config.validate_material_repeat(db, second, allow_statement_upgrade=True)
        work.deduction_type_id = target.id
        work.handling_note = reason
        if candidate:
            work.first_deduction_id = candidate.id
            candidate.upgrade_request_id, candidate.upgrade_role, candidate.upgrade_state = work.id, "source_first", "pending"
            second.points = Decimal("0")
        else:
            check_upgrade_scoring_material(db, second)
            second.status = "active"
            second.upgrade_request_id, second.upgrade_role, second.upgrade_state = None, None, None
            work.status = "reclassified"
            work.resolved_by, work.resolved_by_name, work.resolved_at = user.id, user.name, datetime.now()
        after = {"type_id": target.id, "type_name": second.deduction_type_name, "second_deduction_id": second.id,
                 "matched_first_id": candidate.id if candidate else None, "status": work.status, "points": second.points}
        write_audit(db, user.employee, "更正升级工单第二张声明类型", "deduction_upgrade", work.id,
                    before=before, after=after, reason=reason, ip_address=client_ip(request))
        db.commit()
    except Exception:
        db.rollback()
        raise
    invalidate_data_caches()
    return {"ok": True, "request": deduction_upgrade_payload(db, work)}


@router.post("/deduction-upgrades/{request_id}/resolve")
def resolve_deduction_upgrade(request_id: int, payload: dict, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    try:
        user = lock_upgrade_write(db, user)
        row = pending_upgrade_for_review(db, user, request_id, payload)
        decision = str(payload.get("decision") or "")
        note = str(payload.get("handling_note") or "").strip()
        if not note:
            raise HTTPException(400, "处理说明必填")
        first, second = db.get(DeductionRecord, row.first_deduction_id), db.get(DeductionRecord, row.second_deduction_id)
        if not first or not second:
            raise HTTPException(409, "来源声明不存在")
        ensure_deduction_months_open(db, second, (second.deduction_month,), "处理声明升级工单")
        if decision not in {"approve", "reject"}:
            raise HTTPException(400, "无效处理结论")
        decided_at = datetime.now()
        effective_on = decided_at.date().isoformat()
        level = None
        if decision == "approve":
            level_id = int(payload.get("result_level_id") or 0)
            confirmed = bool(payload.get("issued_confirmed"))
            level = db.get(DeductionLevel, level_id)
            if not confirmed:
                raise HTTPException(400, "请先确认已完成真实备忘录或一级警告开具")
            if not level or level.code not in {"MEMO", "WARNING_1"}:
                raise HTTPException(400, "升级结果仅可选择备忘录或一级警告")
            scoring_config.validate_statement_upgrade_pair(db, second, first.id)
            if not level.active:
                raise HTTPException(409, "所选处分等级已停用，请刷新后重选")
            if effective_on[:7] != second.deduction_month:
                ensure_deduction_months_open(db, second, (effective_on[:7],), "开具声明升级处分")
            check_upgrade_scoring_material(db, second)
        claimed = db.execute(
            update(DeductionUpgradeRequest)
            .where(DeductionUpgradeRequest.id == row.id, DeductionUpgradeRequest.status == "pending")
            .values(status="approved" if decision == "approve" else "rejected")
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:
            raise HTTPException(404, "待审核工单不存在或已被处理")
        db.refresh(row)
        if decision == "reject":
            second.status, second.upgrade_state = "void", "rejected"
            second.void_reason = "声明升级审核不通过：" + note
            first.upgrade_request_id, first.upgrade_role, first.upgrade_state = None, None, "eligible"
            row.handling_note, row.resolved_by, row.resolved_by_name, row.resolved_at = note, user.id, user.name, decided_at
        else:
            placeholder = StoredFile(storage_key=f"system/no-document-{secrets.token_hex(12)}", original_filename="无需上传正式文书", extension=".none", mime_type="application/octet-stream", file_size=0, sha256="0" * 64, uploaded_by=user.id, status="not_required")
            db.add(placeholder)
            db.flush()
            result = DeductionRecord(
                employee_id=second.employee_id, employee_no=second.employee_no, employee_name=second.employee_name,
                employee_role_snapshot=second.employee_role_snapshot, employee_type_snapshot=second.employee_type_snapshot,
                employee_group_id_snapshot=second.employee_group_id_snapshot,
                attraction_id_snapshot=second.attraction_id_snapshot, deduction_type_id=second.deduction_type_id,
                deduction_type_name=second.deduction_type_name, deduction_level_id=level.id,
                deduction_level_name=deduction_level_label(level, second.employee_type_snapshot),
                points=scoring_config.stored_deduction_points(db, second, level), scoring_policy_json=second.scoring_policy_json,
                occurred_on=effective_on, incident_on=second.incident_date, deduction_month=effective_on[:7],
                description=note, document_file_id=placeholder.id, submitted_at=decided_at,
                submitter_id=user.id, submitter_name=user.name, submitter_role_snapshot=user.role.name,
                submitter_role_code_snapshot=user.role.code, submitter_base_role_code_snapshot=user.base_role.code,
                permission_scope_snapshot="声明升级审核", status="active", upgrade_role="result", upgrade_state="result",
            )
            db.add(result)
            db.flush()
            first.upgrade_role, first.upgrade_state = "source_first", "source_first"
            second.status, second.upgrade_role, second.upgrade_state = "active", "source_second", "source_second"
            row.result_level_id, row.result_deduction_id, row.handling_note, row.issued_confirmed = level.id, result.id, note, True
            row.resolved_by, row.resolved_by_name, row.resolved_at = user.id, user.name, decided_at
        write_audit(db, user.employee, "处理声明升级工单", "deduction_upgrade", row.id,
                    after={"decision": decision, "note": note, "reviewer_id": row.reviewer_id,
                           "resolved_by": row.resolved_by}, ip_address=client_ip(request))
        db.commit()
    except Exception:
        db.rollback()
        raise
    invalidate_data_caches()
    return {"ok": True, "request": deduction_upgrade_payload(db, row)}


@router.get("/deductions")
def list_deductions(month: str | None = None, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    if not ({"DEDUCTION_DIRECT", "DEDUCTION_ALL", "SYSTEM_ADMIN"} & user.permissions) and not user.delegated("entries","void"):
        raise HTTPException(403, "没有扣分查询权限")
    query = db.query(DeductionRecord)
    if user.role.code in LEADER_CODES:
        query = query.filter(lead_statement_filter())
    if "SYSTEM_ADMIN" not in user.permissions:
        query = query.filter(DeductionRecord.submitter_id == user.id)
    if user.base_role.code == "ADMIN" and user.admin_circles is not None:
        query = query.filter(DeductionRecord.attraction_id_snapshot.in_(user.admin_circles))
    if month:
        query = query.filter(DeductionRecord.deduction_month == month)
    items = deduction_payloads(db, query.order_by(DeductionRecord.submitted_at.desc()).limit(500).all())
    return [lead_statement_payload(item) for item in items] if user.role.code in LEADER_CODES else items


@router.get("/deductions/pending-materials")
def pending_deduction_materials(
    scope: str = "mine",
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    status: str = "",
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    """Shared material queue for LEAD and GSM collaboration.

    The default is the operator's own circle; the explicitly selected ``all``
    view preserves the agreed cross-circle support workflow.
    """
    if user.role.code not in MATERIAL_COLLABORATOR_CODES:
        raise HTTPException(403, "仅TA主管、主管、TA GSM或GSM可查看待补充材料")
    if scope not in {"mine", "all"}:
        raise HTTPException(400, "材料范围仅支持我的景点圈或全部景点圈")
    query = db.query(DeductionRecord).filter(DeductionRecord.status.in_({"pending_material", "material_failed"}))
    if user.role.code in LEADER_CODES:
        query = query.filter(lead_statement_filter())
    own_attraction_id = user.employee.attraction_id
    if scope == "mine":
        query = query.filter(DeductionRecord.attraction_id_snapshot == own_attraction_id) if own_attraction_id else query.filter(DeductionRecord.id == -1)
    if status not in {"", "pending_material", "material_failed"}:
        raise HTTPException(400, "请选择待补充材料或材料生成失败")
    if status:
        query = query.filter(DeductionRecord.status == status)
    total = query.count()
    rows = query.order_by(DeductionRecord.submitted_at.desc(), DeductionRecord.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {
        "items": [lead_statement_payload(item) for item in deduction_payloads(db, rows)] if user.role.code in LEADER_CODES else deduction_payloads(db, rows),
        "scope": scope,
        "total": total,
        "page": page,
        "page_size": page_size,
        "own_attraction_id": own_attraction_id,
    }


@router.get("/deductions/{record_id}/material-status")
def deduction_material_status(record_id: int, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    row = db.get(DeductionRecord, record_id)
    if not row:
        raise HTTPException(404, "扣分记录不存在")
    require_lead_statement(db, user, row)
    if not can_supplement_deduction_material(user, row):
        raise HTTPException(403, "无权查看该材料状态")
    record = deduction_payloads(db, [row])[0]
    return {"ok": True, "record": lead_statement_payload(record) if user.role.code in LEADER_CODES else record}


def require_material_retry_access(db, row: DeductionRecord, user: V2User) -> None:
    require_lead_statement(db, user, row)
    if not can_supplement_deduction_material(user, row):
        raise HTTPException(403, "仅原登记人、主管或管理员可以补充材料")


def material_retry_record(db, record_id, user):
    row = db.get(DeductionRecord, record_id)
    if not row:
        raise HTTPException(404, "扣分记录不存在")
    require_material_retry_access(db, row, user)
    if row.status not in {"pending_material", "material_failed"}:
        raise HTTPException(409, "该声明已被处理，请刷新待办")
    ensure_deduction_months_open(db, row, (row.deduction_month,), "重新提交扣分材料")
    return row


@router.get("/deductions/{record_id}/material-upgrade-preview")
def material_upgrade_preview(record_id: int, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    row = material_retry_record(db, record_id, user)
    work = db.get(DeductionUpgradeRequest, row.upgrade_request_id) if row.upgrade_request_id else None
    job = db.get(DeductionMaterialJob, row.material_job_id) if row.material_job_id else None
    if not work and job and job.mode in {"upgrade","upgrade_pdf_compress"} and not reviewer_available(db, job.reviewer_id):
        if not can_recover_legacy(user, row):
            raise HTTPException(403, "请由原登记人、原补材料发起人或系统管理员重新指派审核经理")
        first = db.get(DeductionRecord, job.first_deduction_id)
        if not first or first.status != "active" or first.upgrade_request_id:
            raise HTTPException(409, "历史来源状态已变化，请联系管理员核对")
        minimum = scoring_config.validate_statement_upgrade_pair(db, row, first.id)
        reviewers = statement_upgrade_reviewer_options(db)
        return {"eligible": True, "recover_legacy": True, "first_record": deduction_payload(first), "reviewers": reviewers,
                "minimum_level_id": minimum.id, "minimum_level_name": minimum.name,
                "default_reviewer_id": user.id if any(r["id"] == user.id for r in reviewers) else None}
    if work or (job and job.mode in {"upgrade", "upgrade_pdf_compress"}):
        return {"eligible": False, "existing_upgrade": True,
                "needs_recovery": not reviewer_available(db, work.reviewer_id if work else job.reviewer_id)}
    first = scoring_config.validate_material_repeat(db, row, allow_statement_upgrade=True)
    if not isinstance(first, DeductionRecord):
        return {"eligible": False}
    reviewers = statement_upgrade_reviewer_options(db)
    minimum = scoring_config.validate_statement_upgrade_pair(db, row, first.id)
    return {"eligible": True, "first_record": deduction_payload(first), "reviewers": reviewers,
            "minimum_level_id": minimum.id, "minimum_level_name": minimum.name,
            "default_reviewer_id": user.id if any(r["id"] == user.id for r in reviewers) else None}


@router.post("/deductions/{record_id}/material")
async def retry_deduction_material(
    record_id: int,
    request: Request,
    document: UploadFile | None = File(None),
    document_images: list[UploadFile] | None = File(None),
    reviewer_id: int | None = Form(None),
    expected_first_id: int | None = Form(None),
    recovery_reason: str = Form(""),
    expected_operator_id: int | None = Form(None),
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    """Claim and supplement an existing declaration without creating another deduction."""
    actor_id, account_id = user.id, user.account.id
    if expected_operator_id is not None and expected_operator_id != actor_id:
        raise HTTPException(409, {"code": "MATERIAL_OPERATOR_CHANGED", "message": "当前登录账号已变化，请重新登录原账号后再提交材料"})
    row = material_retry_record(db, record_id, user)
    expected_status = row.status
    expected_revision = row.material_revision
    photo_mode = bool([item for item in (document_images or []) if item and item.filename])
    pdf_mode = bool(document and document.filename)
    if pdf_mode == photo_mode:
        raise HTTPException(400, "请上传一个PDF，或选择1至6张照片材料")
    source_rows: list[StoredFile] = []
    output = None
    try:
        source_rows = [await stage_pdf_material(db, document, actor_id)] if pdf_mode else await stage_photo_materials(db, list(document_images or []), actor_id)
        # The status and revision can change while files are read. Claim the
        # row before touching its upgrade or queuing a job in this transaction.
        claimed = db.execute(
            update(DeductionRecord)
            .where(
                DeductionRecord.id == record_id,
                DeductionRecord.status == expected_status,
                DeductionRecord.material_revision == expected_revision,
            )
            .values(status="material_processing", material_revision=int(expected_revision or 0) + 1)
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:
            raise HTTPException(409, "该声明已被处理，请刷新待办")
        db.refresh(row)
        user = reload_upgrade_operator(db, actor_id, account_id)
        require_material_retry_access(db, row, user)
        ensure_deduction_months_open(db, row, (row.deduction_month,), "重新提交扣分材料")
        old_job = db.get(DeductionMaterialJob, row.material_job_id) if row.material_job_id else None
        upgrade_request = db.get(DeductionUpgradeRequest, row.upgrade_request_id) if row.upgrade_request_id else None
        first = None
        reviewer = None
        upgrade_material = False
        if upgrade_request and upgrade_request.status == "awaiting_material":
            first = db.get(DeductionRecord, upgrade_request.first_deduction_id)
            reviewer = db.get(Employee, upgrade_request.reviewer_id)
            if not first or not reviewer or first.upgrade_request_id != upgrade_request.id or row.upgrade_request_id != upgrade_request.id or first.status != "active":
                raise HTTPException(409, "关联升级声明状态已变化，无法重新提交材料")
            first.upgrade_state, first.upgrade_role = "material_processing", "source_first"
            row.upgrade_state, row.upgrade_role = "material_processing", "source_second"
            upgrade_material = True
        elif old_job and old_job.mode in {"upgrade", "upgrade_pdf_compress"}:
            first = db.get(DeductionRecord, old_job.first_deduction_id) if old_job.first_deduction_id else None
            reviewer = db.get(Employee, old_job.reviewer_id) if old_job.reviewer_id else None
            recovered_legacy = False
            if not reviewer_available(db, old_job.reviewer_id):
                if not can_recover_legacy(user, row):
                    raise HTTPException(403, "没有重新指派原审核经理的权限")
                if not first or expected_first_id != first.id:
                    raise HTTPException(409, "原审核经理失效，请刷新补材料入口重新选择经理")
                if not recovery_reason.strip():
                    raise HTTPException(400, "重新指派原因必填")
                reviewer = checked_upgrade_reviewer(db, reviewer_id)
                recovered_legacy = True
            if not first or not reviewer or first.upgrade_request_id or first.status != "active":
                raise HTTPException(409, "关联升级声明状态已变化，无法重新提交材料")
            claimed = db.execute(
                update(DeductionRecord)
                .where(DeductionRecord.id == first.id, or_(DeductionRecord.upgrade_state.is_(None), DeductionRecord.upgrade_state == "eligible"))
                .values(upgrade_state="material_processing", upgrade_role="source_first")
                .execution_options(synchronize_session=False)
            )
            if claimed.rowcount != 1:
                db.rollback()
                raise HTTPException(409, "关联历史声明正在被其他工单使用，请刷新后重试")
            work = DeductionUpgradeRequest(employee_id=row.employee_id, deduction_type_id=row.deduction_type_id,
                first_deduction_id=first.id, second_deduction_id=row.id, reviewer_id=reviewer.id,
                reviewer_name=reviewer.name, submitted_by=user.id, submitted_by_name=user.name, status="awaiting_material")
            db.add(work); db.flush()
            first.upgrade_request_id = row.upgrade_request_id = work.id
            if recovered_legacy:
                db.add(DeductionUpgradeTransfer(request_id=work.id, from_reviewer_id=old_job.reviewer_id,
                    from_reviewer_name=db.get(Employee, old_job.reviewer_id).name if db.get(Employee,old_job.reviewer_id) else "原审核经理",
                    to_reviewer_id=reviewer.id, to_reviewer_name=reviewer.name, reason="旧版任务重新指派："+recovery_reason.strip()))
                write_audit(db, user.employee, "重新指派失效升级审核经理", "deduction_upgrade", work.id,
                    after={"reviewer_id":reviewer.id,"previous_reviewer_id":old_job.reviewer_id,"legacy_job_id":old_job.id,"reason":recovery_reason.strip()}, ip_address=client_ip(request))
            upgrade_material = True
        if not upgrade_material:
            candidate = scoring_config.validate_material_repeat(db, row, allow_statement_upgrade=True)
            if isinstance(candidate, DeductionRecord):
                if expected_first_id != candidate.id:
                    raise HTTPException(409, "此声明需要升级或历史来源已变化，请刷新升级入口并选择审核经理")
                reviewer = checked_upgrade_reviewer(db, reviewer_id)
                first = candidate
                claimed = db.execute(update(DeductionRecord).where(
                    DeductionRecord.id == first.id, DeductionRecord.status == "active",
                    DeductionRecord.upgrade_request_id.is_(None),
                    or_(DeductionRecord.upgrade_state.is_(None), DeductionRecord.upgrade_state == "eligible"),
                ).values(upgrade_state="material_processing", upgrade_role="source_first").execution_options(synchronize_session=False))
                if claimed.rowcount != 1:
                    raise HTTPException(409, "关联历史声明正在被其他工单使用，请刷新后重试")
                # Reserve both records in the same transaction. Keeping an
                # awaiting-material work order makes failed conversion retries
                # retain the selected manager and the original declaration.
                work = DeductionUpgradeRequest(employee_id=row.employee_id, deduction_type_id=row.deduction_type_id,
                    first_deduction_id=first.id, second_deduction_id=row.id, reviewer_id=reviewer.id,
                    reviewer_name=reviewer.name, submitted_by=user.id, submitted_by_name=user.name,
                    status="awaiting_material")
                db.add(work); db.flush()
                first.upgrade_request_id = row.upgrade_request_id = work.id
                row.upgrade_role = "source_second"
                upgrade_material = True
            elif reviewer_id or expected_first_id:
                raise HTTPException(409, "升级条件已变化，请刷新后按当前业务状态提交")
        output = create_pdf_placeholder(db, user.id)
        old_output = db.get(StoredFile, row.document_file_id)
        if old_output and old_output.status == "pending_conversion":
            old_output.status = "superseded"
        row.document_file_id = output.id
        row.material_status = "processing"
        row.material_error = None
        row.material_source_type = "pdf" if pdf_mode else "photos"
        row.material_uploaded_by = user.id
        row.material_uploaded_by_name = user.name
        row.material_uploaded_at = datetime.now()
        # Records originally submitted without material have no job yet.  They
        # may be supplemented later, so never dereference a missing old job.
        row.upgrade_state = "material_processing" if upgrade_material else row.upgrade_state
        queue_photo_material_job(
            db,
            row,
            output,
            source_rows,
            mode=("upgrade_pdf_compress" if upgrade_material and pdf_mode else ("upgrade" if upgrade_material else ("pdf_compress" if pdf_mode else "deduction"))),
            reviewer_id=reviewer.id if reviewer else None,
            first_deduction_id=first.id if first else None,
        )
        write_audit(db, user.employee, DEDUCTION_MATERIAL_SUPPLEMENT_ACTION, "deduction", row.id, after={"material_status": "processing", "contributor": user.name, "retry_of_job_id": old_job.id if old_job else None}, ip_address=client_ip(request))
        db.commit()
    except Exception:
        db.rollback()
        remove_upload_file(output)
        for source in source_rows:
            remove_upload_file(source)
        raise
    invalidate_data_caches()
    return {"ok": True, "record": deduction_payload(row)}


@router.patch("/deductions/{record_id}/level")
def correct_deduction_level(record_id: int, payload: dict, request: Request,
                            db: Session = Depends(get_db),
                            user: V2User = Depends(current_user)):
    """Correct a standalone record without replaying entry/upgrade workflows."""
    db.execute(text("BEGIN IMMEDIATE"))
    admin = "SYSTEM_ADMIN" in user.permissions
    if not admin and not _formal_correction_operator(db, user):
        raise HTTPException(403, "仅正式GSM或最高管理员可以更正扣分")
    row = db.get(DeductionRecord, record_id)
    if not row:
        raise HTTPException(404, "扣分记录不存在")
    if not admin:
        require_gsm_standalone_correction(db, row, user)
    if row.status not in {"active", "pending_material", "material_failed"}:
        raise HTTPException(400, "当前记录状态不可修改级别")
    _standalone_correction(db, row, "修改处分级别")
    level_id, expected = payload.get("level_id"), payload.get("expected_level_id")
    if type(level_id) is not int or type(expected) is not int:
        raise HTTPException(400, "请选择有效处分级别并刷新原记录")
    if row.deduction_level_id != expected:
        raise HTTPException(409, "处分级别已变化，请刷新后核对")
    for field, current in [('expected_type_id', row.deduction_type_id), ('expected_status', row.status)]:
        if field in payload and payload[field] != current:
            raise HTTPException(409, "处分类型或状态已变化，请刷新后核对")
    level = db.get(DeductionLevel, level_id)
    allowed = {"STATEMENT", "MEMO", "WARNING_1", "WARNING_2"}
    original = db.get(DeductionLevel, row.deduction_level_id)
    if not level or level.code not in allowed or not original or original.code not in allowed:
        raise HTTPException(400, "处分级别无效")
    if not admin:
        if not level.active or level.code not in GSM_CORRECTION_LEVEL_CODES:
            raise HTTPException(403, "正式GSM仅可更正为声明、备忘录或一级警告")
        preview = _level_correction_preview(db, row)
        if payload.get("confirmation") != submission_payload_digest(preview):
            raise HTTPException(409, "记录或计分结果已变化，请重新打开弹窗核对")
    if level.code == "STATEMENT" and db.get(DeductionOriginalUpgrade, row.id):
        raise HTTPException(409, "原单升级已按确认月份生效，此处不能改回声明")
    reason = str(payload.get("reason") or "").strip()
    if not reason or len(reason) > 500:
        raise HTTPException(400, "请填写500字以内的修改原因")
    if row.deduction_level_id == level.id:
        return {"ok": True}
    before = deduction_payload(row)
    row.deduction_level_id = level.id
    row.deduction_level_name = deduction_level_label(level, row.employee_type_snapshot)
    row.points = scoring_config.stored_deduction_points(db, row, level)
    if row.status == 'active':
        scoring_config.validate_material_repeat(db, row)
    write_audit(db, user.employee, "修改处分级别", "deduction", row.id,
                before=before, after=deduction_payload(row), reason=reason, ip_address=client_ip(request))
    db.commit()
    invalidate_data_caches()
    return {"ok": True}


def _standalone_correction(db, row, action):
    if row.upgrade_request_id or row.upgrade_role or related_pair_work(db, row.id):
        raise HTTPException(400, "升级工单关联记录请通过原升级流程处理")
    if used_as_prior_warning(db, row.id):
        raise HTTPException(409, "该警告已作为二级警告的历史依据，不能单独更正")
    ensure_deduction_months_open(db, row, (row.deduction_month,), action)


def _formal_correction_operator(db: Session, user: V2User) -> bool:
    return bool(user.account and can_upgrade_original(db, user)
                and can_upgrade_original(db, reload_upgrade_operator(db, user.id, user.account.id)))


def _level_correction_preview(db: Session, row: DeductionRecord) -> dict:
    counts = deduction_counts_for_score(row) and not loa_excludes_month(db, row.employee_id, row.deduction_month)
    levels = db.query(DeductionLevel).filter(
        DeductionLevel.active.is_(True), DeductionLevel.code.in_(GSM_CORRECTION_LEVEL_CODES),
    ).order_by(DeductionLevel.points, DeductionLevel.id).all()
    options = []
    for level in levels:
        points = float(scoring_config.stored_deduction_points(db, row, level))
        options.append({"id": level.id, "name": deduction_level_label(level, row.employee_type_snapshot),
                        "points": points, "actual_points": points if counts else 0})
    return {
        "id": row.id, "level_id": row.deduction_level_id, "level_name": row.deduction_level_name,
        "type_id": row.deduction_type_id, "status": row.status, "month": row.deduction_month,
        "actual_points": float(row.points) if counts else 0, "levels": options,
    }


@router.get("/deductions/{record_id}/correction-preview")
def preview_deduction_correction(
    record_id: int, action: str, db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    admin = "SYSTEM_ADMIN" in user.permissions
    if not admin and not can_upgrade_original(db, user):
        raise HTTPException(403, "仅正式GSM或最高管理员可以更正扣分")
    row = db.get(DeductionRecord, record_id)
    if not row:
        raise HTTPException(404, "扣分记录不存在")
    if not admin:
        require_gsm_standalone_correction(db, row, user)
    if action == "level" and row.status in {"active", "pending_material", "material_failed"}:
        _standalone_correction(db, row, "修改处分级别")
        preview = _level_correction_preview(db, row)
        return {**preview, "confirmation": submission_payload_digest(preview)}
    if action == "restore" and row.status == "void":
        _standalone_correction(db, row, "还原扣分")
        return restore_event_check(db, row)
    raise HTTPException(409, "该记录当前不可执行此操作，请刷新核对")


def _correction_reason(payload):
    reason = str(payload.get("reason") or "").strip()
    if not reason or len(reason) > 500:
        raise HTTPException(400, "请填写500字以内的操作原因")
    return reason


@router.get("/deductions/{record_id}/effective-date")
def preview_effective_date_correction(
    record_id: int, effective_on: str | None = None,
    db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    row = db.get(DeductionRecord, record_id)
    if not row:
        raise HTTPException(404, "扣分记录不存在")
    require_lead_statement(db, user, row)
    return correction_plan(db, user, row, effective_on, datetime.now().date(), include_history=effective_on is None)


@router.patch("/deductions/{record_id}/effective-date")
def correct_effective_date(record_id: int, command: EffectiveDateCorrection, request: Request,
                           db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    reason = _correction_reason({"reason": command.reason})
    with write_transaction(db):
        user = revalidate_user(db, request)
        row = db.get(DeductionRecord, record_id)
        if not row:
            raise HTTPException(404, "扣分记录不存在")
        require_lead_statement(db, user, row)
        plan = correction_plan(db, user, row, command.effective_on, datetime.now().date())
        if plan["confirmation"] != command.confirmation:
            raise HTTPException(409, "记录或计分结果已变化，请重新预览")
        before = {"effective_on": row.occurred_on, "incident_on": row.incident_date, "deduction_month": row.deduction_month}
        row.incident_on = row.incident_date
        row.occurred_on = plan["effective_on"]
        row.deduction_month = plan["new_month"]
        write_audit(db, user.employee, DATE_CORRECTION_ACTION, "deduction", row.id, before=before,
                    after={"effective_on": row.occurred_on, "incident_on": row.incident_on,
                           "deduction_month": row.deduction_month, "mode": plan["mode"]},
                    reason=reason, ip_address=client_ip(request))
        db.commit()
    invalidate_data_caches()
    return {"ok": True, "record": deduction_payload(row)}


@router.get("/deductions/{record_id}/original-upgrade")
def preview_original_upgrade(
    record_id: int, db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    effective_day = datetime.now().date()
    row = check_original_upgrade(db, user, record_id, effective_day)
    preview = original_upgrade_preview(db, row, effective_day)
    return {**preview, "confirmation": submission_payload_digest(preview)}


@router.post("/deductions/{record_id}/original-upgrade")
def commit_original_upgrade(
    record_id: int, payload: OriginalUpgradeSubmission, request: Request,
    db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    mod_name, reason = payload.mod_name.strip(), payload.reason.strip()
    if not mod_name or not reason:
        raise HTTPException(400, "请填写MOD确认人和处理说明")
    mod_day = parse_iso_date(payload.mod_confirmed_on, "MOD确认日期")
    try:
        user = lock_upgrade_write(db, user)
        decided_at = datetime.now()
        effective_day = decided_at.date()
        row = check_original_upgrade(db, user, record_id, effective_day)
        preview = original_upgrade_preview(db, row, effective_day)
        if payload.confirmation != submission_payload_digest(preview):
            raise HTTPException(409, "记录或计分日期已变化，请刷新后重新核对")
        if not (parse_iso_date(preview["record"]["incident_on"]) <= mod_day <= effective_day):
            raise HTTPException(400, "MOD确认日期须在原事件日期与本次生效日之间")
        options = {item["id"] for item in preview["levels"]}
        if payload.level_id not in options:
            raise HTTPException(400, "请选择有效的备忘录或警告级别")
        level = db.get(DeductionLevel, payload.level_id)
        points = scoring_config.stored_deduction_points(db, row, level)
        before = {**deduction_payload(row), "deduction_month": row.deduction_month}
        db.add(DeductionOriginalUpgrade(
            record_id=row.id, original_month=row.deduction_month, original_level_id=row.deduction_level_id,
            original_level_name=row.deduction_level_name, original_points=row.points,
            result_level_name=deduction_level_label(level, row.employee_type_snapshot),
            result_points=points, decided_by=user.id, decided_by_name=user.name,
            decided_at=decided_at, mod_name=mod_name, mod_confirmed_on=mod_day.isoformat(), reason=reason,
        ))
        row.incident_on = row.incident_on or row.occurred_on
        row.occurred_on = preview["effective_on"]
        row.deduction_month = preview["effective_month"]
        row.deduction_level_id = level.id
        row.deduction_level_name = deduction_level_label(level, row.employee_type_snapshot)
        row.points = points
        write_audit(db, user.employee, "原单升级", "deduction", row.id, before=before, after={
            **deduction_payload(row), "deduction_month": row.deduction_month,
            "incident_on": row.incident_on, "mod_name": mod_name, "mod_confirmed_on": mod_day.isoformat(),
        }, reason=reason, ip_address=client_ip(request))
        db.commit()
    except Exception:
        db.rollback()
        raise
    invalidate_data_caches()
    return {"ok": True, "record_id": record_id, "effective_on": preview["effective_on"],
            "effective_month": preview["effective_month"]}


@router.patch("/deductions/{record_id}/type")
def correct_deduction_type(record_id: int, payload: dict, request: Request,
                          db: Session = Depends(get_db),
                          user: V2User = Depends(require_permissions("SYSTEM_ADMIN"))):
    db.execute(text("BEGIN IMMEDIATE"))
    row = db.get(DeductionRecord, record_id)
    if not row:
        raise HTTPException(404, "扣分记录不存在")
    _standalone_correction(db, row, "修改处分类型")
    if row.status not in {"active", "pending_material", "material_failed", "void"}:
        raise HTTPException(400, "当前记录状态不可修改类型")
    type_id, expected = payload.get("type_id"), payload.get("expected_type_id")
    if type(type_id) is not int or type(expected) is not int:
        raise HTTPException(400, "请选择有效处分类型并刷新原记录")
    if (row.deduction_type_id != expected or row.status != payload.get("expected_status")
            or row.deduction_level_id != payload.get("expected_level_id")):
        raise HTTPException(409, "记录已变化，请刷新后核对")
    target = db.get(DeductionType, type_id)
    if not target or not target.active:
        raise HTTPException(400, "处分类型无效或已停用")
    reason = _correction_reason(payload)
    if type_id == expected:
        return {"ok": True}
    before = deduction_payload(row)
    scoring_config.apply_corrected_deduction_type(db, row, target)
    if row.status == 'active':
        scoring_config.validate_material_repeat(db, row)
    write_audit(db, user.employee, "修改处分类型", "deduction", row.id,
                before=before, after=deduction_payload(row), reason=reason, ip_address=client_ip(request))
    db.commit()
    invalidate_data_caches()
    return {"ok": True}


@router.post("/deductions/{record_id}/restore")
def restore_deduction(record_id: int, payload: dict, request: Request,
                      db: Session = Depends(get_db),
                      user: V2User = Depends(current_user)):
    db.execute(text("BEGIN IMMEDIATE"))
    admin = "SYSTEM_ADMIN" in user.permissions
    if not admin and not _formal_correction_operator(db, user):
        raise HTTPException(403, "仅正式GSM或最高管理员可以还原扣分")
    row = db.get(DeductionRecord, record_id)
    if not row:
        raise HTTPException(404, "扣分记录不存在")
    if not admin:
        require_gsm_standalone_correction(db, row, user)
    _standalone_correction(db, row, "还原扣分")
    if row.status != 'void':
        raise HTTPException(409, "记录状态已变化，请刷新后核对")
    if not row.voided_at or payload.get('expected_voided_at') != row.voided_at.isoformat():
        raise HTTPException(409, "作废记录已变化，请刷新后核对")
    if (payload.get('expected_type_id') != row.deduction_type_id
            or payload.get('expected_level_id') != row.deduction_level_id):
        raise HTTPException(409, "处分类型或等级已变化，请刷新后核对")
    reason = _correction_reason(payload)
    previous = row.voided_from_status
    if previous not in {'active', 'pending_material', 'material_failed'}:
        raise HTTPException(400, "缺少可核实的作废前状态，不能直接还原")
    if row.material_status == 'processing':
        raise HTTPException(409, "材料正在处理中，请完成后再还原")
    checked = restore_event_check(db, row)
    distinct_reason = str(payload.get("different_event_reason") or "").strip()
    if checked["records"] and (payload.get("event_confirmation") != checked["confirmation"]
                               or not distinct_reason or len(distinct_reason) > 500):
        raise HTTPException(409, "该员工同日已有其他记录，请重新打开弹窗核对并填写不同事件说明")
    if previous == 'active':
        material = db.get(StoredFile, row.document_file_id)
        if row.material_status != 'ready' or not material or material.status != 'active':
            raise HTTPException(409, "原生效材料不可用，不能直接恢复计分")
        try:
            path = (FILE_DIR / material.storage_key).resolve()
            available = False
            if FILE_DIR.resolve() in path.parents and path.is_file():
                with path.open('rb') as source:
                    available = bool(source.read(1))
        except (OSError, ValueError):
            available = False
        if not available:
            raise HTTPException(409, "原生效材料文件缺失或不可读取，请先核对材料后再还原")
        scoring_config.validate_material_repeat(db, row)
    before = deduction_payload(row)
    row.status = previous
    row.voided_from_status = None
    row.voided_by = row.voided_by_name = row.voided_by_role_code = row.voided_by_role_name = None
    row.void_permission_scope_snapshot = row.voided_at = row.void_reason = None
    write_audit(db, user.employee, DEDUCTION_RESTORE_ACTION, "deduction", row.id,
                before=before, after={**deduction_payload(row), **({"different_event_reason": distinct_reason} if checked["records"] else {})},
                reason=reason, ip_address=client_ip(request))
    db.commit()
    invalidate_data_caches()
    return {"ok": True}


@router.post("/deductions/{record_id}/void")
def void_deduction(record_id: int, payload: dict, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    db.execute(text("BEGIN IMMEDIATE"))
    row = db.get(DeductionRecord, record_id)
    if not row:
        raise HTTPException(404, "扣分记录不存在")
    require_lead_statement(db, user, row)
    if user.base_role.code == "ADMIN" and user.admin_circles is not None and row.attraction_id_snapshot not in user.admin_circles:
        raise HTTPException(403, "记录超出授权范围")
    if "SYSTEM_ADMIN" not in user.permissions:
        if row.submitter_id != user.id:
            if not _formal_correction_operator(db, user):
                raise HTTPException(403, "只有原登记人、正式GSM或最高管理员可以作废")
            require_gsm_standalone_correction(db, row, user)
        elif row.employee_id == user.id and can_upgrade_original(db, user):
            require_gsm_standalone_correction(db, row, user)
        elif db.get(DeductionOriginalUpgrade, row.id):
            raise HTTPException(409, "该记录已原单升级，不能通过普通更正操作")
    _standalone_correction(db, row, "作废扣分")
    if payload.get('expected_status') is not None and payload['expected_status'] != row.status:
        raise HTTPException(409, "记录状态已变化，请刷新后核对")
    for field, current in [('expected_type_id', row.deduction_type_id), ('expected_level_id', row.deduction_level_id)]:
        if field in payload and payload[field] != current:
            raise HTTPException(409, "处分类型或等级已变化，请刷新后核对")
    if row.status not in {"active", "pending_material", "material_failed"}:
        raise HTTPException(400, "记录已经作废")
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(400, "作废原因必填")
    before = deduction_payload(row)
    role_code, role_name, permission_scope = void_operator_snapshot(db, user)
    row.voided_from_status = row.status
    row.status = "void"
    row.voided_by = user.id
    row.voided_by_name = user.name
    row.voided_by_role_code = role_code
    row.voided_by_role_name = role_name
    row.void_permission_scope_snapshot = permission_scope
    row.voided_at = datetime.now()
    row.void_reason = reason
    write_audit(db, user.employee, "作废扣分", "deduction", row.id, before=before, after=deduction_payload(row), reason=reason, ip_address=client_ip(request))
    db.commit()
    invalidate_data_caches()
    return {"ok": True}
