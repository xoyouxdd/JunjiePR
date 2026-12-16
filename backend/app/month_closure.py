"""Month-close scope, mutation gate and unresolved-work checklist."""
from __future__ import annotations

from app.access_policy import scoped_hr_attraction_ids
from app.date_utils import parse_score_month
from app.services.organization import managed_attraction_ids
from app.v2_auth import V2User
from app.v2_models import Attraction, CircleTransferRequest, DeductionFollowUp, DeductionRecord, DeductionUpgradeRequest, Employee, EmployeeMonthOrganizationSnapshot, MonthClosure, RecognitionRecord
from datetime import date, datetime, timedelta
from fastapi import HTTPException
from sqlalchemy import and_, case, event, func, or_, text
from sqlalchemy.orm import Session


MONTH_CLOSE_ROLE_CODES = {"ADMIN", "HR_CIRCLE", "SYSTEM_ADMIN"}


MONTH_CLOSE_EFFECTIVE_DATE = "2026-09-01"


def month_close_period_policy(month: str) -> dict:
    """Completed calendar months may be closed, including historical backfills."""
    current = date.today().replace(day=1)
    latest = (current - timedelta(days=1)).strftime("%Y-%m")
    allowed = parse_score_month(month) <= latest
    return {
        "latest_close_month": latest,
        "close_period_allowed": allowed,
        "close_block_reason": "" if allowed else "仅可关闭上月及更早月份，当月和未来月份不能月结。",
    }


def closed_month_scope_filter(month, attraction_id):
    scope = MonthClosure.attraction_id.is_(None)
    if attraction_id is not None:
        scope = or_(scope, MonthClosure.attraction_id == attraction_id)
    return and_(
        MonthClosure.closure_month == month,
        MonthClosure.status == "closed",
        scope,
    )


def month_closure_scope(db: Session, month: str, attraction_id: int | None) -> MonthClosure | None:
    return db.query(MonthClosure).filter(closed_month_scope_filter(month, attraction_id)).order_by(
        MonthClosure.attraction_id.is_(None).desc()
    ).first()


def ensure_month_open(db: Session, month: str, attraction_id: int | None, operation: str) -> None:
    month = parse_score_month(month)
    _check_month_open(db, month, attraction_id, operation)
    # Reads/uploads need not reserve SQLite's writer. Validate again under the
    # actual write transaction, including callers which use SQL UPDATE directly.
    db.info.setdefault('_month_write_checks', {})[(month, attraction_id)] = operation


def employee_score_month_circles(recorded_circle, current_circle, score_circle):
    record_circle = recorded_circle or current_circle
    return (record_circle, score_circle) if score_circle is not None and score_circle != record_circle else (record_circle,)


def employee_month_scopes(db: Session, month: str, employee_ids) -> dict[int, tuple[int | None, ...]]:
    """Resolve live and frozen circles in one read, even for a whole import."""
    if not employee_ids:
        return {}
    snapshot = EmployeeMonthOrganizationSnapshot
    rows = db.query(Employee.id, Employee.attraction_id, snapshot.attraction_id).outerjoin(
        snapshot, and_(snapshot.employee_id == Employee.id, snapshot.score_month == month)
    ).filter(Employee.id.in_(employee_ids))
    return {eid: employee_score_month_circles(None, current, frozen) for eid, current, frozen in rows}


def ensure_employee_month_open(db: Session, month: str, employee_ids, recorded_circles, operation: str) -> None:
    """Cards and leave affect the original record, live roster and sealed score."""
    circles = set(recorded_circles)
    for scopes in employee_month_scopes(db, month, employee_ids).values():
        circles.update(scopes)
    circles.discard(None)
    for circle in sorted(circles) or (None,):
        ensure_month_open(db, month, circle, operation)


def ensure_employee_score_months_open(db: Session, employee_id: int, recorded_circle: int | None,
                                     months: tuple[str, ...], operation: str) -> None:
    employee = db.get(Employee, employee_id)
    current_circle = employee.attraction_id if employee else None
    months = tuple(dict.fromkeys(months))
    score_circles = dict(db.query(EmployeeMonthOrganizationSnapshot.score_month, EmployeeMonthOrganizationSnapshot.attraction_id)
                         .filter_by(employee_id=employee_id)
                         .filter(EmployeeMonthOrganizationSnapshot.score_month.in_(months)).all())
    for month in months:
        for circle in employee_score_month_circles(recorded_circle, current_circle, score_circles.get(month, current_circle)):
            ensure_month_open(db, month, circle, operation)


def reserve_month_write(db: Session) -> None:
    """Join an existing write transaction, or reserve SQLite's sole writer."""
    connection = db.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        db.execute(text('BEGIN IMMEDIATE'))


