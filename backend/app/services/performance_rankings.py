"""PR performance and recognition-issuer rankings, independent of HTTP routes."""
from __future__ import annotations
from collections import defaultdict
from datetime import date
from typing import TYPE_CHECKING

from fastapi import HTTPException
from sqlalchemy import func, or_, text
from sqlalchemy.orm import Session

from app.activity_points_models import ActivityPointsEntry
from app.date_utils import months_between, parse_iso_date
from app.organization_queries import group_display_metadata_bulk
from app.role_constants import FRONTLINE_CODES, GSM_CODES
from app.score_policy import loa_month_exclusion, score_exclusion_periods
from app.services.activities import EARNED_POINT_KINDS
from app.v2_models import Attraction, DeductionRecord, DeductionType, Employee, GroupMembership, RecognitionRecord, RecognitionType, Role, SickLeaveRecord
from app.services.attendance import ensure_month_attendance, month_end, sick_leave_date_values
from app.services.issuer_rankings import issuer_ranking_payload, ranked_page
from app.services.identity import acting_period_notes, base_roles_at, identity_labels, roles_at

if TYPE_CHECKING:
    from app.v2_auth import V2User

def ranking_employees(db: Session, attraction_id: int | None, on_date: str, role_codes: set[str], *, acting: bool = False) -> tuple[list[Employee], dict[int, Role]]:
    circle_ids = [
        row.id
        for row in db.query(Attraction.id)
        .filter(Attraction.active.is_(True), Attraction.employee_circle.is_(True))
        .order_by(Attraction.id)
        .all()
    ]
    query = db.query(Employee).filter(Employee.is_active.is_(True), Employee.attraction_id.in_(circle_ids or [-1]))
    if attraction_id is not None:
        query = query.filter(Employee.attraction_id == attraction_id)
    candidates = query.order_by(Employee.name, Employee.employee_no).all()
    # Score rankings follow the base identity on the range end date; the
    # issuing ranking follows the role in use (an acting TA主管 issues as one).
    role_map = (roles_at if acting else base_roles_at)(db, [employee.id for employee in candidates], on_date)
    selected = [employee for employee in candidates if role_map.get(employee.id) and role_map[employee.id].code in role_codes]
    return selected, role_map



def ranking_group_labels(db: Session, employee_ids: list[int], on_date: str) -> dict[int, str]:
    """'热力追踪A组 · 主管 X · 代理主管 Y' for each employee's group on the date."""
    if not employee_ids:
        return {}
    memberships = (
        db.query(GroupMembership)
        .filter(
            GroupMembership.employee_id.in_(employee_ids),
            GroupMembership.status == "active",
            GroupMembership.starts_on <= on_date,
            or_(GroupMembership.ends_on.is_(None), GroupMembership.ends_on >= on_date),
        )
        .order_by(GroupMembership.employee_id, GroupMembership.starts_on.desc(), GroupMembership.id.desc())
        .all()
    )
    membership_by_employee: dict[int, GroupMembership] = {}
    for membership in memberships:
        membership_by_employee.setdefault(membership.employee_id, membership)
    display = group_display_metadata_bulk(db, {membership.group_id for membership in membership_by_employee.values()}, on_date)
    labels = {}
    for employee_id, membership in membership_by_employee.items():
        group = display.get(membership.group_id, {})
        labels[employee_id] = " · ".join(part for part in (group.get("name", ""), group.get("label", "")) if part)
    return labels



