"""Operational announcements, explicit grants and immutable signing records."""
from __future__ import annotations

import base64
import binascii
import hashlib
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4
import warnings
import zipfile
from xml.etree import ElementTree

import fitz
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from PIL import Image, ImageStat
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, or_, text
from sqlalchemy.orm import Session

from app import announcement_responsibilities as responsibilities
from app import announcements as domain
from app import announcement_training as training
from app.v2_auth import V2User, current_user
from app.database.connection import FILE_DIR, get_db
from app.v2_models import (Announcement, AnnouncementAsset, AnnouncementDelivery, AnnouncementFavorite,
    AnnouncementGrant, AnnouncementHandover, AnnouncementResponsibility, AnnouncementResponsibilityHandover, AnnouncementNotification, AnnouncementProject,
    AnnouncementProjectMember, AnnouncementVersion, Employee, StoredFile, UserAccount)
from app.upload_storage import remove_upload_file, save_upload
from app.services.audit import write_audit
from app.services.announcement_page import AnnouncementPage
from app.services.background_admission import wait_for_delivery
from app.http_utils import client_ip

router = APIRouter(prefix="/announcements", tags=["announcements"])
Tier = Literal["frontline", "lead", "gsm", "am", "hr"]
Category = Literal["安全 & 合规", "演出 & 5S", "排班 & 效率", "礼仪 & MM", "HR & 活动", "培训"]


class Attachment(BaseModel):
    file_id: int = Field(gt=0)
    kind: Literal["cover", "image", "attachment"]
    caption: str = Field(default="", max_length=300)


class AnnouncementInput(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(default="", max_length=500)
    body: str = Field(min_length=1, max_length=20000)
    category: Category
    scope_kind: Literal["circle", "project", "all_leads"] = "circle"
    attraction_ids: list[int] = Field(default_factory=list, max_length=20)
    project_id: int | None = None
    tiers: list[Tier] = Field(min_length=1, max_length=5)
    confirmation_level: Literal[1, 2, 3] = 2
    training_required: bool = False
    trainer_scope: Literal["circle", "all"] = "circle"
    trainer_ids: list[int] = Field(default_factory=list, max_length=1000)
    effective_on: date
    expires_on: date | None = None
    due_on: date | None = None
    attachments: list[Attachment] = Field(default_factory=list, max_length=12)
    change_summary: str = Field(default="", max_length=1000)
    request_key: str = Field(min_length=8, max_length=96)
    expected_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def valid(self):
        self.title, self.body, self.summary = self.title.strip(), self.body.strip(), self.summary.strip()
        if not self.title or not self.body or not self.request_key.strip():
            raise ValueError("标题、正文和提交标识不能为空")
        if self.expires_on and self.expires_on < self.effective_on:
            raise ValueError("失效日不能早于生效日")
        if self.due_on and (self.due_on < self.effective_on or self.expires_on and self.due_on > self.expires_on):
            raise ValueError("截止日须位于有效期内")
        if sum(x.kind == "cover" for x in self.attachments) > 1:
            raise ValueError("最多选择一张封面")
        if len({x.file_id for x in self.attachments}) != len(self.attachments):
            raise ValueError("不能重复添加同一文件")
        self.tiers = list(dict.fromkeys(self.tiers))
        self.attraction_ids = sorted(set(self.attraction_ids))
        self.trainer_ids = sorted(set(self.trainer_ids))
        if self.training_required and (self.confirmation_level != 3 or not self.trainer_ids):
            raise ValueError("培训码仅用于第三级签字，须指定培训师")
        if not self.training_required and self.trainer_ids:
            raise ValueError("未开启培训签字不能指定培训师")
        return self


class ReceiptInput(BaseModel):
    version: int = Field(ge=1)
    action: Literal["read", "confirm"] = "read"
    acknowledged: bool = False
    signature: str | None = Field(default=None, max_length=1_500_000)
    training_code: str = Field(default="", max_length=6)


class TrainingCodeInput(BaseModel):
    version: int = Field(ge=1)
    hours: int = Field(default=2, ge=1, le=6)
    request_key: str = Field(min_length=8, max_length=96)


class TrainingVerifyInput(BaseModel):
    version: int = Field(ge=1)
    code: str = Field(max_length=6)


class TrainersInput(BaseModel):
    expected_version: int = Field(ge=1)
    trainer_scope: Literal["circle", "all"]
    trainer_ids: list[int] = Field(default_factory=list, max_length=1000)


class ReasonInput(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)
    expected_version: int = Field(ge=1)


class HandoverInput(ReasonInput):
    successor_id: int = Field(gt=0)
    force: bool = False


class ResponsibilityInput(BaseModel):
    key: str = Field(min_length=1, max_length=2000)
    expected_revision: int = Field(ge=0)
    member_ids: list[int] = Field(min_length=1, max_length=2)
    reason: str = Field(min_length=1, max_length=1000)


class ResponsibilityHandoverInput(BaseModel):
    key: str = Field(min_length=1, max_length=2000)
    expected_revision: int = Field(ge=0)
    from_id: int = Field(gt=0)
    successor_id: int = Field(gt=0)
    announcements: list[dict[str, int]] = Field(min_length=1, max_length=10000)
    reason: str = Field(min_length=1, max_length=1000)
    force: bool = False


class GrantInput(BaseModel):
    employee_id: int = Field(gt=0)
    scope_kind: Literal["circle", "project"] = "circle"
    project_id: int = Field(default=0, ge=0)
    enabled: bool = True
    attraction_ids: list[int] = Field(default_factory=list, max_length=20)
    tiers: list[Tier] = Field(default_factory=lambda: list(domain.TIERS), min_length=1, max_length=5)
    categories: list[Category] = Field(default_factory=lambda: list(domain.CATEGORIES), min_length=1, max_length=len(domain.CATEGORIES))
    starts_on: date
    ends_on: date | None = None
    reason: str = Field(min_length=1, max_length=1000)


class ProjectInput(BaseModel):
    id: int | None = None
    name: str = Field(min_length=1, max_length=100)
    active: bool = True
    employee_ids: list[int] = Field(default_factory=list, max_length=10000)


def require_admin(user=Depends(current_user)):
    if not domain.admin(user):
        raise HTTPException(403, "仅最高管理权限可管理公告授权")
    return user


def get_announcement(db, id):
    row = db.get(Announcement, id)
    if not row:
        raise HTTPException(404, "公告不存在")
    return row


def ensure_owner(db, announcement, user):
    if not responsibilities.manages(db, user, announcement):
        raise HTTPException(403, "仅公告负责人可执行；管理员可通过交接接管")


def ensure_version(announcement, expected):
    if announcement.current_version != expected:
        raise HTTPException(409, "公告已更新，请刷新后操作")


def version_from_payload(announcement, payload, user, number):
    values = payload.model_dump(mode="json")
    return AnnouncementVersion(announcement_id=announcement.id, number=number,
        title=payload.title, summary=payload.summary, body=payload.body, category=payload.category,
        scope_kind=payload.scope_kind, project_id=payload.project_id, attraction_ids_json=domain.packed(payload.attraction_ids),
        tiers_json=domain.packed(payload.tiers), confirmation_level=payload.confirmation_level,
        effective_on=payload.effective_on.isoformat(), expires_on=payload.expires_on.isoformat() if payload.expires_on else None,
        due_on=payload.due_on.isoformat() if payload.due_on else None, attachments_json=domain.packed(values["attachments"]),
        change_summary=payload.change_summary, created_by=user.id, request_key=payload.request_key, payload_digest=domain.digest(values))


def write_version(db, announcement, payload, user, number):
    row = version_from_payload(announcement, payload, user, number)
    db.add(row)
    db.flush()
    if payload.training_required:
        training.set_trainers(db, row, payload.trainer_scope, user.employee.attraction_id, payload.trainer_ids,
                              notify_now=number == announcement.current_version)
    return row


async def _after_delivery(request, db, read, *args):
    await wait_for_delivery(request, db, domain.sync_for_read)

    def snapshot():
        db.execute(text("BEGIN"))
        result = read(db, *args)
        db.commit()
        return result

    return await run_in_threadpool(snapshot)


@router.get("/options")
async def options(request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user), initial: bool = False):
    return await _after_delivery(request, db, _options, user, initial)


