"""Versioned operational announcements; receipt evidence is never overwritten."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import difflib
from itertools import islice
import json
import logging

from fastapi import Depends, HTTPException
from sqlalchemy import and_, bindparam, case, func, or_, select, text
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app import announcement_responsibilities as responsibilities
from app.json_digest import canonical_json, json_digest
from app.v2_auth import V2User, current_user
from app.database.connection import get_db
from app.v2_models import (Announcement, AnnouncementAsset, AnnouncementDelivery,
    AnnouncementFavorite, AnnouncementGrant, AnnouncementHandover, AnnouncementMedia,
    AnnouncementResponsibilityHandover,
    AnnouncementNotification, AnnouncementProject, AnnouncementProjectMember,
    AnnouncementVersion, Attraction, Employee, EmployeeLOAPeriod, GroupLeaderAssignment, GroupMembership, StoredFile, UserAccount, WorkGroup)
from app.services.identity import base_roles_at, duties_at_bulk, role_at
from app.services.organization import direct_member_ids
from app.services.announcement_sync import bulk_page_cache, check_rotation, standalone_sync

CATEGORIES = ["安全 & 合规", "演出 & 5S", "排班 & 效率", "礼仪 & MM", "HR & 活动", "培训"]
TIERS = {"frontline": "CM / TR", "lead": "TA LEAD / LEAD", "gsm": "TA GSM / GSM", "am": "AM", "hr": "HR"}
ROLE_TIERS = {"CM": "frontline", "TR": "frontline", "TA_SUPERVISOR": "lead", "SUPERVISOR": "lead",
              "TA_GSM": "gsm", "GSM": "gsm", "AM": "am", "HR_ADMIN": "hr", "HR_CIRCLE": "hr", "SYSTEM_ADMIN": "hr"}


def unpack(value):
    return json.loads(value or "[]")


def packed(value):
    return canonical_json(value, compact=True)


def digest(value):
    return json_digest(value, compact=True)


def admin(user):
    return user.has_role("SYSTEM_ADMIN") or "SYSTEM_ADMIN" in user.permissions


def lock(db):
    # SQLite serializes revision, confirmation and handover transitions.
    db.execute(text("BEGIN IMMEDIATE"))


def live_circles(db):
    return {x.id: x.name for x in db.query(Attraction).filter_by(active=True, employee_circle=True)}


def employee_roles(db, employee_id):
    base = base_roles_at(db, [employee_id]).get(employee_id)
    return ([base] if base else []) + duties_at_bulk(db, [employee_id]).get(employee_id, [])


def grant_config(db, employee_id):
    employee = db.get(Employee, employee_id)
    account = db.query(UserAccount).filter_by(employee_id=employee_id, enabled=True).first()
    today = date.today().isoformat()
    if not employee or not employee.is_active or not account or employee.hired_on and employee.hired_on > today or employee.terminated_on and employee.terminated_on <= today:
        return {"circles": [], "tiers": [], "categories": [], "projects": [], "all_leads": False}
    codes = {r.code for r in employee_roles(db, employee_id)}
    circles = live_circles(db)
    rows = db.query(AnnouncementGrant).filter_by(employee_id=employee_id).all()
    circle = next((r for r in rows if r.scope_kind == "circle"), None)
    def active(r):
        return r.enabled and r.starts_on <= today and (not r.ends_on or r.ends_on >= today)
    result = {"circles": [], "tiers": [], "categories": [], "projects": [], "all_leads": False}
    if codes & {"GSM", "TA_GSM", "AM"}:
        if circle:
            if active(circle):
                result.update(circles=sorted(set(unpack(circle.attraction_ids_json)) & circles.keys()),
                              tiers=unpack(circle.tiers_json), categories=unpack(circle.categories_json))
        else:
            default = list(circles) if codes & {"TA_GSM", "AM"} else ([employee.attraction_id] if employee.attraction_id in circles else [])
            result.update(circles=default, tiers=list(TIERS), categories=CATEGORIES)
    result['all_leads']=bool(result['circles'] and 'lead' in result['tiers'])
    projects = {p.id: p for p in db.query(AnnouncementProject).filter_by(active=True)}
    for row in rows:
        if row.scope_kind == "project" and row.project_id in projects and active(row):
            result["projects"].append({"id": row.project_id, "name": projects[row.project_id].name,
                                       "tiers": unpack(row.tiers_json), "categories": unpack(row.categories_json)})
    return result


def require_publisher(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    config = grant_config(db, user.id)
    if not config["circles"] and not config["projects"]:
        raise HTTPException(403, "未获公告发布授权")
    return user


def validate_scope(db, employee_id, values):
    config = grant_config(db, employee_id)
    if values['scope_kind']=='all_leads':
        if not config['all_leads']:
            raise HTTPException(403,'未获所有 Lead 公告发布权限')
        if values['tiers']!=['lead'] or values['attraction_ids'] or values.get('project_id') is not None:
            raise HTTPException(400,'所有 Lead 仅可选择 Lead／TA Lead，不能附带景点圈、项目或其他层级')
        allowed_tiers,allowed_categories=['lead'],config['categories']
    elif values["scope_kind"] == "circle":
        selected = set(values["attraction_ids"])
        if not selected or values.get("project_id") is not None:
            raise HTTPException(400, "请选择景点圈，圈公告不能同时选择项目")
        if not selected <= set(config["circles"]):
            raise HTTPException(403, "发布范围超出授权")
        allowed_tiers, allowed_categories = config["tiers"], config["categories"]
    else:
        if values["attraction_ids"]:
            raise HTTPException(400, "项目公告不能同时选择景点圈")
        project = next((p for p in config["projects"] if p["id"] == values.get("project_id")), None)
        if not project:
            raise HTTPException(403, "未获该项目的公告授权")
        allowed_tiers, allowed_categories = project["tiers"], project["categories"]
    if not set(values["tiers"]) <= set(allowed_tiers) or values["category"] not in allowed_categories:
        raise HTTPException(403, "板块或接收层级超出授权")


def version_values(version):
    return {"scope_kind": version.scope_kind, "project_id": version.project_id,
            "attraction_ids": unpack(version.attraction_ids_json), "tiers": unpack(version.tiers_json),
            "category": version.category}


def current_version(db, announcement):
    return db.query(AnnouncementVersion).filter_by(announcement_id=announcement.id, number=announcement.current_version).one()


def notify(db, employee_id, announcement_id, event_key, kind, message):
    db.execute(insert(AnnouncementNotification).values(employee_id=employee_id, announcement_id=announcement_id,
        event_key=event_key, kind=kind, message=message, created_at=datetime.now()).on_conflict_do_nothing())


def audience_context(db):
    today = date.today().isoformat()
    # Independent reconciliation only uses these fields. A receipt or
    # publication can still depend on unflushed ORM objects in its session.
    query = (db.query(Employee.id, Employee.employee_no, Employee.name, Employee.attraction_id)
             if db.info.get("standalone_delivery") else db.query(Employee))
    employees = query.join(UserAccount, UserAccount.employee_id == Employee.id).filter(
        Employee.is_active.is_(True), UserAccount.enabled.is_(True),
        or_(Employee.hired_on.is_(None), Employee.hired_on <= today),
        or_(Employee.terminated_on.is_(None), Employee.terminated_on > today)).all()
    ids = [e.id for e in employees]
    bases, duties = base_roles_at(db, ids), duties_at_bulk(db, ids)
    loa = {r.employee_id for r in db.query(EmployeeLOAPeriod).filter(
        EmployeeLOAPeriod.period_type == "LOA", EmployeeLOAPeriod.status == "active", EmployeeLOAPeriod.starts_on <= today,
        or_(EmployeeLOAPeriod.ends_on.is_(None), EmployeeLOAPeriod.ends_on >= today))}
    projects = {p.id for p in db.query(AnnouncementProject).filter_by(active=True)}
    memberships = {}
    for member in db.query(AnnouncementProjectMember).filter_by(active=True):
        if member.project_id in projects:
            memberships.setdefault(member.project_id, set()).add(member.employee_id)
    context = {}
    circles=live_circles(db)
    for employee in employees:
        roles = ([bases[employee.id]] if bases.get(employee.id) else []) + duties.get(employee.id, [])
        context[employee.id] = {"employee": employee, "tiers": {ROLE_TIERS[r.code] for r in roles if r.code in ROLE_TIERS},
                                "role_label": " / ".join(r.name for r in roles), "loa": employee.id in loa,
                                "employee_circle":employee.attraction_id in circles}
    return context, memberships


def intended(context, memberships, version):
    circles, tiers = set(unpack(version.attraction_ids_json)), set(unpack(version.tiers_json))
    if version.scope_kind=='all_leads':
        return {id for id,data in context.items() if 'lead' in data['tiers'] and data['employee_circle']}
    return {id for id, data in context.items() if data["tiers"] & tiers and (
        data["employee"].attraction_id in circles if version.scope_kind == "circle" else id in memberships.get(version.project_id, set()))}


def scheduled_version(db, announcement):
    return db.query(AnnouncementVersion).filter_by(
        announcement_id=announcement.id, number=announcement.current_version + 1).first()


def activate_revision(db, announcement, previous, version):
    """Switch receipt, training and notification state in the sync writer transaction."""
    from app import announcement_training as training

    training.end_codes(db, previous.id)
    seen = set()
    for delivery in db.query(AnnouncementDelivery).filter_by(version_id=previous.id):
        if delivery.seen_at:
            seen.add(delivery.employee_id)
        if delivery.status == "pending" and not delivery.confirmed_at:
            delivery.status = "superseded"
    announcement.current_version = version.number
    db.flush()
    for employee_id in training.settings(db, version.id)["trainer_ids"]:
        if training.authorized(db, version.id, employee_id):
            notify(db, employee_id, announcement.id, f"training:{version.id}:start",
                   "training", f"请跟进培训：《{version.title}》V{version.number}")
    return seen


def _settled_versions(db, targets, on_leave):
    """Prove that _sync_recipients would make no changes, inside the writer lock.

    Check the actual employee sets, not just counts. Suspended, exited, revised
    or inconsistent receipts must go through the original reconciliation.
    """
    if not targets:
        return set()
    d = AnnouncementDelivery
    stable = and_(d.reason != "LOA暂缓", or_(
        and_(d.status == "pending", d.confirmed_at.is_(None)),
        and_(d.status == "completed", d.confirmed_at.is_not(None))))
    rows = db.query(d.version_id, func.json_group_array(d.employee_id)).filter(
        d.version_id.in_(list(targets))).group_by(d.version_id).having(
            func.min(case((stable, 1), else_=0)) == 1)
    return {version_id for version_id, members in rows
            if targets[version_id].isdisjoint(on_leave)
            and targets[version_id] == set(json.loads(members))}


def _sync_batches(db, due_revisions, audience, on_leave, today):
    """Bound the number of delivery sets held at once inside the existing writer lock."""
    current = db.query(Announcement, AnnouncementVersion).outerjoin(
        AnnouncementVersion, (AnnouncementVersion.announcement_id == Announcement.id) &
        (AnnouncementVersion.number == Announcement.current_version)
    ).filter(Announcement.status == "published").yield_per(16)
    rows = iter(current)
    while batch := list(islice(rows, 16)):
        versions = {}
        for announcement, version in batch:
            if version is None or version.number != announcement.current_version:
                version = current_version(db, announcement)
            versions[announcement.id] = version
        candidates = {v.id: audience(v) for key, v in versions.items()
                      if key not in due_revisions and v.effective_on <= today
                      and (not v.expires_on or v.expires_on >= today)}
        settled = _settled_versions(db, candidates, on_leave)
        targets = {due_revisions.get(key, version).id: [] for key, version in versions.items()
                   if version.id not in settled}
        if not targets:
            continue
        d = AnnouncementDelivery
        receipts = db.query(d.version_id, d.id, d.employee_id, d.status, d.reason, d.due_on, d.confirmed_at)
        for receipt in receipts.filter(d.version_id.in_(targets)).yield_per(256):
            targets[receipt.version_id].append(receipt)
        for announcement, _ in batch:
            version = versions[announcement.id]
            if version.id in settled:
                continue
            yield announcement, version, targets[due_revisions.get(announcement.id, version).id]


def _insert_new(db, model, rows):
    """Bound each executemany, without releasing the caller's writer lock."""
    if not rows:
        return
    statement = insert(model.__table__).on_conflict_do_nothing()
    for start in range(0, len(rows), 256):
        check_rotation(db)
        db.execute(statement, rows[start:start + 256])


