"""File serving and shared option endpoints."""
from __future__ import annotations
from datetime import date
from app.services import scoring_policies as scoring_config

from io import BytesIO
import re
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from app.v2_auth import V2User, current_user
from app.database.reference_data import EMPLOYEE_CIRCLES, LEGACY_CIRCLE_BY_VENUE, RECOGNITION_VENUES
from app.database.connection import FILE_DIR, get_db
from app.v2_models import AnnouncementAsset, AnnouncementDelivery, AnnouncementMedia, Attraction, DeductionLevel, DeductionRecord, DeductionType, Employee, RecognitionRecord, RecognitionAttachment, RecognitionInboxItem, RecognitionType, Role, SickLeaveRecord, StoredFile
from app.services.organization import direct_member_ids
from app.services.audit import write_audit
from app.services.deduction_dates import selectable_deduction_levels
from app.v2_watermark import watermark_image, watermark_pdf
from app.v2_preview_cache import watermarked_preview_cache
from app.access_policy import CIRCLE_HR_MANAGED_ROLE_CODES, HR_PERFORMANCE_REGISTER, SCOPED_HR_ROLE_CODE, scoped_hr_attraction_ids
from app.recognition_policy import DEDICATED_RECOGNITION_TYPE_CODES, SPECIAL_RECOGNITION_TYPES
from app.deduction_policy import (
    DEDUCTION_TYPE_ORDER, lead_statement_filter,
    DIRECT_HIDDEN_DEDUCTION_CODES,
    REPEAT_CONTROLLED_DEDUCTION_CODES,
    direct_only_deduction_user,
)
from app.role_constants import LEADER_CODES
from app.v2_models import DeductionOriginalUpgrade
from app.file_types import PREVIEW_IMAGE_EXTENSIONS, PREVIEW_PDF_EXTENSIONS

router = APIRouter()


def deduction_download_name(record: DeductionRecord, suffix: str) -> str:
    """Use event snapshots without changing the stored material or its original name."""
    parts = (record.incident_date, record.employee_name, record.deduction_type_name)
    safe = [re.sub(r'[<>:"/\\|?*\x00-\x1f]', '-', str(value)).strip(' .') or '未记录' for value in parts]
    return '_'.join(safe) + suffix


