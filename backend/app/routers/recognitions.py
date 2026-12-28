"""Recognition entry and review endpoints."""
from __future__ import annotations
from app.database.connection import reserve_writer
from app.deduction_policy import lead_statement_filter
from app.record_payloads import lead_statement_payload
from app.employee_numbers import employee_number, employee_number_aliases

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
from typing import Literal
from urllib.parse import quote
from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy import case, func, or_, select, update, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.v2_auth import V2User, current_user, load_user_identity, require_permissions
from app.database.connection import FILE_DIR, get_db
from app.database.reference_data import LEGACY_CIRCLE_BY_VENUE
from app.v2_models import Attraction, DeductionFollowUp, DeductionOriginalUpgrade, DeductionRecord, Employee, EmployeeRoleAssignment, RecognitionRecord, RecognitionAttachment, RecognitionInboxItem, RecognitionMonthlyQuota, RecognitionReissue, RecognitionReview, RecognitionType, Role, SickLeaveRecord, UserAccount
from app.services import scoring_policies as scoring_config
from app.recognition_encouragement import encouragement_options
from app.recognition_timing import identify, stage
from app.role_constants import ACTIVE_RECOGNITION_SENDER_CODES, GSM_CODES
from app.services.attachments import BUSINESS_ATTACHMENT_MAX_BYTES
from app.services.attendance import loa_excludes_month
from app.services.identity import TEMPORARY_RECOGNIZER_LABEL, temporary_recognizer_ids
from app.services.activity_points import sync_recognition as sync_activity_points
from app.services.monthly_ranks import sealed_self_score
from app.poc_batch_xlsx import POC_FILE_LIMIT, PocWorkbookRow, poc_row_errors, poc_template, read_poc_workbook
from app.role_constants import (
    ACTING_TA_GSM_RECOGNIZER_CODES,
    FRONTLINE_CODES,
    LEADER_CODES,
    RECOGNIZER_CODES,
    SENIOR_RECOGNIZER_CODES,
)
from app.services.identity import (
    base_role_at,
    scoring_category,
    duty_code_at,
    employed_on,
    recognition_score_for_role,
    recognizer_role_for_date,
    recognizer_options,
    role_at,
)
from app.services.organization import current_leader_for_employee, direct_member_ids
from app.upload_storage import save_image_upload
from app.services.audit import historical_material_uploaders, write_audit
from app.services.deduction_dates import correction_controls
from app.record_payloads import (
    ATTENDANCE_FILTER_STATUSES,
    DEDUCTION_FILTER_STATUSES,
    RECOGNITION_FILTER_STATUSES,
    deduction_follow_up_payload,
    deduction_payload,
    recognition_payload,
    sick_leave_payloads,
)
from app.recognition_policy import (
    DEDICATED_RECOGNITION_TYPE_CODES,
    MONTHLY_CATEGORY_CAP_CODES,
    MONTHLY_CATEGORY_CAP_EFFECTIVE_DATE,
    MONTHLY_CATEGORY_CAP_LIMIT,
    SPECIAL_RECOGNITION_TYPES,
)
from app.access_policy import (
    HR_PERFORMANCE_REGISTER,
    PERFORMANCE_RECOGNITION_PERMISSIONS,
    SCOPED_HR_ROLE_CODE,
    ensure_enabled_frontline_target,
    ensure_enabled_scored_target,
    ensure_supervisor_target_allowed,
    ensure_scoped_hr_attraction,
    ensure_scoped_hr_employee,
    void_operator_snapshot,
)
from app.http_utils import client_ip
from app.month_closure import employee_month_scopes, ensure_employee_month_open, ensure_month_open
from app.idempotency import (
    existing_submission,
    normalize_request_key,
    remember_submission,
    submission_payload_digest,
)
from app.data_cache import invalidate_data_caches
from app.quarterly_efficiency_models import EFFICIENCY_SOURCE
from app.search_utils import like_escaped_pattern
from app.date_utils import parse_iso_date

router = APIRouter()


def recognition_inbox_query(db: Session, employee_id: int):
    return db.query(RecognitionInboxItem, RecognitionRecord).join(
        RecognitionRecord, RecognitionInboxItem.recognition_id == RecognitionRecord.id,
    ).filter(RecognitionRecord.employee_id == employee_id, RecognitionRecord.status.in_(("confirmed", "void")))


def reissue_original(db: Session, user: V2User, record_id: int) -> RecognitionRecord:
    row = db.get(RecognitionRecord, record_id)
    if not row or row.operator_employee_id != user.id or not db.get(RecognitionInboxItem, record_id):
        raise HTTPException(404, "这封主动认可来信不存在")
    if row.status != "void":
        raise HTTPException(409, "请先撤回原签卡，再重新发卡")
    if db.get(RecognitionReissue, record_id):
        raise HTTPException(409, "原签卡已重新发卡")
    return row