def _previous_recipients(db, version, missing):
    if version.number <= 1 or not missing:
        return set()
    previous = set()
    query = db.query(AnnouncementDelivery.employee_id).join(
        AnnouncementVersion, AnnouncementVersion.id == AnnouncementDelivery.version_id).filter(
        AnnouncementVersion.announcement_id == version.announcement_id,
        AnnouncementVersion.number < version.number)
    people = iter(missing)
    while batch := list(islice(people, 400)):
        previous.update(employee_id for employee_id, in query.filter(
            AnnouncementDelivery.employee_id.in_(batch)).distinct())
    return previous


def _update_receipts(db, changes):
    # Only changed receipts need ORM tracking. Preserve identity for other users
    # of this session, including the receipt and training paths after sync.
    ids = iter(changes)
    while batch := list(islice(ids, 400)):
        for receipt in db.query(AnnouncementDelivery).filter(AnnouncementDelivery.id.in_(batch)):
            receipt.status, receipt.reason, receipt.due_on = changes[receipt.id]


def _bulk_supplements(db, announcement, version, people, context, due):
    """New, regular late recipients only. Eligibility is still computed by intended()."""
    # Use the same pinned snapshot for employee details and delivery. Pass only
    # the selected IDs and current role labels; never infer eligibility in SQL.
    if len(people) >= 1024:
        bulk_page_cache(db, len(people))
    # Adjacent versions often supplement the exact same audience. The
    # context is fixed within this scan. Match the whole ordered list and
    # retain at most one batch, never across transactions or retries.
    keys = tuple(people)
    previous = db.info.get("delivery_participants")
    if previous and previous[0] is context and previous[1] == keys:
        recipients = previous[2]
    else:
        recipients = json.dumps({key: context[key]["role_label"] for key in people}, ensure_ascii=False)
        if db.info.get("standalone_delivery"):
            db.info["delivery_participants"] = context, keys, recipients
    params = dict(participants=recipients, version=version.id, due=due, announcement=announcement.id,
                  event=f"delivery:{version.id}", message=f"{version.title} · V{version.number} · 补收",
                  stamp=datetime.now().isoformat(" ", timespec="microseconds"))
    db.execute(text("""
        INSERT INTO announcement_deliveries
            (version_id, employee_id, employee_no, employee_name, attraction_id, role_label,
             status, reason, due_on, delivered_at)
        SELECT :version, e.id, e.employee_no, e.name, e.attraction_id, j.value,
               'pending', '适用公告补收', :due, :stamp
          FROM json_each(:participants) j JOIN employees e ON e.id = CAST(j.key AS INTEGER)
         WHERE true ON CONFLICT(version_id, employee_id) DO NOTHING
    """), params)
    check_rotation(db)
    db.execute(text("""
        INSERT INTO announcement_notifications
            (employee_id, announcement_id, event_key, kind, message, created_at)
        SELECT CAST(key AS INTEGER), :announcement, :event, 'supplement', :message, :stamp
          FROM json_each(:participants) WHERE true ON CONFLICT(employee_id, event_key) DO NOTHING
    """), params)