@event.listens_for(Session, 'before_flush')
@event.listens_for(Session, 'before_commit')
def _validate_month_writes(db: Session, *args) -> None:
    checks = db.info.get('_month_write_checks')
    if not checks:
        return
    reserve_month_write(db)
    with db.no_autoflush:
        for (month, attraction_id), operation in tuple(checks.items()):
            _check_month_open(db, month, attraction_id, operation)


@event.listens_for(Session, 'after_transaction_end')
def _clear_month_write_checks(db: Session, transaction) -> None:
    if transaction.parent is None:
        db.info.pop('_month_write_checks', None)


def _check_month_open(db: Session, month: str, attraction_id: int | None, operation: str) -> None:
    closure = month_closure_scope(db, month, attraction_id)
    if not closure:
        return
    attraction = db.get(Attraction, closure.attraction_id) if closure.attraction_id else None
    scope_name = attraction.name if attraction else "全部景点圈"
    raise HTTPException(
        423,
        detail={
            "code": "MONTH_CLOSED",
            "message": f"{month} · {scope_name}已月结，不能{operation}。" + ("如需更正，请由最高管理员填写原因后临时开放全部景点圈月结。" if closure.attraction_id is None else "如需更正，请由该景点圈HR或最高管理员填写原因后临时开放。"),
            "month": month,
            "attraction_id": closure.attraction_id,
            "attraction_name": scope_name,
            "closed_at": closure.closed_at.strftime("%Y-%m-%d %H:%M:%S") if closure.closed_at else "",
            "closed_by_name": closure.closed_by_name or "",
        },
    )


def _deduction_work_in_circle(query, month: str, attraction_id: int):
    snapshot = EmployeeMonthOrganizationSnapshot
    recorded_circle = func.coalesce(DeductionRecord.attraction_id_snapshot, Employee.attraction_id)
    score_circle = case((snapshot.id.is_not(None), snapshot.attraction_id), else_=Employee.attraction_id)
    return query.outerjoin(Employee, Employee.id == DeductionRecord.employee_id).outerjoin(
        snapshot, and_(snapshot.employee_id == DeductionRecord.employee_id, snapshot.score_month == month),
    ).filter(or_(recorded_circle == attraction_id, score_circle == attraction_id))


def month_close_work_queries(db: Session, month: str, attraction_id: int | None) -> dict:
    """Only unresolved work that can alter this month blocks the close."""
    month_start = date.fromisoformat(f"{month}-01")
    month_end = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    employee_query = db.query(Employee.id)
    if attraction_id is not None:
        employee_query = employee_query.filter(Employee.attraction_id == attraction_id)
    employee_ids = [row[0] for row in employee_query.all()]
    pending_recognitions = db.query(RecognitionRecord).filter(
        RecognitionRecord.recognition_month == month,
        RecognitionRecord.status == "pending",
    )
    if attraction_id is not None:
        snapshot = EmployeeMonthOrganizationSnapshot
        pending_recognitions = pending_recognitions.outerjoin(
            Employee, Employee.id == RecognitionRecord.employee_id
        ).outerjoin(
            snapshot, and_(snapshot.employee_id == RecognitionRecord.employee_id, snapshot.score_month == month)
        ).filter(or_(RecognitionRecord.home_attraction_id == attraction_id,
                     Employee.attraction_id == attraction_id, snapshot.attraction_id == attraction_id))
    unresolved_materials = db.query(DeductionRecord).filter(
        DeductionRecord.deduction_month == month,
        DeductionRecord.status.in_({"pending_material", "material_processing", "material_failed"}),
    )
    upgrade_query = db.query(DeductionUpgradeRequest).join(
        DeductionRecord, DeductionRecord.id == DeductionUpgradeRequest.second_deduction_id
    ).filter(
        DeductionRecord.deduction_month == month,
        or_(
            DeductionUpgradeRequest.status == "pending",
            and_(DeductionUpgradeRequest.status == "awaiting_material",
                 DeductionRecord.material_status == "ready", DeductionRecord.upgrade_state == "awaiting_reviewer"),
        ),
    )
    if attraction_id is not None:
        unresolved_materials = _deduction_work_in_circle(unresolved_materials, month, attraction_id)
        upgrade_query = _deduction_work_in_circle(upgrade_query, month, attraction_id)
    follow_up_query = db.query(DeductionFollowUp).filter(
        DeductionFollowUp.occurred_on.like(f"{month}%"),
        DeductionFollowUp.status == "pending",
    )
    if attraction_id is not None:
        follow_up_query = follow_up_query.filter(
            DeductionFollowUp.employee_id.in_(employee_ids) if employee_ids else DeductionFollowUp.id == -1
        )
    transfer_query = db.query(CircleTransferRequest).filter(
        CircleTransferRequest.status == "pending",
        CircleTransferRequest.requested_at >= datetime.combine(month_start, datetime.min.time()),
        CircleTransferRequest.requested_at < datetime.combine(month_end, datetime.min.time()),
    )
    if attraction_id is not None:
        transfer_query = transfer_query.filter(
            or_(CircleTransferRequest.source_attraction_id == attraction_id, CircleTransferRequest.target_attraction_id == attraction_id)
        )
    return {"recognition_review": pending_recognitions, "deduction_material": unresolved_materials,
            "deduction_upgrade": upgrade_query, "deduction_follow_up": follow_up_query,
            "circle_transfer": transfer_query}


