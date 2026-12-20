"""Authorized report preview and editable PPTX export, no business mutations."""
from hashlib import sha256
from io import BytesIO
import json
from threading import BoundedSemaphore
from typing import Annotated, Literal
import warnings

from fastapi import APIRouter, Depends, Form, File, Query, UploadFile, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import Response
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.json_digest import json_digest
from app.hr_monthly_report import require_report, report_data, report_difference, TEMPLATES, TEMPLATE_DESCRIPTIONS, SECTIONS
from app.services.month_close_review import settlement_dates, settlement_review
from app.hr_monthly_pptx import build_pptx, TEMPLATE_VERSION
from app.hr_monthly_layouts import export_report
from app.hr_monthly_brief import brief_pages, build_brief
from app.v2_auth import current_user, V2User
from app.database.connection import get_db, read_transaction, write_transaction
from app.v2_models import Attraction, HRMonthlyReportArchive
from app.services.audit import write_audit
from app.services.employee_types import business_today
from app.v2_watermark import watermark_label
from app.excel_export_utils import content_disposition

class ReportRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def limited(request):
            if request.method == "POST":
                limit = 32 * 1024 * 1024  # Includes multipart headers and config.
                receive = request._receive
                received = 0
                async def bounded_receive():
                    nonlocal received
                    message = await receive()
                    received += len(message.get("body", b""))
                    if received > limit:
                        raise HTTPException(413, "月报上传请求超过32MB")
                    return message
                request._receive = bounded_receive
                try:
                    if int(request.headers.get("content-length", "0")) > limit:
                        raise HTTPException(413, "月报上传请求超过32MB")
                except ValueError as exc:
                    raise HTTPException(400, "上传长度无效") from exc
            return await handler(request)
        return limited


router = APIRouter(route_class=ReportRoute)
EXPORT_SLOTS = BoundedSemaphore(2)


class ReportOptions(BaseModel):
    month: str
    attraction_id: int | None = None
    template: str = "forest"
    mode: Literal["brief", "detail"] = "detail"
    meeting_notes: str = Field(default="", max_length=120)
    sections: list[str] = Field(default_factory=lambda: list(SECTIONS))
    excellent_ids: list[int] = Field(default_factory=list, max_length=100)
    excellent_reasons: dict[int, str] = Field(default_factory=dict, max_length=100)
    notes: str = Field(default="", max_length=2000)
    birthday: str = Field(default="", max_length=1000)
    photo_caption: str = Field(default="", max_length=150)
    preview_digest: str = ""
    plan_digest: str = ""
    trend_months: int = Field(default=6, ge=3, le=12)
    photo_count: int = Field(default=0, ge=0, le=12)
    photo_hashes: list[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]] = Field(default_factory=list, max_length=12)
    archive_version: int | None = Field(default=None, ge=0)


class ArchiveOptions(ReportOptions):
    expected_archive_version: int = Field(ge=0)
    revision_reason: str = Field(default="", max_length=120)


def digest(data):
    # Report data can include date/datetime values from production SQLite rows.
    # Match FastAPI's response encoding before creating the preview/export fingerprint.
    normalized = jsonable_encoder({k: v for k, v in data.items() if k != "generated_at"})
    return json_digest(normalized, compact=True)