def _sync_recipients(db, announcement, version, deliveries, ids, context, late, today):
    def grace():
        until = (date.today() + timedelta(days=3)).isoformat()
        return min(until, version.expires_on) if version.expires_on else until

    existing = {row.employee_id: row for row in deliveries}
    missing = ids - existing.keys()
    previous = _previous_recipients(db, version, missing)
    additions, notices, changes = [], [], {}

    remaining = ids
    check_rotation(db, max(len(ids), len(deliveries)), len(missing))
    if late and db.info.get("standalone_delivery") and len(missing) >= 128:
        regular = {key for key in missing - previous if not context[key]["loa"]}
        due = version.due_on
        if due and due < today:
            due = grace()
        people = iter(regular)
        batch_size = 5000 if len(regular) >= 1024 else 256
        while batch := list(islice(people, batch_size)):
            check_rotation(db)
            _bulk_supplements(db, announcement, version, batch, context, due)
        remaining = ids - regular

    def queue(employee_id, event_key, kind, message):
        notices.append(dict(employee_id=employee_id, announcement_id=announcement.id,
                            event_key=event_key, kind=kind, message=message, created_at=datetime.now()))

    for employee_id in remaining:
        data = context[employee_id]
        row = existing.get(employee_id)
        if row is None:
            employee = data["employee"]
            updated = employee_id in previous
            reason = "版本更新" if updated else "适用公告补收" if late else "首次接收"
            due = version.due_on
            if late and due and due < today:
                due = grace()
            additions.append(dict(version_id=version.id, employee_id=employee_id,
                employee_no=employee.employee_no, employee_name=employee.name, attraction_id=employee.attraction_id,
                role_label=data["role_label"], status="suspended" if data["loa"] else "pending",
                reason="LOA暂缓" if data["loa"] else reason, due_on=due, delivered_at=datetime.now()))
            queue(employee_id, f"updated:{version.id}" if updated else f"delivery:{version.id}",
                  "updated" if updated else "supplement" if late else "published",
                  f"{version.title} · V{version.number}" + (" · 请确认更新" if updated else " · 补收" if late else ""))
            continue

        _, receipt_id, _, old_status, reason, due, confirmed = row
        status = "suspended" if data["loa"] else ("completed" if confirmed else "pending")
        if data["loa"]:
            if not confirmed:
                reason = "LOA暂缓"
        elif reason == "LOA暂缓":
            reason = "返岗补收"
            if due and due < today:
                due = grace()
            if not confirmed:
                queue(employee_id, f"return:{version.id}:{today}", "supplement",
                      f"返岗补收：{version.title} · V{version.number}")
        elif old_status == "exited" and not confirmed:
            reason = "重新适用补收"
            if due and due < today:
                due = grace()
            queue(employee_id, f"rejoin:{version.id}:{today}", "supplement",
                  f"适用公告补收：{version.title} · V{version.number}")
        if status != old_status or reason != row.reason or due != row.due_on:
            changes[receipt_id] = status, reason, due

    for employee_id in existing.keys() - ids:
        row = existing[employee_id]
        if row.status != "exited":
            changes[row.id] = "exited", row.reason, row.due_on
    check_rotation(db, changes=len(changes))
    _insert_new(db, AnnouncementDelivery, additions)
    _insert_new(db, AnnouncementNotification, notices)
    _update_receipts(db, changes)