@router.get("/options")
def options(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    recognition_types = db.query(RecognitionType).filter(RecognitionType.active.is_(True)).order_by(RecognitionType.id).all()
    deduction_types = db.query(DeductionType).filter(DeductionType.active.is_(True)).all()
    deduction_order = {code: index for index, code in enumerate(DEDUCTION_TYPE_ORDER)}
    deduction_types.sort(key=lambda row: (deduction_order.get(row.code, len(deduction_order)), row.id))
    if direct_only_deduction_user(user):
        deduction_types = [row for row in deduction_types if row.code not in DIRECT_HIDDEN_DEDUCTION_CODES]
    day = date.today().isoformat()
    deduction_types = [row for row in deduction_types if scoring_config.category(db,'deduction','all',row.code,day)['active'] and
                       (scoring_config.category(db,'deduction','all',row.code,day)['direct'] if direct_only_deduction_user(user) else scoring_config.category(db,'deduction','all',row.code,day)['manager'])]
    role_query = db.query(Role).filter(Role.active.is_(True))
    if user.base_role.code != "SYSTEM_ADMIN":
        role_query = role_query.filter(Role.code != "ADMIN")
    if "HR_MANAGE" in user.permissions and "SYSTEM_ADMIN" not in user.permissions:
        role_query = role_query.filter(Role.code.in_(CIRCLE_HR_MANAGED_ROLE_CODES))
    circle_rows = (
        db.query(Attraction)
        .filter(Attraction.active.is_(True), Attraction.employee_circle.is_(True))
        .all()
    )
    venue_rows = (
        db.query(Attraction)
        .filter(Attraction.active.is_(True), Attraction.recognition_venue.is_(True))
        .all()
    )
    circles_by_name = {row.name: row for row in circle_rows}
    venues_by_name = {row.name: row for row in venue_rows}
    circles = [circles_by_name[name] for name in EMPLOYEE_CIRCLES if name in circles_by_name]
    venues = [venues_by_name[name] for name in RECOGNITION_VENUES if name in venues_by_name]
    performance_registration = {}
    if HR_PERFORMANCE_REGISTER in user.permissions:
        performance_registration["performance_registration"] = {
            "employee_circles": [{"id": row.id, "name": row.name} for row in circles],
            "recognition_venues": [{"id": row.id, "name": row.name} for row in venues],
        }
    allowed_attractions = scoped_hr_attraction_ids(db, user)
    if allowed_attractions is not None:
        circles = [row for row in circles if row.id in allowed_attractions]
        allowed_circle_names = {row.name for row in circles}
        venues = [row for row in venues if LEGACY_CIRCLE_BY_VENUE.get(row.name, row.name) in allowed_circle_names]
    if user.base_role.code == "ADMIN":
        performance_registration = {}
    circle_payload = [{"id": row.id, "name": row.name} for row in circles]
    return {
        "roles": [{"id": row.id, "code": row.code, "name": row.name} for row in role_query.order_by(Role.rank).all()],
        # Keep the legacy key for existing management screens; it now contains circles only.
        "attractions": circle_payload,
        "employee_circles": circle_payload,
        "recognition_venues": [{"id": row.id, "name": row.name} for row in venues],
        **performance_registration,
        "recognition_types": scoring_config.recognition_types(db, 'supervisor' if user.base_role.code=='SUPERVISOR' else 'frontline', day),
        "deduction_types": [
            {
                "id": row.id,
                "code": row.code,
                "name": scoring_config.category(db,'deduction','all',row.code,day).get('name',row.name),
                "repeat_check": scoring_config.repeats(db,row,day),
                "fixed_points": scoring_config.category(db,'deduction','all',row.code,day)['score'] if scoring_config.category(db,'deduction','all',row.code,day)['mode']=='fixed' else None,
            }
            for row in deduction_types
        ],
        "deduction_levels": [{"id": row.id, "code": row.code, "name": row.name, "points": float(scoring_config.level_score(db,row,day))} for row in db.query(DeductionLevel).filter(DeductionLevel.active.is_(True)).order_by(DeductionLevel.points).all()],
        "deduction_effective_date_levels": selectable_deduction_levels(db, user),
    }


@router.get("/files/{file_id}")
def download_file(file_id: int, preview: bool = False, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    row = db.get(StoredFile, file_id)
    if not row or row.status != "active":
        raise HTTPException(404, "文件不存在")
    media = db.query(AnnouncementMedia).filter_by(file_id=file_id).first()
    asset = db.query(AnnouncementAsset).filter_by(file_id=file_id).first()
    signature = db.query(AnnouncementDelivery).filter_by(signature_file_id=file_id).first()
    announcement_authorized = False
    if media or asset or signature:
        from app.announcements import attachment_allowed, signature_allowed
        announcement_authorized = signature_allowed(db, user, signature) if signature else (
            (media.owner_id if media else asset.owner_id) == user.id or attachment_allowed(db, user, file_id))
        if not announcement_authorized:
            raise HTTPException(404, "文件不存在")
    authorized = row.uploaded_by == user.id or "SYSTEM_ADMIN" in user.permissions
    authorized = authorized or announcement_authorized
    if user.base_role.code == "ADMIN":
        managed_attractions = (user.admin_circles if user.admin_circles is not None else {
            i for i, in db.query(Attraction.id)}) if user.delegated("data","export") else set()
    elif user.role.code == SCOPED_HR_ROLE_CODE:
        managed_attractions = scoped_hr_attraction_ids(db, user) or set()
    else:
        managed_attractions = {
            attraction_id
            for (attraction_id,) in db.query(Attraction.id)
            .filter(Attraction.active.is_(True), Attraction.employee_circle.is_(True))
            .all()
        } if {"DATA_VIEW", "DATA_EXPORT"} & user.permissions else set()
    recognition_links = db.query(RecognitionAttachment).filter(RecognitionAttachment.file_id == file_id).all()
    recognition_link = recognition_links[0] if recognition_links else None
    for link in recognition_links:
        recognition = db.get(RecognitionRecord, link.recognition_id)
        if recognition and user.base_role.code == "ADMIN" and user.admin_circles is not None and recognition.home_attraction_id not in user.admin_circles:
            raise HTTPException(403, "文件不在授权范围")
        if recognition and recognition.status == "void" and db.get(RecognitionInboxItem, recognition.id):
            scoped_archive_admin = (
                user.id != recognition.employee_id
                and user.role.code == SCOPED_HR_ROLE_CODE
                and recognition.home_attraction_id in managed_attractions
            )
            authorized = authorized or user.id == recognition.operator_employee_id or scoped_archive_admin
            continue
        authorized = authorized or bool(
            recognition
            and (
                user.id in {recognition.employee_id, recognition.operator_employee_id, recognition.assigned_reviewer_id, recognition.reviewed_by}
                or recognition.employee_id in direct_member_ids(db, user.id, include_overseen=True)
                or recognition.home_attraction_id in managed_attractions
            )
        )
    deduction = db.query(DeductionRecord).filter(DeductionRecord.document_file_id == file_id).first()
    if deduction and user.role.code in LEADER_CODES:
        # In-place upgrades retain the original statement PDF. Other manager
        # documents are private even when a LEAD uploaded the file in the past.
        hidden = db.query(DeductionRecord.id).filter(
            DeductionRecord.document_file_id == file_id, ~lead_statement_filter(),
            ~DeductionRecord.id.in_(db.query(DeductionOriginalUpgrade.record_id)),
        ).first()
        if hidden:
            raise HTTPException(403, "无权查看该文件")
    if deduction:
        authorized = authorized or "DECLARATION_STATS_VIEW" in user.permissions or user.id in {deduction.employee_id, deduction.submitter_id} or deduction.employee_id in direct_member_ids(db, user.id, include_overseen=True) or deduction.attraction_id_snapshot in managed_attractions
    sick_leave = db.query(SickLeaveRecord).filter(SickLeaveRecord.proof_file_id == file_id).first()
    if sick_leave and user.role.code in LEADER_CODES and sick_leave.employee_id != user.id:
        raise HTTPException(403, "无权查看该文件")
    if sick_leave:
        sick_employee = db.get(Employee, sick_leave.employee_id)
        authorized = authorized or user.id in {sick_leave.employee_id, sick_leave.submitted_by} or sick_leave.employee_id in direct_member_ids(db, user.id, include_overseen=True) or bool((sick_leave.attraction_id_snapshot or (sick_employee.attraction_id if sick_employee else None)) in managed_attractions)
    if user.base_role.code == "ADMIN" and user.admin_circles is not None:
        if any(r and r.attraction_id_snapshot not in user.admin_circles for r in (deduction,sick_leave)):
            raise HTTPException(403, "文件不在授权范围")
    if not authorized:
        raise HTTPException(403, "没有权限查看该文件")
    path = (FILE_DIR / row.storage_key).resolve()
    if FILE_DIR.resolve() not in path.parents or not path.exists():
        raise HTTPException(404, "文件不存在")
    suffix = path.suffix.lower()
    image_suffixes = PREVIEW_IMAGE_EXTENSIONS
    preview_suffixes = image_suffixes | PREVIEW_PDF_EXTENSIONS
    if preview and suffix not in preview_suffixes:
        raise HTTPException(415, "该材料不是可预览图片或PDF")
    cache_hit = False
    try:
        if suffix == ".pdf":
            content = watermark_pdf(path, user.employee.employee_no)
            media_type = "application/pdf"
        elif suffix in image_suffixes:
            if preview:
                cache_key = f"{row.sha256}:{user.employee.employee_no}:image-preview-v1-1920"
                cached = watermarked_preview_cache.get(cache_key)
                if cached:
                    content, media_type = cached
                    cache_hit = True
                else:
                    content, media_type = watermark_image(path, user.employee.employee_no, max_dimension=1920)
                    watermarked_preview_cache.put(cache_key, content, media_type)
            else:
                content, media_type = watermark_image(path, user.employee.employee_no)
        else:
            raise HTTPException(415, "该文件类型暂不支持安全水印下载")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, "文件水印生成失败，请联系管理员") from exc
    context_type = "recognition" if recognition_link else "deduction" if deduction else "sick_leave" if sick_leave else "stored_file"
    download_name = deduction_download_name(deduction, suffix) if deduction and not preview else row.original_filename
    write_audit(
        db,
        user.employee,
        "查看带水印材料" if preview else "下载带水印材料",
        context_type,
        file_id,
        after={
            "filename": row.original_filename,
            "download_filename": download_name,
            "watermark_account": user.employee.employee_no,
            "delivery_mode": "preview" if preview else "download",
            "preview_cache": "hit" if cache_hit else "miss" if preview else "not_used",
        },
    )
    db.commit()
    inline_preview = preview and (media_type.startswith("image/") or media_type == "application/pdf")
    headers = {
        "Content-Disposition": f"{'inline' if inline_preview else 'attachment'}; filename*=UTF-8''{quote(download_name, safe='')}",
        "Cache-Control": "private, no-store",
        "X-Preview-Cache": "HIT" if cache_hit else "MISS" if preview else "BYPASS",
    }
    return StreamingResponse(BytesIO(content), media_type=media_type, headers=headers)