def pr_ranking_scope(db: Session, user: V2User, attraction_id: int | None, population: str = "frontline", category: str = "overall") -> int | None:
    """Authorize before cache lookup; every ranking and export shares this scope."""
    if user.base_role.code == "ADMIN":
        if not user.delegated("ranking", "rank_export"):
            raise HTTPException(403, "未授权排名数据")
        if user.admin_circles is not None:
            if attraction_id is None:
                return min(user.admin_circles)
            if attraction_id not in user.admin_circles:
                raise HTTPException(403, "未授权此景点圈")
        return attraction_id
    if category == "points" and user.role.code not in {"GSM", "AM", "OM"}:
        raise HTTPException(403, "仅GSM、AM和OM可以查看积点榜")
    if user.role.code not in GSM_CODES | {"AM", "OM", "HR_CIRCLE"}:
        raise HTTPException(403, "仅TA GSM、GSM、AM、OM和景点圈HR可以查看PR排名数据")
    if user.role.code == "HR_CIRCLE":
        own_id = user.employee.attraction_id
        circle = db.get(Attraction, own_id) if own_id is not None else None
        if not circle or not circle.active or not circle.employee_circle:
            raise HTTPException(403, "景点圈HR未配置有效的所属景点圈")
        if attraction_id is not None and attraction_id != own_id:
            raise HTTPException(403, "景点圈HR仅可查询和导出所属景点圈的PR排名")
        if population != "frontline" or category not in {"overall", "recognition", "deduction", "absence", "leader", "gsm_leader"}:
            raise HTTPException(403, "景点圈HR仅可查询和导出本圈CM/TR绩效及发放统计，不开放主管个人绩效排名")
        return own_id
    return attraction_id