def sync_current(db, initial_id=None):
    """Idempotent lazy reconciliation, also invoked by the existing scheduler."""
    if not db.connection().connection.driver_connection.in_transaction:
        lock(db)
    from app import announcement_training as training
    training.reconcile(db)
    today = date.today().isoformat()
    context, memberships = audience_context(db)
    due_revisions = {v.announcement_id: v for v in db.query(AnnouncementVersion).join(
        Announcement, Announcement.id == AnnouncementVersion.announcement_id).filter(
            Announcement.status == "published", AnnouncementVersion.number == Announcement.current_version + 1,
            AnnouncementVersion.effective_on <= today)}
    # Only identical scopes in this sync share a set. Membership, role dates,
    # leave and training are still re-read on every invocation.
    scopes = {}
    on_leave = {key for key, person in context.items() if person["loa"]}

    def audience(version):
        key = (version.scope_kind, version.attraction_ids_json, version.tiers_json, version.project_id)
        if key not in scopes:
            scopes[key] = intended(context, memberships, version)
        return scopes[key]

    for announcement, version, deliveries in _sync_batches(db, due_revisions, audience, on_leave, today):
        check_rotation(db)
        seen = set()
        if announcement.id in due_revisions:
            superseded, version = version, due_revisions[announcement.id]
            seen = activate_revision(db, announcement, superseded, version)
        if version.expires_on and version.expires_on < today:
            _update_receipts(db, {d.id: ("expired", d.reason, d.due_on) for d in deliveries
                                  if d.status == "pending" and not d.confirmed_at})
            continue
        if version.effective_on > today:
            continue
        ids = audience(version)
        _sync_recipients(db, announcement, version, deliveries, ids, context, announcement.id != initial_id, today)
        for employee_id in seen - ids:
            notify(db, employee_id, announcement.id, f"updated:{version.id}", "updated",
                   f"《{superseded.title}》已更新，请在公告中心查看适用版本。")
    db.flush()


