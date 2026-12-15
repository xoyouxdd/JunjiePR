"""Versioned operational announcements; receipt evidence is never overwritten."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import difflib
import json

from fastapi import Depends, HTTPException
from sqlalchemy import or_, text
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app import announcement_responsibilities as responsibilities
from app.json_digest import canonical_json, json_digest
from app.v2_auth import V2User, current_user
from app.database.connection import get_db
from app.v2_models import (Announcement, AnnouncementAsset, AnnouncementDelivery,
    AnnouncementFavorite, AnnouncementGrant, AnnouncementHandover, AnnouncementMedia,
    AnnouncementNotification, AnnouncementProject, AnnouncementProjectMember,
    AnnouncementVersion, Attraction, Employee, EmployeeLOAPeriod, GroupLeaderAssignment, GroupMembership, StoredFile, UserAccount, WorkGroup)
from app.services.identity import base_roles_at, duties_at_bulk, role_at
from app.services.organization import direct_member_ids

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
    employees = db.query(Employee).join(UserAccount, UserAccount.employee_id == Employee.id).filter(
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


def sync_current(db, initial_id=None):
    """Idempotent lazy reconciliation, also invoked by the existing scheduler."""
    if not db.connection().connection.driver_connection.in_transaction:
        lock(db)
    from app import announcement_training as training
    training.reconcile(db)
    today = date.today().isoformat()
    context, memberships = audience_context(db)
    def grace(version):
        until = (date.today()+timedelta(days=3)).isoformat()
        return min(until, version.expires_on) if version.expires_on else until
    for announcement in db.query(Announcement).filter_by(status="published"):
        version = current_version(db, announcement)
        deliveries = db.query(AnnouncementDelivery).filter_by(version_id=version.id).all()
        if version.expires_on and version.expires_on < today:
            for delivery in deliveries:
                if not delivery.confirmed_at:
                    delivery.status = "expired"
            continue
        if version.effective_on > today:
            continue
        ids = intended(context, memberships, version)
        existing = {d.employee_id: d for d in deliveries}
        for id in ids:
            data = context[id]
            if id not in existing:
                employee = data["employee"]
                late = announcement.id != initial_id
                previous = version.number > 1 and db.query(AnnouncementDelivery.id).join(
                    AnnouncementVersion, AnnouncementVersion.id == AnnouncementDelivery.version_id).filter(
                    AnnouncementVersion.announcement_id == announcement.id,
                    AnnouncementVersion.number < version.number, AnnouncementDelivery.employee_id == id).first()
                reason = "版本更新" if previous else "适用公告补收" if late else "首次接收"
                due = version.due_on
                if late and due and due < today:
                    due = grace(version)
                db.execute(insert(AnnouncementDelivery).values(version_id=version.id, employee_id=id,
                    employee_no=employee.employee_no, employee_name=employee.name, attraction_id=employee.attraction_id,
                    role_label=data["role_label"], status="suspended" if data["loa"] else "pending",
                    reason="LOA暂缓" if data["loa"] else reason, due_on=due, delivered_at=datetime.now()).on_conflict_do_nothing())
                notify(db, id, announcement.id, f"updated:{version.id}" if previous else f"delivery:{version.id}",
                       "updated" if previous else "supplement" if late else "published",
                       f"{version.title} · V{version.number}" + (" · 请确认更新" if previous else " · 补收" if late else ""))
            else:
                delivery = existing[id]
                previous_status = delivery.status
                delivery.status = "suspended" if data["loa"] else ("completed" if delivery.confirmed_at else "pending")
                if not data["loa"] and delivery.reason == "LOA暂缓":
                    delivery.reason = "返岗补收"
                    if delivery.due_on and delivery.due_on < today:
                        delivery.due_on = grace(version)
                    if not delivery.confirmed_at:
                        notify(db, id, announcement.id, f"return:{version.id}:{today}", "supplement",
                               f"返岗补收：{version.title} · V{version.number}")
                elif not data["loa"] and previous_status == "exited" and not delivery.confirmed_at:
                    delivery.reason = "重新适用补收"
                    if delivery.due_on and delivery.due_on < today:
                        delivery.due_on = grace(version)
                    notify(db, id, announcement.id, f"rejoin:{version.id}:{today}", "supplement",
                           f"适用公告补收：{version.title} · V{version.number}")
                if data["loa"] and not delivery.confirmed_at:
                    delivery.reason = "LOA暂缓"
        for id, delivery in existing.items():
            if id not in ids:
                delivery.status = "exited"
    db.flush()


def record_ids(db, user, announcement, version):
    rows = db.query(AnnouncementDelivery).filter_by(version_id=version.id)
    if admin(user) or user.id == announcement.publisher_id or responsibilities.manages(db, user, announcement):
        return None
    if user.has_role("GSM", "TA_GSM", "AM"):
        config = grant_config(db, user.id)
        if version.scope_kind == "project" and version.project_id in {p["id"] for p in config["projects"]}:
            return None
        # Suspending publication does not remove ordinary management access.
        managed = set(live_circles(db)) if user.has_role("TA_GSM", "AM") else ({user.employee.attraction_id} | set(config["circles"]))
        ids = {d.employee_id for d in rows if d.attraction_id in managed} if version.scope_kind in ("circle","all_leads") else set()
        if ids:
            return ids
    if user.has_role("SUPERVISOR", "TA_SUPERVISOR"):
        ids = direct_member_ids(db, user.id, include_overseen=True)
        return ids & {d.employee_id for d in rows}
    return set()


def can_read_version(db, user, announcement, version):
    from app import announcement_training as training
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


def delivery_payload(db, row):
    from app import announcement_training as training
    circles = live_circles(db)
    return {"id": row.id, "employee_id": row.employee_id, "employee_no": row.employee_no, "employee_name": row.employee_name,
            "role_label": row.role_label, "attraction_id": row.attraction_id, "attraction_name": circles.get(row.attraction_id, ""),
            "status": row.status, "reason": row.reason, "due_on": row.due_on, "seen_at": row.seen_at,
            "confirmed_at": row.confirmed_at, "delivered_at": row.delivered_at,
            "signature_url": f"/api/files/{row.signature_file_id}?preview=true" if row.signature_file_id else None,
            "signing_statement": row.signing_statement, **training.receipt_fields(db, row.id),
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


def can_view_handover(db, user, announcement):
    return admin(user) or user.id == announcement.publisher_id or responsibilities.manages(db, user, announcement)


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


def version_attachments(db, version):
    return [{**item, "filename": db.get(StoredFile, item["file_id"]).original_filename,
             "url": f"/api/files/{item['file_id']}"} for item in unpack(version.attachments_json)]


def revision_markup(db, version, previous, training_settings, attachments):
    fields, lines, assets, removed_lines, removed_assets = (
        revision_changes(db, previous, version, training_settings) if previous else ([], set(), {}, 0, {}))
    for attachment in attachments:
        if attachment["file_id"] in assets:
            attachment["change"] = assets[attachment["file_id"]]
    return {"body_lines": [{"text": line, "changed": i in lines} for i, line in enumerate(version.body.splitlines())],
            "changed_fields": fields, "removed_body_lines": removed_lines, "removed_assets": removed_assets}


def payload(db, user, announcement, version, detail=False):
    from app import announcement_training as training
    receipt = db.query(AnnouncementDelivery).filter_by(version_id=version.id, employee_id=user.id).first()
    favorite = db.query(AnnouncementFavorite.id).filter_by(announcement_id=announcement.id, employee_id=user.id).first()
    circles = live_circles(db)
    project = db.get(AnnouncementProject, version.project_id) if version.project_id else None
    today = date.today().isoformat()
    effective = announcement.status == "published" and version.number == announcement.current_version and version.effective_on <= today and (not version.expires_on or version.expires_on >= today)
    attachments = version_attachments(db, version)
    training_settings = training.settings(db, version.id)
    publisher = db.get(Employee, announcement.publisher_id)
    result = {"id": announcement.id, "version_id": version.id, "version": version.number, "current_version": announcement.current_version,
        "title": version.title, "summary": version.summary, "category": version.category,
        "scope_kind": version.scope_kind, "attraction_ids": unpack(version.attraction_ids_json), "project_id": version.project_id,
        "scope_label": '所有 Lead（含 TA Lead）' if version.scope_kind=='all_leads' else project.name if project else "、".join(circles.get(id, str(id)) for id in unpack(version.attraction_ids_json)),
        "tiers": unpack(version.tiers_json), "confirmation_level": version.confirmation_level,
        "effective_on": version.effective_on, "expires_on": version.expires_on, "due_on": receipt.due_on if receipt else version.due_on,
        "published_at": announcement.published_at, "updated_at": version.created_at, "owner_id": announcement.owner_id,
        "publisher_id": announcement.publisher_id, "publisher_name": publisher.name if publisher else "",
        "status": announcement.status, "effective": effective, "favorite": bool(favorite), "change_summary": version.change_summary,
        "receipt": delivery_payload(db, receipt) if receipt else None, "attachments": attachments,
        "can_edit": responsibilities.manages(db, user, announcement), "owners": responsibilities.people(db, responsibilities.member_ids(db, announcement)) if can_view_handover(db, user, announcement) else [], "can_manage": record_ids(db, user, announcement, version) != set(),
        "responsibility_scope_locked": responsibilities.responsibility(db, announcement) is not None,
        "withdrawn_reason": announcement.withdrawn_reason, "withdrawn_at": announcement.withdrawn_at,
        **training_settings, "can_train": effective and training.authorized(db, version.id, user.id),
        "can_view_handover": can_view_handover(db, user, announcement),
        "can_followup_export": can_view_handover(db, user, announcement)}
    if detail:
        previous = db.query(AnnouncementVersion).filter_by(announcement_id=announcement.id, number=version.number-1).first()
        result.update(body=version.body, announcement_due_on=version.due_on,
                      **revision_markup(db, version, previous, training_settings, attachments),
                      author=db.get(Employee, version.created_by).name,
                      versions=[{"number": v.number, "title": v.title, "created_at": v.created_at, "accessible": True}
                                for v in db.query(AnnouncementVersion).filter_by(announcement_id=announcement.id).order_by(AnnouncementVersion.number.desc())
                                if can_read_version(db, user, announcement, v)])
    return result


def committed_summary(db, user):
    pending = db.query(AnnouncementDelivery).filter_by(employee_id=user.id, status="pending").count()
    messages = db.query(AnnouncementNotification).filter_by(employee_id=user.id, read_at=None).count()
    from app.v2_models import AnnouncementResponsibilityHandover
    batches = db.query(AnnouncementResponsibilityHandover).filter_by(to_id=user.id, status="pending").all()
    linked = {id for b in batches for id in unpack(b.handover_ids_json)}
    handovers = len(batches) + db.query(AnnouncementHandover).filter_by(to_id=user.id, status="pending").filter(AnnouncementHandover.id.notin_(linked)).count()
    return {"pending": pending, "messages": messages, "handovers": handovers, "total": pending+messages+handovers}


def summary(db, user):
    sync_current(db)
    counts = committed_summary(db, user)
    db.commit()
    return counts