def pr_ranking_payload(
    db: Session,
    user: V2User,
    start_value: str,
    end_value: str,
    category: str,
    subtype_id: int | None,
    sort_by: str,
    keyword: str,
    page: int,
    page_size: int | None,
    attraction_id: int | None = None,
    population: str = "frontline",
    *,
    supervisor_details_for: int | None = None,
) -> dict:
    attraction_id = pr_ranking_scope(db, user, attraction_id, population, category)
    if population not in {"frontline", "supervisor", "all"} or (population == "all" and category != "gsm_leader") or (category == "leader" and population != "frontline"):
        raise HTTPException(400, "排名人群无效")
    start = parse_iso_date(start_value, "开始日期")
    end = parse_iso_date(end_value, "结束日期")
    start_value, end_value = start.isoformat(), end.isoformat()
    if start > end:
        raise HTTPException(400, "开始日期不能晚于结束日期")
    if end > date.today():
        raise HTTPException(400, "结束日期不能晚于今天")
    if (end - start).days > 366:
        raise HTTPException(400, "单次排名查询最多支持367天")
    if category not in {"overall", "recognition", "deduction", "absence", "leader", "gsm_leader", "points"}:
        raise HTTPException(400, "排名类型无效")
    if sort_by not in {"score", "count"}:
        raise HTTPException(400, "排名依据无效")
    if category == "points" and (subtype_id is not None or sort_by != "score"):
        raise HTTPException(400, "积点榜按区间累计积点排名")
    if supervisor_details_for is not None and (category != "gsm_leader" or population == "frontline"):
        raise HTTPException(403, "当前榜单和人群不支持查看主管认可明细")

    attraction = None
    if attraction_id is not None:
        attraction = (
            db.query(Attraction)
            .filter(
                Attraction.id == attraction_id,
                Attraction.active.is_(True),
                Attraction.employee_circle.is_(True),
            )
            .first()
        )
        if not attraction:
            raise HTTPException(400, "请选择有效的员工景点圈")
    if category in {"leader", "gsm_leader"}:
        return issuer_ranking_payload(db, user, start_value, end_value, category, subtype_id, keyword, page, page_size,
                                      attraction, population, supervisor_details_for=supervisor_details_for)
    end_iso = end.isoformat()
    role_codes = {"SUPERVISOR"} if population == "supervisor" else FRONTLINE_CODES
    employees, role_map = ranking_employees(db, attraction_id, end_iso, role_codes)
    employee_ids = [employee.id for employee in employees]
    aggregates: dict[int, dict] = {employee_id: {} for employee_id in employee_ids}
    subtype_name = ""
    uncapped_ranking = False

    if category == "points":
        entry = ActivityPointsEntry
        rows = db.query(entry.employee_id, func.sum(entry.delta), func.count(entry.id)).filter(
            entry.employee_id.in_(employee_ids),
            entry.kind.in_(EARNED_POINT_KINDS),
            entry.business_date.between(start.isoformat(), end_iso),
        ).group_by(entry.employee_id)
        for employee_id, score, count in rows:
            aggregates[employee_id] = {"score": int(score), "count": count}
        circle_names = dict(db.query(Attraction.id, Attraction.name).all())
    elif category == "recognition":
        subtype = db.get(RecognitionType, subtype_id) if subtype_id else None
        if subtype_id and (not subtype or not subtype.active):
            raise HTTPException(400, "请选择有效的认可类型")
        subtype_name = subtype.name if subtype else "全部加分类别"
        uncapped_ranking = bool(subtype and subtype.code in {"SAFETY", "COURTESY", "EFFICIENCY", "SHOW", "INCLUSION"})
        rows = db.query(RecognitionRecord.employee_id, func.count(RecognitionRecord.id), text("SUM(CASE WHEN recognition_date < '2026-09-01' AND COALESCE(monthly_cap_rule_code,'') != 'configured_category' THEN fraction ELSE credited_fraction END)"), func.max(RecognitionRecord.recognition_date), func.sum(RecognitionRecord.fraction)).filter(
            RecognitionRecord.employee_id.in_(employee_ids) if employee_ids else RecognitionRecord.employee_id == -1,
            RecognitionRecord.status == "confirmed", RecognitionRecord.recognition_date >= start_value, RecognitionRecord.recognition_date <= end_value,
        )
        if subtype:
            rows = rows.filter(RecognitionRecord.recognition_type_id == subtype.id)
        rows = rows.group_by(RecognitionRecord.employee_id).all()
        for employee_id, count, score, recent_date, uncapped_score in rows:
            aggregates[employee_id] = {"count": int(count or 0), "score": float(score or 0), "recent_date": recent_date or "", "uncapped_score": float(uncapped_score or 0)}
    elif category == "deduction":
        subtype = db.get(DeductionType, subtype_id) if subtype_id else None
        if subtype_id and (not subtype or not subtype.active):
            raise HTTPException(400, "请选择有效的扣分类型")
        subtype_name = subtype.name if subtype else "全部扣分类型"
        rows = db.query(DeductionRecord.employee_id, func.count(DeductionRecord.id), func.sum(DeductionRecord.points), func.max(DeductionRecord.occurred_on)).filter(
            DeductionRecord.employee_id.in_(employee_ids) if employee_ids else DeductionRecord.employee_id == -1,
            DeductionRecord.status == "active", or_(DeductionRecord.upgrade_role.is_(None), DeductionRecord.upgrade_role != "source_second"), DeductionRecord.occurred_on >= start_value, DeductionRecord.occurred_on <= end_value,
        )
        if subtype:
            rows = rows.filter(DeductionRecord.deduction_type_id == subtype.id)
        rows = rows.group_by(DeductionRecord.employee_id).all()
        for employee_id, count, score, recent_date in rows:
            aggregates[employee_id] = {"count": int(count or 0), "score": float(score or 0), "recent_date": recent_date or ""}
    elif category == "absence":
        if subtype_id not in {None, 1, 2}:
            raise HTTPException(400, "缺勤类型无效")
        subtype_name = "违规病假" if subtype_id == 2 else ("病假" if subtype_id == 1 else "全部缺勤类型")
        months = months_between(start, end)
        sick_rows = db.query(
            SickLeaveRecord.employee_id, SickLeaveRecord.attendance_month,
            SickLeaveRecord.leave_start_date, SickLeaveRecord.leave_end_date, SickLeaveRecord.leave_days,
        ).filter(
            SickLeaveRecord.employee_id.in_(employee_ids), SickLeaveRecord.attendance_month.in_(months),
            SickLeaveRecord.status == "active", SickLeaveRecord.leave_end_date >= start_value,
            SickLeaveRecord.leave_start_date <= end_value,
        )
        if subtype_id:
            sick_rows = sick_rows.filter(SickLeaveRecord.is_violation.is_(subtype_id == 2))
        # Allocate first, then clip. Restarting a half-day or a rest-day-adjusted
        # record at the query boundary would award the same absence twice.
        days = defaultdict(dict)
        selected = defaultdict(set)
        for row in sick_rows:
            values = sick_leave_date_values([row], row.attendance_month)
            overlap = {day: value for day, value in values.items() if start <= day <= end}
            if not overlap:
                continue
            data = aggregates[row.employee_id]
            data["count"] = data.get("count", 0) + 1
            data["registered_days"] = data.get("registered_days", 0) + row.leave_days
            data["recent_date"] = max(data.get("recent_date", ""), max(overlap).isoformat())
            selected[row.attendance_month].add(row.employee_id)
            by_day = days[row.employee_id, row.attendance_month]
            for day, value in overlap.items():
                by_day[day] = max(by_day.get(day, 0), value)
        for (eid, month), values in days.items():
            amount = sum(values.values())
            data = aggregates[eid]
            data["leave_days"] = data.get("leave_days", 0) + amount
            data["charged_days"] = data.get("charged_days", 0) + min(22, amount)
        # The bonus, threshold and cap are monthly rules. Never apportion the
        # settlement deduction between individual dates or absence subtypes.
        for month, ids in selected.items():
            for eid, row in ensure_month_attendance(db, month, ids, persist=False).items():
                data = aggregates[eid]
                data["score"] = data.get("score", 0) + float(row.sick_deduction or 0)
    else:
        months = months_between(start, end)
        recognition_totals = dict(
            db.query(RecognitionRecord.employee_id, text("SUM(CASE WHEN recognition_date < '2026-09-01' AND COALESCE(monthly_cap_rule_code,'') != 'configured_category' THEN fraction ELSE credited_fraction END)"))
            .filter(
                RecognitionRecord.employee_id.in_(employee_ids) if employee_ids else RecognitionRecord.employee_id == -1,
                RecognitionRecord.status == "confirmed",
                RecognitionRecord.recognition_date >= start_value,
                RecognitionRecord.recognition_date <= end_value,
                ~loa_month_exclusion(RecognitionRecord.employee_id, RecognitionRecord.recognition_month),
            )
            .group_by(RecognitionRecord.employee_id)
            .all()
        )
        deduction_totals = dict(
            db.query(DeductionRecord.employee_id, func.sum(DeductionRecord.points))
            .filter(
                DeductionRecord.employee_id.in_(employee_ids) if employee_ids else DeductionRecord.employee_id == -1,
                DeductionRecord.status == "active",
                or_(DeductionRecord.upgrade_role.is_(None), DeductionRecord.upgrade_role != "source_second"),
                DeductionRecord.occurred_on >= start_value,
                DeductionRecord.occurred_on <= end_value,
                ~loa_month_exclusion(DeductionRecord.employee_id, DeductionRecord.deduction_month),
            )
            .group_by(DeductionRecord.employee_id)
            .all()
        )
        excluded = defaultdict(set)
        for period in score_exclusion_periods(db, employee_ids, months[0] + "-01", month_end(months[-1])):
            for month in months:
                if period.starts_on[:7] <= month and (not period.ends_on or period.ends_on[:7] >= month):
                    excluded[month].add(period.employee_id)
        attendance_totals = defaultdict(float)
        for month in months:
            for eid, row in ensure_month_attendance(db, month, employee_ids, persist=False).items():
                if row.eligible and eid not in excluded[month]:
                    attendance_totals[eid] += float(row.final_score or 0)
        for employee_id in employee_ids:
            recognition_score = float(recognition_totals.get(employee_id) or 0)
            deduction_score = float(deduction_totals.get(employee_id) or 0)
            attendance_score = float(attendance_totals.get(employee_id) or 0)
            aggregates[employee_id] = {
                "recognition_score": recognition_score,
                "deduction_score": deduction_score,
                "attendance_score": attendance_score,
                "total_score": round(recognition_score + attendance_score - deduction_score, 2),
            }

    result_rows = []
    for employee in employees:
        data = aggregates.get(employee.id, {})
        role = role_map.get(employee.id)
        result_rows.append(
            {
                "employee_id": employee.id,
                "employee_no": employee.employee_no,
                "employee_name": employee.name,
                **({"attraction_name": circle_names.get(employee.attraction_id, "")} if category == "points" else {}),
                "role_name": role.name if role else "未配置",
                "count": int(data.get("count", 0)),
                "uncapped_score": round(float(data.get("uncapped_score", 0)), 2),
                "score": round(float(data.get("score", 0)), 2),
                "recent_date": str(data.get("recent_date") or ""),
                "leave_days": round(float(data.get("leave_days", 0)), 1),
                "charged_days": round(float(data.get("charged_days", 0)), 1),
                **({"registered_days": float(data.get("registered_days", 0))} if category == "absence" else {}),
                "recognition_score": round(float(data.get("recognition_score", 0)), 2),
                "deduction_score": round(float(data.get("deduction_score", 0)), 2),
                "attendance_score": round(float(data.get("attendance_score", 0)), 2),
                "total_score": round(float(data.get("total_score", 0)), 2),
            }
        )

    if category == "overall":
        result_rows.sort(key=lambda row: (-row["total_score"], -row["recognition_score"], row["employee_no"]))
    elif sort_by == "count":
        result_rows.sort(key=lambda row: (-row["count"], -row["score"], row["employee_no"]))
    elif uncapped_ranking:
        result_rows.sort(key=lambda row: (-row["uncapped_score"], -row["count"], row["employee_no"]))
    else:
        result_rows.sort(key=lambda row: (-row["score"], -row["count"], row["employee_no"]))
    for index, row in enumerate(result_rows, start=1):
        row["rank"] = index
    board = {
        "category": category,
        "population": population,
        "subtype_id": subtype_id,
        "subtype_name": subtype_name,
        "uncapped_ranking": uncapped_ranking,
        "sort_by": sort_by,
        "start_date": start_value,
        "end_date": end_value,
        "attraction_id": attraction_id,
        "attraction_name": attraction.name if attraction else "全部景点圈",
        "rows": result_rows,
    }
    if category in {"overall", "absence"}:
        board["attendance_months"] = months
        board["partial_month"] = start.day != 1 or end_iso != month_end(months[-1])
        board["attendance_note"] = (
            "加分、扣分按所选日期统计。全勤分按涉及的自然月整月计入综合分，不按天折算。"
            if category == "overall" else
            "区间天数按日期去重，原单天数保留整笔登记。全勤扣分按匹配月份整月合计，含其他类型和区间外缺勤，不能跨筛选相加。"
        )
    return board if page_size is None else ranking_result(db, board, keyword, page, page_size)


def ranking_result(db, board, keyword, page, page_size):
    """Enrich only visible rows, leaving the shared ranking untouched."""
    result = {**board, **ranked_page(board["rows"], keyword, page, page_size)}
    if not result["rows"] or board["category"] in {"leader", "gsm_leader"}:
        return result
    ids = [r["employee_id"] for r in result["rows"]]
    end = board["end_date"]
    labels = identity_labels(db, ids, end)
    supervisor = board["population"] == "supervisor"
    groups = {} if supervisor else ranking_group_labels(db, ids, end)
    notes = {} if board["category"] == "points" else acting_period_notes(db, ids, board["start_date"], end)
    visible = []
    for row in result["rows"]:
        eid = row["employee_id"]
        visible.append({**row, "role_name": labels.get(eid) or row["role_name"], "acting_note": notes.get(eid, ""),
                        "group_label": "—" if supervisor else groups.get(eid, "未分组")})
    result["rows"] = visible
    return result