def sync_for_read(engine):
    """Run independently of any waiting HTTP request, including cancellation."""
    try:
        with Session(bind=engine, autoflush=False) as db:
            standalone_sync(db, sync_current)
    except HTTPException:
        raise
    except Exception as exc:
        logging.getLogger(__name__).error("Announcement synchronization failed (%s)", type(exc).__name__)
        raise HTTPException(503, "公告同步暂未完成，请重新加载核对收件状态。无需重复签收。",
                            headers={"Retry-After": "2"}) from exc


def record_ids(db, user, announcement, version, *, page=None):
    if can_view_handover(db, user, announcement, page=page):
        return None
    if not user.has_role("GSM", "TA_GSM", "AM", "SUPERVISOR", "TA_SUPERVISOR"):
        return set()
    rows = page.recipients[version.id] if page else db.query(AnnouncementDelivery).filter_by(version_id=version.id)
    if user.has_role("GSM", "TA_GSM", "AM"):
        config = page.grant if page else grant_config(db, user.id)
        if version.scope_kind == "project" and version.project_id in {p["id"] for p in config["projects"]}:
            return None
        # Suspending publication does not remove ordinary management access.
        managed = set(page.circles if page else live_circles(db)) if user.has_role("TA_GSM", "AM") else ({user.employee.attraction_id} | set(config["circles"]))
        ids = {d.employee_id for d in rows if d.attraction_id in managed} if version.scope_kind in ("circle","all_leads") else set()
        if ids:
            return ids
    if user.has_role("SUPERVISOR", "TA_SUPERVISOR"):
        ids = page.reports if page else direct_member_ids(db, user.id, include_overseen=True)
        return ids & {d.employee_id for d in rows}
    return set()


def can_read_version(db, user, announcement, version):
    from app import announcement_training as training
    if version.number > announcement.current_version:
        return (user.id == announcement.publisher_id or admin(user)
                or responsibilities.manages(db, user, announcement))
    ids = record_ids(db, user, announcement, version)
    return training.authorized(db, version.id, user.id) or admin(user) or user.id in {announcement.owner_id, announcement.publisher_id} or bool(
        db.query(AnnouncementDelivery.id).filter_by(version_id=version.id, employee_id=user.id).first()) or ids is None or bool(ids) or bool(
        db.query(AnnouncementHandover.id).filter_by(announcement_id=announcement.id, to_id=user.id, status="pending").first())


def attachment_allowed(db, user, file_id):
    for version in db.query(AnnouncementVersion):
        if file_id in {a["file_id"] for a in unpack(version.attachments_json)}:
            announcement = db.get(Announcement, version.announcement_id)
            if can_read_version(db, user, announcement, version):
                return True
    return False


def signature_allowed(db, user, delivery):
    version = db.get(AnnouncementVersion, delivery.version_id)
    announcement = db.get(Announcement, version.announcement_id)
    ids = record_ids(db, user, announcement, version)
    return delivery.employee_id == user.id or ids is None or delivery.employee_id in ids


def validate_attachments(db, user, attachments, previous=None):
    previous_ids = {a["file_id"] for a in unpack(previous.attachments_json)} if previous else set()
    for item in attachments:
        file = db.get(StoredFile, item["file_id"])
        media = db.query(AnnouncementMedia).filter_by(file_id=item["file_id"], owner_id=user.id).first()
        asset = db.query(AnnouncementAsset).filter_by(file_id=item["file_id"], owner_id=user.id).first()
        if not file or file.status != "active" or not (media or asset or file.id in previous_ids):
            raise HTTPException(400, "只能使用本人素材或该公告已有附件")
        if item["kind"] in {"cover", "image"} and file.extension.lower() not in {".png", ".jpg", ".webp"}:
            raise HTTPException(400, "封面和正文配图必须是图片")


def delivery_payload(db, row, *, page=None):
    from app import announcement_training as training
    circles = page.circles if page else live_circles(db)
    return {"id": row.id, "employee_id": row.employee_id, "employee_no": row.employee_no, "employee_name": row.employee_name,
            "role_label": row.role_label, "attraction_id": row.attraction_id, "attraction_name": circles.get(row.attraction_id, ""),
            "status": row.status, "reason": row.reason, "due_on": row.due_on, "seen_at": row.seen_at,
            "confirmed_at": row.confirmed_at, "delivered_at": row.delivered_at,
            "signature_url": f"/api/files/{row.signature_file_id}?preview=true" if row.signature_file_id else None,
            "signing_statement": row.signing_statement, **training.receipt_fields(db, row.id, evidence=page.evidence if page else None),
            "overdue": row.status == "pending" and bool(row.due_on and row.due_on < date.today().isoformat())}