@router.get("/hr-monthly-reports/options")
def options(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    require_report(user)
    return {"default_mode": "brief", "archives_supported": True, "maximum_month": business_today().isoformat()[:7],
            "templates": [{"id": k, "name": v, "description": TEMPLATE_DESCRIPTIONS[k]} for k, v in TEMPLATES.items()],
            "sections": [{"id": k, "name": v} for k, v in SECTIONS.items()],
            "attractions": [{"id": r.id, "name": r.name} for r in db.query(Attraction).filter(Attraction.employee_circle.is_(True)).order_by(Attraction.id).all()]}


@router.get("/hr-monthly-reports/preview")
def preview(month: str, attraction_id: int | None = None, trend_months: int = Query(6, ge=3, le=12),
            archive_version: int | None = Query(None, ge=0),
            db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    require_report(user)
    config = ReportOptions(month=month, attraction_id=attraction_id, trend_months=trend_months, archive_version=archive_version)
    with read_transaction(db):
        data = report_for_config(db, config, set(SECTIONS))
        review = archive_review(db, config, data)
    return {"report": data, "digest": digest(data), "archive_review": review}


def report_selection(config):
    if config.mode == "brief":
        if sum(bool(line.strip()) for line in config.meeting_notes.splitlines()) > 4:
            raise HTTPException(400, "下月安排最多填写4行")
        return set()
    sections = set(config.sections)
    if config.template not in TEMPLATES or not sections <= set(SECTIONS):
        raise HTTPException(400, "模板或章节无效")
    return sections


def nomination_details(data, config, sections):
    if "excellent" not in sections:
        return set(), {}
    selected = set(config.excellent_ids)
    eligible = eligible_nominees(data)
    if not selected <= eligible:
        raise HTTPException(400, "优秀员工须为当前报告范围内的计分人员")
    reasons = {eid: reason.strip() for eid, reason in config.excellent_reasons.items() if eid in selected and reason.strip()}
    candidates = {row["employee_id"] for row in data["candidates"]}
    if any(len(reason) > 120 for reason in reasons.values()) or selected - candidates - reasons.keys():
        raise HTTPException(400, "补充提名须填写依据，每条最多120字")
    return selected, reasons


def eligible_nominees(data):
    return {row["employee_id"] for ranking in data["rankings"] for row in ranking["rows"]}


def selected_photo_hashes(config, sections):
    if "photos" not in sections:
        return []
    if config.photo_count != len(config.photo_hashes):
        raise HTTPException(400, "活动照片指纹不完整，请重新选择照片并预览")
    return config.photo_hashes


def plan_payload(data, config, sections, selected, reasons, photo_hashes):
    if config.mode == "brief":
        pages = [{"subtitle": "", "text": {}, "photos": [], **page} for page in brief_pages(data, config.meeting_notes)]
        return {"pages": pages, "digest": digest({"month": data["month"], "attraction_id": data["attraction_id"],
                "mode": config.mode, "version": TEMPLATE_VERSION, "archive_version": data["archive_version"], "pages": pages}), "skipped": []}
    photos = list(range(len(photo_hashes)))
    pages = export_report(data, config.template, sections, selected, config.notes, config.birthday, photos,
                          config.photo_caption, "", reasons=reasons, preview=True)
    present = {page["section"] for page in pages}
    missing = {"excellent": "尚未确认名单", "notes": "未填写工作说明", "birthdays": "未填写生日祝福", "photos": "未选活动照片"}
    return {"pages": pages, "digest": digest({"month": data["month"], "attraction_id": data["attraction_id"],
            "template": config.template, "version": TEMPLATE_VERSION, "archive_version": data["archive_version"],
            "data_cutoff": data["data_cutoff"], "pages": pages, "excellent_ids": sorted(selected), "photo_hashes": photo_hashes}),
            "skipped": [{"section": key, "name": name, "reason": missing.get(key, "暂无可展示数据")}
                        for key, name in SECTIONS.items() if key in sections - present]}


def archive_scope(db, config):
    return db.query(HRMonthlyReportArchive).filter_by(month=config.month, scope_key=str(config.attraction_id or 0))


def archive_review(db, config, data, versions=None):
    # Live status stays outside the immutable report, slide plan and export digest.
    version = data["archive_version"]
    if not version:
        return None
    if versions is None:
        versions = archive_versions(db, config)
    saved = next(row.archived_at for row in versions if row.version == version)
    names = {r["id"]: r["name"] for r in data["circles"]}
    affected = settlement_review(settlement_dates(db, config.month), names, saved)
    return {"latest": versions[0].version, "saved_at": saved.isoformat(timespec="seconds"),
            "open": [names[r["id"]] for r in affected if not r["closed"]],
            "resealed": [names[r["id"]] for r in affected if r["closed"]]}


def archive_versions(db, config):
    return archive_scope(db, config).with_entities(
        HRMonthlyReportArchive.version, HRMonthlyReportArchive.archived_at
    ).order_by(HRMonthlyReportArchive.version.desc()).all()


@router.get("/hr-monthly-reports/compare")
def compare_archive(month: str, archive_version: int = Query(..., ge=1),
                    attraction_id: int | None = Query(None, ge=1),
                    db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    require_report(user)
    config = ReportOptions(month=month, attraction_id=attraction_id, archive_version=archive_version)
    with read_transaction(db):
        archived = report_for_config(db, config, set())
        live = report_data(db, month, attraction_id, with_trend=False, attendance_change=False)
        return report_difference(archived, live)


def report_for_config(db, config, sections, *, legacy=False):
    archive = None
    if config.archive_version != 0:
        scope = archive_scope(db, config)
        archive = scope.filter_by(version=config.archive_version).first() if config.archive_version else scope.order_by(
            HRMonthlyReportArchive.version.desc()).first()
        if config.archive_version and not archive:
            raise HTTPException(404, "当前月份和景点圈没有这个归档版本")
    with_trend = legacy or "recognition_stats" in sections
    if archive:
        data = json.loads(archive.payload)
        data["trend"] = data.get("trend", [])[-config.trend_months:] if with_trend else []
        return data
    return report_data(db, config.month, config.attraction_id, with_trend=with_trend,
                       trend_months=config.trend_months, insights=config.mode == "brief" or legacy or bool(sections & {"personnel", "attendance", "deductions", "engagement"}),
                       details=config.mode == "detail")


def planned_report(data, config, sections):
    selected, reasons = nomination_details(data, config, sections)
    return plan_payload(data, config, sections, selected, reasons, selected_photo_hashes(config, sections))


@router.post("/hr-monthly-reports/plan")
def plan(config: ReportOptions, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    require_report(user)
    sections = report_selection(config)
    photo_hashes = selected_photo_hashes(config, sections)
    with read_transaction(db):
        # The detail view and the slide plan both come from this SQLite snapshot.
        data = report_for_config(db, config, sections, legacy=config.mode == "detail")
        versions = archive_versions(db, config)
        review = archive_review(db, config, data, versions)
    removed = sorted(set(config.excellent_ids) - eligible_nominees(data)) if config.mode == "detail" else []
    safe_config = config.model_copy(update={"excellent_ids": [eid for eid in config.excellent_ids if eid not in removed]})
    result = {"archives": [row.version for row in versions], "archive_version": data["archive_version"],
              "data_cutoff": data["data_cutoff"], "removed_nominees": removed, "archive_review": review}
    if config.mode == "detail":
        result["report"] = data
    try:
        selected, reasons = nomination_details(data, safe_config, sections)
    except HTTPException as error:
        return {**result, "plan_error": error.detail, "can_archive": False}
    return {**result, **plan_payload(data, safe_config, sections, selected, reasons, photo_hashes),
            "can_archive": not data["archive_version"] and data["period_elapsed"] and data["scoring_closed"]}


@router.post("/hr-monthly-reports/archive", status_code=201)
def create_archive(config: ArchiveOptions, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    require_report(user)
    if config.archive_version not in (None, 0):
        raise HTTPException(400, "请从实时草稿创建归档版本")
    sections = report_selection(config)
    with write_transaction(db):
        latest = archive_scope(db, config).with_entities(HRMonthlyReportArchive.version).order_by(HRMonthlyReportArchive.version.desc()).first()
        version = latest.version if latest else 0
        if config.expected_archive_version != version:
            raise HTTPException(409, "归档版本已变化，请刷新后重新确认")
        reason = config.revision_reason.strip()
        if version and not reason:
            raise HTTPException(400, "创建修订版须填写更正原因")
        data = report_data(db, config.month, config.attraction_id, trend_months=12)
        if not data["period_elapsed"] or not data["scoring_closed"]:
            raise HTTPException(409, "统计期结束且所选景点圈全部月结后才能归档")
        selected_data = {**data, "trend": data["trend"][-config.trend_months:]}
        if planned_report(selected_data, config, sections)["digest"] != config.plan_digest:
            raise HTTPException(409, "月报内容已变化，请重新预览后归档")
        data.update({"archive_version": version + 1, "draft": False})
        db.add(HRMonthlyReportArchive(month=config.month, scope_key=str(config.attraction_id or 0), version=version + 1,
                                      payload=json.dumps(jsonable_encoder(data), ensure_ascii=False), reason=reason, archived_by=user.id))
        write_audit(db, user.employee, "归档HR月报", "hr_monthly_report_archive", config.month, reason=reason or None,
                    after={"attraction_id": config.attraction_id, "version": version + 1, "data_cutoff": data["data_cutoff"],
                           "data_digest": digest(data)})
        db.commit()
    return {"archive_version": version + 1, "data_cutoff": data["data_cutoff"]}


def prepare_photo(raw, display_box=(1600, 1600)):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(raw)) as source:
                if source.format not in {"PNG", "JPEG", "WEBP"} or source.width * source.height > 12_000_000:
                    raise HTTPException(400, "照片仅支持PNG、JPEG、WebP，像素不超过1200万")
                image = ImageOps.exif_transpose(source)
                alpha = image.mode in {"RGBA", "LA"} or "transparency" in image.info
                photo = image.convert("RGBA" if alpha else "RGB")
                photo.thumbnail(display_box, Image.Resampling.LANCZOS)
                if alpha and photo.getextrema()[3] == (255, 255):
                    # An opaque RGBA photo does not need a lossless alpha channel.
                    alpha = False
                    photo = photo.convert("RGB")
                png = BytesIO()
                if source.format != "JPEG" or alpha:
                    photo.save(png, "PNG", compress_level=3)
                content, extension, content_type = png.getvalue(), "png", "image/png"
                if not alpha:
                    jpeg = BytesIO()
                    photo.save(jpeg, "JPEG", quality=85, optimize=True, progressive=True)
                    if source.format == "JPEG" or len(jpeg.getvalue()) < len(content):
                        content, extension, content_type = jpeg.getvalue(), "jpg", "image/jpeg"
                if extension == "png":
                    png = BytesIO()
                    photo.save(png, "PNG", optimize=True)
                    content = png.getvalue()
                return {"bytes": content, "width": photo.width, "height": photo.height, "extension": extension, "content_type": content_type}
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise HTTPException(400, "照片无效或过大") from exc


def generate(db, user, config, raw_photos):
    if not EXPORT_SLOTS.acquire(blocking=False):
        raise HTTPException(429, "月报正在生成，请稍后重试")
    try:
        sections = report_selection(config)
        legacy_preview = config.mode == "detail" and not config.plan_digest
        photo_hashes = [sha256(raw).hexdigest() for raw in raw_photos]
        if "photos" in sections and (photo_hashes or config.photo_count or config.photo_hashes):
            if legacy_preview or photo_hashes != selected_photo_hashes(config, sections):
                raise HTTPException(409, "照片内容、数量或顺序已变化，请重新预览后导出")
        with read_transaction(db):
            data = report_for_config(db, config, sections, legacy=legacy_preview)
            selected, reasons = nomination_details(data, config, sections)
            current_digest = digest(data) if legacy_preview else plan_payload(data, config, sections, selected, reasons, photo_hashes)["digest"]
        if current_digest != (config.preview_digest if legacy_preview else config.plan_digest):
            raise HTTPException(409, "本次导出的内容已变化或尚未预览，请重新预览后导出")
        # Resolution follows the actual single/two/four-photo display size.
        display_box = (1680, 1000) if len(raw_photos) == 1 else (1000, 360) if len(raw_photos) > 8 else (1000, 700)
        photos = [prepare_photo(raw, display_box) for raw in raw_photos] if "photos" in sections else []
        label = watermark_label(user.employee.employee_no)
        if config.mode == "brief":
            content = build_brief(data, config.meeting_notes, label)
            template_name, template_id = "会议简报", "brief"
        else:
            content = build_pptx(data, config.template, sections, selected, config.notes, config.birthday, photos, config.photo_caption, label, reasons=reasons)
            template_name, template_id = TEMPLATES[config.template], config.template
        write_audit(db, user.employee, "导出HR月报", "hr_monthly_report_export", config.month, after={"attraction_id": config.attraction_id, "template": template_id, "template_version": TEMPLATE_VERSION, "sections": [key for key in SECTIONS if key in sections], "excellent_ids": sorted(selected), "photo_count": len(photos), "photo_hashes": photo_hashes, "data_digest": current_digest, "generated_at": data["generated_at"], "draft": data["draft"], "archive_version": data["archive_version"], "data_cutoff": data["data_cutoff"], "summary": data["summary"]})
        db.commit()
        status_suffix = "_草稿" if data["draft"] else f'_v{data["archive_version"]}'
        filename = f'HR月报_{config.month}_{data["scope_name"]}_{template_name}{status_suffix}.pptx'
        return Response(content, media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation", headers={"Content-Disposition": content_disposition("hr-monthly-report.pptx", filename), "Cache-Control": "no-store"})
    finally:
        EXPORT_SLOTS.release()


@router.post("/hr-monthly-reports/export")
async def export_route(config: str = Form(...), photos: list[UploadFile] = File(default=[]), db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    return await export(config, photos, db, user)


async def export(config: str, photos: list[UploadFile], db: Session, user: V2User):
    require_report(user)
    try:
        options = ReportOptions.model_validate_json(config)
    except ValueError as exc:
        raise HTTPException(400, "月报参数无效") from exc
    sections = report_selection(options)
    if "photos" not in sections:
        for upload in photos:
            await upload.close()
        photos = []
    if len(photos) > 12:
        raise HTTPException(400, "最多上传12张活动照片")
    raw_photos = []
    total = 0
    try:
        for upload in photos:
            raw = await upload.read(5 * 1024 * 1024 + 1)
            total += len(raw)
            if len(raw) > 5 * 1024 * 1024 or total > 30 * 1024 * 1024:
                raise HTTPException(400, "每张照片不超过5MB，总计不超过30MB")
            raw_photos.append(raw)
        return await run_in_threadpool(generate, db, user, options, raw_photos)
    finally:
        for upload in photos:
            await upload.close()
