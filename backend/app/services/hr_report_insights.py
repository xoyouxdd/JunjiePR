"""HR aggregates from existing personnel, attendance and engagement records."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import String, cast, func, or_, select

from app.guest_letters.models import GuestLetter, GuestLetterReward
from app.services.attendance import ensure_month_attendance
from app.services.employee_types import business_today
from app.services.employment import employment_history
from app.services.identity import base_roles_at
from app.v2_models import (
    Announcement, AnnouncementDelivery, AnnouncementTrainingConfig, AnnouncementTrainingReceipt, AnnouncementVersion,
    AuditLog, CircleTransferRequest, DeductionRecord, DeductionUpgradeRequest, Employee, EmployeeMonthOrganizationSnapshot,
    EmployeeRoleAssignment, SickLeaveRecord,
)


@dataclass(frozen=True)
class ReportWindow:
    first: date
    cutoff: date
    elapsed: bool

    @property
    def exclusive_end(self):
        return datetime.combine(self.cutoff + timedelta(days=1), datetime.min.time())


def report_window(month):
    first = date.fromisoformat(f"{month}-01")
    today = business_today()
    if first > today:
        raise HTTPException(400, "未来月份尚无实际数据，请选择当前或历史月份")
    following = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return ReportWindow(first, min(today, following - timedelta(days=1)), today >= following)


def personnel_rows(db, month, names, window=None):
    window = window or report_window(month)
    first = window.first
    opening = (first - timedelta(days=1)).isoformat()
    closing = window.cutoff.isoformat()
    ids = set(names)
    snapshots = {(row.employee_id, row.score_month): row for row in db.query(EmployeeMonthOrganizationSnapshot).filter(
        EmployeeMonthOrganizationSnapshot.score_month.in_({opening[:7], month}),
    )}
    transfers = db.query(CircleTransferRequest).filter(
        CircleTransferRequest.status == "completed", CircleTransferRequest.completed_at.is_not(None),
    ).order_by(CircleTransferRequest.completed_at, CircleTransferRequest.id).all()
    future_by_person = defaultdict(list)
    for row in transfers:
        future_by_person[row.employee_id].append(row)
    people = db.query(Employee).all()
    people_ids = [employee.id for employee in people]
    roles = {day: base_roles_at(db, people_ids, day) for day in (opening, closing)}
    rows = {cid: {"id": cid, "name": name, "opening": 0, "closing": 0, "hired": 0,
                  "departed": 0, "in": 0, "out": 0, "role_changes": 0,
                  "opening_unverified": 0, "closing_unverified": 0,
                  "opening_roles": Counter(), "closing_roles": Counter()} for cid, name in names.items()}

    histories = {employee.id: employment_history(employee) for employee in people}

    def circle_on(employee, day, cycle=None, *, use_snapshot=True):
        snapshot_allowed = use_snapshot and (day == opening or window.elapsed)
        snap = snapshots.get((employee.id, day[:7])) if snapshot_allowed else None
        if snap is not None:
            return snap.attraction_id
        cycle = cycle or {}
        cycle_end = cycle.get("terminated_on") or "9999-12-31"
        history = future_by_person[employee.id]
        future = next((row for row in history
                       if day < row.completed_at.date().isoformat() < cycle_end), None)
        if future:
            return future.source_attraction_id
        start = cycle.get("hired_on") or ""
        prior = next((row for row in reversed(history) if start <= row.completed_at.date().isoformat() <= day), None)
        return prior.target_attraction_id if prior else cycle.get("attraction_id", employee.attraction_id)

    for employee in people:
        current = {"hired_on": employee.hired_on, "terminated_on": employee.terminated_on, "attraction_id": employee.attraction_id}
        cycles = {(cycle.get("hired_on"), cycle.get("terminated_on")): cycle for cycle in [*histories[employee.id], current]}
        for day, key in ((opening, "opening"), (closing, "closing")):
            applicable = [cycle for (start, end), cycle in cycles.items()
                          if (not start or start <= day) and (not end or day < end)
                          and (end or cycle is current and employee.is_active)]
            if not applicable:
                continue
            cycle = max(applicable, key=lambda item: item.get("hired_on") or "")
            cid = circle_on(employee, day, cycle)
            if cid not in ids:
                continue
            snap = snapshots.get((employee.id, day[:7])) if day == opening or window.elapsed else None
            if not cycle.get("hired_on") and not snap:
                if cycle is not current or (employee.created_at and employee.created_at.date().isoformat() <= day):
                    rows[cid][f"{key}_unverified"] += 1
                continue
            role = roles[day].get(employee.id)
            code = (snap.base_role_code if snap else None) or (role.code if role else "OTHER")
            group = "主管" if code in {"SUPERVISOR", "TA_SUPERVISOR"} else code if code in {"CM", "TR"} else "其他"
            rows[cid][key] += 1
            rows[cid][f"{key}_roles"][group] += 1
        for field, key in (("hired_on", "hired"), ("terminated_on", "departed")):
            entries = {cycle[field]: cycle for cycle in cycles.values() if first.isoformat() <= (cycle.get(field) or "") <= closing}
            for day, cycle in entries.items():
                lookup_day = (date.fromisoformat(day) - timedelta(days=1)).isoformat() if key == "departed" else day
                cid = circle_on(employee, lookup_day, cycle, use_snapshot=False)
                if cid in ids:
                    rows[cid][key] += 1
    for row in transfers:
        if first <= row.completed_at.date() <= window.cutoff:
            if row.source_attraction_id in ids:
                rows[row.source_attraction_id]["out"] += 1
            if row.target_attraction_id in ids:
                rows[row.target_attraction_id]["in"] += 1
    employees = {employee.id: employee for employee in people}
    assignments = db.query(EmployeeRoleAssignment).filter(
        EmployeeRoleAssignment.status == "active", EmployeeRoleAssignment.starts_on >= first.isoformat(),
        EmployeeRoleAssignment.starts_on <= closing,
    ).all()
    role_days = defaultdict(set)
    for item in assignments:
        role_days[item.starts_on].add(item.employee_id)
    for day, changed in role_days.items():
        before_day = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        before = base_roles_at(db, changed, before_day)
        after = base_roles_at(db, changed, day)
        for eid in changed:
            employee = employees[eid]
            if before[eid] and after[eid] and before[eid].id != after[eid].id and day != employee.hired_on:
                cid = circle_on(employee, day, use_snapshot=False)
                if cid in ids:
                    rows[cid]["role_changes"] += 1
    return list(rows.values())


def attendance_rows(db, month, names, scores, excluded, window=None):
    window = window or report_window(month)
    score_circles = {row["employee_id"]: row["attraction_id"] for row in scores}
    attendance = ensure_month_attendance(db, month, list(score_circles), persist=False) if score_circles else {}
    eligible = Counter(score_circles[eid] for eid, row in attendance.items() if row.eligible)
    perfect = Counter(score_circles[eid] for eid, row in attendance.items() if row.eligible and not row.actual_sick_days)
    leaves, sick = defaultdict(set), defaultdict(set)
    records = db.query(SickLeaveRecord, EmployeeMonthOrganizationSnapshot.attraction_id, Employee.attraction_id).join(
        Employee, Employee.id == SickLeaveRecord.employee_id,
    ).outerjoin(EmployeeMonthOrganizationSnapshot,
                (EmployeeMonthOrganizationSnapshot.employee_id == SickLeaveRecord.employee_id)
                & (EmployeeMonthOrganizationSnapshot.score_month == month)).filter(
        SickLeaveRecord.attendance_month == month, SickLeaveRecord.status == "active",
        SickLeaveRecord.leave_start_date <= window.cutoff.isoformat(),
        or_(SickLeaveRecord.attraction_id_snapshot.in_(names), SickLeaveRecord.attraction_id_snapshot.is_(None)),
    )
    for record, snapshot_circle, current_circle in records:
        cid = (record.attraction_id_snapshot or score_circles.get(record.employee_id)
               or excluded.get(record.employee_id, {}).get("attraction_id") or snapshot_circle or current_circle)
        if cid in names:
            leaves[cid].add(record.employee_id)
            if record.leave_type == "病假":
                sick[cid].add(record.employee_id)
    return [{"id": cid, "name": name, "eligible": eligible[cid], "perfect": perfect[cid] if window.elapsed else None,
             "absence": len(leaves[cid]), "sick": len(sick[cid])} for cid, name in names.items()]


def declaration_backlog(db, names, window):
    """Open material and upgrade work by the reporting cutoff, including earlier months."""
    cutoff = window.exclusive_end
    late_pdf = select(AuditLog.entity_id).where(
        AuditLog.entity_type == "deduction", AuditLog.action == "材料PDF已就绪", AuditLog.created_at >= cutoff,
    )
    candidates = db.query(DeductionRecord, DeductionUpgradeRequest).outerjoin(
        DeductionUpgradeRequest, DeductionUpgradeRequest.second_deduction_id == DeductionRecord.id,
    ).filter(DeductionRecord.attraction_id_snapshot.in_(names), DeductionRecord.submitted_at < cutoff,
             DeductionRecord.deduction_month <= window.cutoff.isoformat()[:7],
             DeductionRecord.incident_date <= window.cutoff.isoformat(),
             or_(DeductionRecord.status.in_({"pending_material", "material_processing", "material_failed", "pending_upgrade"}),
                 DeductionRecord.voided_at >= cutoff, DeductionRecord.material_uploaded_at >= cutoff,
                 cast(DeductionRecord.id, String).in_(late_pdf),
                 DeductionUpgradeRequest.resolved_at >= cutoff)).all()
    ids = {str(row.id) for row, _ in candidates}
    completed_pdf = dict(db.query(AuditLog.entity_id, func.min(AuditLog.created_at)).filter(
        AuditLog.entity_type == "deduction", AuditLog.entity_id.in_(ids), AuditLog.action == "材料PDF已就绪",
    ).group_by(AuditLog.entity_id).all()) if ids else {}
    rows = {cid: {"id": cid, "name": name, "materials_new": 0, "materials_carried": 0,
                  "reviews_new": 0, "reviews_carried": 0, "unverified": 0} for cid, name in names.items()}
    for row, work in candidates:
        bucket = rows[row.attraction_id_snapshot]
        if row.voided_at and row.voided_at < cutoff:
            continue
        status = (row.voided_from_status or "unknown") if row.status == "void" else row.status
        if work and work.resolved_at and work.resolved_at < cutoff:
            continue
        material_ready = completed_pdf.get(str(row.id), row.material_uploaded_at)
        if material_ready and material_ready >= cutoff:
            status = "pending_material"
        elif work and work.created_at < cutoff and status not in {"pending_material", "material_processing", "material_failed"}:
            status = "pending_upgrade"
        if status == "unknown":
            bucket["unverified"] += 1
        if status == "pending_upgrade":
            prefix, opened = "reviews", work.created_at if work else row.submitted_at
        elif status in {"pending_material", "material_processing", "material_failed"}:
            prefix, opened = "materials", row.submitted_at
        else:
            continue
        age = "new" if opened.date() >= window.first else "carried"
        bucket[f"{prefix}_{age}"] += 1
    return list(rows.values())


def engagement_rows(db, month, names, window=None):
    window = window or report_window(month)
    first, deadline = window.first, window.exclusive_end
    training, incomplete, assigned_tasks, done_tasks = defaultdict(set), defaultdict(set), Counter(), Counter()
    carried, unverified = Counter(), Counter()
    next_version = AnnouncementVersion.__table__.alias("following_training_version")
    deliveries = db.query(AnnouncementDelivery, AnnouncementTrainingReceipt, Announcement.withdrawn_at,
                          next_version.c.created_at, AnnouncementVersion.expires_on).join(
        AnnouncementTrainingConfig, AnnouncementTrainingConfig.version_id == AnnouncementDelivery.version_id,
    ).join(AnnouncementVersion, AnnouncementVersion.id == AnnouncementDelivery.version_id).join(
        Announcement, Announcement.id == AnnouncementVersion.announcement_id,
    ).outerjoin(next_version, (next_version.c.announcement_id == AnnouncementVersion.announcement_id)
                & (next_version.c.number == AnnouncementVersion.number + 1)).outerjoin(
        AnnouncementTrainingReceipt, AnnouncementTrainingReceipt.delivery_id == AnnouncementDelivery.id,
    ).filter(
        AnnouncementDelivery.attraction_id.in_(names), AnnouncementDelivery.delivered_at < deadline,
        or_(AnnouncementDelivery.due_on <= window.cutoff.isoformat(), AnnouncementDelivery.due_on.is_(None)),
    )
    for delivery, receipt, withdrawn_at, replaced_at, expires_on in deliveries:
        cid, eid = delivery.attraction_id, delivery.employee_id
        done = bool(receipt and delivery.confirmed_at and delivery.confirmed_at < deadline and receipt.verified_at < deadline)
        if not done and expires_on and expires_on < window.cutoff.isoformat():
            continue
        if not done and delivery.status in {"exited", "suspended"}:
            unverified[cid] += 1
            continue
        if not done and delivery.status in {"withdrawn", "superseded"}:
            transitions = [value for value in (withdrawn_at, replaced_at) if value]
            if not transitions:
                unverified[cid] += 1
                continue
            if min(transitions) < deadline:
                continue
        cohort_date = delivery.due_on or delivery.delivered_at.date().isoformat()
        if cohort_date < first.isoformat():
            if not done:
                carried[cid] += 1
            continue
        training[cid].add(eid)
        assigned_tasks[cid] += 1
        if done:
            done_tasks[cid] += 1
        else:
            incomplete[cid].add(eid)
    guest = db.query(GuestLetter.id, GuestLetter.occurred_attraction_id, GuestLetterReward.employee_id).outerjoin(
        GuestLetterReward, (GuestLetterReward.letter_id == GuestLetter.id) & (GuestLetterReward.status != "cancelled"),
    ).filter(GuestLetter.recognition_date.between(first.isoformat(), window.cutoff.isoformat()),
             GuestLetter.occurred_attraction_id.in_(names), GuestLetter.published_at < deadline)
    letters, praised = defaultdict(set), defaultdict(set)
    for letter_id, cid, eid in guest:
        letters[cid].add(letter_id)
        if eid is not None:
            praised[cid].add(eid)
    return [{"id": cid, "name": name, "training_people": len(training[cid]),
             "trained_people": len(training[cid] - incomplete[cid]), "assigned_tasks": assigned_tasks[cid],
             "done_tasks": done_tasks[cid], "training_carried": carried[cid], "training_unverified": unverified[cid],
             "guest_letters": len(letters[cid]), "praised_people": len(praised[cid])}
            for cid, name in names.items()]