def record_group_leaders(db, groups):
    """Current contacts only, for groups already admitted by receipt scope checks."""
    group_ids = {group["id"] for group in groups if group["id"] is not None}
    names = {}
    today = date.today().isoformat()
    # Match group_leader_of_type's effective-date and latest-assignment rules,
    # but fetch both types for all visible groups in one query.
    rows = db.query(GroupLeaderAssignment, Employee.name).join(
        Employee, Employee.id == GroupLeaderAssignment.leader_employee_id
    ).filter(
        GroupLeaderAssignment.group_id.in_(group_ids),
        GroupLeaderAssignment.status == "active",
        GroupLeaderAssignment.starts_on <= today,
        or_(GroupLeaderAssignment.ends_on.is_(None), GroupLeaderAssignment.ends_on >= today),
        GroupLeaderAssignment.leader_type.in_({"formal", "acting"}),
    ).order_by(GroupLeaderAssignment.starts_on.desc(), GroupLeaderAssignment.id.desc()).all() if group_ids else []
    for assignment, name in rows:
        names.setdefault((assignment.group_id, assignment.leader_type), name)
    return [{**group, "formal_leader_name": names.get((group["id"], "formal"), ""),
             "acting_leader_name": names.get((group["id"], "acting"), "")} for group in groups]


def grouped_records(db, rows):
    """Current organization is a display aid; historical signing snapshots stay intact."""
    today = date.today().isoformat()
    memberships = db.query(GroupMembership, WorkGroup).join(WorkGroup).filter(
        GroupMembership.employee_id.in_({row.employee_id for row in rows}),
        GroupMembership.status == "active", GroupMembership.starts_on <= today,
        or_(GroupMembership.ends_on.is_(None), GroupMembership.ends_on >= today),
    ).order_by(GroupMembership.starts_on.desc(), GroupMembership.id.desc()).all()
    current = {}
    for membership, group in memberships:
        current.setdefault(membership.employee_id, group)
    items, groups = [], {}
    for row in rows:
        item = delivery_payload(db, row)
        group = current.get(row.employee_id)
        # A later cross-circle move must not expose the new circle's group via an old receipt.
        if group and group.attraction_id != row.attraction_id:
            group = None
        key = f"group:{group.id}" if group else f"ungrouped:{row.attraction_id or 0}"
        name = group.name if group else "未分组 / 管理人员"
        item.update(group_key=key, group_id=group.id if group else None, group_name=name)
        items.append(item)
        if key not in groups:
            groups[key] = {"key": key, "id": group.id if group else None, "name": name,
                "attraction_id": row.attraction_id, "attraction_name": item["attraction_name"],
                "code": group.code or group.name if group else "", "total": 0,
                "required": 0, "completed": 0, "pending": 0, "suspended": 0, "exited": 0}
        bucket = groups[key]
        bucket["total"] += 1
        if row.status in {"suspended", "exited"}:
            bucket[row.status] += 1
        else:
            bucket["required"] += 1
            bucket["completed" if row.confirmed_at else "pending"] += 1
    ordered = sorted(groups.values(), key=lambda g: (g["attraction_id"] or 0, g["id"] is None, g["code"], g["id"] or 0))
    rank = {g["key"]: index for index, g in enumerate(ordered)}
    items.sort(key=lambda item: (rank[item["group_key"]], item["employee_no"], item["id"]))
    return items, ordered


def can_view_handover(db, user, announcement, *, page=None):
    if admin(user) or user.id == announcement.publisher_id:
        return True
    return user.id in page.members[announcement.id] if page else responsibilities.manages(db, user, announcement)


def handover_overview(db, announcement, user):
    if not can_view_handover(db, user, announcement):
        return None
    rows = db.query(AnnouncementHandover).filter_by(announcement_id=announcement.id).order_by(
        AnnouncementHandover.requested_at.desc(), AnnouncementHandover.id.desc()).all()
    ids = {announcement.owner_id} | {id for h in rows for id in (h.from_id, h.to_id, h.requested_by)}
    people = {e.id: {"id": e.id, "name": e.name, "employee_no": e.employee_no}
              for e in db.query(Employee).filter(Employee.id.in_(ids))}
    key = responsibilities.scope_key(current_version(db, announcement))
    can_handover = admin(user) or all(responsibilities.manages(db, user, a) for a, _ in responsibilities.current_rows(db, key))
    return {"owner": people[announcement.owner_id], "owners": responsibilities.people(db, responsibilities.member_ids(db, announcement)), "scope_key": key, "can_handover": can_handover, "history": [
        {"id": h.id, "from": people[h.from_id], "to": people[h.to_id], "requested_by": people[h.requested_by],
         "reason": h.reason, "status": h.status, "requested_at": h.requested_at, "completed_at": h.completed_at,
         "can_accept": h.status == "pending" and h.to_id == user.id and h.from_id == announcement.owner_id}
        for h in rows]}