def month_close_checklist(db: Session, month: str, attraction_id: int | None, *, include_record_links: bool = False) -> list[dict]:
    queries = month_close_work_queries(db, month, attraction_id)
    pending_recognitions = queries["recognition_review"].count()
    unresolved_materials = queries["deduction_material"].count()
    upgrade_requests = queries["deduction_upgrade"].count()
    follow_ups = queries["deduction_follow_up"].count()
    pending_transfers = queries["circle_transfer"].count()
    checklist = [
        {"code": "recognition_review", "name": "待复核签卡", "count": pending_recognitions, "target": None, "responsible": "请联系对应主管完成复核"},
        {"code": "deduction_material", "name": "待补/生成失败材料", "count": unresolved_materials, "target": None, "responsible": "请联系登记人或主管补充材料"},
        {"code": "deduction_upgrade", "name": "待升级工单", "count": upgrade_requests, "target": None, "responsible": "请联系有审核权限的GSM处理"},
        {"code": "deduction_follow_up", "name": "重复违规待跟进", "count": follow_ups, "target": None, "responsible": "请联系对应主管完成跟进"},
        {"code": "circle_transfer", "name": "待确认跨圈调动", "count": pending_transfers, "target": "circleTransfers", "responsible": "由目标景点圈HR确认"},
    ]
    if include_record_links:
        for item in checklist:
            if item["code"] not in ("recognition_review", "deduction_material") or item["count"] != 1:
                continue
            record = queries[item["code"]].first()
            if record:
                item["record"] = {"id": record.id, "employee_name": record.employee_name, "employee_no": record.employee_no}
    return checklist


def month_closure_payload(db: Session, month: str, attraction_id: int | None, user: V2User, *, include_record_links: bool = False) -> dict:
    global_row = db.query(MonthClosure).filter_by(
        closure_month=month, attraction_id=None, status="closed"
    ).first()
    scope_row = None
    if attraction_id is not None:
        scope_row = db.query(MonthClosure).filter_by(
            closure_month=month, attraction_id=attraction_id, status="closed"
        ).first()
    effective = global_row or scope_row
    attraction = db.get(Attraction, attraction_id) if attraction_id else None
    effective_attraction = db.get(Attraction, effective.attraction_id) if effective and effective.attraction_id else None
    period_policy = month_close_period_policy(month)
    can_close = False
    if not effective and period_policy["close_period_allowed"] and user.role.code in MONTH_CLOSE_ROLE_CODES:
        if user.role.code == "ADMIN":
            can_close = user.delegated("close") and (user.admin_circles is None or attraction_id in user.admin_circles)
        elif user.role.code == "SYSTEM_ADMIN":
            can_close = True
        elif attraction_id is not None and attraction_id in managed_attraction_ids(db, user.id):
            can_close = True
    return {
        "month": month,
        "attraction_id": attraction_id,
        "attraction_name": attraction.name if attraction else "全部景点圈",
        "status": "closed" if effective else "open",
        "is_closed": bool(effective),
        "effective_scope": effective_attraction.name if effective_attraction else ("全部景点圈" if effective else ""),
        "closed_by_name": effective.closed_by_name if effective else "",
        "closed_at": effective.closed_at.strftime("%Y-%m-%d %H:%M:%S") if effective and effective.closed_at else "",
        "close_reason": effective.close_reason if effective else "",
        "can_close": can_close,
        **period_policy,
        "can_reopen": bool(effective and (user.role.code == "SYSTEM_ADMIN" or (user.role.code == "ADMIN" and user.delegated("reopen") and (user.admin_circles is None or effective.attraction_id in user.admin_circles)) or (effective.attraction_id is not None and user.role.code == "HR_CIRCLE" and attraction_id is not None and attraction_id in scoped_hr_attraction_ids(db, user)))),
        "reopen_block_reason": "本月受全部景点圈月结限制，请联系最高管理员填写原因后临时开放；景点圈HR不能开放全局月结。" if global_row and user.role.code != "SYSTEM_ADMIN" else "",
        "reopen_target_attraction_id": effective.attraction_id if effective else attraction_id,
        "checklist": month_close_checklist(db, month, attraction_id, include_record_links=include_record_links),
    }
