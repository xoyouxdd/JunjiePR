"""Link publication to the ordinary fixed-score commendation record."""
from __future__ import annotations

from decimal import Decimal

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.access_policy import ensure_enabled_scored_target, ensure_supervisor_target_allowed
from app.date_utils import parse_iso_date
from app.month_closure import employee_month_scopes, month_closure_scope
from app.services import scoring_policies
from app.services.identity import scoring_category
from app.v2_auth import V2User
from app.v2_models import Attraction, Employee, RecognitionMonthlyQuota, RecognitionRecord, RecognitionType


LETTER_CODE = "COMMENDATION_LETTER"
LETTER_POINTS = Decimal("3")


def _result(status: str, reason: str, points: float = 0, record_id: int | None = None) -> dict:
    return {"status": status, "reason": reason, "points": points, "record_id": record_id}


def preview_score(
    db: Session, user: V2User, employee: Employee, occurred_attraction_id: int, recognition_date: str,
) -> dict:
    on_date = parse_iso_date(str(recognition_date), "认可日期").isoformat()
    if employee.id == user.id:
        return _result("ineligible", "本人不能为自己登记表扬信")
    try:
        _, base = ensure_enabled_scored_target(db, employee.id, "加分")
        scope = scoring_category(base)
        if scope == "supervisor":
            ensure_supervisor_target_allowed(db, user, employee, on_date, "加分")
        elif "EMPLOYEE_ADD" not in user.permissions:
            return _result("ineligible", "当前账号没有员工加分权限")
    except HTTPException as exc:
        return _result("ineligible", str(exc.detail))

    venue = db.get(Attraction, occurred_attraction_id)
    circle = db.get(Attraction, employee.attraction_id) if employee.attraction_id else None
    if not venue or not venue.active or not venue.recognition_venue:
        return _result("blocked", "请选择有效认可发生景点")
    if not circle or not circle.active or not circle.employee_circle:
        return _result("blocked", "员工尚未配置有效景点圈")

    recognition_type = db.query(RecognitionType).filter_by(code=LETTER_CODE, active=True).one_or_none()
    if not recognition_type:
        return _result("blocked", "系统的表扬信认可类别当前未启用")
    month = on_date[:7]
    quota = db.query(RecognitionMonthlyQuota.id).filter_by(
        employee_id=employee.id, quota_code=LETTER_CODE, quota_month=month,
    ).first()
    existing = db.query(RecognitionRecord.id).filter(
        RecognitionRecord.employee_id == employee.id,
        RecognitionRecord.recognition_type_id == recognition_type.id,
        RecognitionRecord.recognition_month == month,
        RecognitionRecord.status.in_(("pending", "confirmed")),
    ).first()
    if quota or existing:
        return _result("monthly_limit", "本月已有表扬信记录，每人每月只计一次")
    scopes = employee_month_scopes(db, month, (employee.id,))
    if any(month_closure_scope(db, month, cid) for cid in scopes.get(employee.id, (circle.id,))):
        return _result("blocked", "该员工的认可月份已月结")

    policy = scoring_policies.category(db, "recognition", scope, LETTER_CODE, on_date)
    if (
        not policy["active"] or policy["mode"] != "fixed" or Decimal(str(policy["score"])) != LETTER_POINTS
        or policy["count"] != 1 or policy["overflow"] != "block"
        or (policy["cap"] is not None and Decimal(str(policy["cap"])) < LETTER_POINTS)
    ):
        return _result("blocked", "当前表扬信规则与每月一次、固定加 3 分的口径不一致，请核对分值设置")
    return _result("credited", "表扬信 +3 分", 3)


async def record_score(
    db: Session, user: V2User, employee: Employee, occurred_attraction_id: int,
    recognition_date: str, letter_id: int, *, request: Request,
) -> dict:
    """Write in the publication transaction using the normal award record path."""
    from app.routers.recognitions import _create_recognition

    planned = preview_score(db, user, employee, occurred_attraction_id, recognition_date)
    if planned["status"] != "credited":
        return planned
    category = db.query(RecognitionType).filter_by(code=LETTER_CODE).one()
    result = await _create_recognition(
        request=request,
        recognition_date=str(recognition_date),
        occurred_attraction_id=occurred_attraction_id,
        recognition_type_id=category.id,
        recognizer_employee_id=f"special:{LETTER_CODE}",
        content="游客来信表扬",
        employee_id=employee.id,
        idempotency_key=f"guest-letter:{letter_id}:{employee.id}",
        same_day_duplicate_confirmed=False,
        image=None,
        db=db,
        user=user,
        commit=False,
    )
    record = result["record"]
    if Decimal(str(record["credited_fraction"])) != LETTER_POINTS:
        raise HTTPException(409, "表扬信实际分值发生变化，请重新预览发布")
    return _result("credited", "表扬信 +3 分已登记", 3, record["id"])