def handover_center(db, user):
    query = db.query(Announcement, AnnouncementVersion).join(AnnouncementVersion,
        (AnnouncementVersion.announcement_id == Announcement.id) & (AnnouncementVersion.number == Announcement.current_version))
    all_rows = query.order_by(AnnouncementVersion.created_at.desc(), Announcement.id.desc()).all()
    rows = [(a, v) for a, v in all_rows if can_view_handover(db, user, a)]
    ids = {a.id for a, _ in rows}
    people_ids = {id for a, _ in rows for id in (a.owner_id, a.publisher_id)}
    people = {e.id: {"id": e.id, "name": e.name, "employee_no": e.employee_no}
              for e in db.query(Employee).filter(Employee.id.in_(people_ids))}
    circles = live_circles(db)
    projects = {p.id: p.name for p in db.query(AnnouncementProject)}
    pending = {}
    if ids:
        for h in db.query(AnnouncementHandover).filter(AnnouncementHandover.announcement_id.in_(ids), AnnouncementHandover.status == "pending"):
            pending[h.announcement_id] = pending.get(h.announcement_id, 0) + 1
    return {"all_visible": admin(user), "groups": responsibilities.center_groups(db, user, all_rows), "items": [{"id": a.id, "title": v.title, "category": v.category,
        "version": a.current_version, "status": a.status, "scope_kind": v.scope_kind,
        "scope_label": '所有 Lead（含 TA Lead）' if v.scope_kind=='all_leads' else projects.get(v.project_id, "项目") if v.scope_kind == "project" else "、".join(circles.get(id, str(id)) for id in unpack(v.attraction_ids_json)),
        "owner": people[a.owner_id], "publisher": people[a.publisher_id], "pending": pending.get(a.id, 0),
        "can_handover": admin(user) or all(responsibilities.manages(db, user, other)
            for other, _ in responsibilities.current_rows(db, responsibilities.scope_key(v)))} for a, v in rows]}


def revision_changes(db, previous, version, training_settings):
    fields = [name for name in ('title', 'summary', 'body', 'category', 'confirmation_level',
                                 'effective_on', 'due_on', 'expires_on')
              if getattr(previous, name) != getattr(version, name)]
    if (previous.scope_kind, previous.project_id, set(unpack(previous.attraction_ids_json))) != (
            version.scope_kind, version.project_id, set(unpack(version.attraction_ids_json))):
        fields.append('scope')
    if set(unpack(previous.tiers_json)) != set(unpack(version.tiers_json)):
        fields.append('tiers')

    from app import announcement_training as training
    old_training = training.settings(db, previous.id)
    if (old_training['training_required'], old_training['trainer_scope'], old_training['trainer_circle_id'],
            set(old_training['trainer_ids'])) != (training_settings['training_required'], training_settings['trainer_scope'],
            training_settings['trainer_circle_id'], set(training_settings['trainer_ids'])):
        fields.append('training')

    old_assets = {asset['file_id']: asset for asset in unpack(previous.attachments_json)}
    asset_changes = {}
    removed_assets = dict.fromkeys(('images', 'attachments'), 0)
    for asset in unpack(version.attachments_json):
        file_id = asset['file_id']
        old_asset = old_assets.pop(file_id, None)
        if (not old_asset or old_asset['kind'] != asset['kind']
                or old_asset.get('caption', '') != asset.get('caption', '')):
            asset_changes[file_id] = 'modified' if old_asset else 'added'
            fields.append('attachments' if asset['kind'] == 'attachment' else 'images')
            if old_asset and (old_asset['kind'] == 'attachment') != (asset['kind'] == 'attachment'):
                fields.append('attachments' if old_asset['kind'] == 'attachment' else 'images')
    for asset in old_assets.values():
        field = 'attachments' if asset['kind'] == 'attachment' else 'images'
        fields.append(field)
        removed_assets[field] += 1

    changed_lines = set()
    removed_lines = 0
    if 'body' in fields:
        matcher = difflib.SequenceMatcher(a=previous.body.splitlines(), b=version.body.splitlines())
        for tag, old_start, old_end, start, end in matcher.get_opcodes():
            if tag in {'insert', 'replace'}:
                changed_lines.update(range(start, end))
            elif tag == 'delete':
                removed_lines += old_end - old_start
    return list(dict.fromkeys(fields)), changed_lines, asset_changes, removed_lines, removed_assets


def version_attachments(db, version, *, page=None):
    def filename(key):
        return (page.files[key] if page else db.get(StoredFile, key)).original_filename
    return [{**item, "filename": filename(item["file_id"]),
             "url": f"/api/files/{item['file_id']}"} for item in unpack(version.attachments_json)]


def revision_markup(db, version, previous, training_settings, attachments):
    fields, lines, assets, removed_lines, removed_assets = (
        revision_changes(db, previous, version, training_settings) if previous else ([], set(), {}, 0, {}))
    for attachment in attachments:
        if attachment["file_id"] in assets:
            attachment["change"] = assets[attachment["file_id"]]
    return {"body_lines": [{"text": line, "changed": i in lines} for i, line in enumerate(version.body.splitlines())],
            "changed_fields": fields, "removed_body_lines": removed_lines, "removed_assets": removed_assets}


