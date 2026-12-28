"""Governance, month-close and action-center endpoints."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from time import perf_counter
from typing import Literal
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from sqlalchemy import insert, or_, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, SessionTransactionOrigin
from app.activity_priority import signal_clock_release, queued_clock_retry, handoff_reserved_writer, clock_write_pending, rotation_action_pending, yield_before_background_write
from app.v2_auth import V2User, current_user, revalidate_user
from app.database.connection import get_db
from app.v2_models import Attraction, CircleTransferRequest, DeductionFollowUp, DeductionRecord, Employee, EmployeeMonthOrganizationSnapshot, GovernanceCase, GroupMembership, MonthClosure, RecognitionRecord
from app.backup_management import backup_todo_dismissed, claim_manual_backup, health_fingerprint, manual_backup_status, run_manual_backup
from app.score_queries import month_score_employee_ids
from app.month_closure import month_close_period_policy, month_close_work_queries, reserve_month_write
from app.services.monthly_ranks import capture_month_ranks, prepare_rank_attendance
from app.services.month_close_review import month_review
from app.services.review_followup import PendingReview, REVIEW_REMINDER_AGE, pending_reviews_for_management, shared_review_label
from app.services.warning_escalation import can_escalate_warning, warning_escalation_reminders
from app.deduction_policy import lead_statement_filter
from app.role_constants import FRONTLINE_CODES, GSM_CODES, LEADER_CODES
from app.services.organization import (
    current_group_for_employee,
    active_group_leaders_bulk,
    managed_attraction_ids,
)
from app.services.identity import acting_duty_summaries, base_role_at, base_roles_at, roles_at, scoring_category
from app.organization_queries import group_display_metadata_bulk
from app.services.attendance import month_end
from app.services.audit import write_audit
from app.access_policy import MATERIAL_COLLABORATOR_CODES, scoped_hr_attraction_ids, visible_system_alerts
from app.month_closure import (
    MONTH_CLOSE_EFFECTIVE_DATE,
    MONTH_CLOSE_ROLE_CODES,
    month_close_checklist,
    month_closure_payload,
    month_closure_scope,
)
from app.operations_health import backup_health_payload
from app.http_utils import client_ip
from app.data_cache import invalidate_data_caches
from app.date_utils import parse_score_month
from app.guest_letters.access import can_view as can_view_guest_letters
from app.warehouse.assessment import action_counts as warehouse_action_counts
from app.warehouse.photo_tasks import photo_reminder_counts

router = APIRouter()


def month_close_attraction_id(payload: dict) -> int | None:
    value = payload.get('attraction_id')
    if value is None or value == '':
        return None
    if type(value) is int and 0 < value <= 2**63 - 1:
        return value
    if isinstance(value, str):
        value = value.strip()
        if len(value) <= 19 and value.isascii() and value.isdecimal() and 0 < int(value) <= 2**63 - 1:
            return int(value)
    raise HTTPException(400, '请选择有效景点圈')


def ensure_month_close_scope(db: Session, user: V2User, attraction_id: int | None) -> Attraction | None:
    if user.role.code not in MONTH_CLOSE_ROLE_CODES:
        raise HTTPException(403, "仅景点圈HR或最高管理员可以关闭月结")
    if user.role.code == "ADMIN" and user.admin_circles is not None and attraction_id not in user.admin_circles:
        raise HTTPException(403, "请选择已授权景点圈")
    if attraction_id is None:
        if user.role.code not in {"SYSTEM_ADMIN","ADMIN"}:
            raise HTTPException(400, "请选择要关闭的景点圈")
        return None
    attraction = db.get(Attraction, attraction_id)
    if not attraction or not attraction.active or not attraction.employee_circle:
        raise HTTPException(400, "请选择有效景点圈")
    if user.role.code not in {"SYSTEM_ADMIN","ADMIN"} and attraction.id not in managed_attraction_ids(db, user.id):
        raise HTTPException(403, "只能关闭自己管理范围内的景点圈")
    return attraction


def capture_month_organization_snapshots(db: Session, month: str, attraction_id: int | None) -> int:
    """Freeze organization context once; later transfers cannot rewrite closed reports."""
    employee_ids = month_score_employee_ids(db, month)
    if not employee_ids:
        return 0
    snapshot = EmployeeMonthOrganizationSnapshot
    # Only new snapshots in this scope. Keep the close transaction's existing
    # writer through attendance, frozen organization, ranks and audit.
    existing = db.query(snapshot.employee_id).filter(snapshot.score_month == month)
    query = db.query(Employee.id, Employee.attraction_id).filter(Employee.id.in_(employee_ids), Employee.id.notin_(existing))
    if attraction_id is not None:
        query = query.filter(Employee.attraction_id == attraction_id)
    employees = query.all()
    if not employees:
        return 0
    ids = [employee.id for employee in employees]
    roles = base_roles_at(db, ids, month_end(month))
    duties = acting_duty_summaries(db, ids, month)
    circles = {circle.id: circle.name for circle in db.query(Attraction).filter(
        Attraction.id.in_({e.attraction_id for e in employees if e.attraction_id}))}

    # Group and reviewer are current at close, unlike the month-end base role.
    today = date.today().isoformat()
    membership = GroupMembership
    groups = {}
    for employee_id, group_id in (db.query(membership.employee_id, membership.group_id)
            .filter(membership.employee_id.in_(ids), membership.status == "active",
                    membership.starts_on <= today, or_(membership.ends_on.is_(None), membership.ends_on >= today))
            .order_by(membership.employee_id, membership.starts_on.desc(), membership.id.desc())):
        groups.setdefault(employee_id, group_id)
    group_ids = set(groups.values())
    leaders = active_group_leaders_bulk(db, group_ids, today)
    labels = group_display_metadata_bulk(db, group_ids, today)
    rows = []
    for employee in employees:
        key = employee.id
        group_id = groups.get(key)
        meta = labels.get(group_id, {})
        leader = leaders.get(group_id)
        reviewer = leader.leader_employee_id if leader else None
        if reviewer == key:
            reviewer = meta.get("formal_leader_id")
        base_role = roles.get(key)
        duty_code, duty_days = duties.get(key, (None, 0))
        rows.append(dict(
            employee_id=key, score_month=month,
            attraction_id=employee.attraction_id,
            attraction_name=circles.get(employee.attraction_id, "未设置景点圈"),
            group_id=group_id, group_name=meta.get("name", "未分组"),
            leader_employee_id=reviewer if reviewer != key else None,
            leader_name=meta.get("label") or "未设置负责人",
            base_role_code=base_role.code if base_role else None,
            scoring_category=scoring_category(base_role),
            acting_duty_code=duty_code, acting_days=duty_days,
        ))
    db.execute(insert(snapshot.__table__), rows)
    return len(rows)


def pending_follow_ups_for_user(db: Session, user: V2User):
    query = db.query(DeductionFollowUp).filter_by(status="pending")
    if user.role.code in GSM_CODES:
        return query
    if user.role.code in LEADER_CODES:
        return query.filter_by(supervisor_id=user.id)
    raise HTTPException(403, "无权查看重复违规跟进明细")


def action_center_item(item_type: str, title: str, count: int, tab: str, severity: str, description: str) -> dict:
    return {
        "type": item_type,
        "title": title,
        "count": int(count),
        "tab": tab,
        "severity": severity,
        "description": description,
    }


def action_center_wait_hours(submitted_at: datetime, now: datetime) -> float:
    return round(max(0, (now - submitted_at).total_seconds()) / 3600, 1)


def action_center_recognition_details(
    db: Session, entries: list[PendingReview], now: datetime,
) -> list[dict]:
    reviewer_roles = roles_at(db, {entry.reviewer.id for entry in entries if entry.reviewer}, now.date())
    details = []
    for entry in entries:
        row, reviewer = entry.row, entry.reviewer
        reviewer_role = reviewer_roles.get(reviewer.id) if reviewer else None
        details.append({
            "group_name": entry.group_name,
            "id": row.id,
            "employee_name": row.employee_name,
            "employee_no": row.employee_no,
            "attraction_name": row.home_attraction_name or "未设置景点圈",
            "recognition_type": row.recognition_type_name,
            "recognition_date": row.recognition_date,
            "submitted_at": row.submitted_at.strftime("%Y-%m-%d %H:%M:%S"),
            "waiting_hours": action_center_wait_hours(row.submitted_at, now),
            "reviewer_name": reviewer.name if reviewer else entry.shared_queue or "未设置",
            "reviewer_no": reviewer.employee_no if reviewer else "",
            "reviewer_role_name": reviewer_role.name if reviewer_role else "",
            "reviewer_group": f"employee:{reviewer.id}" if reviewer else entry.shared_queue or "unassigned",
            "unassigned": entry.unassigned,
        })
    return details


@router.get("/action-center")
def action_center(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    """A read-only queue built from existing workflow records and role scopes."""
    items: list[dict] = []
    if can_escalate_warning(user):
        warning_reminders = warning_escalation_reminders(db)
        if warning_reminders:
            items.append(action_center_item(
                "warning_escalation", "二级警告待核对", len(warning_reminders), "declarationStatistics", "warning",
                "新一级警告匹配到可用的历史警告，请打开原工单核对。",
            ))
    from app.services import attendance_medals as medal_service
    from app.attendance_medals_models import MedalLeaveMonth, MedalNotice
    if medal_service.can_manage(user):
        medal_circles = db.query(Attraction).filter_by(employee_circle=True, active=True).all()
        if not medal_service.is_admin(user):
            medal_circles = [c for c in medal_circles if c.id == user.employee.attraction_id]
        pending_medals = 0
        for medal_month in db.query(MedalLeaveMonth).filter(MedalLeaveMonth.confirmed_revision == MedalLeaveMonth.revision).all():
            for circle in medal_circles:
                status = medal_service.preview(db, user, medal_month.month, circle.id)
                if status['status'] in {'待确认发放', '待调整'}:
                    pending_medals += 1
        if pending_medals:
            items.append(action_center_item('attendance_medals', '全勤勋章待确认', pending_medals, 'sickLeaveImport', 'info', '请在缺勤登记核对各月名单，确认发放或调整。'))
    if medal_service.employee_content_visible():
        unread_medals = medal_service.visible_notices(db, user.id).filter_by(read_at=None).count()
        if unread_medals:
            items.append(action_center_item('attendance_medal_notice', '全勤勋章消息', unread_medals, 'home', 'info', '请在本人首页查看勋章消息。'))
    from app.routers.rotation_board import can_enter as rotation_allowed
    from app.rotation.participation import pending_formal_steps
    if rotation_allowed(user, db):
        actionable_count = pending_formal_steps(db, user.employee.employee_no, user.employee.attraction_id)
        if actionable_count:items.append(action_center_item('rotation_step','本人轮岗待确认',actionable_count,'rotationTest','warning','确认班前已到、待上岗或待休息（吃饭），同步对应景点圈轮岗看板。'))

    from app.announcements import committed_summary as announcement_summary
    from app.learning import approval_rows
    learning_pending = len(approval_rows(db, user))
    if learning_pending:
        items.append(action_center_item('learning_access', '跨圈学习查看申请', learning_pending, 'learningShares', 'warning', '人工确认本组人员多资质情况，批准后开放对应景点圈7天查看权限。'))
    announcement_counts = announcement_summary(db, user)
    if announcement_counts["pending"]:
        items.append(action_center_item("announcement_receipt", "公告待查收", announcement_counts["pending"], "announcements", "warning", "查看适用公告并完成确认。"))
    if announcement_counts["messages"]:
        items.append(action_center_item("announcement_message", "公告消息", announcement_counts["messages"], "announcements", "info", "公告更新、撤下及交接提醒。"))
    if announcement_counts["handovers"]:
        items.append(action_center_item("announcement_handover", "公告待交接", announcement_counts["handovers"], "announcements", "warning", "确认继任者交接申请。"))
    role_code = user.role.code
    now = datetime.now()
    overdue_queries = []
    current_month = date.today().strftime("%Y-%m")
    month_to_close = (date.today().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")

    if "REVIEW_SUPERVISOR" in user.permissions:
        from app.routers.recognitions import supervisor_review_query

        supervisor_queue = supervisor_review_query(db, user).filter(RecognitionRecord.status == "pending")
        pending_supervisor = supervisor_queue.count()
        if pending_supervisor:
            items.append(action_center_item("supervisor_review", "主管待复核签卡", pending_supervisor, "supervisorReview", "warning", "主管本人提交的签卡由任一正式GSM复核（不限景点圈）；代理TA GSM期间的签卡也可由AM复核，不含本人，OM不能复核。"))
            overdue_queries.append(supervisor_queue)

    if "REVIEW_DIRECT" in user.permissions:
        from app.routers.recognitions import direct_review_query

        direct_queue = direct_review_query(db, user.id, pending=True)
        pending_reviews = direct_queue.count()
        if pending_reviews:
            items.append(action_center_item("recognition_review", "待复核签卡", pending_reviews, "review", "warning", "直属组员提交的签卡等待复核。"))
            overdue_queries.append(direct_queue)
    if role_code in LEADER_CODES | GSM_CODES:
        count = pending_follow_ups_for_user(db, user).count()
        if count:
            manager = role_code in GSM_CODES
            title = "全部景点圈重复违规待跟进" if manager else "重复违规待跟进"
            description = "查看各景点圈的未结跟进单及负责人。" if manager else "请完成声明、备忘录或警告的管理闭环。"
            items.append(action_center_item("deduction_follow_up", title, count, "entries", "warning", description))
    if role_code in MATERIAL_COLLABORATOR_CODES:
        pending_materials = db.query(DeductionRecord).filter(
            DeductionRecord.status.in_({"pending_material", "material_failed"}),
        )
        if role_code in LEADER_CODES:
            pending_materials = pending_materials.filter(lead_statement_filter())
        pending_materials = pending_materials.count()
        if pending_materials:
            items.append(action_center_item("deduction_material", "待补充声明材料", pending_materials, "entries", "warning", "TA主管、主管、TA GSM和GSM均可协作补充；材料处理成功后该扣分才会正式生效。"))

    if role_code in {"HR_CIRCLE", "HR_ADMIN", "SYSTEM_ADMIN"}:
        open_alerts = [row for row in visible_system_alerts(db, user) if row.status == "open"]
        if open_alerts:
            items.append(action_center_item("system_alert", "系统告警待处理", len(open_alerts), "hrGroups", "critical", "员工、小组或规则存在需要核对的告警，请在小组管理查看。"))
        allowed_attractions = scoped_hr_attraction_ids(db, user)
        employee_query = db.query(Employee).filter(Employee.is_active.is_(True), Employee.attraction_id.is_not(None))
        if allowed_attractions is not None:
            employee_query = employee_query.filter(Employee.attraction_id.in_(allowed_attractions))
        ungrouped = 0
        for employee in employee_query.all():
            role = base_role_at(db, employee.id)
            if role and role.code in FRONTLINE_CODES and not current_group_for_employee(db, employee.id):
                ungrouped += 1
        if ungrouped:
            items.append(action_center_item("ungrouped_employee", "在职CM/TR待分组", ungrouped, "hrEmployees", "warning", "人员尚未归入小组，影响直属复核和管理范围。"))
        transfers = db.query(CircleTransferRequest).filter(CircleTransferRequest.status == "pending")
        if allowed_attractions is not None:
            transfers = transfers.filter(CircleTransferRequest.target_attraction_id.in_(allowed_attractions))
        pending_transfers = transfers.count()
        if pending_transfers:
            items.append(action_center_item("circle_transfer", "待确认跨圈调动", pending_transfers, "circleTransfers", "warning", "确认后将按既有规则迁移归属、组关系和当月数据。"))
        if role_code == "HR_CIRCLE":
            attraction_ids = allowed_attractions or set()
            open_circles = sum(1 for attraction_id in attraction_ids if not month_closure_scope(db, month_to_close, attraction_id))
            if open_circles:
                items.append(action_center_item("month_close", "上月待月结景点圈", open_circles, "monthClose", "info", f"{month_to_close} 数据待核对；完成月结检查清单后即可关闭月结。"))
        if role_code == "SYSTEM_ADMIN":
            health = backup_health_payload()
            if not health["ok"] and not backup_todo_dismissed(db, health):
                items.append(action_center_item("backup_health", "备份健康异常", max(1, len(health["issues"])), "operations", "critical", "备份巡检报告存在异常，请立即进入系统运营核对。"))
            closed_count = db.query(MonthClosure).filter(
                MonthClosure.closure_month == current_month,
                MonthClosure.status == "closed",
            ).count()
            if closed_count:
                items.append(action_center_item("month_close", "本月已关闭月结", closed_count, "operations", "info", "最高管理员可在系统运营页汇总查看，并通过原月结流程进行复查。"))
            escalated = sum(entry.needs_followup(now) for entry in pending_reviews_for_management(db, now))
            if escalated:
                items.append(action_center_item("overdue_review", "签卡复核待跟进", escalated, "operations", "warning", "超出7天或暂无应复核人的签卡，请按现有复核边界跟进。"))

    reminder_queries = [
        query.filter(RecognitionRecord.submitted_at < now - REVIEW_REMINDER_AGE).with_entities(RecognitionRecord.id)
        for query in overdue_queries
    ]
    if len(reminder_queries) > 1:
        overdue_count = reminder_queries[0].union(*reminder_queries[1:]).count()
    else:
        overdue_count = reminder_queries[0].count() if reminder_queries else 0
    from app.warehouse.scope import warehouse_name, using
    from app.warehouse.access import can_dispatch, is_manager
    from app.warehouse.models import WarehouseOwner
    from app.warehouse.transfers import transfer_tasks

    if can_dispatch(user):
        codes = db.query(WarehouseOwner.warehouse_code).filter_by(employee_id=user.id).all()
        managed_codes = {code for code, in codes}
        for (code,) in codes:
            with using(db, code):
                if not is_manager(db, user):
                    continue
                issues, low, empty = warehouse_action_counts(db, user)
                pending_transfers = transfer_tasks(db, managed_codes)
                transfers = len(pending_transfers)
                overdue = sum(t["overdue"] for t in pending_transfers)
                count = issues + low + empty + transfers
                if count:
                    summary = "、".join(f"{value} 项{label}" for label, value in (
                        ("缺货", empty), ("低库存", low), ("待核对", issues), ("调拨", transfers),
                    ) if value)
                    title = "物资缺货 · 立即核对" if empty else "物资管理待处理"
                    if overdue:
                        title = "调拨超时 · 请立即处理" if not empty else "缺货及调拨超时 · 立即核对"
                        summary += f"（其中 {overdue} 项调拨已超 24 小时）"
                    task = action_center_item("warehouse_followup", f"{warehouse_name(db, code)} · {title}",
                                              count, "warehouse", "critical", summary)
                    items.append({**task, "strong_reminder": True, "warehouse": code})
                photo_count, handover_due = photo_reminder_counts(db, user)
                if photo_count:
                    label = "交班待补货位照" if handover_due else "货位待补照"
                    task = action_center_item(
                        "warehouse_photo_followup", f"{warehouse_name(db, code)} · {label}",
                        photo_count, "warehouse", "warning" if handover_due else "info",
                        f"交班时仍有 {handover_due} 个货位待补拍。" if handover_due else "可直接补拍，符合条件的出库照也能自动结办。",
                    )
                    items.append({**task, "warehouse": code})
    if can_view_guest_letters(user):
        from app.guest_letters.service import pending_reward_count

        reward_count = pending_reward_count(db, user.id)
        if reward_count:
            items.append(action_center_item(
                "guest_letter_reward", "游客来信奖励", reward_count, "guestLetters", "info",
                "抽奖，或查看已抽中奖品的领取信息。",
            ))
    order = {"critical": 0, "warning": 1, "info": 2}
    items.sort(key=lambda row: (not row.get("strong_reminder"), order.get(row["severity"], 9), row["title"]))
    return {"items": items, "total": sum(row["count"] for row in items), "role": role_code, "month": current_month,
            "overdue_review_reminder": overdue_count,
            "announcement_counts": announcement_counts}


@router.post("/admin/backup-health/dismiss")
def dismiss_backup_todo(request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    if user.role.code != "SYSTEM_ADMIN":
        raise HTTPException(403, "只有最高管理员可以清除备份待办")
    health = backup_health_payload()
    if health["ok"]:
        raise HTTPException(409, "当前没有备份异常待办")
    write_audit(db, user.employee, "清除备份待办", "backup_health", after={"fingerprint": health_fingerprint(health)}, ip_address=client_ip(request))
    db.commit()
    return {"ok": True, "message": "本次备份异常待办已移除；新巡检异常或24小时后会重新提醒"}


@router.get("/admin/backup-health/manual-status")
def get_manual_backup_status(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    if user.role.code != "SYSTEM_ADMIN":
        raise HTTPException(403, "只有最高管理员可以查看手动备份状态")
    return manual_backup_status(db)


@router.post("/admin/backup-health/retry", status_code=202)
def retry_backup(background_tasks: BackgroundTasks, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    if user.role.code != "SYSTEM_ADMIN":
        raise HTTPException(403, "只有最高管理员可以重新备份")
    if backup_health_payload()["ok"]:
        raise HTTPException(409, "当前备份巡检没有异常")
    token = claim_manual_backup(db, user.employee, client_ip(request))
    if not token:
        raise HTTPException(409, "手动备份正在执行或刚刚完成，请稍后重试")
    background_tasks.add_task(run_manual_backup, user.id, client_ip(request), token)
    return {"ok": True, "message": "手动备份已开始；此操作不会创建或修复每日计划任务"}


def recognition_detail_page(query, page_size: int, cursor: str | None, direction: str):
    timestamp, record_id = RecognitionRecord.submitted_at, RecognitionRecord.id
    order_key = tuple_(timestamp, record_id)
    if cursor is None:
        rows = query.order_by(timestamp, record_id).limit(page_size).all()
    else:
        try:
            submitted_at, raw_id = cursor.split("|")
            anchor = datetime.fromisoformat(submitted_at), int(raw_id)
            if anchor[0].tzinfo is not None or not 0 < anchor[1] < 2**63:
                raise ValueError
        except ValueError:
            raise HTTPException(400, "翻页位置无效，请重新打开明细") from None
        if direction == "previous":
            rows = query.filter(order_key < anchor).order_by(timestamp.desc(), record_id.desc()).limit(page_size).all()
            rows.reverse()
        else:
            rows = query.filter(order_key > anchor).order_by(timestamp, record_id).limit(page_size).all()

    previous_cursor = next_cursor = None
    if rows:
        first, last = rows[0], rows[-1]
        if query.filter(order_key < (first.submitted_at, first.id)).first() is not None:
            previous_cursor = f"{first.submitted_at.isoformat()}|{first.id}"
        if query.filter(order_key > (last.submitted_at, last.id)).first() is not None:
            next_cursor = f"{last.submitted_at.isoformat()}|{last.id}"
    return rows, previous_cursor, next_cursor


@router.get("/action-center/{item_type}/details")
def action_center_details(
    item_type: str, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100),
    cursor: str | None = Query(None, max_length=64), direction: Literal["next", "previous"] = "next",
    escalated_only: bool = False,
    db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    """Expose only the concrete records behind a visible action-center item."""
    now = datetime.now()
    role_code = user.role.code
    if item_type == "warning_escalation":
        if not can_escalate_warning(user):
            raise HTTPException(403, "仅最高管理员可以查看二级警告待办")
        return {"type": item_type, "title": "二级警告待核对", "items": warning_escalation_reminders(db)}
    if item_type == "deduction_follow_up":
        query = pending_follow_ups_for_user(db, user)
        total = query.count()
        rows = query.order_by(DeductionFollowUp.created_at, DeductionFollowUp.id).offset((page - 1) * page_size).limit(page_size).all()
        return {"type": item_type, "title": "重复违规待跟进明细", "total": total, "page": page, "page_size": page_size,
                "items": [{"id": row.id, "employee_name": row.employee_name, "employee_no": row.employee_no,
                           "occurred_on": row.occurred_on, "summary": row.deduction_type_name,
                           "responsible": row.supervisor_name, "can_handle": row.supervisor_id == user.id} for row in rows]}
    if item_type == "backup_health":
        if role_code != "SYSTEM_ADMIN":
            raise HTTPException(403, "只有最高管理员可以查看备份健康明细")
        health = backup_health_payload()
        return {
            "type": item_type,
            "title": "备份健康异常明细",
            "items": [
                {"code": issue.get("code", "unknown"), "message": issue.get("message", "")}
                for issue in health.get("issues", [])
            ],
            "checked_at_utc": health.get("checked_at_utc", ""),
            "manual_backup": manual_backup_status(db),
        }

    if item_type == "ungrouped_employee":
        if role_code not in {"HR_CIRCLE", "HR_ADMIN", "SYSTEM_ADMIN"}:
            raise HTTPException(403, "当前账号不能查看待分组员工明细")
        allowed_attractions = scoped_hr_attraction_ids(db, user)
        query = db.query(Employee).filter(Employee.is_active.is_(True), Employee.attraction_id.is_not(None))
        if allowed_attractions is not None:
            query = query.filter(Employee.attraction_id.in_(allowed_attractions))
        attractions = {row.id: row.name for row in db.query(Attraction).all()}
        candidates = query.order_by(Employee.name, Employee.employee_no).all()
        prior_memberships: dict[int, GroupMembership] = {}
        memberships = db.query(GroupMembership).filter(
            GroupMembership.employee_id.in_([employee.id for employee in candidates])
        ).all() if candidates else []
        for membership in memberships:
            existing = prior_memberships.get(membership.employee_id)
            membership_end = membership.ends_on or membership.starts_on
            existing_end = (existing.ends_on or existing.starts_on) if existing else ""
            if not existing or membership_end > existing_end or (membership_end == existing_end and membership.id > existing.id):
                prior_memberships[membership.employee_id] = membership
        rows = []
        for employee in candidates:
            role = base_role_at(db, employee.id)
            if not role or role.code not in FRONTLINE_CODES or current_group_for_employee(db, employee.id):
                continue
            previous = prior_memberships.get(employee.id)
            since = (previous.ends_on or previous.starts_on) if previous else employee.hired_on
            try:
                waiting_days = max(0, (date.today() - date.fromisoformat(since)).days) if since else None
            except ValueError:
                waiting_days = None
            rows.append({
                "employee_name": employee.name,
                "employee_no": employee.employee_no,
                "role_name": role.name,
                "attraction_name": attractions.get(employee.attraction_id, "未设置景点圈"),
                "hired_on": employee.hired_on or "",
                "unassigned_since": since or "",
                "waiting_days": waiting_days,
                "waiting_basis": "最后结束组员关系" if previous else "入职日期",
            })
        return {"type": item_type, "title": "在职CM/TR待分组明细", "items": rows}

    if item_type in {"recognition_review", "supervisor_review"}:
        from app.routers.recognitions import direct_review_query, supervisor_review_query

        shared = item_type == "supervisor_review"
        if shared:
            query = supervisor_review_query(db, user).filter(RecognitionRecord.status == "pending")
        else:
            if "REVIEW_DIRECT" not in user.permissions:
                raise HTTPException(403, "当前账号不能查看直属签卡复核明细")
            query = direct_review_query(db, user.id, pending=True)
        if page > 1 and cursor is None:
            raise HTTPException(400, "翻页位置已变更，请刷新并重新打开明细")
        total = query.count()
        rows, previous_cursor, next_cursor = recognition_detail_page(query, page_size, cursor, direction)
        entries = []
        for row in rows:
            group = current_group_for_employee(db, row.employee_id)
            entries.append(PendingReview(row, group.name if group else "未分组",
                                         reviewer=None if shared else user.employee,
                                         shared_queue=shared_review_label(row) if shared else ""))
        return {"type": item_type, "title": "主管签卡复核明细" if shared else "待复核签卡明细",
                "total": total, "page_size": page_size,
                "previous_cursor": previous_cursor, "next_cursor": next_cursor,
                "items": action_center_recognition_details(db, entries, now)}

    if item_type == "overdue_review":
        if role_code != "SYSTEM_ADMIN":
            raise HTTPException(403, "只有最高管理员可以查看超时签卡复核明细")
        pending = pending_reviews_for_management(db, now)
        if escalated_only:
            entries = [entry for entry in pending if entry.needs_followup(now)]
        else:
            entries = [entry for entry in pending if entry.unassigned or entry.row.submitted_at < now - REVIEW_REMINDER_AGE]
        title = "签卡复核待跟进明细" if escalated_only else "超期及无人复核的签卡明细"
        return {"type": item_type, "title": title, "escalated_only": escalated_only,
                "items": action_center_recognition_details(db, entries, now)}

    raise HTTPException(404, "该待办暂无可展开的异常明细")


@router.get("/month-closes/{month}")
def month_close_status(
    month: str,
    attraction_id: int | None = None,
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    month = parse_score_month(month)
    ensure_month_close_scope(db, user, attraction_id)
    data = month_closure_payload(db, month, attraction_id, user, include_record_links=True)
    data["advisories"] = month_review(db, month, attraction_id, user, data["is_closed"])
    return data


@router.get("/month-closes/{month}/blockers/{item_type}")
def month_close_blockers(month: str, item_type: str, attraction_id: int | None = None,
                         page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100),
                         record_id: int | None = Query(None, ge=1, le=2**63 - 1),
                         db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    month = parse_score_month(month)
    ensure_month_close_scope(db, user, attraction_id)
    queries = month_close_work_queries(db, month, attraction_id)
    if item_type not in queries or item_type == "circle_transfer":
        raise HTTPException(404, "该月结项目暂无明细")
    query = queries[item_type]
    model = query.column_descriptions[0]["entity"]
    if record_id is not None:
        query = query.filter(model.id == record_id)
    total = query.count()
    rows = query.order_by(model.id).offset((page - 1) * page_size).limit(page_size).all()
    items = []
    for row in rows:
        if item_type == "recognition_review":
            reviewer = db.get(Employee, row.assigned_reviewer_id) if row.assigned_reviewer_id else None
            items.append({"id": row.id, "employee_name": row.employee_name, "employee_no": row.employee_no,
                          "occurred_on": row.recognition_date, "summary": row.recognition_type_name,
                          "responsible": reviewer.name if reviewer else "未分配，请联系业务负责人"})
        elif item_type == "deduction_material":
            items.append({"id": row.id, "employee_name": row.employee_name, "employee_no": row.employee_no,
                          "occurred_on": row.occurred_on, "summary": row.deduction_type_name,
                          "responsible": row.submitter_name, "status": row.status})
        elif item_type == "deduction_upgrade":
            employee = db.get(Employee, row.employee_id)
            deduction = db.get(DeductionRecord, row.second_deduction_id)
            items.append({"id": row.id, "employee_name": employee.name if employee else "员工记录已变化",
                          "employee_no": employee.employee_no if employee else "", "occurred_on": deduction.occurred_on if deduction else "",
                          "summary": f"{deduction.deduction_type_name} · 待升级工单" if deduction else "待升级工单", "responsible": row.reviewer_name})
        else:
            items.append({"id": row.id, "employee_name": row.employee_name, "employee_no": row.employee_no,
                          "occurred_on": row.occurred_on, "summary": row.deduction_type_name,
                          "responsible": row.supervisor_name})
    return {"items": items, "total": total, "page": page, "page_size": page_size, "month": month,
            "attraction_id": attraction_id, "type": item_type}


class _YieldMonthWriter(Exception):
    """Only raised at explicit pre-commit checkpoints in the close request."""


@router.post("/month-closes/{month}/close")
def close_month(
    month: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    month = parse_score_month(month)
    attraction_id = month_close_attraction_id(payload)
    attraction = ensure_month_close_scope(db, user, attraction_id)
    period_policy = month_close_period_policy(month)
    if not period_policy["close_period_allowed"]:
        raise HTTPException(400, detail={"code": "MONTH_CLOSE_PERIOD_NOT_ENDED", "message": period_policy["close_block_reason"], "latest_close_month": period_policy["latest_close_month"]})
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(400, "关闭月结原因必填")
    # A slow close can monopolize SQLite even when rotation has its own pool.
    # Only replay a clean standalone request, never a caller's transaction.
    connection = db.connection()
    standalone = (
        connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction
        and db.get_transaction().origin is SessionTransactionOrigin.AUTOBEGIN
        and not db.in_nested_transaction() and not (db.new or db.dirty or db.deleted)
        and bool(request.cookies.get("rc_v2_session"))
    )
    # A lastTick write can already be waiting when an actual handoff arrives.
    # Keep separate bounded retries. A clock-only collision while waiting
    # for BEGIN IMMEDIATE must not consume the next handoff or user action.
    clock_retries = action_retries = 2 if standalone else 0

    # Reserve one last handoff for a confirmation arriving at the lock or
    # during attendance. Do not restart the final rank/snapshot pass.
    early_handoff = standalone
    queued_handoff = clock_handoff = standalone

    def checkpoint(*, preparing=False):
        if action_retries and rotation_action_pending():
            raise _YieldMonthWriter("action")
        if preparing and early_handoff and not action_retries and rotation_action_pending():
            raise _YieldMonthWriter("early")
        if clock_retries and clock_write_pending():
            raise _YieldMonthWriter("clock")

    if standalone:
        db.rollback()
        yield_before_background_write(month_close=True)
    while True:
        started = perf_counter()
        reserve_month_write(db)
        # At most one extra clean handoff across the entire close if a
        # second reservation queued behind a bulk job and the tick is due.
        if (clock_handoff or (queued_handoff and queued_clock_retry(started))) and handoff_reserved_writer(db):
            if not clock_handoff:
                queued_handoff = False
            clock_handoff = False
            yield_before_background_write(month_close=True)
            continue
        try:
            if standalone:
                if not action_retries:
                    checkpoint(preparing=True)
                user = revalidate_user(db, request)
                attraction = ensure_month_close_scope(db, user, attraction_id)
            return _close_reserved_month(db, request, user, month, attraction_id, attraction, reason, checkpoint)
        except _YieldMonthWriter as pause:
            db.rollback()
            signal_clock_release()
            # A bounded business retry can queue behind a different long
            # writer. Offer one clean handoff per attempt, never re-arm
            # on the handoff itself or restart a final calculation.
            clock_handoff = standalone
            if pause.args[0] == "action":
                action_retries -= 1
                clock_retries = 0
            elif pause.args[0] == "early":
                early_handoff = False
            else:
                clock_retries -= 1
            yield_before_background_write(month_close=True, last_attempt=not action_retries,
                                          retry=pause.args[0] == 'clock' and not clock_retries)


def _close_reserved_month(db, request, user, month, attraction_id, attraction, reason, checkpoint):
    checkpoint()
    effective = month_closure_scope(db, month, attraction_id)
    if effective:
        effective_attraction = db.get(Attraction, effective.attraction_id) if effective.attraction_id else None
        scope_name = effective_attraction.name if effective_attraction else "全部景点圈"
        raise HTTPException(409, f"{month} · {scope_name}已经关闭月结")
    checklist = month_close_checklist(db, month, attraction_id)
    blocking = [item for item in checklist if item["count"]]
    if blocking:
        raise HTTPException(
            409,
            detail={
                "code": "MONTH_CLOSE_CHECKLIST_INCOMPLETE",
                "message": "月结前仍有待办或待跟进事项，请先处理完成。",
                "items": blocking,
            },
        )
    scope_filter = MonthClosure.attraction_id == attraction_id if attraction_id is not None else MonthClosure.attraction_id.is_(None)
    row = db.query(MonthClosure).filter(MonthClosure.closure_month == month, scope_filter).first()
    before = {
        "status": row.status,
        "reopened_at": row.reopened_at.strftime("%Y-%m-%d %H:%M:%S") if row.reopened_at else "",
        "reopen_reason": row.reopen_reason or "",
    } if row else None
    now = datetime.now()
    values = {
        "status": "closed",
        "closed_by": user.id,
        "closed_by_name": user.name,
        "closed_at": now,
        "close_reason": reason,
        "uses_archive_statistics": True,
        "reopened_by": None,
        "reopened_by_name": None,
        "reopened_at": None,
        "reopen_reason": None,
        "updated_at": now,
    }
    if row:
        claimed = db.execute(
            update(MonthClosure)
            .where(MonthClosure.id == row.id, MonthClosure.status == "open")
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "该月份和景点圈刚刚已由其他管理员关闭月结")
        db.refresh(row)
    else:
        row = MonthClosure(closure_month=month, attraction_id=attraction_id, **values)
        db.add(row)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(409, "该月份和景点圈刚刚已由其他管理员关闭月结") from exc
    scope_name = attraction.name if attraction else "全部景点圈"
    checkpoint()
    prepare_rank_attendance(db, month, attraction_id, lambda: checkpoint(preparing=True))
    checkpoint(preparing=True)
    snapshot_count = capture_month_organization_snapshots(db, month, attraction_id)
    checkpoint()
    rank_count = capture_month_ranks(db, row, checkpoint)
    write_audit(
        db,
        user.employee,
        "关闭月结",
        "month_close",
        row.id,
        before=before,
        after={"month": month, "attraction_id": attraction_id, "scope": scope_name, "status": "closed", "organization_snapshots_created": snapshot_count, "rank_snapshots_created": rank_count, "checklist": "completed", "rule_effective_date": MONTH_CLOSE_EFFECTIVE_DATE},
        reason=reason,
        ip_address=client_ip(request),
    )
    db.commit()
    signal_clock_release()
    invalidate_data_caches()
    return {"ok": True, **month_closure_payload(db, month, attraction_id, user)}


@router.post("/month-closes/{month}/reopen")
def reopen_month(
    month: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
):
    month = parse_score_month(month)
    attraction_id = month_close_attraction_id(payload)
    attraction = ensure_month_close_scope(db, user, attraction_id)
    if user.role.code not in MONTH_CLOSE_ROLE_CODES:
        raise HTTPException(403, "仅景点圈HR或最高管理员可以临时开放月结")
    if user.role.code == "HR_CIRCLE" and (attraction_id is None or attraction_id not in scoped_hr_attraction_ids(db, user)):
        raise HTTPException(403, "景点圈HR只能临时开放所属景点圈的月结")
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(400, "重新开启原因必填")
    reserve_month_write(db)
    effective = month_closure_scope(db, month, attraction_id)
    if attraction_id is not None and effective and effective.attraction_id is None:
        raise HTTPException(409, detail={
            "code": "MONTH_CLOSE_SCOPE_MISMATCH",
            "message": "本月实际受全部景点圈月结限制；请由最高管理员选择全部景点圈并填写原因后临时开放，单圈操作不会解除全局限制。",
            "month": month, "reopen_target_attraction_id": None, "effective_scope": "全部景点圈",
        })
    scope_filter = MonthClosure.attraction_id == attraction_id if attraction_id is not None else MonthClosure.attraction_id.is_(None)
    row = db.query(MonthClosure).filter(
        MonthClosure.closure_month == month,
        scope_filter,
        MonthClosure.status == "closed",
    ).first()
    if not row:
        raise HTTPException(409, "该月份和景点圈当前没有可重开的月结")
    before = {
        "month": row.closure_month,
        "attraction_id": row.attraction_id,
        "status": row.status,
        "closed_by_name": row.closed_by_name or "",
        "closed_at": row.closed_at.strftime("%Y-%m-%d %H:%M:%S") if row.closed_at else "",
        "close_reason": row.close_reason or "",
    }
    row.status = "open"
    row.reopened_by = user.id
    row.reopened_by_name = user.name
    row.reopened_at = datetime.now()
    row.reopen_reason = reason
    row.updated_at = datetime.now()
    scope_name = attraction.name if attraction else "全部景点圈"
    correction_case = GovernanceCase(
        case_type="month_correction",
        record_type="month_close",
        record_id=row.id,
        attraction_id=attraction_id,
        score_month=month,
        subject_employee_id=None,
        submitted_by=user.id,
        submitted_by_name=user.name,
        reason=reason,
        status="resolved",
        decision="month_reopened",
        resolution="已按景点圈HR受控权限临时开放月结；后续更正仍通过既有受控写入与审计路径完成。",
        resolved_by=user.id,
        resolved_by_name=user.name,
        resolved_at=datetime.now(),
        due_at=datetime.now(),
    )
    db.add(correction_case)
    db.flush()
    write_audit(
        db,
        user.employee,
        "重新开启月结",
        "month_close",
        row.id,
        before=before,
        after={"month": month, "attraction_id": attraction_id, "scope": scope_name, "status": "open", "correction_case_id": correction_case.id},
        reason=reason,
        ip_address=client_ip(request),
    )
    db.commit()
    invalidate_data_caches()
    return {"ok": True, **month_closure_payload(db, month, attraction_id, user)}
