"""Employee master data, employee-number and import endpoints."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from io import BytesIO
import json
from uuid import uuid4
from app.database.connection import read_transaction, reserve_writer, write_transaction
from app.employee_numbers import employee_number, employee_number_aliases
from pathlib import Path
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.v2_auth import V2User, current_user, require_permissions, revalidate_user
from app.v2_crypto import default_initial_password, hash_password
from app.database.connection import get_db
from app.services.management_scopes import synchronize_gsm_management_scope
from app.v2_models import Attraction, Employee, EmployeeAccountChange, EmployeeNumberHistory, EmployeeScoreExclusionPeriod, EmployeeRoleAssignment, Role, UserAccount, UserSession
from app.score_policy import SCORE_EXCLUSION_MODELS
from app.role_constants import FRONTLINE_CODES, LEADER_CODES
from app.services.audit import write_audit
from app.services.identity import base_role_at, duties_at_bulk, role_at
from app.services.employee_commands import EmployeeEditContext, apply_employee_edit
from app.services.employee_status import employee_circle_id
from app.services.employment import restart_employment
from app.v2_watermark import watermark_workbook
from app.excel_export import build_employee_import_template
from app.services import employee_conversions, loa_commands
from app.access_policy import (
    CIRCLE_HR_MANAGED_ROLE_CODES,
    EMPLOYEE_TARGET_PERMISSIONS,
    HR_PERFORMANCE_REGISTER,
    SCOPED_HR_ROLE_CODE,
    ensure_scoped_hr_attraction,
    ensure_scoped_hr_employee,
    scoped_hr_attraction_ids,
)
from app.http_utils import client_ip
from app.organization_queries import employee_payloads, search_employee_targets
from app.month_closure import ensure_month_open
from app.data_cache import invalidate_data_caches
from app.search_utils import like_escaped_pattern
from app.date_utils import parse_iso_date

router = APIRouter()


@router.get("/hr/temporary-recognizers")
def temporary_recognizers(db: Session = Depends(get_db), user: V2User = Depends(require_permissions("HR_MANAGE"))):
    from app.services.temporary_recognition import qualification_overview
    return qualification_overview(db, user)


@router.put("/hr/temporary-recognizers/{employee_id}")
def save_temporary_recognizer(employee_id: int, payload: dict, request: Request,
                              db: Session = Depends(get_db), user: V2User = Depends(require_permissions("HR_MANAGE"))):
    from app.services.temporary_recognition import update_qualification
    try:
        result = update_qualification(db, user, employee_id, payload, client_ip(request))
    except Exception:
        db.rollback()
        raise
    invalidate_data_caches()
    return result

LOA_REGISTRAR_ROLE_CODES = {"ADMIN", "TA_GSM", "GSM", "AM", "OM", "HR_CIRCLE"}


def checked_period_type(user: V2User, value: str) -> str:
    if not isinstance(value, str) or value not in {"LOA", "STA"}:
        raise HTTPException(400, "请选择 LOA 或 STA")
    if user.base_role.code == "ADMIN":
        if not user.delegated(value.lower()):
            raise HTTPException(403, "未开通此登记权限")
        return value
    if value == "STA" and (user.base_role.code != "HR_CIRCLE" or "LOA_REGISTER" not in user.permissions):
        raise HTTPException(403, "仅景点圈HR可以登记或查看STA")
    return value


def ensure_employee_number_change_target(db: Session, user: V2User, employee: Employee, role: Role | None = None) -> Role:
    """Apply the employee-number migration scope without changing org data."""
    if user.role.code not in {SCOPED_HR_ROLE_CODE, "SYSTEM_ADMIN", "ADMIN"}:
        raise HTTPException(403, "仅景点圈HR和最高管理员可以变更员工号")
    target_role = role or role_at(db, employee.id)
    if not target_role:
        raise HTTPException(400, "该员工当前没有有效角色")
    if target_role.code in {"ADMIN", "HR_ADMIN", "HR_CIRCLE", "SYSTEM_ADMIN"}:
        raise HTTPException(403, "HR和最高管理员账号不能在此处变更员工号")
    ensure_scoped_hr_employee(db, user, employee)
    if user.role.code == SCOPED_HR_ROLE_CODE and target_role.code not in CIRCLE_HR_MANAGED_ROLE_CODES:
        raise HTTPException(403, "景点圈HR只能变更本圈CM、TR、TA主管或主管的员工号")
    return target_role


def ensure_hr_role_allowed(user: V2User, role_code: str, label: str = "角色") -> None:
    if "SYSTEM_ADMIN" not in user.permissions and role_code not in CIRCLE_HR_MANAGED_ROLE_CODES:
        raise HTTPException(403, f"景点圈HR只能设置{label}为CM、TR、TA主管或主管")


def employee_payload(db: Session, employee: Employee) -> dict:
    return employee_payloads(db, [employee])[employee.id]


@router.get("/frontline-employees")
def frontline_employees(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    if not ({"EMPLOYEE_ADD", "SICK_REGISTER", "DEDUCTION_ALL", "DEDUCTION_DIRECT"} & user.permissions) and user.role.code != "ADMIN":
        raise HTTPException(403, "没有权限查询CM/TR")
    allowed = scoped_hr_attraction_ids(db, user)
    return search_employee_targets(db, allowed_circles=allowed, limit=500)["items"]


def supervisor_targets(db: Session, user: V2User, usage: str, keyword: str, attraction_id: int | None, limit: int) -> dict:
    """Supervisors that this account may credit or deduct (see ensure_supervisor_target_allowed)."""
    if usage not in {"recognition", "deduction"}:
        raise HTTPException(400, "员工查询用途无效")
    if not ("SUPERVISOR_SCORE" in user.permissions and user.role.code in {"GSM", "TA_GSM"}):
        raise HTTPException(403, "没有为主管登记的权限")
    if not keyword.strip():
        return {"items": [], "total": 0, "limit": max(1, min(limit, 50)), "search_scope": "全部景点圈在职主管（请输入姓名或员工号）"}
    result = search_employee_targets(db, keyword=keyword, attraction_id=attraction_id, limit=200,
                                     role_codes=("SUPERVISOR",), include_intern=usage == "deduction")
    duties = duties_at_bulk(db, [row["id"] for row in result["items"]])
    items = []
    for row in result["items"]:
        duty = (duties.get(row["id"]) or [None])[0]
        # Supervisors acting as TA GSM are scored by nobody else.
        if row["id"] == user.id or (duty and duty.code == "TA_GSM"):
            continue
        items.append({**row, "duty_role_code": duty.code if duty else "", "role_name": f"主管 · 代理{duty.name}" if duty else row["role_name"], "scoring_category": "supervisor"})
    shown = items[: max(1, min(limit, 50))]
    return {"items": shown, "total": len(items), "limit": max(1, min(limit, 50)), "search_scope": "全部景点圈在职主管（不含代理TA GSM期间的主管）"}


@router.get("/employee-targets")
def employee_targets(
    usage: str,
    keyword: str = "",
    attraction_id: int | None = None,
    limit: int = 30,
    db: Session = Depends(get_db),
    user: V2User = Depends(current_user),
    scope: str = "frontline",
):
    if user.base_role.code == "ADMIN":
        feature = {"recognition":"plus","deduction":"minus","circle_transfer":"transfer"}.get(usage,usage)
        if not user.delegated(feature):
            raise HTTPException(403, "无此查询权限")
        if attraction_id is not None:
            ensure_scoped_hr_attraction(db, user, attraction_id)
    if scope == "supervisor":
        return supervisor_targets(db, user, usage, keyword, attraction_id, limit)
    required = EMPLOYEE_TARGET_PERMISSIONS.get(usage)
    if not required:
        raise HTTPException(400, "员工查询用途无效")
    if not (required & user.permissions):
        raise HTTPException(403, "没有对应的员工登记权限")
    if usage == "poc":
        if user.role.code not in {"TA_GSM", "GSM", "AM", "OM", "ADMIN"}:
            raise HTTPException(403, "仅TA GSM、GSM、AM、OM可以查询POC被认可员工")
        value = like_escaped_pattern(employee_number(keyword))
        query = db.query(Employee).join(UserAccount, UserAccount.employee_id == Employee.id).filter(
            Employee.is_active.is_(True), UserAccount.enabled.is_(True),
            or_(Employee.name.like(value, escape="\\"), Employee.employee_no.like(value, escape="\\")),
        )
        if attraction_id is not None:
            query = query.filter(Employee.attraction_id == attraction_id)
        rows = []
        for item in query.order_by(Employee.name, Employee.employee_no).limit(max(1, min(limit, 50)) * 4).all():
            role = role_at(db, item.id)
            if role and role.code in (FRONTLINE_CODES | LEADER_CODES):
                circle = db.get(Attraction, item.attraction_id) if item.attraction_id else None
                rows.append({"id": item.id, "employee_no": item.employee_no, "name": item.name, "role_code": role.code, "role_name": role.name, "attraction_id": item.attraction_id, "attraction_name": circle.name if circle else "", "group_id": None, "group_name": ""})
        return {"items": rows[:max(1, min(limit, 50))], "total": len(rows), "limit": max(1, min(limit, 50))}
    if usage in {"loa", "sta"}:
        period_type = checked_period_type(user, usage.upper())
        # LOA registration deliberately permits its three authorized roles to
        # locate every active employee.  This expands lookup only, not any
        # other HR management scope.
        if user.role.code not in LOA_REGISTRAR_ROLE_CODES:
            raise HTTPException(403, "仅TA GSM、GSM、AM、OM、景点圈HR可以登记LOA")
        if not keyword.strip():
            return {"items": [], "total": 0, "limit": max(1, min(limit, 50)), "search_scope": "全部在职员工（请输入姓名或员工号）"}
        value = like_escaped_pattern(employee_number(keyword))
        query = db.query(Employee).filter(
            Employee.is_active.is_(True),
            or_(Employee.name.like(value, escape="\\"), Employee.employee_no.like(value, escape="\\")),
        )
        if attraction_id is not None:
            query = query.filter(Employee.attraction_id == attraction_id)
        if (period_type == "STA" or user.base_role.code == "ADMIN") and scoped_hr_attraction_ids(db, user) is not None:
            query = query.filter(Employee.attraction_id.in_(scoped_hr_attraction_ids(db, user) or set()))
        model = SCORE_EXCLUSION_MODELS[period_type]
        rows = []
        for item in query.order_by(Employee.name, Employee.employee_no).limit(max(1, min(limit, 50)) * 2).all():
            role = role_at(db, item.id)
            if role and role.code == "ADMIN":
                continue
            circle = db.get(Attraction, item.attraction_id) if item.attraction_id else None
            active_loa = (
                db.query(model)
                .filter(
                    model.employee_id == item.id,
                    model.status == "active",
                    or_(model.ends_on.is_(None), model.ends_on >= date.today().isoformat()),
                )
                .order_by(model.starts_on.desc(), model.id.desc())
                .first()
            )
            rows.append({"id": item.id, "employee_no": item.employee_no, "name": item.name, "role_code": role.code if role else "", "role_name": role.name if role else "未分配角色", "attraction_id": item.attraction_id, "attraction_name": circle.name if circle else "", "group_id": None, "group_name": "", "loa_active": bool(active_loa), "loa_period_id": active_loa.id if active_loa else None, "loa_starts_on": active_loa.starts_on if active_loa else "", "loa_ends_on": active_loa.ends_on if active_loa else ""})
        return {"items": rows[:max(1, min(limit, 50))], "total": len(rows), "limit": max(1, min(limit, 50)), "search_scope": "全部在职员工"}
    # Deduction/absence target searches are intentionally keyword-only for
    # cross-circle managers.  TA主管 retains its home-circle boundary, while
    # 主管、TA GSM、GSM may locate active CM/TR across all circles.
    cross_circle_performance = usage in {"recognition", "deduction"} and HR_PERFORMANCE_REGISTER in user.permissions
    global_target_search = cross_circle_performance or (
        usage in {"deduction", "attendance"} and user.role.code in {"SUPERVISOR", "TA_GSM", "GSM"}
    )
    if global_target_search and not keyword.strip():
        return {"items": [], "total": 0, "limit": max(1, min(limit, 50)), "search_scope": "全部景点圈在职CM/TR（请输入姓名或员工号）"}
    if user.role.code == "TA_SUPERVISOR" and usage in {"deduction", "attendance"}:
        attraction_id = user.employee.attraction_id
    if attraction_id is not None:
        circle = db.get(Attraction, attraction_id)
        if not circle or not circle.active or not circle.employee_circle:
            raise HTTPException(400, "请选择有效员工景点圈")
    elif not global_target_search and user.base_role.code != "ADMIN":
        allowed = scoped_hr_attraction_ids(db, user)
        attraction_id = next(iter(allowed)) if allowed else None
    if not global_target_search and user.base_role.code != "ADMIN":
        ensure_scoped_hr_attraction(db, user, attraction_id)
    result = search_employee_targets(
        db,
        keyword=keyword,
        attraction_id=attraction_id,
        limit=max(1, min(limit, 50)),
        include_intern=usage == "deduction",
        require_active_circle=cross_circle_performance,
        allowed_circles=user.admin_circles if user.base_role.code == "ADMIN" else None,
        include_pinyin=usage in {"recognition", "deduction", "attendance"} and scope == "frontline",
    )
    result["search_scope"] = "全部景点圈在职CM/TR（请输入姓名或员工号）" if global_target_search else "本景点圈在职CM/TR"
    return result


def loa_period_payload(row: EmployeeScoreExclusionPeriod, employee: Employee | None = None) -> dict:
    return {
        "id": row.id,
        "period_type": row.period_type,
        "employee_id": row.employee_id,
        "employee_no": employee.employee_no if employee else "",
        "employee_name": employee.name if employee else "",
        "starts_on": row.starts_on,
        "ends_on": row.ends_on or "",
        "note": row.note or "",
        "status": row.status,
        "created_by_name": row.created_by_name,
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else "",
    }


def loa_today() -> date:
    """Indirection so tests can pin the "today" used by the open-LOA horizon."""
    return date.today()


def _list_score_periods(db: Session, user: V2User, month: str | None, period_type: str):
    checked_period_type(user, period_type)
    model = SCORE_EXCLUSION_MODELS[period_type]
    query = db.query(model).filter(model.status != "cancelled")
    if (period_type == "STA" or user.base_role.code == "ADMIN") and scoped_hr_attraction_ids(db, user) is not None:
        query = query.join(Employee, Employee.id == model.employee_id).filter(
            Employee.attraction_id.in_(scoped_hr_attraction_ids(db, user) or set()))
    if month:
        start = parse_iso_date(f"{month}-01", "月份")
        finish = start.replace(day=28) + timedelta(days=4)
        finish -= timedelta(days=finish.day)
        query = query.filter(model.starts_on <= finish.isoformat(), or_(model.ends_on.is_(None), model.ends_on >= start.isoformat()))
    rows = query.order_by(model.starts_on.desc(), model.id.desc()).limit(200).all()
    employees = {row.id: row for row in db.query(Employee).filter(Employee.id.in_({row.employee_id for row in rows})).all()} if rows else {}
    return {"items": [loa_period_payload(row, employees.get(row.employee_id)) for row in rows]}


@router.get("/loa-periods")
def list_loa_periods(month: str | None = None, db: Session = Depends(get_db),
                     user: V2User = Depends(require_permissions("LOA_REGISTER")), period_type: str = "LOA"):
    if period_type != "LOA":
        raise HTTPException(409, "登记入口已更新，请刷新页面")
    return _list_score_periods(db, user, month, "LOA")


@router.get("/sta-periods")
def list_sta_periods(month: str | None = None, db: Session = Depends(get_db),
                     user: V2User = Depends(require_permissions("LOA_REGISTER"))):
    return _list_score_periods(db, user, month, "STA")


def _score_period_target(db, user, employee_id, kind, *, require_active=True):
    if user.role.code not in LOA_REGISTRAR_ROLE_CODES:
        raise HTTPException(403, "当前角色没有登记权限")
    employee = db.get(Employee, employee_id)
    if not employee or (require_active and not employee.is_active):
        raise HTTPException(400, "请选择在职员工")
    role = base_role_at(db, employee.id)
    if role and role.code == "ADMIN":
        raise HTTPException(403, "ADMIN 不参与考勤")
    if kind == "STA" or user.base_role.code == "ADMIN":
        ensure_scoped_hr_employee(db, user, employee)
    if employee.id == user.id:
        raise HTTPException(403, f"不能操作本人的{kind}")
    return employee


def _save_score_period(db, user, request, employee, change, action, before=None, reason=None):
    row = change.period
    loa_commands.recalculate_changed_months(db, employee, change.changed_months)
    write_audit(db, user.employee, action, f"employee_{row.period_type.lower()}_period", row.id,
                before=before, after=loa_period_payload(row, employee), reason=reason, ip_address=client_ip(request))
    db.commit()
    invalidate_data_caches()
    return {"ok": True, "record": loa_period_payload(row, employee), "excluded_months": list(change.excluded_months),
            "completed": bool(row.ends_on)}


def _create_score_period(payload, request, db, user, kind):
    checked_period_type(user, kind)
    if payload.get("period_type", kind) != kind or payload.get("expected_period_id") is not None:
        raise HTTPException(409, "登记入口已更新，请刷新页面")
    try:
        employee_id = int(payload.get("employee_id") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "请选择员工") from exc
    employee = _score_period_target(db, user, employee_id, kind)
    starts_on = parse_iso_date(str(payload.get("starts_on") or ""), f"{kind}进入日期")
    ends_value = str(payload.get("ends_on") or "").strip()
    ends_on = parse_iso_date(ends_value, f"{kind}结束日期") if ends_value else None
    if loa_commands.current_open_period(db, employee.id, kind):
        raise HTTPException(409, f"该员工已有进行中的{kind}登记，请刷新后从原记录补登记结束")
    action = f"登记{kind}"
    change = loa_commands.create_period(
        db, employee, starts_on, ends_on, actor_id=user.id, actor_name=user.name,
        note=str(payload.get("note") or "").strip() or None,
        today=loa_today(), gate=ensure_month_open, operation=action, period_type=kind,
    )
    return _save_score_period(db, user, request, employee, change, action)


@router.post("/loa-periods")
def create_loa_period(payload: dict, request: Request, db: Session = Depends(get_db),
                      user: V2User = Depends(require_permissions("LOA_REGISTER"))):
    with write_transaction(db):
        return _create_score_period(payload, request, db, user, "LOA")


@router.post("/sta-periods")
def create_sta_period(payload: dict, request: Request, db: Session = Depends(get_db),
                      user: V2User = Depends(require_permissions("LOA_REGISTER"))):
    with write_transaction(db):
        return _create_score_period(payload, request, db, revalidate_user(db, request), "STA")


def _get_score_period(db, user, period_id, kind, *, ending=False):
    checked_period_type(user, kind)
    row = db.get(SCORE_EXCLUSION_MODELS[kind], period_id)
    if ending and (not row or row.status != "active" or row.ends_on):
        raise HTTPException(409, "登记状态已变化，请刷新后再操作")
    if not row or row.status == "cancelled":
        raise HTTPException(404, f"{kind}记录不存在或已撤销")
    employee = _score_period_target(db, user, row.employee_id, kind, require_active=False)
    return row, employee


def _end_score_period(period_id, payload, request, db, user, kind):
    row, employee = _get_score_period(db, user, period_id, kind, ending=True)
    ends_on = parse_iso_date(str(payload.get("ends_on") or ""), f"{kind}结束日期")
    before = loa_period_payload(row, employee)
    action = f"登记{kind}结束"
    change = loa_commands.close_period(
        db, employee, row, ends_on, actor_id=user.id, actor_name=user.name,
        today=loa_today(), gate=ensure_month_open, operation=action,
        note=str(payload.get("note") or "").strip() or None,
    )
    return _save_score_period(db, user, request, employee, change, action, before=before)


@router.post("/loa-periods/{period_id}/end")
def end_loa_period(period_id: int, payload: dict, request: Request, db: Session = Depends(get_db),
                   user: V2User = Depends(require_permissions("LOA_REGISTER"))):
    with write_transaction(db):
        return _end_score_period(period_id, payload, request, db, user, "LOA")


@router.post("/sta-periods/{period_id}/end")
def end_sta_period(period_id: int, payload: dict, request: Request, db: Session = Depends(get_db),
                   user: V2User = Depends(require_permissions("LOA_REGISTER"))):
    with write_transaction(db):
        return _end_score_period(period_id, payload, request, db, revalidate_user(db, request), "STA")


def _cancel_score_period(period_id, payload, request, db, user, kind):
    row, employee = _get_score_period(db, user, period_id, kind)
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(400, "请填写撤销原因")
    before = loa_period_payload(row, employee)
    action = f"撤销{kind}"
    change = loa_commands.cancel_period(db, employee, row, today=loa_today(), gate=ensure_month_open,
                                        reason=reason, operation=action)
    return _save_score_period(db, user, request, employee, change, action, before=before, reason=reason)


@router.delete("/loa-periods/{period_id}")
def cancel_loa_period(period_id: int, payload: dict, request: Request, db: Session = Depends(get_db),
                      user: V2User = Depends(require_permissions("LOA_REGISTER"))):
    with write_transaction(db):
        return _cancel_score_period(period_id, payload, request, db, user, "LOA")


@router.delete("/sta-periods/{period_id}")
def cancel_sta_period(period_id: int, payload: dict, request: Request, db: Session = Depends(get_db),
                      user: V2User = Depends(require_permissions("LOA_REGISTER"))):
    with write_transaction(db):
        return _cancel_score_period(period_id, payload, request, db, revalidate_user(db, request), "STA")


@router.get("/hr/employees")
def hr_employees(db: Session = Depends(get_db), user: V2User = Depends(require_permissions("HR_MANAGE"))):
    allowed_attractions = scoped_hr_attraction_ids(db, user)
    employee_query = db.query(Employee)
    if allowed_attractions is not None:
        employee_query = employee_query.filter(Employee.attraction_id.in_(allowed_attractions))
    employees = employee_query.order_by(Employee.employee_no).all()
    payloads = employee_payloads(db, employees)
    return [payloads[employee.id] for employee in employees]


@router.get("/hr/import-template")
def employee_import_template(db: Session = Depends(get_db), user: V2User = Depends(require_permissions("HR_MANAGE"))):
    wb = build_employee_import_template()
    watermark_workbook(wb, user.employee.employee_no)
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    write_audit(db, user.employee, "下载员工导入模板", "employee_import_template", None)
    db.commit()
    return StreamingResponse(output, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": 'attachment; filename="employee_import_template_v3.xlsx"'})


@router.post("/hr/import-employees")
async def import_employees(request: Request, workbook: UploadFile = File(...), preview: bool = Form(False),
                           skip_existing: bool = Form(False), expected_digest: str = Form(''), decisions: str = Form(''),
                           db: Session = Depends(get_db), user: V2User = Depends(require_permissions("HR_MANAGE"))):
    from app.services.employee_import import preflight
    from app.services.employee_types import expire_accounts, business_today
    if Path(workbook.filename or "").suffix.lower() != ".xlsx":
        raise HTTPException(400, "请上传xlsx文件")
    content = await workbook.read(5 * 1024 * 1024 + 1)
    if not content or len(content) > 5 * 1024 * 1024:
        raise HTTPException(400, "导入文件不能为空且不能超过5MB")
    try:
        if not preview:
            reserve_writer(db)
        if not preview and user.role.code == "ADMIN":
            user = revalidate_user(db, request)
        allowed = scoped_hr_attraction_ids(db, user)
        roles = {r.code:r for r in db.query(Role).all()}
        allowed_roles = (set(roles) - {"ADMIN"}) if "SYSTEM_ADMIN" in user.permissions else CIRCLE_HR_MANAGED_ROLE_CODES
        try:
            selections=json.loads(decisions) if decisions else None
        except (ValueError,TypeError) as exc:
            raise HTTPException(400,'导入选择格式不正确') from exc
        if decisions and selections is None:raise HTTPException(400,'导入选择必须为逐行选择列表')
        batch = preflight(db,user,content,allowed,allowed_roles,selections)
        report = {k:v for k,v in batch.items() if k!='rows'}
        if preview:
            return {"ok":True,"preview":True,"created":0,**report}
        if expected_digest and expected_digest!=batch['digest']:
            raise HTTPException(409,'文件、员工名单或日期已变化，请重新预检后确认')
        if batch['duplicates'] and (not expected_digest or selections is None and not skip_existing):
            raise HTTPException(409,'员工已存在，请先预检并明确选择覆盖或跳过')
        if batch['expired'] and not expected_digest:
            raise HTTPException(409,'包含实习已到期人员，请先预检并确认创建为停用状态')
        for row in batch['rows']:
            employee=Employee(employee_no=row['employee_no'],name=row['name'],attraction_id=row['attraction_id'],
                is_active=True,hired_on=business_today().isoformat(),employee_type=row['employee_type'],internship_ends_on=row['internship_ends_on'])
            db.add(employee);db.flush()
            from app.rotation.temporary import adopt
            adopt(db,employee)
            db.add(EmployeeRoleAssignment(employee_id=employee.id,role_id=roles[row['role_code']].id,
                starts_on=business_today().isoformat(),assignment_type='permanent',status='active',reason='HR Excel导入',created_by=user.id))
            db.add(UserAccount(employee_id=employee.id,login_account=employee.employee_no,
                password_hash=hash_password(default_initial_password(employee.employee_no)),enabled=True,
                must_change_password=True,credential_initialized=True))
            synchronize_gsm_management_scope(db,employee,row['role_code'])
        import_batch_id = uuid4().hex
        for row in batch['updates']:
            employee=db.get(Employee,row['employee_id'])
            for key,value in row['after'].items():
                setattr(employee,key,value)
            write_audit(db,user.employee,'Excel更新员工','employee',employee.id,
                        before=row['before'],after={**row['after'], '_import_batch_id': import_batch_id},
                        reason=f"Excel导入第{row['row']}行：明确选择覆盖；角色与景点圈不变",ip_address=client_ip(request))
        db.flush()
        for row in batch['rows']:
            employee=db.query(Employee).filter_by(employee_no=row['employee_no']).one()
            expire_accounts(db,employee.id)
        for row in batch['updates']:
            expire_accounts(db,row['employee_id'])
        write_audit(db,user.employee,'Excel导入员工','employee_import',after={'created':len(batch['rows']),
            'updated':len(batch['updates']),'renamed':batch['would_rename'],'skipped':batch['would_skip'],'unchanged':batch['unchanged'],'expired':len(batch['expired']),'filename':workbook.filename,'_import_batch_id':import_batch_id},ip_address=client_ip(request))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409,'员工号刚刚已被注册，请重新预检') from exc
    except Exception:
        db.rollback()
        raise
    invalidate_data_caches()
    return {'ok':True,'created':len(batch['rows']),'updated':len(batch['updates']),'renamed':batch['would_rename'],'skipped':batch['would_skip'],**report}


@router.post("/hr/employees")
def create_employee(payload: dict, request: Request, db: Session = Depends(get_db), user: V2User = Depends(require_permissions("HR_MANAGE"))):
    try:
        reserve_writer(db)
        if user.role.code == "ADMIN":
            user = revalidate_user(db, request)
        return _create_employee(payload, request, db, user)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "该员工号刚刚已被注册，请刷新后确认") from exc
    except Exception:
        db.rollback()
        raise


def _create_employee(payload: dict, request: Request, db: Session, user: V2User):
    from app.services.employee_types import normalize as normalize_type, expire_accounts
    employee_type, internship_ends_on = normalize_type(payload.get('employee_type'), payload.get('internship_ends_on'))
    employee_no = employee_number(payload.get("employee_no"))
    name = str(payload.get("name") or "").strip()
    role = db.query(Role).filter(Role.code == str(payload.get("role_code") or "")).first()
    if not employee_no or not name or not role:
        raise HTTPException(400, "员工号、姓名和角色必填")
    if len(employee_no) != 7 or not employee_no.isascii() or not employee_no.isdigit():
        raise HTTPException(400, "员工号必须为7位纯数字")
    if role.code == "ADMIN":
        from app.routers.admin_accounts import highest
        highest(user)
        if payload.get("ends_on") or payload.get("starts_on") or payload.get("return_role_code"):
            raise HTTPException(400, "ADMIN 只能按当日永久本职创建")
    ensure_hr_role_allowed(user, role.code)
    aliases = employee_number_aliases(employee_no)
    existing = db.query(Employee).filter(Employee.employee_no.in_(aliases)).first()
    if db.query(UserAccount).filter(UserAccount.login_account.in_(aliases)).first() or (existing and not existing.account_deleted_at):
        raise HTTPException(400, "该员工号已存在，不能重复创建账号")
    attraction_id = employee_circle_id(db, payload.get("attraction_id"))
    ensure_scoped_hr_attraction(db, user, attraction_id)
    from app.rotation.temporary import pending, adopt
    temporary = pending(db,employee_no,name,attraction_id)
    if temporary and role.code == "ADMIN":
        raise HTTPException(409, "该工号仍有轮岗身份，请先处理班表")
    rehire = bool(existing)
    reviewed = payload.get("identity_review")
    if not rehire:
        review = employee_conversions.creation_review(db, user, payload)
        if (review["candidates"] or reviewed is not None) and reviewed != review["digest"]:
            raise HTTPException(409, {"message": "请先核对同名员工，确认是不同人员后再创建", "code": "employee_identity_review"})
    previous_deleted_at = None
    if existing:
        ensure_scoped_hr_employee(db, user, existing)
        old_role = role_at(db, existing.id)
        if old_role:
            ensure_hr_role_allowed(user, old_role.code)
        if db.query(UserAccount).filter(UserAccount.employee_id == existing.id).first():
            raise HTTPException(409, "该历史档案仍有关联账号，请先核对")
        if name != existing.name:
            raise HTTPException(409, "该工号属于已删除档案，但姓名不一致，请核对是否为同一人员")
        if role.code in {"TA_SUPERVISOR", "TA_GSM"}:
            raise HTTPException(400, "重新入职请先选择本职，注册后再设置代理职务")
        starts_on = parse_iso_date(str(payload.get("starts_on") or payload.get("hired_on") or date.today().isoformat()), "入职日期").isoformat()
        if starts_on != date.today().isoformat():
            raise HTTPException(400, "重新注册以本次入职当天生效，请使用今天的入职日期")
        ensure_month_open(db, starts_on[:7], existing.attraction_id, "重新入职注册")
        ensure_month_open(db, starts_on[:7], attraction_id, "重新入职注册")
        previous_deleted_at = existing.account_deleted_at.isoformat()
        cancelled_qualifications = restart_employment(db, existing, attraction_id, starts_on, actor_id=user.id)
        employee = existing
    else:
        starts_on = str(payload.get("starts_on") or date.today().isoformat())
        employee = Employee(employee_no=employee_no, name=name, attraction_id=attraction_id, is_active=True, hired_on=str(payload.get("hired_on") or date.today().isoformat()))
        db.add(employee)
    employee.employee_type = employee_type
    employee.internship_ends_on = internship_ends_on
    db.flush()
    adopt(db,employee)
    ends_on = str(payload.get("ends_on") or "").strip() or None
    return_role = db.query(Role).filter(Role.code == str(payload.get("return_role_code") or "")).first() if ends_on else None
    if ends_on:
        if return_role and return_role.code == "ADMIN":
            raise HTTPException(403, "不能自动恢复为 ADMIN")
        if not return_role:
            raise HTTPException(400, "临时角色必须选择有效的到期恢复角色")
        ensure_hr_role_allowed(user, return_role.code, "到期恢复角色")
    db.add(
        EmployeeRoleAssignment(
            employee_id=employee.id,
            role_id=role.id,
            starts_on=starts_on,
            ends_on=ends_on,
            assignment_type="temporary" if ends_on else "permanent",
            return_role_id=return_role.id if return_role else None,
            status="active",
            reason="HR重新入职注册" if rehire else "HR新建员工",
            created_by=user.id,
        )
    )
    db.flush()
    synchronize_gsm_management_scope(db, employee, role.code)
    requested_password = str(payload.get("password") or "").strip()
    # New accounts use the employee-number suffix by default. The user must
    # change it on the first successful login; HR may still explicitly provide
    # a different initial password when needed.
    temporary_password = requested_password or default_initial_password(employee_no)
    account = UserAccount(
            employee_id=employee.id,
            login_account=employee_no,
            password_hash=hash_password(temporary_password),
            enabled=True,
            must_change_password=True,
            credential_initialized=True,
    )
    db.add(account)
    db.flush()
    if role.code == "ADMIN":
        from app.routers.admin_accounts import provision
        provision(db, request, user, employee, payload)
    expire_accounts(db, employee.id)
    write_audit(db, user.employee, "重新入职注册" if rehire else "新建员工", "employee", employee.id,
                before={"previous_deleted_at": previous_deleted_at} if rehire else None,
                after={"employee_no": employee_no, "role": role.name, "rehired": rehire, "history_retained": True,
                       'employee_type': employee_type, 'internship_ends_on': internship_ends_on,
                       **({'cancelled_temporary_recognizer_dates': cancelled_qualifications} if rehire else {})}, ip_address=client_ip(request))
    change = None
    if not rehire and not temporary and employee_conversions.allowed_target(db, user, employee):
        change = employee_conversions.save_change(db, employee, account, kind="creation", old_no=None)
    db.commit()
    invalidate_data_caches()
    return {
        "ok": True,
        "employee": employee_payload(db, employee),
        "temporary_password": temporary_password,
        "must_change_password": True,
        "rehired": rehire,
        "account_change_id": change.id if change else None,
    }


@router.post("/hr/employee-account-changes/review")
def review_employee_account_change(payload: dict, db: Session = Depends(get_db),
                                   user: V2User = Depends(require_permissions("HR_MANAGE"))):
    with read_transaction(db):
        if payload.get("employee_id") is None:
            return employee_conversions.creation_review(db, user, payload)
        return employee_conversions.conversion_review(db, user, payload)[0]


@router.post("/hr/employee-account-changes")
def convert_intern(payload: dict, request: Request, db: Session = Depends(get_db),
                   user: V2User = Depends(require_permissions("HR_MANAGE"))):
    try:
        with write_transaction(db):
            change = employee_conversions.commit_conversion(db, user, payload, client_ip(request))
            result = employee_conversions.change_payload(change)
            db.commit()
    except IntegrityError as exc:
        raise HTTPException(409, "员工号或档案已发生变化，请重新核对") from exc
    invalidate_data_caches()
    return result


@router.get("/hr/employee-account-changes")
def list_employee_account_changes(before_id: int | None = None, db: Session = Depends(get_db),
                                  user: V2User = Depends(require_permissions("HR_MANAGE"))):
    model = EmployeeAccountChange
    query = db.query(model)
    allowed = scoped_hr_attraction_ids(db, user)
    if allowed is not None:
        query = query.filter(model.attraction_id.in_(allowed))
    elif user.role.code not in {"HR_ADMIN", "SYSTEM_ADMIN", "ADMIN"}:
        return {"items": []}
    if user.role.code == "HR_ADMIN":
        query = query.filter(model.kind == "creation")
    if before_id is not None:
        query = query.filter(model.id < before_id)
    rows = query.order_by(model.id.desc()).limit(51).all()
    items = []
    for row in rows[:50]:
        employee = db.get(Employee, row.employee_id)
        if employee and employee_conversions.allowed_target(db, user, employee):
            items.append(employee_conversions.change_payload(row))
    return {"items": items, "next_before_id": rows[49].id if len(rows) > 50 else None}


@router.post("/hr/employee-account-changes/{change_id}/undo")
def undo_employee_account_change(change_id: int, payload: dict, request: Request, db: Session = Depends(get_db),
                                  user: V2User = Depends(require_permissions("HR_MANAGE"))):
    reason = str(payload.get("reason") or "").strip()
    if not reason or len(reason) > 300:
        raise HTTPException(400, "请填写300字以内的撤销原因")
    try:
        with write_transaction(db):
            change = db.get(EmployeeAccountChange, change_id)
            if not change:
                raise HTTPException(404, "找不到可撤销的操作")
            employee_conversions.undo_change(db, user, change, reason, client_ip(request))
            result = employee_conversions.change_payload(change)
            db.commit()
    except IntegrityError as exc:
        raise HTTPException(409, "工号已被其他档案占用，撤销未生效") from exc
    invalidate_data_caches()
    return result


@router.get("/hr/employee-number-targets")
def employee_number_targets(
    keyword: str = "",
    limit: int = 30,
    db: Session = Depends(get_db),
    user: V2User = Depends(require_permissions("HR_MANAGE")),
):
    """Search current or historic employee numbers without exposing HR accounts."""
    if user.role.code not in {SCOPED_HR_ROLE_CODE, "SYSTEM_ADMIN", "ADMIN"}:
        raise HTTPException(403, "仅景点圈HR和最高管理员可以变更员工号")
    normalized = employee_number(keyword)
    if not normalized:
        return {"items": [], "total": 0}
    escaped = normalized.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    pattern = f"%{escaped}%"
    candidate_rows = (
        db.query(Employee, EmployeeNumberHistory.old_employee_no)
        .join(UserAccount, UserAccount.employee_id == Employee.id)
        .outerjoin(EmployeeNumberHistory, EmployeeNumberHistory.employee_id == Employee.id)
        .filter(
            or_(
                Employee.employee_no.like(pattern, escape="!"),
                Employee.name.like(pattern, escape="!"),
                EmployeeNumberHistory.old_employee_no.like(pattern, escape="!"),
            )
        )
        .order_by(Employee.name, Employee.employee_no, EmployeeNumberHistory.id.desc())
        .limit(max(1, min(int(limit or 30) * 3, 150)))
        .all()
    )
    items: list[dict] = []
    seen: set[int] = set()
    for employee, matched_old_number in candidate_rows:
        if employee.id in seen:
            continue
        role = role_at(db, employee.id)
        try:
            ensure_employee_number_change_target(db, user, employee, role)
        except HTTPException:
            continue
        seen.add(employee.id)
        items.append(
            {
                "id": employee.id,
                "employee_no": employee.employee_no,
                "name": employee.name,
                "role_code": role.code,
                "role_name": role.name,
                "attraction_name": employee.attraction.name if employee.attraction else "未分配景点圈",
                "matched_historical_no": matched_old_number or "",
            }
        )
        if len(items) >= max(1, min(int(limit or 30), 50)):
            break
    return {"items": items, "total": len(items)}


@router.post("/hr/employees/{employee_id}/employee-number")
def change_employee_number(
    employee_id: int,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: V2User = Depends(require_permissions("HR_MANAGE")),
):
    """Migrate a login number while preserving the employee primary key and all records."""
    employee = db.get(Employee, employee_id)
    if not employee:
        raise HTTPException(404, "员工不存在")
    role = ensure_employee_number_change_target(db, user, employee)
    new_employee_no = employee_number(payload.get("new_employee_no"))
    reason = str(payload.get("reason") or "").strip()
    reset_password = bool(payload.get("reset_password"))
    if len(new_employee_no) != 7 or not new_employee_no.isascii() or not new_employee_no.isdigit():
        raise HTTPException(400, "新员工号必须为7位纯数字")
    if not reason:
        raise HTTPException(400, "请填写员工号变更原因")
    if len(reason) > 300:
        raise HTTPException(400, "员工号变更原因不能超过300个字符")
    old_employee_no = employee.employee_no
    if new_employee_no == old_employee_no:
        return {"ok": True, "unchanged": True, "employee_id": employee.id, "employee_no": employee.employee_no}
    collision = db.query(Employee).filter(Employee.employee_no.in_(employee_number_aliases(new_employee_no)), Employee.id != employee.id).first()
    account = db.query(UserAccount).filter(UserAccount.employee_id == employee.id).first()
    login_collision = db.query(UserAccount).filter(UserAccount.login_account.in_(employee_number_aliases(new_employee_no))).first()
    if collision or (login_collision and (not account or login_collision.id != account.id)):
        raise HTTPException(400, "新员工号已存在，不能合并或重复创建账号")
    if not account:
        raise HTTPException(400, "该员工尚未开通登录账号")
    before = {"employee_no": old_employee_no, "login_account": account.login_account, "role": role.name}
    employee.employee_no = new_employee_no
    employee.updated_at = datetime.now()
    account.login_account = new_employee_no
    account.failed_attempts = 0
    account.locked_until = None
    if reset_password:
        account.password_hash = hash_password(default_initial_password(new_employee_no))
        account.must_change_password = True
        account.credential_initialized = True
        account.password_changed_at = None
    employee_conversions.number_history(db, employee, old_employee_no, new_employee_no, user, reason, effective_on=date.today().isoformat())
    revoked_sessions = employee_conversions.revoke_sessions(db, account)
    write_audit(
        db,
        user.employee,
        "变更员工号",
        "employee_number_change",
        employee.id,
        before=before,
        after={
            "employee_no": new_employee_no,
            "login_account": new_employee_no,
            "role": role.name,
            "password_reset": reset_password,
            "sessions_revoked": int(revoked_sessions),
        },
        reason=reason,
        ip_address=client_ip(request),
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(400, "新员工号已存在，不能合并或重复创建账号")
    invalidate_data_caches()
    return {
        "ok": True,
        "unchanged": False,
        "employee_id": employee.id,
        "old_employee_no": old_employee_no,
        "employee_no": new_employee_no,
        "sessions_revoked": int(revoked_sessions),
        "must_change_password": bool(account.must_change_password),
        "password_reset": reset_password,
    }


@router.put("/hr/employees/{employee_id}")
def update_employee(employee_id: int, payload: dict, request: Request, db: Session = Depends(get_db), user: V2User = Depends(require_permissions("HR_MANAGE"))):
    try:
        reserve_writer(db)
        if user.role.code == "ADMIN":
            user = revalidate_user(db, request)
        result = _update_employee(employee_id, payload, request, db, user)
    except Exception:
        # LOA and the surrounding employee/account/group changes are one unit.
        db.rollback()
        raise
    invalidate_data_caches()
    return result


def _update_employee(employee_id: int, payload: dict, request: Request, db: Session, user: V2User):
    employee = db.get(Employee, employee_id)
    if not employee:
        raise HTTPException(404, "员工不存在")
    ensure_scoped_hr_employee(db, user, employee)
    existing_role = role_at(db, employee.id)
    existing_base_role = base_role_at(db, employee.id)
    if existing_base_role and existing_base_role.code == "ADMIN":
        raise HTTPException(403, "请在景点圈HR账号中管理 ADMIN")
    if user.base_role.code == "ADMIN":
        if not existing_base_role or existing_base_role.code not in CIRCLE_HR_MANAGED_ROLE_CODES:
            raise HTTPException(403, "不可修改管理账号")
        allowed = {"reason"}
        if user.delegated("edit"):
            allowed.update(("name", "role_code", "role_ends_on", "return_role_code", "employee_type", "internship_ends_on", "attraction_id"))
        if user.delegated("groups"):
            allowed.add("group_id")
        if user.delegated("status"):
            allowed.update(("account_enabled", "employment_status", "is_active"))
        if user.delegated("loa"):
            allowed.add("loa_start_date")
        if payload.get("employment_status") and not user.delegated("loa") and (
                payload.get("employment_status") == "loa" or loa_commands.current_open_period(db, employee.id)):
            raise HTTPException(403, "未获得 LOA 登记权限")
        if set(payload) - allowed:
            raise HTTPException(403, "包含未授权的员工修改项")
    if payload.get("role_code") == "ADMIN":
        from app.routers.admin_accounts import provision
        from app.access_policy import REGULAR_ACCOUNT_ROLE_CODES
        if not existing_base_role or existing_base_role.code not in REGULAR_ACCOUNT_ROLE_CODES or payload.get("role_ends_on"):
            raise HTTPException(403, "仅常规员工可转换为 ADMIN 本职")
        if any(loa_commands.current_open_period(db, employee.id, kind) for kind in ("LOA","STA")):
            raise HTTPException(409, "请先核对未结束的 LOA 或 STA，再转换 ADMIN")
        if payload.get("employment_status", "active") != "active" or payload.get("is_active") is False:
            raise HTTPException(400, "请先确认员工在职状态")
        provision(db, request, user, employee, payload, conversion=True)
        payload = dict(payload, group_id=None)
    if existing_role and existing_role.code not in CIRCLE_HR_MANAGED_ROLE_CODES and "SYSTEM_ADMIN" not in user.permissions:
        raise HTTPException(403, "景点圈HR只能编辑LEAD及以下员工")
    before = employee_payload(db, employee)
    context = EmployeeEditContext(
        db=db, employee=employee, payload=payload, user=user,
        existing_role=existing_role, existing_base_role=existing_base_role,
        today=date.today(), loa_today=loa_today(), month_gate=ensure_month_open,
        ip_address=client_ip(request),
    )
    warnings = apply_employee_edit(context)
    write_audit(
        db, user.employee, "修改员工", "employee", employee.id,
        before=before, after=employee_payload(db, employee),
        reason=str(payload.get("reason") or ""), ip_address=client_ip(request),
    )
    db.commit()
    return {"ok": True, "warnings": warnings}