@router.get("/recognitions/{record_id}/reissue")
def recognition_reissue_draft(record_id: int, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    row = reissue_original(db, user, record_id)
    recognizer_id = row.recognizer_employee_id
    if row.recognizer_role_snapshot == "系统固定分值":
        recognizer_id = f"special:{db.get(RecognitionType, row.recognition_type_id).code}"
    return {
        "id": row.id, "employee_no": row.employee_no, "employee_name": row.employee_name,
        "supervisor_target": row.employee_role_code_snapshot == "SUPERVISOR",
        "recognition_date": row.recognition_date, "recognition_type_id": row.recognition_type_id,
        "occurred_attraction_id": row.occurred_attraction_id, "content": row.content,
        "recognizer_employee_id": recognizer_id,
        "poc_period_type": row.poc_period_type, "poc_reason": row.poc_reason,
        "points": float(row.fraction),
    }


@router.get("/recognition-inbox")
def recognition_inbox(
    response: Response, page: int = Query(1, ge=1, le=100000),
    db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    response.headers["Cache-Control"] = "private, no-store"
    query = recognition_inbox_query(db, user.id)
    unread_count = query.filter(RecognitionInboxItem.read_at.is_(None)).count()
    total = query.count()
    page_size = 20
    page = min(page, max(1, (total + page_size - 1) // page_size))
    rows = query.outerjoin(RecognitionReissue, RecognitionReissue.replacement_id == RecognitionRecord.id).add_columns(
        RecognitionReissue.original_id
    ).order_by(
        RecognitionInboxItem.read_at.is_not(None),
        func.coalesce(RecognitionRecord.voided_at, RecognitionRecord.submitted_at).desc(), RecognitionRecord.id.desc(),
    ).offset((page - 1) * page_size).limit(page_size).all()
    return {
        "unread_count": unread_count, "total": total, "page": page, "page_size": page_size,
        "items": [
            {"id": row.id, "recognition_type": row.recognition_type_name, "sender": row.operator_name,
             "sender_role": row.operator_role_snapshot,
             "submitted_at": (row.voided_at or row.submitted_at).isoformat(timespec="minutes"),
             "unread": item.read_at is None, "cancelled": row.status == "void", "reissued": original_id is not None}
            for item, row, original_id in rows
        ],
    }


@router.post("/recognition-inbox/{record_id}/read")
def read_recognition_inbox(
    record_id: int, response: Response, db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    response.headers["Cache-Control"] = "private, no-store"
    eligible = select(RecognitionRecord.id).where(
        RecognitionRecord.id == record_id, RecognitionRecord.employee_id == user.id,
        RecognitionRecord.status.in_(("confirmed", "void")),
    )
    db.execute(update(RecognitionInboxItem).where(
        RecognitionInboxItem.recognition_id.in_(eligible), RecognitionInboxItem.read_at.is_(None),
    ).values(read_at=datetime.now()))
    result = recognition_inbox_query(db, user.id).filter(RecognitionInboxItem.recognition_id == record_id).first()
    if not result:
        raise HTTPException(404, "这条认可来信不存在")
    _, row = result
    if row.status == "void":
        payload = {"cancelled": True, "recognition_type": row.recognition_type_name,
                   "sender": row.operator_name, "sender_role": row.operator_role_snapshot,
                   "cancelled_at": row.voided_at.isoformat(timespec="minutes") if row.voided_at else "",
                   "cancel_reason": row.void_reason or ""}
        db.commit()
        return payload
    record = recognition_payload(row)
    frozen = sealed_self_score(db, row.recognition_month, user.id)
    excluded = frozen.status == "excluded" if frozen else loa_excludes_month(db, user.id, row.recognition_month)
    venue = db.get(Attraction, row.occurred_attraction_id)
    payload = {
        "recognition_type": row.recognition_type_name, "sender": row.operator_name,
        "sender_role": row.operator_role_snapshot, "signer": row.recognizer_name,
        "recognition_date": row.recognition_date, "recognition_month": row.recognition_month,
        "venue": venue.name if venue else "", "content": row.poc_reason or row.content,
        "poc_period": row.poc_period_key or "", "image_url": record["image_url"],
        "image_preview_kind": record["image_preview_kind"],
        "credited_score": 0 if excluded else record["credited_fraction"],
        "score_note": "该月不参与计分" if excluded else record["monthly_cap_reason"],
        "thanks": "谢谢你在工作中的用心，这份认可记录了你的付出。",
        "reissued": db.query(RecognitionReissue).filter_by(replacement_id=row.id).first() is not None,
    }
    db.commit()
    return payload


def ensure_enabled_poc_target(db: Session, employee_id: int) -> tuple[Employee, Role]:
    target = db.get(Employee, employee_id)
    target_role = base_role_at(db, employee_id) if target else None
    account_enabled = bool(target and db.query(UserAccount.id).filter(UserAccount.employee_id == target.id, UserAccount.enabled.is_(True)).first())
    if not target or not target.is_active or not account_enabled or not target_role or target_role.code not in (FRONTLINE_CODES | LEADER_CODES):
        raise HTTPException(400, "POC仅可认可在职、账号启用的CM/TR、TA主管或主管")
    return target, target_role


def apply_monthly_category_cap(db: Session, row: RecognitionRecord, recognition_type: RecognitionType, *, already_counted=False) -> None:
    """Freeze the actually credited score when a record becomes confirmed."""
    if scoring_config.apply_credit(db, row, already_counted=already_counted):
        return
    row.credited_fraction = Decimal("0.00")
    row.monthly_cap_rule_code = None
    row.monthly_cap_status = "not_applicable"
    row.monthly_cap_limit = None
    row.monthly_cap_confirmed_before = None
    row.monthly_cap_reason = None
    row.monthly_cap_evaluated_at = datetime.now()
    if recognition_type.code not in MONTHLY_CATEGORY_CAP_CODES or date.fromisoformat(row.recognition_date) < MONTHLY_CATEGORY_CAP_EFFECTIVE_DATE:
        row.credited_fraction = Decimal(row.fraction or 0)
        row.monthly_cap_status = "legacy_not_limited" if date.fromisoformat(row.recognition_date) < MONTHLY_CATEGORY_CAP_EFFECTIVE_DATE else "not_applicable"
        return
    previous = db.query(func.coalesce(func.sum(RecognitionRecord.credited_fraction), 0)).filter(
        RecognitionRecord.employee_id == row.employee_id,
        RecognitionRecord.recognition_month == row.recognition_month,
        RecognitionRecord.recognition_type_id == row.recognition_type_id,
        RecognitionRecord.status == "confirmed",
        RecognitionRecord.id != (row.id or -1),
    ).scalar() or Decimal("0.00")
    previous = Decimal(previous)
    raw = Decimal(row.fraction or 0)
    credit = min(raw, max(Decimal("0.00"), MONTHLY_CATEGORY_CAP_LIMIT - previous))
    row.credited_fraction = credit
    row.monthly_cap_rule_code = "five_category_monthly_5_points"
    row.monthly_cap_limit = MONTHLY_CATEGORY_CAP_LIMIT
    row.monthly_cap_confirmed_before = previous
    if credit == raw:
        row.monthly_cap_status = "within_limit"
    elif credit > 0:
        row.monthly_cap_status = "partially_capped"
        row.monthly_cap_reason = f"本月{recognition_type.name}已确认 {previous:.2f} 分，本条仅计入 {credit:.2f} 分（单项上限5分）"
    else:
        row.monthly_cap_status = "capped_zero"
        row.monthly_cap_reason = f"本月{recognition_type.name}已达5分上限，本条保留认可记录但不再计分"


@router.get("/recognizers")
def get_recognizers(attraction_id: int, recognition_date: str | None = None, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    circle = db.get(Attraction, attraction_id)
    if not circle or not circle.active or not circle.employee_circle:
        raise HTTPException(400, "请选择有效员工景点圈")
    if user.base_role.code == "ADMIN" or HR_PERFORMANCE_REGISTER not in user.permissions:
        ensure_scoped_hr_attraction(db, user, attraction_id)
    if recognition_date:
        parse_iso_date(recognition_date, "认可日期")
    rows = recognizer_options(db, attraction_id, recognition_date)
    day = recognition_date or date.today().isoformat()
    role_scores = {}
    for row in rows:
        code = row['role_code']
        if code not in role_scores:
            role = db.query(Role).filter_by(code=code).one()
            role_scores[code] = (float(recognition_score_for_role(db,role.id,day,'CM')),float(recognition_score_for_role(db,role.id,day,'SUPERVISOR')))
        row['score'],row['supervisor_score'] = role_scores[code]
    for item in db.query(RecognitionType).filter_by(active=True):
        policies = [scoring_config.category(db, 'recognition', scope, item.code, day) for scope in ('frontline','supervisor')]
        if item.code != 'POC' and any(p['active'] and p['mode']=='fixed' for p in policies):
            rows.append(dict(id='special:'+item.code, employee_no='',name=item.name,role_code=item.code,
                             role_name='系统固定分值',score=policies[0]['score'],supervisor_score=policies[1]['score'],special=True))
    return rows


@router.post("/recognitions")
async def create_recognition(
    request: Request,
    recognition_date: str = Form(...),
    occurred_attraction_id: int = Form(...),
    recognition_type_id: int = Form(...),
    recognizer_employee_id: str = Form(...),
    content: str = Form(...),
    employee_id: int | None = Form(None),
    idempotency_key: str | None = Form(None),
    same_day_duplicate_confirmed: bool = Form(False),
    same_day_duplicate_token: str | None = Form(None, pattern=r"^[0-9a-f]{64}$"),
    active_recognition: bool = Form(False),
    reissue_of_id: int | None = Form(None, gt=0),
    image: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    identify(user.id)
    with stage('record_ms'):
        return await _create_recognition(request, recognition_date, occurred_attraction_id,
            recognition_type_id, recognizer_employee_id, content, employee_id,
            idempotency_key, same_day_duplicate_confirmed, image, db, user,
            active_recognition=active_recognition, reissue_of_id=reissue_of_id,
            same_day_duplicate_token=same_day_duplicate_token)


async def _create_recognition(request, recognition_date, occurred_attraction_id,
    recognition_type_id, recognizer_employee_id, content, employee_id,
    idempotency_key, same_day_duplicate_confirmed, image, db, user,
    *, shared_file=None, commit=True, active_recognition=False, reissue_of_id=None,
    same_day_duplicate_token=None, batch_row_indices=None):
    request_key = normalize_request_key(idempotency_key)
    payload_digest = None
    compatible_match = None
    if request_key:
        fields = {
            "employee_id": int(employee_id or 0),
            "recognition_date": str(recognition_date or "").strip(),
            "occurred_attraction_id": int(occurred_attraction_id or 0),
            "recognition_type_id": int(recognition_type_id or 0),
            "recognizer_employee_id": str(recognizer_employee_id or "").strip(),
            "content": str(content or "").strip(),
            "same_day_duplicate_confirmed": bool(same_day_duplicate_confirmed),
            **({"active_recognition": True} if active_recognition else {}),
            **({"reissue_of_id": reissue_of_id} if reissue_of_id is not None else {}),
        }
        image_sha256 = None
        if image and image.filename:
            digest = hashlib.sha256()
            size = 0
            while chunk := await image.read(1024 * 1024):
                size += len(chunk)
                if size > BUSINESS_ATTACHMENT_MAX_BYTES:
                    raise HTTPException(400, "认可图片不能超过100MB")
                digest.update(chunk)
            await image.seek(0)
            image_sha256 = digest.hexdigest()
        payload_digest = submission_payload_digest({**fields, "image_sha256": image_sha256})
        legacy_digests = {submission_payload_digest(fields)}
        confirmed_digest = None
        if not same_day_duplicate_confirmed:
            # A retry may omit the confirmation after the confirmed response was lost.
            # Match only an existing receipt, so fresh submissions still need confirmation.
            confirmed_fields = {**fields, "same_day_duplicate_confirmed": True}
            confirmed_digest = submission_payload_digest({**confirmed_fields, "image_sha256": image_sha256})
            legacy_digests.add(submission_payload_digest(confirmed_fields))

        def compatible_match(stored_digest: str, record: RecognitionRecord) -> bool:
            if stored_digest == confirmed_digest:
                return True
            # Older receipts omitted the photo. Verify it against the original stored bytes.
            if stored_digest not in legacy_digests:
                return False
            evidence = next((item.file for item in record.attachments if item.attachment_type == "evidence"), None)
            return (evidence.sha256 if evidence else None) == image_sha256

    def find_previous():
        return existing_submission(
            db, user.id, "recognition", request_key, RecognitionRecord, payload_digest, compatible_match=compatible_match,
        )

    duplicate_row = find_previous()
    if duplicate_row:
        return {"ok": True, "record": recognition_payload(duplicate_row), "duplicate": True}
    recognition_date = str(recognition_date or "")
    parse_iso_date(recognition_date, "认可日期")
    content = str(content or "").strip()
    if not content or len(content) > 20:
        raise HTTPException(400, "认可内容必填且不能超过20字")
    target_id = int(employee_id or user.id)
    target, target_role = ensure_enabled_scored_target(db, target_id, "加分")
    cross_circle_performance = HR_PERFORMANCE_REGISTER in user.permissions
    if not cross_circle_performance or user.base_role.code == "ADMIN":
        ensure_scoped_hr_employee(db, user, target)
    target_category = scoring_category(target_role)
    target_duty_code = duty_code_at(db, target.id, recognition_date)
    is_self = target.id == user.id
    if active_recognition and (is_self or user.role.code not in ACTIVE_RECOGNITION_SENDER_CODES):
        raise HTTPException(403, "当前登记不能主动发送认可")
    if not is_self:
        if target_category == "supervisor":
            ensure_supervisor_target_allowed(db, user, target, recognition_date, "加分")
        elif not (PERFORMANCE_RECOGNITION_PERMISSIONS & user.permissions):
            raise HTTPException(403, "没有员工加分权限")
    attraction = db.get(Attraction, int(occurred_attraction_id or 0))
    if not attraction or not attraction.active or not attraction.recognition_venue:
        raise HTTPException(400, "请选择有效认可发生景点")
    target_circle = db.get(Attraction, target.attraction_id) if target.attraction_id else None
    if not target_circle or not target_circle.active or not target_circle.employee_circle:
        raise HTTPException(400, "被加分员工未配置有效景点圈")
    if (user.role.code == SCOPED_HR_ROLE_CODE and not cross_circle_performance
            and LEGACY_CIRCLE_BY_VENUE.get(attraction.name, attraction.name) != target_circle.name):
        raise HTTPException(403, "景点圈HR只能登记所属景点圈发生的认可")
    recognition_type = db.get(RecognitionType, int(recognition_type_id or 0))
    if not recognition_type or not recognition_type.active:
        raise HTTPException(400, "请选择有效认可类型")
    if recognition_type.code in DEDICATED_RECOGNITION_TYPE_CODES:
        raise HTTPException(400, "POC特别贡献只能通过专用入口开具")
    selected_recognizer = str(recognizer_employee_id or "").strip()
    score_policy = scoring_config.category(db, 'recognition', target_category, recognition_type.code, recognition_date)
    if not score_policy['active']:
        raise HTTPException(400, '该认可类别在此日期或人群未启用')
    special_rule = ({'option_id':'special:'+recognition_type.code,'name':score_policy.get('name', recognition_type.name),'score':Decimal(str(score_policy['score'])),
                     'monthly_limit':score_policy['count']} if score_policy['mode']=='fixed' else None)
    recognizer_role = None
    if special_rule:
        if selected_recognizer != special_rule["option_id"]:
            raise HTTPException(400, f"认可类型为{recognition_type.name}时，认可人/签卡人必须选择{recognition_type.name}")
        recognizer = user.employee
        recognizer_name = special_rule["name"]
        recognizer_role_name = "系统固定分值"
        fraction = special_rule["score"]
    else:
        if selected_recognizer.startswith("special:"):
            raise HTTPException(400, "普通认可类型必须选择实际认可人/签卡人")
        try:
            recognizer_id = int(selected_recognizer)
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "请选择有效认可人") from exc
        recognizer = db.get(Employee, recognizer_id)
        recognizer_role = recognizer_role_for_date(db, recognizer.id, recognition_date) if recognizer else None
        if not recognizer or not employed_on(recognizer, min(recognition_date, date.today().isoformat())) or not recognizer_role or recognizer_role.code not in RECOGNIZER_CODES:
            raise HTTPException(400, "请选择有效认可人")
        recognizer_choices = {row["id"]: row for row in recognizer_options(db, target_circle.id, recognition_date)}
        allowed_ids = set(recognizer_choices)
        if recognizer.id not in allowed_ids:
            raise HTTPException(400, "认可人必须是TALEAD/LEAD或TAGSM及以上的非HR在职人员")
        if recognizer.id == target.id:
            raise HTTPException(400, "认可人不能是被加分员工本人")
        if target_category == "supervisor":
            # Supervisors are recognized by TA GSM and above; while acting as TA GSM by GSM, AM or OM.
            allowed_codes = ACTING_TA_GSM_RECOGNIZER_CODES if target_duty_code == "TA_GSM" else SENIOR_RECOGNIZER_CODES
            if recognizer_role.code not in allowed_codes:
                raise HTTPException(400, "代理TA GSM期间的认可人必须是GSM、AM或OM" if target_duty_code == "TA_GSM" else "主管的认可人必须是TA GSM、GSM、AM或OM")
        recognizer_name = recognizer.name
        recognizer_role_name = recognizer_choices[recognizer.id]["role_name"]
        fraction = recognition_score_for_role(db, recognizer_role.id, recognition_date, target_role.code)
    if not is_self and not special_rule and target_duty_code == "TA_SUPERVISOR" and user.role.code in LEADER_CODES:
        raise HTTPException(403, "该员工认可日期处于代理TA主管期间，主管和TA主管不能为其代录加分")
    quota_code = recognition_type.code if special_rule and score_policy["count"] == 1 and score_policy["overflow"] == "block" else None
    reviewer = current_leader_for_employee(db, target.id) if is_self else None
    if reissue_of_id is not None and not active_recognition:
        raise HTTPException(400, "请使用原签卡对应的主动认可入口重新发卡")
    if is_self and not shared_file and (not image or not image.filename):
        raise HTTPException(400, "CM/TR本人登记必须上传1张认可图片")
    file_row = None
    row = RecognitionRecord(
        employee_id=target.id,
        employee_no=target.employee_no,
        employee_name=target.name,
        employee_role_snapshot=target_role.name,
        employee_role_code_snapshot=target_role.code,
        home_attraction_id=target.attraction_id,
        home_attraction_name=target.attraction.name if target.attraction else "",
        occurred_attraction_id=attraction.id,
        recognition_date=recognition_date,
        recognition_month=recognition_date[:7],
        recognition_type_id=recognition_type.id,
        recognition_type_name=score_policy.get('name', recognition_type.name),
        content=content,
        recognizer_employee_id=recognizer.id,
        recognizer_name=recognizer_name,
        recognizer_role_snapshot=recognizer_role_name,
        recognizer_role_code_snapshot=(recognizer_choices[recognizer.id]["identity_role_code"]
            if recognizer_role_name == TEMPORARY_RECOGNIZER_LABEL else recognizer_role.code if recognizer_role else None),
        operator_employee_id=user.id,
        operator_name=user.name,
        operator_role_snapshot=user.role.name,
        operator_role_code_snapshot=user.role.code,
        operator_base_role_code_snapshot=user.base_role.code,
        recognizer_base_role_code_snapshot=(
            recognizer_choices[recognizer.id]["identity_role_code"] if recognizer_role_name == TEMPORARY_RECOGNIZER_LABEL
            else (base_role_at(db, recognizer.id, recognition_date) or recognizer_role).code if recognizer_role else None
        ),
        employee_acting_duty_code=target_duty_code,
        source="self" if is_self else "manager",
        fraction=fraction,
        scoring_policy_json=scoring_config.dump(score_policy),
        status="pending" if is_self else "confirmed",
        assigned_reviewer_id=reviewer.id if reviewer else None,
    )
    try:
        image_error = None
        if (is_self or active_recognition) and shared_file is None and image and image.filename:
            # Finish image IO before reserving SQLite's writer.
            try:
                file_row = await save_image_upload(db, image, user.id, persist=False)
            except HTTPException as exc:
                # Let an existing receipt or same-day warning take precedence.
                image_error = exc
        db.add(row)
        db.flush()
        # Resolve concurrent retries before applying rules for a new card.
        remember_submission(db, user.id, "recognition", request_key, row.id, payload_digest)
        ensure_employee_month_open(db, row.recognition_month, (row.employee_id,), (target_circle.id,), "新增签卡")
        if reissue_of_id is not None and reissue_original(db, user, reissue_of_id).poc_period_type:
            raise HTTPException(400, "请使用原签卡对应的主动认可入口重新发卡")
        # The insert holds the writer, so another submission cannot pass the
        # same-day check against the same set of records.
        fixed_signer = RecognitionRecord.recognizer_role_snapshot == "系统固定分值"
        same_signer = fixed_signer if special_rule else (
            (RecognitionRecord.recognizer_employee_id == recognizer.id) & ~fixed_signer
        )
        active_same_day_rows = (
            db.query(RecognitionRecord)
            .filter(
                RecognitionRecord.id != row.id,
                RecognitionRecord.employee_id == target.id,
                RecognitionRecord.recognition_date == recognition_date,
                RecognitionRecord.recognition_type_id == recognition_type.id,
                same_signer,
                RecognitionRecord.status.in_(("pending", "confirmed")),
            )
            .order_by(RecognitionRecord.submitted_at.asc(), RecognitionRecord.id.asc())
            .all()
        )
        if active_same_day_rows:
            signer_key = special_rule["option_id"] if special_rule else recognizer.id
            duplicate_group = f"{recognition_date}:{target.id}:{recognition_type.id}:{signer_key}"
            token_required = is_self or same_day_duplicate_token is not None
            if token_required or not same_day_duplicate_confirmed:
                sent_ids = set()
                if is_self:
                    other_confirmed_ids = [item.id for item in active_same_day_rows
                                           if item.status == "confirmed" and item.operator_employee_id != user.id]
                    if other_confirmed_ids:
                        sent_ids = {rid for (rid,) in db.query(RecognitionInboxItem.recognition_id)
                                    .filter(RecognitionInboxItem.recognition_id.in_(other_confirmed_ids)).all()}
                previous_records = []
                matches = []
                for item in active_same_day_rows:
                    previous = {
                        "id": item.id,
                        "submitted_at": item.submitted_at.strftime("%Y-%m-%d %H:%M"),
                        "status": item.status,
                        "content": item.content,
                        **({"active_sender": item.operator_name} if item.id in sent_ids else {}),
                    }
                    entry_index = (batch_row_indices or {}).get(item.id)
                    if entry_index is not None:
                        # A rolled-back batch can get different row IDs and timestamps on retry.
                        previous["batch_entry_index"] = entry_index
                        matches.append({"batch_entry_index": entry_index, "content": item.content})
                    else:
                        matches.append(previous)
                    previous_records.append(previous)
                matches.sort(key=lambda item: (item.get("id", 0), item.get("batch_entry_index", 0)))
                token = submission_payload_digest({"group": duplicate_group, "matches": matches, "user_id": user.id})
                if not same_day_duplicate_confirmed or token != same_day_duplicate_token:
                    message = (
                        f"{recognition_date} 已收到别人主动发来的认可，签卡人和认可类型相同。请确认本次是否为另一项独立表现。"
                        if sent_ids else "该员工今日已由该认可人登记过同类认可，请确认是否为另一项独立表现。"
                    )
                    if same_day_duplicate_token:
                        message = f"同日同类记录已更新，请重新核对。{message}"
                    raise HTTPException(
                        409,
                        {
                            "code": "SAME_DAY_RECOGNITION_DUPLICATE",
                            "message": message,
                            "previous_records": previous_records,
                            "same_day_duplicate_token": token,
                        },
                    )
            for index, item in enumerate(active_same_day_rows, start=1):
                item.same_day_duplicate_group = duplicate_group
                item.same_day_duplicate_sequence = index
            row.same_day_duplicate_group = duplicate_group
            row.same_day_duplicate_sequence = len(active_same_day_rows) + 1
        if quota_code and db.query(RecognitionMonthlyQuota).filter_by(
            employee_id=target.id, quota_code=quota_code, quota_month=recognition_date[:7]
        ).first():
            message = "该员工本月已经登记过表扬信，每名员工每月只能获得一次表扬信加分" if recognition_type.code == "COMMENDATION_LETTER" else "本类别每名员工每月只能计分一次"
            raise HTTPException(409, message)
        if image_error is not None:
            raise image_error
        # The write lock acquired by flush serializes this check with qualification cancellation.
        if recognizer_role_name == TEMPORARY_RECOGNIZER_LABEL and recognizer.id not in temporary_recognizer_ids(db, recognition_date):
            raise HTTPException(409, "临时主管认可资格已变更，请刷新后重新选择认可人")
        scoring_config.reserve_count(db, row, score_policy)
        if row.status == "confirmed":
            apply_monthly_category_cap(db, row, recognition_type)
            if active_recognition:
                db.add(RecognitionInboxItem(recognition_id=row.id))
            if reissue_of_id is not None:
                db.add(RecognitionReissue(original_id=reissue_of_id, replacement_id=row.id))
            db.flush()
        if quota_code:
            db.add(
                RecognitionMonthlyQuota(
                    employee_id=target.id,
                    quota_code=quota_code,
                    quota_month=recognition_date[:7],
                    recognition_id=row.id,
                )
            )
            db.flush()
        if file_row is not None:
            db.add(file_row)
            db.flush()
        evidence = shared_file or file_row
        if evidence is not None:
            row.attachments.append(RecognitionAttachment(file_id=evidence.id, attachment_type="evidence", sort_order=1))
            db.flush()
        audit_payload = recognition_payload(row)
        if evidence is not None:
            audit_payload["image"] = {"sha256": evidence.sha256, "size": evidence.file_size, "type": evidence.mime_type}
        write_audit(db, user.employee, "登记签卡", "recognition", row.id, after=audit_payload, ip_address=client_ip(request))
        sync_activity_points(db, row)
        if commit:
            with stage('commit_ms'):
                db.commit()
    except IntegrityError as exc:
        if not commit:
            raise
        db.rollback()
        if file_row:
            path = (FILE_DIR / file_row.storage_key).resolve()
            if FILE_DIR.resolve() in path.parents:
                path.unlink(missing_ok=True)
        duplicate_row = find_previous()
        if duplicate_row:
            return {"ok": True, "record": recognition_payload(duplicate_row), "duplicate": True}
        if reissue_of_id is not None and db.get(RecognitionReissue, reissue_of_id):
            raise HTTPException(409, "原签卡已重新发卡") from exc
        if quota_code:
            raise HTTPException(409, ("该员工本月已经登记过表扬信，每名员工每月只能获得一次表扬信加分" if recognition_type.code == "COMMENDATION_LETTER" else "本类别每名员工每月只能计分一次")) from exc
        raise
    except Exception:
        if not commit:
            raise
        db.rollback()
        if file_row:
            path = (FILE_DIR / file_row.storage_key).resolve()
            if FILE_DIR.resolve() in path.parents:
                path.unlink(missing_ok=True)
        raise
    if commit:
        invalidate_data_caches()
    response = {"ok": True, "record": recognition_payload(row)}
    if is_self:
        response["encouragement_options"] = encouragement_options(
            record_id=row.id,
            recognition_type_name=recognition_type.name,
            content=row.content,
            stage="submitted",
        )
    return response


@router.post("/recognitions/batch")
async def create_self_recognition_batch(
    request: Request, entries: str = Form(...), idempotency_key: str = Form(...),
    image: UploadFile = File(...), db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    """One upload and one transaction, with ordinary independent recognition rows."""
    identify(user.id)
    if user.base_role.code not in FRONTLINE_CODES or "SELF_RECOGNITION" not in user.permissions:
        raise HTTPException(403, "此入口仅供CM/TR及TA主管本人登记")
    key = normalize_request_key(idempotency_key)
    if not key:
        raise HTTPException(400, "缺少提交标识")
    try:
        items = json.loads(entries)
    except (ValueError, TypeError):
        raise HTTPException(400, "登记字段无法解析，请重新提交")
    if not isinstance(items, list) or not 1 <= len(items) <= 5:
        raise HTTPException(400, "一次只能提交1至5条认可")
    fields = {"recognition_date", "occurred_attraction_id", "recognition_type_id", "recognizer_employee_id", "content"}
    confirmation_fields = {"same_day_duplicate_confirmed", "same_day_duplicate_token"}
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict) or set(item) - fields - confirmation_fields:
            raise HTTPException(400, f"第{index}条：登记字段无效，不允许指定其他员工")
        if any(not isinstance(item.get(name), (str, int)) or isinstance(item.get(name), bool) or not str(item[name]).strip() for name in fields):
            raise HTTPException(400, f"第{index}条：日期、类型、内容、景点和认可人均须填写")
        if not isinstance(item.get("same_day_duplicate_confirmed", False), bool):
            raise HTTPException(400, f"第{index}条：重复登记确认字段无效")
        token = item.get("same_day_duplicate_token")
        if token is not None and (not isinstance(token, str) or len(token) != 64 or any(c not in "0123456789abcdef" for c in token)):
            raise HTTPException(400, f"第{index}条：重复登记确认标识无效")
        if not isinstance(item["content"], str) or not isinstance(item["recognition_date"], str):
            raise HTTPException(400, f"第{index}条：日期和内容必须是文字")
        try:
            item["occurred_attraction_id"] = int(item["occurred_attraction_id"])
            item["recognition_type_id"] = int(item["recognition_type_id"])
        except (ValueError, TypeError):
            raise HTTPException(400, f"第{index}条：景点或认可类型无效")
    digest = hashlib.sha256()
    size = 0
    while chunk := await image.read(1024 * 1024):
        size += len(chunk)
        if size > 100 * 1024 * 1024:
            raise HTTPException(413, "认可图片不能超过100MB")
        digest.update(chunk)
    await image.seek(0)
    # Confirmation snapshots can change before acceptance. They are not part of the saved content.
    receipt_entries = [{k: v for k, v in item.items() if k != "same_day_duplicate_token"} for item in items]
    payload_digest = submission_payload_digest({"entries": receipt_entries, "image_sha256": digest.hexdigest()})
    shared = None
    try:
        # Finish upload IO before holding the database write reservation.
        shared = await save_image_upload(db, image, user.id, persist=False)
        # Authentication reads have already opened a session; acquire a write
        # reservation before validating quotas and recording the complete batch.
        db.rollback()
        with stage('write_lock_ms'):
            db.execute(text("BEGIN IMMEDIATE"))
        previous = existing_submission(db, user.id, "recognition_batch", key, RecognitionRecord, payload_digest)
        if previous:
            records = [existing_submission(db, user.id, "recognition_batch_item", f"{key}:{i}", RecognitionRecord) for i in range(len(items))]
            result = {"ok": True, "records": [recognition_payload(row) for row in records], "duplicate": True}
            db.rollback()
            (FILE_DIR / shared.storage_key).unlink(missing_ok=True)
            return result
        db.add(shared)
        db.flush()
        results = []
        batch_row_indices = {}
        for index, item in enumerate(items, 1):
            try:
                with stage('record_ms'):
                    result = await _create_recognition(request, item["recognition_date"], item["occurred_attraction_id"],
                        item["recognition_type_id"], str(item["recognizer_employee_id"]), item["content"],
                        None, None, item.get("same_day_duplicate_confirmed", False), None, db, user,
                        shared_file=shared, commit=False, same_day_duplicate_token=item.get("same_day_duplicate_token"),
                        batch_row_indices=batch_row_indices)
            except HTTPException as exc:
                detail = dict(exc.detail) if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
                detail["entry_index"] = index
                detail["message"] = f"第{index}条：{detail.get('message', '登记失败')}"
                raise HTTPException(exc.status_code, detail) from exc
            results.append(result)
            batch_row_indices[result["record"]["id"]] = index
            remember_submission(db, user.id, "recognition_batch_item", f"{key}:{index-1}", result["record"]["id"])
        remember_submission(db, user.id, "recognition_batch", key, results[0]["record"]["id"], payload_digest)
        with stage('commit_ms'):
            db.commit()
    except Exception:
        db.rollback()
        if shared:
            path = (FILE_DIR / shared.storage_key).resolve()
            if FILE_DIR.resolve() in path.parents:
                path.unlink(missing_ok=True)
        raise
    invalidate_data_caches()
    return {"ok": True, "records": [result["record"] for result in results],
            "encouragement_options": results[0].get("encouragement_options", [])}


def ensure_poc_issuer(user: V2User) -> None:
    if user.role.code not in SENIOR_RECOGNIZER_CODES | {"ADMIN"} or "POC_ISSUE" not in user.permissions:
        raise HTTPException(403, "仅TA GSM、GSM、AM、OM可以开具POC特别贡献")


def poc_amount(points: str) -> Decimal:
    try:
        amount = Decimal(str(points))
    except InvalidOperation as exc:
        raise HTTPException(400, "POC分值必须为1至5的整数") from exc
    if not amount.is_finite() or amount not in {Decimal("1"), Decimal("2"), Decimal("3"), Decimal("4"), Decimal("5")}:
        raise HTTPException(400, "POC分值必须为1至5分")
    return amount


def poc_day(value: str) -> date:
    day = parse_iso_date(value, "认可日期")
    if day.isoformat() != value:
        raise HTTPException(400, "认可日期格式必须为YYYY-MM-DD")
    return day


def poc_recognition_type(db: Session) -> RecognitionType:
    recognition_type = db.query(RecognitionType).filter_by(code="POC", active=True).first()
    if not recognition_type:
        raise HTTPException(500, "POC认可类型尚未初始化")
    return recognition_type


def build_poc_recognition(
    db: Session, user: V2User, employee_id: int, day: date, amount: Decimal,
    poc_period_type: str, reason: str, recognition_type: RecognitionType,
) -> RecognitionRecord:
    if poc_period_type not in {"month", "quarter"}:
        raise HTTPException(400, "请选择月度或季度认可周期")
    if not reason or len(reason) > 100:
        raise HTTPException(400, "特别贡献原因必填且不能超过100字")
    target, target_role = ensure_enabled_poc_target(db, employee_id)
    if target.id == user.id:
        raise HTTPException(403, "不能为本人开具POC特别贡献")
    recognition_date = day.isoformat()
    acting_duty = duty_code_at(db, target.id, recognition_date)
    if acting_duty == "TA_GSM":
        raise HTTPException(403, "代理TA GSM期间的主管不能由他人开具POC，请其本人登记后由AM或正式GSM复核")
    target_circle = db.get(Attraction, target.attraction_id) if target.attraction_id else None
    if not target_circle or not target_circle.employee_circle:
        raise HTTPException(400, "被认可员工未配置有效景点圈")
    period_key = recognition_date[:7] if poc_period_type == "month" else f"{day.year}-Q{((day.month - 1) // 3) + 1}"
    return RecognitionRecord(
        employee_id=target.id, employee_no=target.employee_no, employee_name=target.name,
        employee_role_snapshot=target_role.name, employee_role_code_snapshot=target_role.code,
        home_attraction_id=target.attraction_id, home_attraction_name=target.attraction.name if target.attraction else "",
        occurred_attraction_id=target_circle.id, recognition_date=recognition_date, recognition_month=recognition_date[:7],
        recognition_type_id=recognition_type.id, recognition_type_name=recognition_type.name, content="POC特别贡献",
        recognizer_employee_id=user.id, recognizer_name=user.name, recognizer_role_snapshot=user.role.name,
        recognizer_role_code_snapshot=user.role.code, operator_employee_id=user.id, operator_name=user.name,
        operator_role_snapshot=user.role.name, operator_role_code_snapshot=user.role.code, source="manager",
        operator_base_role_code_snapshot=user.base_role.code, recognizer_base_role_code_snapshot=user.base_role.code,
        employee_acting_duty_code=acting_duty,
        fraction=amount, credited_fraction=amount, monthly_cap_status="not_applicable", status="confirmed",
        poc_period_type=poc_period_type, poc_period_key=period_key, poc_reason=reason,
    )


def deliver_poc_recognition(
    db: Session, user: V2User, row: RecognitionRecord, request: Request, *, batch_line: int | None = None,
) -> None:
    db.add(RecognitionInboxItem(recognition_id=row.id))
    write_audit(
        db, user.employee, "登记POC特别贡献", "recognition", row.id, after=recognition_payload(row),
        reason=f"Excel批量导入第{batch_line}行" if batch_line is not None else None, ip_address=client_ip(request),
    )
    sync_activity_points(db, row)


@router.post("/recognitions/poc")
def create_poc_recognition(
    request: Request,
    recognition_date: str = Form(...),
    employee_id: int = Form(...),
    points: str = Form(...),
    poc_period_type: str = Form(...),
    poc_reason: str = Form(...),
    idempotency_key: str | None = Form(None),
    reissue_of_id: int | None = Form(None, gt=0),
    db: Session = Depends(get_db),
    user: V2User = Depends(require_permissions("POC_ISSUE")),
):
    ensure_poc_issuer(user)
    request_key = normalize_request_key(idempotency_key)
    payload_digest = submission_payload_digest(
        {
            "employee_id": int(employee_id),
            "recognition_date": recognition_date.strip(),
            "points": points.strip(),
            "poc_period_type": poc_period_type.strip(),
            "poc_reason": poc_reason.strip(),
            **({"reissue_of_id": reissue_of_id} if reissue_of_id is not None else {}),
        }
    )
    duplicate_row = existing_submission(db, user.id, "poc", request_key, RecognitionRecord, payload_digest)
    if duplicate_row:
        return {"ok": True, "record": recognition_payload(duplicate_row), "duplicate": True}
    day = poc_day(recognition_date)
    row = build_poc_recognition(
        db, user, employee_id, day, poc_amount(points), poc_period_type, poc_reason.strip(), poc_recognition_type(db),
    )
    try:
        db.add(row)
        db.flush()
        remember_submission(db, user.id, "poc", request_key, row.id, payload_digest)
        ensure_employee_month_open(db, row.recognition_month, (row.employee_id,), (row.home_attraction_id,), "新增POC特别贡献")
        if reissue_of_id is not None:
            if not reissue_original(db, user, reissue_of_id).poc_period_type:
                raise HTTPException(400, "请使用原签卡对应的主动认可入口重新发卡")
            db.add(RecognitionReissue(original_id=reissue_of_id, replacement_id=row.id))
        deliver_poc_recognition(db, user, row, request)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        duplicate_row = existing_submission(db, user.id, "poc", request_key, RecognitionRecord, payload_digest)
        if duplicate_row:
            return {"ok": True, "record": recognition_payload(duplicate_row), "duplicate": True}
        if reissue_of_id is not None and db.get(RecognitionReissue, reissue_of_id):
            raise HTTPException(409, "原签卡已重新发卡") from exc
        raise HTTPException(409, "POC特别贡献提交冲突，请刷新后重试") from exc
    except HTTPException:
        db.rollback()
        raise
    invalidate_data_caches()
    return {"ok": True, "record": recognition_payload(row)}


@router.get("/recognitions/poc-batch/template")
def download_poc_batch_template(user: V2User = Depends(require_permissions("POC_ISSUE"))):
    ensure_poc_issuer(user)
    filename = quote("特别贡献认可导入模板.xlsx")
    return Response(
        poc_template(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=poc-recognition-template.xlsx; filename*=UTF-8''{filename}",
                 "Cache-Control": "private, no-store"},
    )


def poc_batch_input(workbook: UploadFile, recognition_date: str):
    if not (workbook.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(400, "请导入下载并填好的 .xlsx 原文件。")
    content = workbook.file.read(POC_FILE_LIMIT + 1)
    if len(content) > POC_FILE_LIMIT:
        raise HTTPException(400, "认可模板文件不能超过 1 MB。")
    day = poc_day(recognition_date)
    lines = read_poc_workbook(content)
    data = sorted((row.employee_no, row.name, row.period_type, row.reason, row.points) for row in lines)
    scores = {row.points for row in lines}
    if len(scores) == 1:
        # Keep the receipt key for equivalent batches sent with the original common-score template.
        batch_key = submission_payload_digest({"date": day.isoformat(), "points": lines[0].points,
                                               "rows": [row[:-1] for row in data]})
    else:
        batch_key = submission_payload_digest({"date": day.isoformat(), "rows": data})
    return day, lines, batch_key


def plan_poc_batch(
    db: Session, user: V2User, day: date, lines: list[PocWorkbookRow], batch_key: str,
):
    recognition_type = poc_recognition_type(db)
    numbers = {alias for line in lines for alias in employee_number_aliases(line.employee_no)}
    matches: dict[str, list[Employee]] = {}
    for employee in db.query(Employee).filter(Employee.employee_no.in_(numbers)):
        matches.setdefault(employee_number(employee.employee_no), []).append(employee)
    scopes = employee_month_scopes(db, day.isoformat()[:7], [e.id for group in matches.values() for e in group])
    checked_circles = set()
    records, preview_rows, errors = [], [], []
    for line in lines:
        candidates = matches.get(line.employee_no, [])
        if len(candidates) != 1:
            message = "此员工号匹配到多个账号，请联系管理员核对。" if candidates else "该员工号未找到，请核对。"
            errors.append({"row": line.line, "message": message})
            continue
        target = candidates[0]
        if target.name.strip() != line.name:
            errors.append({"row": line.line, "message": "姓名与该员工号对应的在职档案不一致。"})
            continue
        try:
            row = build_poc_recognition(
                db, user, target.id, day, Decimal(line.points), line.period_type, line.reason, recognition_type,
            )
            for circle in (row.home_attraction_id, *scopes[target.id]):
                if circle not in checked_circles:
                    ensure_month_open(db, row.recognition_month, circle, "新增POC特别贡献")
                    checked_circles.add(circle)
        except HTTPException as exc:
            message = exc.detail.get("message") if isinstance(exc.detail, dict) else exc.detail
            errors.append({"row": line.line, "message": message})
            continue
        records.append(row)
        preview_rows.append({
            "row": line.line, "employee_name": row.employee_name, "employee_no": employee_number(row.employee_no),
            "circle": row.home_attraction_name, "role": row.employee_role_snapshot,
            "period_type": row.poc_period_type, "period_key": row.poc_period_key, "reason": row.poc_reason,
            "points": line.points,
        })
    poc_row_errors(errors)
    confirmation = submission_payload_digest({
        "batch": batch_key,
        "issuer": [user.id, user.role.code, user.name],
        "targets": sorted((row.employee_id, row.home_attraction_id, row.home_attraction_name,
                           row.employee_role_code_snapshot, row.employee_name, row.poc_period_type, row.poc_reason)
                          for row in records),
        "type": [recognition_type.id, recognition_type.name],
    })
    return records, preview_rows, confirmation


@router.post("/recognitions/poc-batch/preview")
def preview_poc_batch(
    workbook: UploadFile = File(...),
    recognition_date: str = Form(...),
    db: Session = Depends(get_db),
    user: V2User = Depends(require_permissions("POC_ISSUE")),
):
    ensure_poc_issuer(user)
    day, lines, batch_key = poc_batch_input(workbook, recognition_date)
    if existing_submission(db, user.id, "poc_batch", batch_key, RecognitionRecord):
        return {"duplicate": True, "sent_count": len(lines)}
    records, rows, confirmation = plan_poc_batch(db, user, day, lines, batch_key)
    return {
        "rows": rows, "recipient_count": len({row.employee_id for row in records}),
        "recognition_date": day.isoformat(), "confirmation": confirmation,
    }


@router.post("/recognitions/poc-batch/send")
def send_poc_batch(
    request: Request,
    workbook: UploadFile = File(...),
    recognition_date: str = Form(...),
    confirmation: str = Form(..., min_length=64, max_length=64),
    db: Session = Depends(get_db),
    user: V2User = Depends(require_permissions("POC_ISSUE")),
):
    ensure_poc_issuer(user)
    day, lines, batch_key = poc_batch_input(workbook, recognition_date)
    actor_id, account_id = user.id, user.account.id
    reserve_writer(db)
    try:
        employee = db.get(Employee, actor_id)
        account = db.get(UserAccount, account_id)
        if not employee or not employee.is_active or not account or not account.enabled or account.employee_id != actor_id:
            raise HTTPException(403, "签卡账号已不可用，请重新登录。")
        user = load_user_identity(db, employee, account)
        ensure_poc_issuer(user)
        if existing_submission(db, actor_id, "poc_batch", batch_key, RecognitionRecord, confirmation):
            db.rollback()
            return {"ok": True, "duplicate": True, "sent_count": len(lines)}

        records, _, current_confirmation = plan_poc_batch(db, user, day, lines, batch_key)
        if confirmation != current_confirmation:
            raise HTTPException(409, "表格或收件人信息已变化，请重新核对后再发送。")
        db.add_all(records)
        db.flush()
        for line, row in zip(lines, records):
            deliver_poc_recognition(db, user, row, request, batch_line=line.line)
        remember_submission(db, actor_id, "poc_batch", batch_key, records[0].id, confirmation)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "本批认可未发送，请重新核对后再试。") from exc
    except Exception:
        db.rollback()
        raise
    invalidate_data_caches()
    return {"ok": True, "sent_count": len(records)}


@router.delete("/recognitions/{record_id}")
def withdraw_recognition(
    record_id: int, request: Request, reason: str | None = Body(None, embed=True, max_length=200),
    db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    reserve_writer(db)
    row = db.get(RecognitionRecord, record_id)
    if not row:
        raise HTTPException(404, "签卡记录不存在")
    if user.base_role.code == "ADMIN":
        ensure_scoped_hr_attraction(db, user, row.home_attraction_id)
    if row.source == EFFICIENCY_SOURCE:
        raise HTTPException(409, "季度效率加分由对应的季度名单覆盖调整。")
    if user.id not in (row.employee_id, row.operator_employee_id) and "SYSTEM_ADMIN" not in user.permissions:
        raise HTTPException(403, "只有CM/TR本人、原代录人或管理员可以撤回")
    if row.status == "void":
        raise HTTPException(400, "签卡记录已经撤回")
    ensure_employee_month_open(db, row.recognition_month, (row.employee_id,), (row.home_attraction_id,), "撤回签卡")
    before = recognition_payload(row)
    role_code, role_name, permission_scope = void_operator_snapshot(db, user)
    row.voided_from_status = row.status
    row.status = "void"
    row.voided_by = user.id
    row.voided_by_name = user.name
    row.voided_by_role_code = role_code
    row.voided_by_role_name = role_name
    row.void_permission_scope_snapshot = permission_scope
    row.voided_at = datetime.now()
    inbox_item = db.get(RecognitionInboxItem, row.id)
    row.void_reason = (reason or "").strip() or "用户撤回"
    if inbox_item:
        inbox_item.read_at = None
    db.query(RecognitionMonthlyQuota).filter(RecognitionMonthlyQuota.recognition_id == row.id).delete(synchronize_session=False)
    db.flush()
    write_audit(
        db,
        user.employee,
        "撤回签卡（留档）",
        "recognition",
        row.id,
        before=before,
        after=recognition_payload(row),
        reason=row.void_reason,
        ip_address=client_ip(request),
    )
    sync_activity_points(db, row)
    db.commit()
    invalidate_data_caches()
    return {"ok": True, "deducted_score": before["credited_fraction"] if before["status"] == "confirmed" else 0}


@router.get("/entered-recognitions")
def entered_recognitions(month: str | None = None, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    if "EMPLOYEE_ADD" not in user.permissions and "SYSTEM_ADMIN" not in user.permissions and not user.delegated("entries","void"):
        raise HTTPException(403, "没有代录查询权限")
    query = db.query(RecognitionRecord).filter(
        RecognitionRecord.operator_employee_id == user.id,
        RecognitionRecord.status != "void",
    )
    if user.base_role.code == "ADMIN" and user.admin_circles is not None:
        query = query.filter(RecognitionRecord.home_attraction_id.in_(user.admin_circles))
    if month:
        query = query.filter(RecognitionRecord.recognition_month == month)
    return [recognition_payload(row) for row in query.order_by(RecognitionRecord.submitted_at.desc()).limit(500).all()]


def direct_review_query(db: Session, reviewer_id: int, *, pending: bool):
    member_ids = direct_member_ids(db, reviewer_id)
    query = db.query(RecognitionRecord).filter(RecognitionRecord.employee_id.in_(member_ids))
    if pending:
        return query.filter(
            RecognitionRecord.status == "pending",
            ~select(RecognitionInboxItem.recognition_id).where(
                RecognitionInboxItem.recognition_id == RecognitionRecord.id
            ).exists(),
        )
    return query.filter(RecognitionRecord.status.in_(("confirmed", "rejected")))


def review_revision():
    # Read the record and its version in the same statement, including when a
    # second decision has returned the record to an earlier status.
    return select(func.coalesce(func.max(RecognitionReview.id), 0)).where(
        RecognitionReview.recognition_id == RecognitionRecord.id
    ).correlate(RecognitionRecord).scalar_subquery()


@router.get("/reviews")
def reviews(
    view: Literal["queue", "history"] = "queue",
    limit: int = Query(200, ge=1, le=500),
    offset: int = Query(0, ge=0),
    record_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
    user: V2User = Depends(require_permissions("REVIEW_DIRECT")),
):
    query = direct_review_query(db, user.id, pending=view == "queue")
    if record_id is not None:
        query = query.filter(RecognitionRecord.id == record_id)
    if view == "history":
        query = query.order_by(RecognitionRecord.submitted_at.desc(), RecognitionRecord.id.desc())
    else:
        query = query.order_by(RecognitionRecord.submitted_at.asc(), RecognitionRecord.id.asc())
    total = query.count()
    rows = query.add_columns(review_revision()).offset(offset).limit(limit).all()
    readonly_ids = set(db.scalars(select(RecognitionInboxItem.recognition_id).where(
        RecognitionInboxItem.recognition_id.in_([row.id for row, _ in rows]),
    )).all()) if view == "history" and rows else set()
    return {
        "view": view,
        "items": [{**recognition_payload(row), "review_read_only": row.id in readonly_ids,
                   "review_revision": rev} for row, rev in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(rows) < total,
    }


def supervisor_review_query(db: Session, user: V2User):
    """Self-submitted supervisor records: any formal GSM reviews them across
    circles, including acting TA GSM records; AM reviews acting records only."""
    if "REVIEW_SUPERVISOR" not in user.permissions:
        raise HTTPException(403, "仅正式GSM、AM可以复核主管签卡")
    acting = RecognitionRecord.employee_acting_duty_code == "TA_GSM"
    not_acting = or_(RecognitionRecord.employee_acting_duty_code.is_(None), RecognitionRecord.employee_acting_duty_code != "TA_GSM")
    scopes = ([not_acting, acting] if user.has_role("GSM") or user.delegated("supervisor") else []) + ([acting] if user.has_role("AM") else [])
    return db.query(RecognitionRecord).filter(
        RecognitionRecord.source == "self",
        RecognitionRecord.employee_role_code_snapshot == "SUPERVISOR",
        RecognitionRecord.employee_id != user.id,
        or_(*scopes) if scopes else RecognitionRecord.id == -1,
    )


@router.get("/supervisor-reviews")
def supervisor_reviews(
    view: Literal["queue", "history"] = "queue",
    limit: int = Query(200, ge=1, le=500),
    offset: int = Query(0, ge=0),
    record_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    query = supervisor_review_query(db, user)
    if record_id is not None:
        query = query.filter(RecognitionRecord.id == record_id)
    if view == "history":
        query = query.filter(RecognitionRecord.status.in_(("confirmed", "rejected"))).order_by(RecognitionRecord.submitted_at.desc(), RecognitionRecord.id.desc())
    else:
        query = query.filter(RecognitionRecord.status == "pending").order_by(RecognitionRecord.submitted_at.asc(), RecognitionRecord.id.asc())
    total = query.count()
    rows = query.add_columns(review_revision()).offset(offset).limit(limit).all()
    return {
        "view": view,
        "items": [{**recognition_payload(row), "review_revision": rev} for row, rev in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(rows) < total,
    }


@router.post("/supervisor-reviews/{record_id}")
def review_supervisor_recognition(record_id: int, payload: dict, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    reserve_writer(db)
    row = supervisor_review_query(db, user).filter(RecognitionRecord.id == record_id).first()
    if not row:
        raise HTTPException(404, "主管签卡不存在或不在复核范围内")
    return apply_recognition_review(db, row, payload, request, user)


@router.post("/reviews/{record_id}")
def review_recognition(record_id: int, payload: dict, request: Request, db: Session = Depends(get_db), user: V2User = Depends(require_permissions("REVIEW_DIRECT"))):
    reserve_writer(db)
    row = db.get(RecognitionRecord, record_id)
    if not row or row.employee_id not in direct_member_ids(db, user.id):
        raise HTTPException(404, "直属组员签卡不存在")
    if db.get(RecognitionInboxItem, row.id):
        raise HTTPException(403, "上级主动发出的认可仅供查看，不能复核或还原")
    return apply_recognition_review(db, row, payload, request, user)


def apply_recognition_review(db: Session, row: RecognitionRecord, payload: dict, request: Request, user: V2User) -> dict:
    if row.employee_id == user.id:
        raise HTTPException(403, "不能复核本人的签卡")
    ensure_employee_month_open(db, row.recognition_month, (row.employee_id,), (row.home_attraction_id,), "复核签卡")
    action = str(payload.get("action") or "")
    mapping = {"confirm": "confirmed", "reject": "rejected", "restore": "pending"}
    if action not in mapping:
        raise HTTPException(400, "无效操作")
    before = row.status
    after = mapping[action]
    allowed_actions = {
        "pending": {"confirm", "reject"},
        "confirmed": {"restore"},
        "rejected": {"restore"},
    }
    expected = payload.get("expected_revision", 0)
    if (type(expected) is not int or not 0 <= expected < 2**63
            or action not in allowed_actions.get(before, set())):
        raise HTTPException(409, {
            "code": "RECOGNITION_REVIEW_STATE_CHANGED",
            "message": "记录状态已经变化，请刷新后按当前状态操作",
        })
    review_note = str(payload.get("note") or "").strip() or None
    if action == "reject" and not review_note:
        raise HTTPException(400, "请填写不通过原因")
    if review_note and len(review_note) > 1000:
        raise HTTPException(400, "复核说明不能超过1000字")
    claimed = db.execute(
        update(RecognitionRecord)
        .where(RecognitionRecord.id == row.id, RecognitionRecord.status == before,
               review_revision() == expected)
        .values(
            status=after,
            reviewed_by=user.id,
            reviewed_by_name=user.name,
            reviewed_at=datetime.now(),
            review_note=review_note,
        )
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, {
            "code": "RECOGNITION_REVIEW_STATE_CHANGED",
            "message": "记录已被其他人处理，请刷新后重试",
        })
    db.refresh(row)
    recognition_type = db.get(RecognitionType, row.recognition_type_id)
    if after == "confirmed" and recognition_type:
        apply_monthly_category_cap(db, row, recognition_type)
    elif after in {"pending", "rejected"}:
        row.credited_fraction = Decimal("0.00")
        row.monthly_cap_status = "not_applicable"
        row.monthly_cap_reason = None
    frozen_policy = json.loads(row.scoring_policy_json) if row.scoring_policy_json else None
    if frozen_policy:
        quota_code = recognition_type.code if recognition_type and frozen_policy['mode']=='fixed' and frozen_policy['count']==1 and frozen_policy['overflow']=='block' else None
    else:
        quota_code = recognition_type.code if recognition_type and recognition_type.code == 'COMMENDATION_LETTER' else None
    if after in ('pending','confirmed') and frozen_policy:
        scoring_config.reserve_count(db, row, frozen_policy)
    quota = db.query(RecognitionMonthlyQuota).filter_by(recognition_id=row.id).first()
    if after == "rejected" and quota:
        db.delete(quota)
    elif after in {"pending", "confirmed"} and quota_code and not quota:
        occupied = db.query(RecognitionMonthlyQuota).filter_by(
            employee_id=row.employee_id, quota_code=quota_code, quota_month=row.recognition_month
        ).first()
        if occupied:
            raise HTTPException(409, "该员工本月已有其他表扬信记录，当前记录不能还原")
        db.add(
            RecognitionMonthlyQuota(
                employee_id=row.employee_id,
                quota_code=quota_code,
                quota_month=row.recognition_month,
                recognition_id=row.id,
            )
        )
    review = RecognitionReview(
        recognition_id=row.id,
        action=action,
        before_status=before,
        after_status=after,
        reviewer_id=user.id,
        reviewer_name=user.name,
        reviewer_role_code=user.role.code,
        reviewer_base_role_code=user.base_role.code,
        note=row.review_note,
    )
    db.add(review)
    write_audit(db, user.employee, "复核签卡", "recognition", row.id, before={"status": before}, after={"status": after}, reason=row.review_note, ip_address=client_ip(request))
    sync_activity_points(db, row)
    try:
        db.flush()
        result = {**recognition_payload(row), "review_revision": review.id}
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "该员工本月已有其他表扬信记录，当前记录不能还原") from exc
    invalidate_data_caches()
    return {"ok": True, "record": result}


@router.get("/my-entries")
def my_entries(
    month: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    keyword: str | None = None,
    status: str | None = None,
    record_type: str = "all",
    scope: str = "mine",
    page: int = 1,
    page_size: int = 100,
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    can_view_entries = bool({"EMPLOYEE_ADD", "SICK_REGISTER", "DEDUCTION_DIRECT", "DEDUCTION_ALL",
                             "SYSTEM_ADMIN", HR_PERFORMANCE_REGISTER} & user.permissions)
    poc_only = not can_view_entries and "POC_ISSUE" in user.permissions
    if not can_view_entries and not poc_only:
        raise HTTPException(403, "没有登记记录查询权限")
    if record_type not in {"all", "recognition", "deduction", "sick_leave", "follow_up"}:
        raise HTTPException(400, "记录类型无效")
    all_follow_ups = scope == "all_follow_ups"
    if all_follow_ups:
        if user.role.code not in GSM_CODES:
            raise HTTPException(403, "仅GSM和TA GSM可查看全部景点圈的重复违规跟进单")
        if record_type != "follow_up":
            raise HTTPException(400, "全部景点圈范围仅适用于重复违规跟进单")
    elif scope not in {"mine", "supervisors"}:
        raise HTTPException(400, "查询范围无效")
    if poc_only:
        if scope != "mine" or record_type not in {"all", "recognition"}:
            raise HTTPException(403, "仅可查看本人发出的POC特别贡献")
        record_type = "recognition"
    is_supervisor_entry_view = user.role.code in LEADER_CODES
    if scope == "supervisors" and not is_supervisor_entry_view:
        raise HTTPException(403, "仅TA主管或主管可查看全部主管登记记录")
    if scope == "supervisors" and record_type in {"recognition", "follow_up"}:
        raise HTTPException(400, "全部主管登记记录仅查询扣分和缺勤")
    parsed_start = parse_iso_date(start_date, "开始日期") if start_date else None
    parsed_end = parse_iso_date(end_date, "结束日期") if end_date else None
    if parsed_start and parsed_end and parsed_start > parsed_end:
        raise HTTPException(400, "开始日期不能晚于结束日期")
    page = max(1, page)
    page_size = min(max(10, page_size), 200)
    items: list[dict] = []
    supervisor_submitter_ids: set[int] = set()
    supervisor_role_names: set[str] = set()
    if scope == "supervisors":
        today_value = date.today().isoformat()
        supervisor_submitter_ids = {
            int(employee_id)
            for (employee_id,) in (
                db.query(EmployeeRoleAssignment.employee_id)
                .join(Role, Role.id == EmployeeRoleAssignment.role_id)
                .filter(
                    EmployeeRoleAssignment.status == "active",
                    EmployeeRoleAssignment.starts_on <= today_value,
                    or_(EmployeeRoleAssignment.ends_on.is_(None), EmployeeRoleAssignment.ends_on >= today_value),
                    Role.code.in_(LEADER_CODES),
                )
                .all()
            )
        }
        supervisor_role_names = {
            name for (name,) in db.query(Role.name).filter(Role.code.in_(LEADER_CODES), Role.active.is_(True)).all()
        }
    if scope != "supervisors" and record_type in {"all", "recognition"}:
        original_id = select(RecognitionReissue.original_id).where(
            RecognitionReissue.replacement_id == RecognitionRecord.id,
        ).correlate(RecognitionRecord).scalar_subquery()
        query = db.query(RecognitionRecord, RecognitionInboxItem.recognition_id, RecognitionReissue.replacement_id, original_id).outerjoin(
            RecognitionInboxItem, RecognitionInboxItem.recognition_id == RecognitionRecord.id,
        ).outerjoin(
            RecognitionReissue, RecognitionReissue.original_id == RecognitionRecord.id,
        ).filter(RecognitionRecord.operator_employee_id == user.id)
        if user.base_role.code == "ADMIN" and user.admin_circles is not None:
            query = query.filter(RecognitionRecord.home_attraction_id.in_(user.admin_circles))
        if poc_only:
            query = query.filter(RecognitionRecord.poc_period_type.is_not(None))
        if start_date:
            query = query.filter(RecognitionRecord.recognition_date >= start_date)
        if end_date:
            query = query.filter(RecognitionRecord.recognition_date <= end_date)
        if month and not (start_date or end_date):
            query = query.filter(RecognitionRecord.recognition_month == month)
        if keyword:
            value = like_escaped_pattern(employee_number(keyword))
            query = query.filter(or_(RecognitionRecord.employee_name.like(value, escape="\\"), RecognitionRecord.employee_no.like(value, escape="\\")))
        if status in RECOGNITION_FILTER_STATUSES:
            query = query.filter(RecognitionRecord.status == status)
        elif status == "void":
            query = query.filter(RecognitionRecord.status == "void", RecognitionInboxItem.recognition_id.is_not(None))
        elif status in ATTENDANCE_FILTER_STATUSES:
            query = query.filter(RecognitionRecord.id == -1)
        else:
            query = query.filter(or_(RecognitionRecord.status != "void", RecognitionInboxItem.recognition_id.is_not(None)))
        for row, inbox_id, replacement_id, previous_id in query.order_by(RecognitionRecord.submitted_at.desc()).all():
            payload = recognition_payload(row)
            if inbox_id is not None:
                payload["active_recognition"] = True
                if row.status == "void" and replacement_id is None:
                    payload["available_actions"].append("reissue")
                payload["replacement_id"] = replacement_id
                payload["reissued"] = previous_id is not None
            items.append(payload)
    if record_type in {"all", "deduction"}:
        query = db.query(DeductionRecord)
        if user.base_role.code == "ADMIN" and user.admin_circles is not None:
            query = query.filter(DeductionRecord.attraction_id_snapshot.in_(user.admin_circles))
        business_date = DeductionRecord.occurred_on
        business_month = DeductionRecord.deduction_month
        if is_supervisor_entry_view:
            query = query.outerjoin(DeductionOriginalUpgrade, DeductionOriginalUpgrade.record_id == DeductionRecord.id)
            original_id = DeductionOriginalUpgrade.record_id
            query = query.filter(or_(lead_statement_filter(), original_id.isnot(None))).add_entity(DeductionOriginalUpgrade)
            business_date = case((original_id.isnot(None), DeductionRecord.incident_date), else_=business_date)
            business_month = func.coalesce(DeductionOriginalUpgrade.original_month, business_month)
        if scope == "supervisors":
            if not supervisor_submitter_ids and not supervisor_role_names:
                query = query.filter(DeductionRecord.id == -1)
            else:
                scope_filters = []
                if supervisor_submitter_ids:
                    scope_filters.append(DeductionRecord.submitter_id.in_(supervisor_submitter_ids))
                if supervisor_role_names:
                    scope_filters.append(DeductionRecord.submitter_role_snapshot.in_(supervisor_role_names))
                query = query.filter(or_(*scope_filters))
        else:
            query = query.filter(DeductionRecord.submitter_id == user.id)
        if start_date:
            query = query.filter(business_date >= start_date)
        if end_date:
            query = query.filter(business_date <= end_date)
        if month and not (start_date or end_date):
            query = query.filter(business_month == month)
        if keyword:
            value = like_escaped_pattern(employee_number(keyword))
            query = query.filter(or_(DeductionRecord.employee_name.like(value, escape="\\"), DeductionRecord.employee_no.like(value, escape="\\")))
        if status in DEDUCTION_FILTER_STATUSES:
            query = query.filter(DeductionRecord.status == status)
        elif status in RECOGNITION_FILTER_STATUSES or status in ATTENDANCE_FILTER_STATUSES:
            query = query.filter(DeductionRecord.id == -1)
        for item in query.order_by(DeductionRecord.submitted_at.desc()):
            row, original = item if is_supervisor_entry_view else (item, None)
            payload = deduction_payload(row)
            if is_supervisor_entry_view:
                lead_statement_payload(payload)
                if original:
                    payload.update(deduction_level=original.original_level_name, points=float(original.original_points),
                                   actual_points=0, occurred_on=row.incident_date, deduction_month=original.original_month,
                                   status_name="已处理", void_reason="", available_actions=[])
            if row.submitter_id == user.id and row.status in {"pending_material", "material_failed"}:
                payload["available_actions"] = [*payload["available_actions"], "void"]
            items.append(payload)
    if record_type in {"all", "sick_leave"}:
        query = db.query(SickLeaveRecord).filter(SickLeaveRecord.import_source.notin_({"monthly_transaction_import", "single_backup"}))
        if user.base_role.code == "ADMIN" and user.admin_circles is not None:
            query = query.filter(SickLeaveRecord.attraction_id_snapshot.in_(user.admin_circles))
        if is_supervisor_entry_view:
            query = query.filter(SickLeaveRecord.employee_id == user.id)
        if scope == "supervisors":
            query = query.filter(SickLeaveRecord.submitted_by.in_(supervisor_submitter_ids) if supervisor_submitter_ids else SickLeaveRecord.id == -1)
        else:
            query = query.filter(SickLeaveRecord.submitted_by == user.id)
        if start_date:
            query = query.filter(SickLeaveRecord.leave_end_date >= start_date)
        if end_date:
            query = query.filter(SickLeaveRecord.leave_start_date <= end_date)
        if month and not (start_date or end_date):
            query = query.filter(SickLeaveRecord.attendance_month == month)
        if keyword:
            value = like_escaped_pattern(employee_number(keyword))
            query = query.join(Employee, Employee.id == SickLeaveRecord.employee_id).filter(or_(Employee.name.like(value, escape="\\"), Employee.employee_no.like(value, escape="\\")))
        if status in ATTENDANCE_FILTER_STATUSES:
            query = query.filter(SickLeaveRecord.status == status)
        elif status in RECOGNITION_FILTER_STATUSES:
            query = query.filter(SickLeaveRecord.id == -1)
        items.extend(sick_leave_payloads(db, query.order_by(SickLeaveRecord.submitted_at.desc()).all()))
    follow_up_total = None
    if user.base_role.code != "ADMIN" and scope != "supervisors" and record_type in {"all", "follow_up"}:
        query = db.query(DeductionFollowUp)
        if not all_follow_ups:
            query = query.filter_by(supervisor_id=user.id)
        if start_date:
            query = query.filter(DeductionFollowUp.occurred_on >= start_date)
        if end_date:
            query = query.filter(DeductionFollowUp.occurred_on <= end_date)
        if month and not (start_date or end_date):
            query = query.filter(DeductionFollowUp.occurred_on.like(f"{month}%"))
        if keyword:
            value = f"%{employee_number(keyword)}%"
            query = query.filter(or_(DeductionFollowUp.employee_name.like(value), DeductionFollowUp.employee_no.like(value)))
        if status in {"pending", "issued"}:
            query = query.filter(DeductionFollowUp.status == status)
        elif status and (all_follow_ups or status in {"active", "void", "confirmed", "rejected"}):
            query = query.filter(DeductionFollowUp.id == -1)
        if all_follow_ups:
            follow_up_total = query.count()
        query = query.order_by(DeductionFollowUp.created_at.desc(), DeductionFollowUp.id.desc())
        if all_follow_ups:
            query = query.offset((page - 1) * page_size).limit(page_size)
        for row in query.all():
            payload = deduction_follow_up_payload(row)
            if is_supervisor_entry_view:
                payload.update(issued_deduction_id=None, issued_at="", issued_by_name="",
                               status_name="已处理" if row.status == "issued" else "已提交经理处理")
            items.append(payload)
    items.sort(key=lambda row: row["submitted_at"], reverse=True)
    total = follow_up_total if all_follow_ups else len(items)
    start = (page - 1) * page_size
    page_items = items if all_follow_ups else items[start:start + page_size]
    missing_uploaders = [
        row for row in page_items if row["record_type"] == "deduction" and not row["material_uploaded_by_name"]
    ]
    historical_uploaders = historical_material_uploaders(db, (row["id"] for row in missing_uploaders))
    for row in missing_uploaders:
        row["material_uploaded_by_name"] = historical_uploaders.get(row["id"], "")
    if scope == "mine":
        own_deduction_ids = [row["id"] for row in page_items if row["record_type"] == "deduction"]
        if own_deduction_ids:
            rows = db.query(DeductionRecord).filter(DeductionRecord.id.in_(own_deduction_ids)).all()
            controls = correction_controls(db, user, rows)
            for row in page_items:
                if row["record_type"] == "deduction" and row["id"] in controls:
                    row["effective_date_correction"] = controls[row["id"]]
    active_deductions = sum(row["actual_points"] for row in items if row["record_type"] == "deduction")
    recognition_score = sum(row.get("credited_fraction", row["fraction"]) for row in items if row["record_type"] == "recognition" and row["status"] == "confirmed")
    active_sick_days = sum(row["leave_days"] for row in items if row["record_type"] == "sick_leave" and row["status"] == "active")
    charged_sick_days = sum(row["charged_days"] for row in items if row["record_type"] == "sick_leave" and row["status"] == "active")
    return {
        "items": page_items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "scope": scope,
        "summary": {
            "recognition_count": sum(row["record_type"] == "recognition" and row["status"] != "void" for row in items),
            "recognition_score": round(recognition_score, 2),
            "deduction_count": sum(row["record_type"] == "deduction" for row in items),
            "deduction_score": round(active_deductions, 2),
            "sick_leave_count": sum(row["record_type"] == "sick_leave" for row in items),
            "active_sick_days": round(active_sick_days, 1),
            "charged_sick_days": charged_sick_days,
            "follow_up_count": total if all_follow_ups else sum(row["record_type"] == "follow_up" for row in items),
        },
    }