def payload(db, user, announcement, version, detail=False, *, page=None):
    from app import announcement_training as training
    if page:
        receipt = page.receipts.get(version.id)
        favorite = announcement.id in page.favorites
        circles = page.circles
        project = page.projects.get(version.project_id)
        publisher = page.employees.get(announcement.publisher_id)
        training_settings = training.training_fields(page.configs.get(version.id), page.trainers[version.id])
        group = page.groups[announcement.id]
        members = page.members[announcement.id]
    else:
        receipt = db.query(AnnouncementDelivery).filter_by(version_id=version.id, employee_id=user.id).first()
        favorite = db.query(AnnouncementFavorite.id).filter_by(announcement_id=announcement.id, employee_id=user.id).first()
        circles = live_circles(db)
        project = db.get(AnnouncementProject, version.project_id) if version.project_id else None
        publisher = db.get(Employee, announcement.publisher_id)
        training_settings = training.settings(db, version.id)
        group = responsibilities.responsibility(db, announcement)
        members = responsibilities.members_for(announcement, group)
    handover = can_view_handover(db, user, announcement, page=page)
    today = date.today().isoformat()
    effective = announcement.status == "published" and version.number == announcement.current_version and version.effective_on <= today and (not version.expires_on or version.expires_on >= today)
    attachments = version_attachments(db, version, page=page)
    result = {"id": announcement.id, "version_id": version.id, "version": version.number, "current_version": announcement.current_version,
        "title": version.title, "summary": version.summary, "category": version.category,
        "scope_kind": version.scope_kind, "attraction_ids": unpack(version.attraction_ids_json), "project_id": version.project_id,
        "scope_label": '所有 Lead（含 TA Lead）' if version.scope_kind=='all_leads' else project.name if project else "、".join(circles.get(id, str(id)) for id in unpack(version.attraction_ids_json)),
        "tiers": unpack(version.tiers_json), "confirmation_level": version.confirmation_level,
        "effective_on": version.effective_on, "expires_on": version.expires_on, "due_on": receipt.due_on if receipt else version.due_on,
        "published_at": announcement.published_at, "updated_at": version.created_at, "owner_id": announcement.owner_id,
        "publisher_id": announcement.publisher_id, "publisher_name": publisher.name if publisher else "",
        "status": announcement.status, "effective": effective, "favorite": bool(favorite), "change_summary": version.change_summary,
        "receipt": delivery_payload(db, receipt, page=page) if receipt else None, "attachments": attachments,
        "can_edit": user.id in members,
        "owners": responsibilities.people(db, members, employees=page.employees if page else None) if handover else [],
        "can_manage": record_ids(db, user, announcement, version, page=page) != set(),
        "responsibility_scope_locked": group is not None,
        "withdrawn_reason": announcement.withdrawn_reason, "withdrawn_at": announcement.withdrawn_at,
        **training_settings, "can_train": effective and training.authorized(db, version.id, user.id, page=page),
        "can_view_handover": handover,
        "can_followup_export": handover}
    if result["can_edit"] and announcement.status == "published":
        scheduled = page.scheduled.get(announcement.id) if page else scheduled_version(db, announcement)
        if scheduled:
            result["scheduled"] = {"number": scheduled.number, "effective_on": scheduled.effective_on}
    if detail:
        previous = db.query(AnnouncementVersion).filter_by(announcement_id=announcement.id, number=version.number-1).first()
        result.update(body=version.body, announcement_due_on=version.due_on,
                      **revision_markup(db, version, previous, training_settings, attachments),
                      author=db.get(Employee, version.created_by).name,
                      versions=[{"number": v.number, "title": v.title, "created_at": v.created_at, "accessible": True}
                                for v in db.query(AnnouncementVersion).filter_by(announcement_id=announcement.id).order_by(AnnouncementVersion.number.desc())
                                if can_read_version(db, user, announcement, v)])
    return result


# Share SQL statement shapes only. Every request still reads the caller's
# current deliveries, notices and pending handovers from the database.
_RECIPIENT = bindparam("recipient_id")
_INBOX_COUNTS = select(
    select(func.count()).select_from(AnnouncementDelivery).where(
        AnnouncementDelivery.employee_id == _RECIPIENT, AnnouncementDelivery.status == "pending").scalar_subquery(),
    select(func.count()).select_from(AnnouncementNotification).where(
        AnnouncementNotification.employee_id == _RECIPIENT, AnnouncementNotification.read_at.is_(None)).scalar_subquery(),
)
_BATCHES = select(AnnouncementResponsibilityHandover).where(
    AnnouncementResponsibilityHandover.to_id == _RECIPIENT, AnnouncementResponsibilityHandover.status == "pending")
_OTHER_HANDOVERS = select(func.count()).select_from(AnnouncementHandover).where(
    AnnouncementHandover.to_id == _RECIPIENT, AnnouncementHandover.status == "pending",
    AnnouncementHandover.id.notin_(bindparam("linked_ids", expanding=True)))


def committed_summary(db, user):
    params = {"recipient_id": user.id}
    pending, messages = db.execute(_INBOX_COUNTS, params).one()
    batches = db.scalars(_BATCHES, params).all()
    linked = {key for b in batches for key in unpack(b.handover_ids_json)}
    handovers = len(batches) + db.scalar(_OTHER_HANDOVERS, {**params, "linked_ids": list(linked)})
    return {"pending": pending, "messages": messages, "handovers": handovers, "total": pending+messages+handovers}