def _options(db, user, initial):
    config = domain.grant_config(db, user.id)
    result = {"categories": domain.CATEGORIES, "tiers": domain.TIERS,
            "circles": [{"id": id, "name": name} for id, name in domain.live_circles(db).items()],
            "publisher": config, "can_publish": bool(config["circles"] or config["projects"]),
            "can_handover": domain.admin(user) or bool(config["circles"] or config["projects"]) or responsibilities.has_handover_access(db, user),
            "can_train": user.has_role("TR"),
            "can_admin": domain.admin(user), "can_follow": user.has_role("SUPERVISOR", "TA_SUPERVISOR", "TA_GSM", "GSM", "AM") or domain.admin(user),
            "counts": domain.committed_summary(db, user)}
    if initial:
        result["initial_page"] = _feed(db, user, "pending", "", "", 1)
    return result


@router.get("/training-options")
def training_options(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    config = domain.grant_config(db, user.id)
    if not config["circles"] and not config["projects"] and not any(responsibilities.manages(db, user, a) for a in db.query(Announcement)):
        raise HTTPException(403, "仅发布者或当前公告负责人可选择培训师")
    return {"items": training.candidates(db), "own_circle_id": user.employee.attraction_id}


@router.get("/summary")
async def summary(request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    return await _after_delivery(request, db, domain.committed_summary, user)


@router.get("")
async def listing(request: Request, view: Literal["pending", "history", "favorites", "manage", "training"] = "pending", q: str = Query("", max_length=100),
            category: str = "", page: int = Query(1, ge=1), db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    return await _after_delivery(request, db, _feed, user, view, q, category, page)


def _receipt_page(db, user, view, q, category, page):
    """Choose the visible version first, then apply filters and page boundaries."""
    if view == "pending":
        query = db.query(Announcement, AnnouncementVersion).join(
            AnnouncementVersion, (AnnouncementVersion.announcement_id == Announcement.id) &
            (AnnouncementVersion.number == Announcement.current_version)
        ).join(AnnouncementDelivery, AnnouncementDelivery.version_id == AnnouncementVersion.id).filter(
            AnnouncementDelivery.employee_id == user.id, AnnouncementDelivery.status == "pending")
    else:
        archived = db.query(AnnouncementVersion.announcement_id.label("aid"),
                            func.max(AnnouncementVersion.number).label("number")).join(
            AnnouncementDelivery, AnnouncementDelivery.version_id == AnnouncementVersion.id
        ).filter(AnnouncementDelivery.employee_id == user.id, AnnouncementDelivery.status != "pending"
        ).group_by(AnnouncementVersion.announcement_id).subquery()
        query = db.query(Announcement, AnnouncementVersion).join(
            archived, archived.c.aid == Announcement.id
        ).join(AnnouncementVersion, (AnnouncementVersion.announcement_id == Announcement.id) &
               (AnnouncementVersion.number == archived.c.number))
    if category:
        query = query.filter(AnnouncementVersion.category == category)
    query = query.order_by(Announcement.published_at.desc(), Announcement.id.desc())
    offset = (page - 1) * 20
    if not q:
        total = query.order_by(None).with_entities(func.count(Announcement.id)).scalar()
        return total, query.offset(offset).limit(20).all()

    # SQLite LIKE has different Unicode and wildcard semantics. Scan only the
    # authorized search fields and materialize the matching page, not every card.
    needle = q.casefold()
    matches = []
    total = 0
    for key, title, summary, body in query.with_entities(
            AnnouncementVersion.id, AnnouncementVersion.title,
            AnnouncementVersion.summary, AnnouncementVersion.body).yield_per(64):
        if needle in (title + summary + body).casefold():
            if offset <= total < offset + 20:
                matches.append(key)
            total += 1
    return total, query.filter(AnnouncementVersion.id.in_(matches)).all() if matches else []


def _other_page(db, user, view, q, category, page, visible_record_ids):
    # Keep the per-version authorization and management visibility checks for
    # these views. Only serialize records belonging to the requested page.
    favorites = {r.announcement_id for r in db.query(AnnouncementFavorite).filter_by(
        employee_id=user.id)} if view == "favorites" else set()
    selected = []
    total = 0
    offset = (page - 1) * 20
    for row in db.query(Announcement).order_by(Announcement.published_at.desc(), Announcement.id.desc()):
        if view == "favorites" and row.id not in favorites:
            continue
        current = domain.current_version(db, row)
        version = current
        if view == "favorites":
            versions = db.query(AnnouncementVersion).filter_by(announcement_id=row.id).filter(
                AnnouncementVersion.number <= row.current_version).order_by(AnnouncementVersion.number.desc())
            version = next((v for v in versions if domain.can_read_version(db, user, row, v)), None)
            if version is None:
                continue
        elif view == "training":
            if not training.authorized(db, current.id, user.id) or not training.effective(row, current):
                continue
        else:
            ids = domain.record_ids(db, user, row, current)
            if row.owner_id != user.id and not domain.admin(user) and ids == set():
                continue
        if category and version.category != category:
            continue
        if q and q.casefold() not in (version.title+version.summary+version.body).casefold():
            continue
        if offset <= total < offset + 20:
            selected.append((row, version))
            if view == "manage":
                visible_record_ids[current.id] = ids
        total += 1
    return total, selected


def _feed(db, user, view, q, category, page):
    visible_record_ids = {}
    if view in {"pending", "history"}:
        total, pairs = _receipt_page(db, user, view, q, category, page)
    else:
        total, pairs = _other_page(db, user, view, q, category, page, visible_record_ids)
    batch = AnnouncementPage(db, user, pairs) if pairs else None
    selected = [domain.payload(db, user, row, version, page=batch) for row, version in pairs]
    if view == 'manage' and selected:
        versions = {item['version_id'] for item in selected if visible_record_ids.get(item['version_id']) != set()}
        counts = {version_id: {'required': 0, 'completed': 0} for version_id in versions}
        for version_id, employee_id, status, confirmed_at in db.query(
                AnnouncementDelivery.version_id, AnnouncementDelivery.employee_id,
                AnnouncementDelivery.status, AnnouncementDelivery.confirmed_at).filter(
                    AnnouncementDelivery.version_id.in_(versions),
                    AnnouncementDelivery.status.notin_(['suspended','exited'])):
            allowed = visible_record_ids.get(version_id)
            if allowed is not None and employee_id not in allowed:
                continue
            counts[version_id]['required'] += 1
            counts[version_id]['completed'] += bool(confirmed_at)
        for item in selected:
            if item['version_id'] in counts:
                item['management_counts'] = counts[item['version_id']]
    return {"items": selected, "total": total, "page": page, "pages": max(1, (total+19)//20)}


@router.post("")
def create(payload: AnnouncementInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    values = payload.model_dump(mode="json")
    prior = db.query(Announcement).filter_by(publisher_id=user.id, request_key=payload.request_key).first()
    if prior:
        if prior.payload_digest != domain.digest(values):
            raise HTTPException(409, "提交标识已用于其他公告")
        result = domain.payload(db, user, prior, domain.current_version(db, prior), True)
        db.commit()
        return result
    domain.validate_scope(db, user.id, values)
    domain.validate_attachments(db, user, values["attachments"])
    row = Announcement(publisher_id=user.id, owner_id=user.id, request_key=payload.request_key, payload_digest=domain.digest(values))
    db.add(row)
    db.flush()
    version = write_version(db, row, payload, user, 1)
    if not responsibilities.manages(db, user, row):
        raise HTTPException(403, "该板块已指定共同负责人，请由共同负责人发布或调整负责人设置")
    domain.sync_current(db, initial_id=row.id)
    write_audit(db, user.employee, "发布公告", "announcement", row.id, after=values, ip_address=client_ip(request))
    result = domain.payload(db, user, row, version, True)
    db.commit()
    return result


def validate_revision(db, row, payload, user, values):
    ensure_version(row, payload.expected_version)
    if row.status != "published":
        raise HTTPException(409, "已撤下公告不能更新，请另发公告")
    if domain.scheduled_version(db, row):
        raise HTTPException(409, "已有等待生效的新版，请在生效后刷新再更新")
    if not payload.change_summary.strip():
        raise HTTPException(400, "请填写变更说明")
    previous = domain.current_version(db, row)
    if responsibilities.responsibility(db, row):
        target_key = domain.packed({"category": payload.category, "scope_kind": payload.scope_kind,
            "attraction_ids": sorted(payload.attraction_ids) if payload.scope_kind == "circle" else [],
            "project_id": payload.project_id if payload.scope_kind == "project" else None})
        if responsibilities.scope_key(previous) != target_key:
            raise HTTPException(409, "该公告已纳入板块负责人管理，更新须保留板块和发布范围；调整范围请另发公告")
    domain.validate_scope(db, user.id, values)
    domain.validate_attachments(db, user, values["attachments"], previous)
    return previous


@router.post("/{id}/versions/preview")
def preview_revision(id: int, payload: AnnouncementInput, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    row = get_announcement(db, id)
    ensure_owner(db, row, user)
    previous = validate_revision(db, row, payload, user, payload.model_dump(mode="json"))
    version = version_from_payload(row, payload, user, previous.number + 1)
    training_settings = {"training_required": payload.training_required,
        "trainer_scope": payload.trainer_scope if payload.training_required else "circle",
        "trainer_circle_id": user.employee.attraction_id if payload.training_required else None,
        "trainer_ids": payload.trainer_ids}
    attachments = domain.version_attachments(db, version)
    return {"title": version.title, "summary": version.summary, "version": version.number,
            "attachments": attachments, **domain.revision_markup(db, version, previous, training_settings, attachments)}


@router.post("/{id}/versions")
def revise(id: int, payload: AnnouncementInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    domain.sync_current(db)
    row = get_announcement(db, id)
    ensure_owner(db, row, user)
    values = payload.model_dump(mode="json")
    retry = db.query(AnnouncementVersion).filter_by(announcement_id=id, request_key=payload.request_key).first()
    if retry:
        if retry.payload_digest != domain.digest(values):
            raise HTTPException(409, "提交标识已用于其他更新")
        result = domain.payload(db, user, row, retry, True)
        db.commit()
        return result
    previous = validate_revision(db, row, payload, user, values)
    version = write_version(db, row, payload, user, previous.number + 1)
    if responsibilities.scope_key(previous) != responsibilities.scope_key(version):
        group = db.query(AnnouncementResponsibility).filter_by(scope_key=responsibilities.scope_key(version)).first()
        if group and user.id not in domain.unpack(group.member_ids_json):
            raise HTTPException(403, "目标板块已指定其他负责人")
    domain.sync_current(db)
    write_audit(db, user.employee, "更新公告", "announcement", id, before={"version": previous.number}, after=values,
                reason=payload.change_summary, ip_address=client_ip(request))
    result = domain.payload(db, user, row, version, True)
    db.commit()
    return result


@router.get("/notifications")
def notifications(page: int = Query(1, ge=1), db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    query = db.query(AnnouncementNotification).filter_by(employee_id=user.id)
    return {"items": [{"id": n.id, "announcement_id": n.announcement_id, "kind": n.kind, "message": n.message,
                       "read_at": n.read_at, "created_at": n.created_at} for n in query.order_by(AnnouncementNotification.id.desc()).offset((page-1)*30).limit(30)],
            "total": query.count(), "page": page}


@router.post("/notifications/{notification_id}/read")
def read_notification(notification_id: int, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    row = db.query(AnnouncementNotification).filter_by(id=notification_id, employee_id=user.id).first()
    if not row:
        raise HTTPException(404, "提醒不存在")
    row.read_at = row.read_at or datetime.now()
    db.commit()
    return {"ok": True}


@router.get("/responsibility")
def responsibility_detail(key: str = Query(max_length=2000), db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    rows = responsibilities.current_rows(db, key)
    if not rows:
        raise HTTPException(404, "该板块没有公告")
    if not domain.admin(user) and not all(responsibilities.manages(db, user, a) for a, _ in rows):
        raise HTTPException(403, "仅共同负责人或最高管理员可安排整组交接")
    return {**responsibilities.describe(db, key, rows, user), "candidates": responsibilities.candidates(db, rows)}


@router.post("/responsibilities")
def save_responsibility(payload: ResponsibilityInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    if not domain.admin(user):
        raise HTTPException(403, "仅最高管理员可设置共同负责人")
    domain.lock(db)
    rows = responsibilities.current_rows(db, payload.key)
    if not rows:
        raise HTTPException(404, "该板块没有公告")
    members = list(dict.fromkeys(payload.member_ids))
    if len(members) != len(payload.member_ids) or not payload.reason.strip():
        raise HTTPException(400, "请选择一至两位不同负责人并填写原因")
    for employee_id in members:
        responsibilities.validate_member(db, employee_id, rows)
    group = db.query(AnnouncementResponsibility).filter_by(scope_key=payload.key).first()
    before = domain.unpack(group.member_ids_json) if group else sorted({a.owner_id for a, _ in rows})
    if (group.revision if group else 0) != payload.expected_revision:
        raise HTTPException(409, "共同负责人已变化，请刷新")
    if not group:
        group = AnnouncementResponsibility(scope_key=payload.key, member_ids_json=domain.packed(members), changed_by=user.id, reason=payload.reason.strip())
        db.add(group)
        db.flush()
    else:
        responsibilities.cancel_pending(db, group)
        group.member_ids_json, group.revision = domain.packed(members), group.revision + 1
        group.changed_by, group.changed_at, group.reason = user.id, datetime.now(), payload.reason.strip()
    for announcement, _ in rows:
        if announcement.owner_id not in members:
            announcement.owner_id = members[0]
    for old in db.query(AnnouncementHandover).filter(AnnouncementHandover.announcement_id.in_([a.id for a, _ in rows]), AnnouncementHandover.status == "pending"):
        old.status = "cancelled"
    for employee_id in set(before) | set(members):
        domain.notify(db, employee_id, rows[0][0].id, f"responsibility:{group.id}:{group.revision}", "handover",
            f"{rows[0][1].category}共同负责人已调整")
    write_audit(db, user.employee, "设置公告共同负责人", "announcement_responsibility", group.id,
        before={"member_ids": before}, after={"member_ids": members, "scope_key": group.scope_key, "announcement_ids": [a.id for a, _ in rows]},
        reason=payload.reason, ip_address=client_ip(request))
    db.commit()
    return {"ok": True, "id": group.id, "revision": group.revision}


@router.post("/responsibility-handover")
def responsibility_handover(payload: ResponsibilityHandoverInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    batch, histories = responsibilities.start(db, payload.key, user, payload.from_id, payload.successor_id,
        payload.reason, payload.force, payload.expected_revision, payload.announcements)
    write_audit(db, user.employee, "兜底公告整组交接" if payload.force else "申请公告整组交接",
        "announcement_responsibility", batch.responsibility_id, before={"from_id": batch.from_id},
        after={"to_id": batch.to_id, "announcements": payload.announcements, "force": payload.force},
        reason=payload.reason, ip_address=client_ip(request))
    db.commit()
    return {"ok": True, "handover_id": histories[0].id, "count": len(histories)}


@router.get("/handover-center")
def handover_center(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    return domain.handover_center(db, user)


@router.get("/handovers")
def handovers(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    rows = db.query(AnnouncementHandover).filter_by(to_id=user.id, status="pending").all()
    batches = db.query(AnnouncementResponsibilityHandover).filter_by(to_id=user.id, status="pending").all()
    linked = {id for b in batches for id in domain.unpack(b.handover_ids_json)}
    batch_items = []
    for batch in batches:
        history = db.get(AnnouncementHandover, domain.unpack(batch.handover_ids_json)[0])
        announcement = db.get(Announcement, history.announcement_id)
        first_snapshot = next(x for x in domain.unpack(batch.snapshot_json) if x["id"] == announcement.id)
        version = db.query(AnnouncementVersion).filter_by(announcement_id=announcement.id, number=first_snapshot["version"]).one()
        batch_items.append({"id": history.id, "announcement_id": announcement.id, "title": version.category + "整组交接",
            "from_name": db.get(Employee, batch.from_id).name, "to_name": user.name,
            "scope_label": domain.payload(db, user, announcement, version)["scope_label"], "version": announcement.current_version,
            "count": len(domain.unpack(batch.snapshot_json)), "requested_at": batch.requested_at, "reason": history.reason})
    rows = [h for h in rows if h.id not in linked]
    return [{"id": h.id, "announcement_id": h.announcement_id, "title": domain.current_version(db, db.get(Announcement, h.announcement_id)).title,
             "from_name": db.get(Employee, h.from_id).name, "to_name": user.name,
             "scope_label": domain.payload(db, user, db.get(Announcement, h.announcement_id), domain.current_version(db, db.get(Announcement, h.announcement_id)))["scope_label"],
             "version": db.get(Announcement, h.announcement_id).current_version,
             "requested_at": h.requested_at, "reason": h.reason} for h in rows] + batch_items


@router.post("/handovers/{handover_id}/accept")
def accept_handover(handover_id: int, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    h = db.get(AnnouncementHandover, handover_id)
    if not h or h.to_id != user.id:
        raise HTTPException(404, "交接申请不存在")
    if h.status != "pending":
        raise HTTPException(409, "交接已处理")
    batch = responsibilities.batch_for_history(db, h.id)
    if batch:
        group, rows = responsibilities.complete(db, batch)
        write_audit(db, user.employee, "接受公告整组交接", "announcement_responsibility", group.id,
            before={"from_id": batch.from_id}, after={"to_id": user.id, "announcement_ids": [a.id for a, _ in rows]},
            reason=h.reason, ip_address=client_ip(request))
        db.commit()
        return {"ok": True, "count": len(rows)}
    row = get_announcement(db, h.announcement_id)
    if row.owner_id != h.from_id:
        raise HTTPException(409, "负责人已变更")
    domain.validate_scope(db, user.id, domain.version_values(domain.current_version(db, row)))
    row.owner_id = user.id
    h.status, h.completed_at = "accepted", datetime.now()
    domain.notify(db, h.from_id, row.id, f"accepted:{h.id}", "handover", "公告交接已接受")
    write_audit(db, user.employee, "接受公告交接", "announcement", row.id, before={"owner_id": h.from_id}, after={"owner_id": user.id}, reason=h.reason, ip_address=client_ip(request))
    db.commit()
    return {"ok": True}


@router.post("/{id}/handover")
def handover(id: int, payload: HandoverInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    row = get_announcement(db, id)
    if payload.force:
        if not domain.admin(user):
            raise HTTPException(403, "仅最高管理权限可兜底交接")
    else:
        ensure_owner(db, row, user)
    ensure_version(row, payload.expected_version)
    if not payload.reason.strip() or payload.successor_id == row.owner_id:
        raise HTTPException(400, "请填写原因并选择其他继任者")
    domain.validate_scope(db, payload.successor_id, domain.version_values(domain.current_version(db, row)))
    key = responsibilities.scope_key(domain.current_version(db, row))
    group = responsibilities.responsibility(db, row)
    rows = responsibilities.current_rows(db, key)
    if len(rows) > 1:
        raise HTTPException(409, "请在交接页核对该板块全部公告后发起整组交接")
    batch, histories = responsibilities.start(db, key, user, row.owner_id if payload.force else user.id,
        payload.successor_id, payload.reason, payload.force, group.revision if group else 0, responsibilities.snapshot(rows))
    h = next(h for h in histories if h.announcement_id == id)
    write_audit(db, user.employee, "兜底公告交接" if payload.force else "申请公告交接", "announcement", id,
                before={"owner_id": h.from_id}, after={"successor_id": h.to_id, "force": payload.force}, reason=payload.reason, ip_address=client_ip(request))
    db.commit()
    return {"ok": True, "handover_id": h.id, "count": len(histories)}


@router.post("/{id}/withdraw")
def withdraw(id: int, payload: ReasonInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    domain.sync_current(db)
    row = get_announcement(db, id)
    ensure_owner(db, row, user)
    ensure_version(row, payload.expected_version)
    training.end_codes(db, domain.current_version(db, row).id)
    if not payload.reason.strip():
        raise HTTPException(400, "请填写撤下原因")
    if row.status != "withdrawn":
        row.status, row.withdrawn_at, row.withdrawn_reason = "withdrawn", datetime.now(), payload.reason.strip()
        deliveries = db.query(AnnouncementDelivery, AnnouncementVersion.title).join(
            AnnouncementVersion, AnnouncementVersion.id == AnnouncementDelivery.version_id
        ).filter(AnnouncementVersion.announcement_id == id).order_by(AnnouncementVersion.number.desc())
        for delivery, title in deliveries:
            if delivery.status == "pending" and not delivery.confirmed_at:
                delivery.status = "withdrawn"
            # The deduplicated notification uses the last version delivered to this employee.
            domain.notify(db, delivery.employee_id, id, f"withdrawn:{id}", "withdrawn", f"公告已撤下：{title}。{payload.reason.strip()}")
        write_audit(db, user.employee, "撤下公告", "announcement", id, reason=payload.reason, ip_address=client_ip(request))
    db.commit()
    return {"ok": True}


@router.post("/{id}/favorite")
def favorite(id: int, enabled: bool = True, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    domain.sync_current(db)
    row = get_announcement(db, id)
    versions = db.query(AnnouncementVersion).filter_by(announcement_id=id).all()
    if not any(domain.can_read_version(db, user, row, v) for v in versions):
        raise HTTPException(404, "公告不存在")
    prior = db.query(AnnouncementFavorite).filter_by(announcement_id=id, employee_id=user.id).first()
    if enabled and not prior:
        db.add(AnnouncementFavorite(announcement_id=id, employee_id=user.id))
    elif not enabled and prior:
        db.delete(prior)
    db.commit()
    return {"ok": True}


def signature_bytes(raw):
    try:
        if not raw or not raw.startswith("data:image/png;base64,"):
            raise ValueError()
        content = base64.b64decode(raw.split(",", 1)[1], validate=True)
        if len(content) > 1_000_000:
            raise ValueError()
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as decoded:
                if decoded.format != "PNG" or decoded.width*decoded.height > 2_000_000 or min(decoded.size) < 32:
                    raise ValueError()
                decoded.load()
                white = Image.new("RGBA", decoded.size, "white")
                white.alpha_composite(decoded.convert("RGBA"))
                gray = white.convert("L")
                ink = gray.point(lambda x: 255 if x < 160 else 0)
                bounds = ink.getbbox()
                if not bounds or bounds[2]-bounds[0] < 15 or bounds[3]-bounds[1] < 10 or ImageStat.Stat(gray).stddev[0] < 2:
                    raise ValueError()
        return content
    except (ValueError, OSError, binascii.Error, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise HTTPException(400, "请在签名区域手写有效签名") from exc


@router.post("/{id}/receipt")
def receipt(id: int, payload: ReceiptInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    domain.sync_current(db)
    row = get_announcement(db, id)
    ensure_version(row, payload.version)
    version = domain.current_version(db, row)
    delivery = db.query(AnnouncementDelivery).filter_by(version_id=version.id, employee_id=user.id).first()
    if not delivery:
        raise HTTPException(404, "公告不存在")
    if row.status != "published" or delivery.status not in {"pending", "completed"}:
        raise HTTPException(409, "当前公告无需确认或暂不可确认")
    path = None
    try:
        if not delivery.confirmed_at:
            code = None
            if payload.action == "confirm" and training.settings(db, version.id)["training_required"]:
                code = training.validate_code(db, row, version, delivery, payload.training_code)
            delivery.seen_at = delivery.seen_at or datetime.now()
            db.query(AnnouncementNotification).filter(AnnouncementNotification.employee_id == user.id,
                AnnouncementNotification.announcement_id == id,
                AnnouncementNotification.kind.in_(["published", "supplement", "updated", "reminder"]),
                AnnouncementNotification.read_at.is_(None)).update({"read_at": datetime.now()}, synchronize_session=False)
            if version.confirmation_level == 1 or payload.action == "confirm":
                if version.confirmation_level > 1 and not payload.acknowledged:
                    raise HTTPException(400, "请明确确认已阅读并知悉")
                if version.confirmation_level == 3:
                    content = signature_bytes(payload.signature)
                    key = f"{uuid4().hex}.png"
                    path = FILE_DIR / key
                    path.write_bytes(content)
                    file = StoredFile(storage_key=key, original_filename="公告签名.png", extension=".png", mime_type="image/png",
                                      file_size=len(content), sha256=hashlib.sha256(content).hexdigest(), uploaded_by=user.id, status="active")
                    db.add(file)
                    db.flush()
                    delivery.signature_file_id = file.id
                    delivery.signing_statement = f"本人{user.name}（{user.employee.employee_no}）已阅读并知悉《{version.title}》V{version.number}的要求。"
                delivery.confirmed_at, delivery.status = datetime.now(), "completed"
                if code:
                    training.evidence(db, delivery, code)
                    db.flush()
                write_audit(db, user.employee, "签收公告", "announcement", id,
                            after={"version": version.number, "level": version.confirmation_level, "delivery_id": delivery.id}, ip_address=client_ip(request))
        result = domain.delivery_payload(db, delivery)
        db.commit()
        return result
    except Exception:
        db.rollback()
        if path:
            path.unlink(missing_ok=True)
        raise


@router.get("/{id}/training")
def training_session(id: int, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.sync_current(db)
    row = get_announcement(db, id)
    version = domain.current_version(db, row)
    if not training.authorized(db, version.id, user.id) or not training.effective(row, version):
        raise HTTPException(403, "仅当前有效公告的授权TR可查看培训跟进")
    from app.v2_models import AnnouncementTrainingCode
    codes = db.query(AnnouncementTrainingCode).filter_by(version_id=version.id, trainer_id=user.id).order_by(AnnouncementTrainingCode.id.desc()).all()
    deliveries = db.query(AnnouncementDelivery).filter_by(version_id=version.id).all()
    items, groups = domain.grouped_records(db, deliveries)
    # Shared progress is visible to assigned trainers; raw signatures stay in
    # existing management permission boundaries, and codes are never listed.
    items = [{k: v for k, v in item.items() if k not in {"signature_url", "signing_statement"}} for item in items]
    result = {"version": version.number, "title": version.title, "items": items, "groups": groups,
              "sessions": [{"id": c.id, "created_at": c.created_at, "expires_at": c.expires_at,
                            "active": c.ended_at is None and c.expires_at > datetime.now()} for c in codes[:20]]}
    db.commit()
    return result


@router.post("/{id}/training/codes")
def generate_training_code(id: int, payload: TrainingCodeInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    domain.sync_current(db)
    row = get_announcement(db, id)
    ensure_version(row, payload.version)
    result = training.generate(db, row, domain.current_version(db, row), user, payload.hours, payload.request_key)
    write_audit(db, user.employee, "生成公告培训码", "announcement", id, after={"version": payload.version, "session": result["id"], "hours": payload.hours}, ip_address=client_ip(request))
    db.commit()
    return result


@router.post("/{id}/training/end")
def end_training_code(id: int, payload: ReasonInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    domain.sync_current(db)
    row = get_announcement(db, id)
    ensure_version(row, payload.expected_version)
    version = domain.current_version(db, row)
    if not training.authorized(db, version.id, user.id):
        raise HTTPException(403, "仅授权TR可结束自己的培训码")
    training.end_codes(db, version.id, user.id)
    write_audit(db, user.employee, "结束公告培训码", "announcement", id, reason=payload.reason, ip_address=client_ip(request))
    db.commit()
    return {"ok": True}


@router.post("/{id}/training/verify")
def verify_training_code(id: int, payload: TrainingVerifyInput, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    domain.sync_current(db)
    row = get_announcement(db, id)
    ensure_version(row, payload.version)
    version = domain.current_version(db, row)
    delivery = db.query(AnnouncementDelivery).filter_by(version_id=version.id, employee_id=user.id).first()
    if not delivery or not training.settings(db, version.id)["training_required"]:
        raise HTTPException(403, "没有此公告的培训签收任务")
    code = training.validate_code(db, row, version, delivery, payload.code)
    trainer = db.get(Employee, code.trainer_id)
    training.evidence(db, delivery, code)
    db.commit()
    return {"ok": True, "trainer_name": trainer.name, "expires_at": code.expires_at}


@router.post("/{id}/training/trainers")
def update_trainers(id: int, payload: TrainersInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    domain.sync_current(db)
    row = get_announcement(db, id)
    ensure_owner(db, row, user)
    ensure_version(row, payload.expected_version)
    version = domain.current_version(db, row)
    if not training.settings(db, version.id)["training_required"] or row.status != "published":
        raise HTTPException(409, "当前公告未开启培训签字或已撤下")
    # Keep the original circle boundary when responsibility is handed over.
    from app.v2_models import AnnouncementTrainingConfig
    circle = db.get(AnnouncementTrainingConfig, version.id).circle_id
    training.set_trainers(db, version, payload.trainer_scope, circle, sorted(set(payload.trainer_ids)))
    write_audit(db, user.employee, "调整公告培训师", "announcement", id, after=payload.model_dump(), ip_address=client_ip(request))
    db.commit()
    return {"ok": True}


@router.get("/{id}/records")
def records(id: int, version: int | None = None, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.sync_current(db)
    row = get_announcement(db, id)
    revision = db.query(AnnouncementVersion).filter_by(announcement_id=id, number=version or row.current_version).first()
    if not revision:
        raise HTTPException(404, "版本不存在")
    ids = domain.record_ids(db, user, row, revision)
    if ids == set():
        raise HTTPException(403, "没有签收记录查看权限")
    query = db.query(AnnouncementDelivery).filter_by(version_id=revision.id)
    if ids is not None:
        query = query.filter(AnnouncementDelivery.employee_id.in_(ids))
    rows = query.order_by(AnnouncementDelivery.employee_no, AnnouncementDelivery.id).all()
    items, groups = domain.grouped_records(db, rows)
    active = [d for d in rows if d.status not in {"suspended", "exited"}]
    result = {"announcement": domain.payload(db, user, row, revision), "items": items, "groups": domain.record_group_leaders(db, groups),
              "group_basis": "当前小组", "handover": domain.handover_overview(db, row, user),
              "counts": {"required": len(active), "completed": sum(bool(d.confirmed_at) for d in active),
                         "pending": sum(not d.confirmed_at for d in active), "suspended": sum(d.status == "suspended" for d in rows),
                         "exited": sum(d.status == "exited" for d in rows)}, "scoped": ids is not None}
    db.commit()
    return result


@router.post("/{id}/remind")
def remind(id: int, payload: ReasonInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.lock(db)
    domain.sync_current(db)
    row = get_announcement(db, id)
    ensure_version(row, payload.expected_version)
    version = domain.current_version(db, row)
    ids = domain.record_ids(db, user, row, version)
    if ids == set():
        raise HTTPException(403, "没有提醒权限")
    recipients = [d for d in db.query(AnnouncementDelivery).filter_by(version_id=version.id, status="pending") if ids is None or d.employee_id in ids]
    for d in recipients:
        domain.notify(db, d.employee_id, id, f"remind:{version.id}:{date.today()}", "reminder", f"请查收《{version.title}》V{version.number}")
    write_audit(db, user.employee, "提醒公告查收", "announcement", id, after={"count": len(recipients)}, ip_address=client_ip(request))
    db.commit()
    return {"ok": True, "count": len(recipients)}


class AnnouncementVersionQuery(BaseModel):
    version: int | None = None


class AnnouncementExportQuery(AnnouncementVersionQuery):
    format: Literal["pdf", "xlsx"] = "pdf"


@router.get("/{id}/export")
def export(id: int, request: Request, query: Annotated[AnnouncementExportQuery, Query()],
           db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    data = announcement_export_records(db, user, id, query.version)
    return export_report(id, query.format, db, user, data, audit_ip=client_ip(request))


def export_report(id, format, db, user, data, *, followup=False, audit_ip=None):
    from app.announcement_exports import export_records
    from app.announcement_export_data import prepare_export_data
    announcement = get_announcement(db, id)
    revision = db.query(AnnouncementVersion).filter_by(announcement_id=id, number=data["announcement"]["version"]).one()
    data["announcement"] = domain.payload(db, user, announcement, revision, True)
    data = prepare_export_data(db, data)
    try:
        content = export_records(data, format, user, followup=followup)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    write_audit(db, user.employee, "导出公告签收", "announcement", id, after={"version": data["announcement"]["version"], "format": format, "scoped": data["scoped"], "report": "followup" if followup else "receipts"}, ip_address=audit_ip)
    db.commit()
    suffix = "-followup" if followup else ""
    return Response(content, media_type="application/pdf" if format == "pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="announcement-{id}-v{data["announcement"]["version"]}{suffix}.{format}"', "Cache-Control": "private, no-store"})


@router.get("/{id}/followup-export")
def followup_export(id: int, request: Request, query: Annotated[AnnouncementVersionQuery, Query()], db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    data = announcement_export_records(db, user, id, query.version, followup=True)
    return export_report(id, "xlsx", db, user, data, followup=True, audit_ip=client_ip(request))


def announcement_export_records(db, user, id, version, *, followup=False):
    if followup and not domain.can_view_handover(db, user, get_announcement(db, id)):
        raise HTTPException(403, "仅原发布者、现负责人及最高管理权限可调取全部跟进记录")
    return records(id, version, db, user)


@router.post("/assets")
async def upload_asset(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db), user: V2User = Depends(domain.require_publisher)):
    stored = None
    try:
        stored = await save_upload(db, file, user.id, allowed_extensions={".pdf", ".docx", ".xlsx", ".pptx"}, max_bytes=20*1024*1024)
        path = FILE_DIR / stored.storage_key
        if stored.extension == ".pdf":
            with fitz.open(path) as document:
                if document.is_encrypted or not document.page_count:
                    raise ValueError("PDF不可读取")
            stored.mime_type = "application/pdf"
        else:
            with zipfile.ZipFile(path) as document:
                expected = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}[stored.extension]
                if expected not in document.namelist() or any(i.file_size > 30*1024*1024 for i in document.infolist()) or sum(i.file_size for i in document.infolist()) > 100*1024*1024:
                    raise ValueError("文档不可读取")
                if document.testzip() is not None:
                    raise ValueError("文档校验失败")
                root = ElementTree.fromstring(document.read(expected))
                if root.tag.split("}")[-1] != {".docx": "document", ".xlsx": "workbook", ".pptx": "presentation"}[stored.extension]:
                    raise ValueError("文档格式不匹配")
            stored.mime_type = "application/octet-stream"
        stored.original_filename = Path(stored.original_filename).name[:255]
        db.add(AnnouncementAsset(owner_id=user.id, file_id=stored.id, kind="attachment"))
        write_audit(db, user.employee, "上传公告附件", "stored_file", stored.id, ip_address=client_ip(request))
        result = {"file_id": stored.id, "kind": "attachment", "caption": "", "filename": stored.original_filename, "url": f"/api/files/{stored.id}"}
        db.commit()
        return result
    except Exception as exc:
        db.rollback()
        remove_upload_file(stored)
        if isinstance(exc, (ValueError, OSError, zipfile.BadZipFile, fitz.FileDataError, ElementTree.ParseError)):
            raise HTTPException(400, "文件无法读取，请检查PDF或Office文档") from exc
        raise
    finally:
        await file.close()


@router.get("/admin/config")
def admin_config(db: Session = Depends(get_db), user: V2User = Depends(require_admin)):
    employees = db.query(Employee).join(UserAccount, UserAccount.employee_id == Employee.id).filter(Employee.is_active.is_(True), UserAccount.enabled.is_(True)).all()
    return {"employees": [{"id": e.id, "name": e.name, "employee_no": e.employee_no, "role_codes": [r.code for r in domain.employee_roles(db, e.id)],
                           "attraction_id": e.attraction_id, "publisher": domain.grant_config(db, e.id)} for e in employees],
            "grants": [{"id": g.id, "employee_id": g.employee_id, "scope_kind": g.scope_kind, "project_id": g.project_id, "enabled": g.enabled,
                        "attraction_ids": domain.unpack(g.attraction_ids_json), "tiers": domain.unpack(g.tiers_json), "categories": domain.unpack(g.categories_json),
                        "starts_on": g.starts_on, "ends_on": g.ends_on, "reason": g.reason, "changed_at": g.changed_at} for g in db.query(AnnouncementGrant)],
            "projects": [{"id": p.id, "name": p.name, "active": p.active, "employee_ids": [m.employee_id for m in db.query(AnnouncementProjectMember).filter_by(project_id=p.id, active=True)]} for p in db.query(AnnouncementProject)]}


@router.post("/admin/grants")
def grant(payload: GrantInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(require_admin)):
    domain.lock(db)
    if not payload.reason.strip() or payload.ends_on and payload.ends_on < payload.starts_on:
        raise HTTPException(400, "请填写授权原因及有效日期")
    employee = db.get(Employee, payload.employee_id)
    if not employee or not employee.is_active:
        raise HTTPException(400, "员工不可用")
    if payload.scope_kind == "circle":
        if payload.project_id or not {r.code for r in domain.employee_roles(db, employee.id)} & {"GSM", "TA_GSM", "AM"}:
            raise HTTPException(400, "圈公告发布授权仅授予GSM、TA GSM或AM")
        if not set(payload.attraction_ids) <= domain.live_circles(db).keys() or payload.enabled and not payload.attraction_ids:
            raise HTTPException(400, "请选择有效景点圈")
    else:
        project = db.get(AnnouncementProject, payload.project_id)
        if not project or not project.active or payload.attraction_ids:
            raise HTTPException(400, "请选择有效项目")
    row = db.query(AnnouncementGrant).filter_by(employee_id=payload.employee_id, scope_kind=payload.scope_kind, project_id=payload.project_id).first()
    if not row:
        row = AnnouncementGrant(employee_id=payload.employee_id, scope_kind=payload.scope_kind, project_id=payload.project_id)
        db.add(row)
    before = {"enabled": row.enabled, "attraction_ids": domain.unpack(row.attraction_ids_json)}
    row.enabled, row.starts_on, row.ends_on = payload.enabled, payload.starts_on.isoformat(), payload.ends_on.isoformat() if payload.ends_on else None
    row.attraction_ids_json, row.tiers_json, row.categories_json = domain.packed(sorted(set(payload.attraction_ids))), domain.packed(payload.tiers), domain.packed(payload.categories)
    row.changed_by, row.changed_at, row.reason = user.id, datetime.now(), payload.reason.strip()
    db.flush()
    write_audit(db, user.employee, "配置公告发布授权", "announcement_grant", row.id, before=before, after=payload.model_dump(mode="json"), reason=payload.reason, ip_address=client_ip(request))
    db.commit()
    return {"ok": True, "id": row.id}


@router.post("/admin/projects")
def project(payload: ProjectInput, request: Request, db: Session = Depends(get_db), user: V2User = Depends(require_admin)):
    domain.lock(db)
    if not payload.name.strip():
        raise HTTPException(400, "请填写项目名称")
    row = db.get(AnnouncementProject, payload.id) if payload.id else None
    if payload.id and not row:
        raise HTTPException(404, "项目不存在")
    duplicate = db.query(AnnouncementProject).filter_by(name=payload.name.strip()).first()
    if duplicate and (not row or duplicate.id != row.id):
        raise HTTPException(409, "项目名称已存在")
    ids = set(payload.employee_ids)
    if db.query(Employee).filter(Employee.id.in_(ids), Employee.is_active.is_(True)).count() != len(ids):
        raise HTTPException(400, "项目成员包含不可用员工")
    if not row:
        row = AnnouncementProject(name=payload.name.strip(), created_by=user.id)
        db.add(row)
        db.flush()
    row.name, row.active = payload.name.strip(), payload.active
    existing = {m.employee_id: m for m in db.query(AnnouncementProjectMember).filter_by(project_id=row.id)}
    for employee_id, member in existing.items():
        member.active = employee_id in ids
    for employee_id in ids-existing.keys():
        db.add(AnnouncementProjectMember(project_id=row.id, employee_id=employee_id))
    db.flush()
    domain.sync_current(db)
    write_audit(db, user.employee, "配置公告项目", "announcement_project", row.id, after=payload.model_dump(mode="json"), ip_address=client_ip(request))
    db.commit()
    return {"ok": True, "id": row.id}


@router.get("/successors/{id}")
def successors(id: int, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    row = get_announcement(db, id)
    if not domain.admin(user):
        ensure_owner(db, row, user)
    version = domain.current_version(db, row)
    result = []
    for employee in db.query(Employee).filter_by(is_active=True):
        if employee.id in responsibilities.member_ids(db, row):
            continue
        try:
            domain.validate_scope(db, employee.id, domain.version_values(version))
        except HTTPException:
            continue
        result.append({"id": employee.id, "name": employee.name, "employee_no": employee.employee_no})
    return result


@router.get("/{id}")
def detail(id: int, version: int | None = None, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    domain.sync_current(db)
    row = get_announcement(db, id)
    revisions = db.query(AnnouncementVersion).filter_by(announcement_id=id).order_by(AnnouncementVersion.number.desc()).all()
    if version is not None:
        revision = next((v for v in revisions if v.number == version), None)
    else:
        revision = next((v for v in revisions if v.number <= row.current_version
                         and domain.can_read_version(db, user, row, v)), None)
    if not revision or not domain.can_read_version(db, user, row, revision):
        raise HTTPException(404, "公告不存在")
    result = domain.payload(db, user, row, revision, True)
    db.commit()
    return result
