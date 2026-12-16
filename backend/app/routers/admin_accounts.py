"""Highest administrator only. All grant changes share the account transaction."""
import json
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Request

from app.admin_policy import validate
from app.database.connection import get_db, reserve_writer
from app.data_cache import invalidate_data_caches
from app.http_utils import client_ip
from app.services.audit import write_audit
from app.services.identity import base_role_at
from app.v2_auth import current_user
from app.v2_crypto import hash_password
from app.v2_models import AdminGrant, Attraction, Employee, UserAccount, UserSession

router = APIRouter(prefix="/admin/delegated-accounts")


def highest(user=Depends(current_user)):
    if user.base_role.code != "SYSTEM_ADMIN" or user.role.code != "SYSTEM_ADMIN" or "SYSTEM_ADMIN" not in user.permissions:
        raise HTTPException(403, "仅最高管理员可管理 ADMIN")
    return user


def details(row, employee, account):
    return dict(id=employee.id, name=employee.name, employee_no=employee.employee_no,
                features=json.loads(row.features), circles=json.loads(row.circles),
                revision=row.revision, enabled=account.enabled)


def revoke_sessions(db, account):
    db.query(UserSession).filter_by(account_id=account.id).delete(synchronize_session=False)


def provision(db, request, user, employee, payload, *, conversion=False):
    highest(user)
    config = validate(db, payload.get("admin_grant"))
    account = db.query(UserAccount).filter_by(employee_id=employee.id).first()
    if (not account or not employee.is_active or account.login_account != employee.employee_no
            or len(employee.employee_no) != 7 or not employee.employee_no.isascii() or not employee.employee_no.isdigit()):
        raise HTTPException(400, "请选择使用员工号登录的在职员工")
    from app.v2_models import EmployeeActingDuty, EmployeeRoleAssignment, CircleTransferRequest
    if conversion:
        from app.month_closure import ensure_month_open
        today = date.today().isoformat()
        ensure_month_open(db, today[:7], employee.attraction_id, "调整 ADMIN 身份")
        if db.query(CircleTransferRequest.id).filter_by(employee_id=employee.id, status="pending").first():
            raise HTTPException(409, "请先处理待确认的跨圈调动")
        for model in (EmployeeActingDuty, EmployeeRoleAssignment):
            if db.query(model.id).filter_by(employee_id=employee.id, status="active").filter(model.starts_on > today).first():
                raise HTTPException(409, "请先处理未来生效的职务")
    from app.rotation.namespace import FORMAL_TABLES
    from app.rotation.participation import contexts
    RotationDay = FORMAL_TABLES.RotationDay
    Entry = FORMAL_TABLES.RotationRosterEntry
    today = date.today().isoformat()
    days = db.query(Entry.work_date).filter(Entry.employee_no == employee.employee_no, Entry.work_date >= today).distinct()
    if any(contexts(db, employee.employee_no, day, include_metadata=False) for day, in days):
        raise HTTPException(409, "请先将该员工从生效班表移除")
    if db.query(RotationDay.id).filter(RotationDay.status != "ended",
            RotationDay.work_date >= date.today().isoformat(),
            RotationDay.state_json.contains('"'+employee.employee_no+'"')).first():
        raise HTTPException(409, "请先将该员工移出当前或未来轮岗计划，再设置 ADMIN")
    if conversion:
        revoke_sessions(db, account)
    db.add(AdminGrant(employee_id=employee.id, features=json.dumps(config["features"]),
                      circles=json.dumps(config["circles"])))
    write_audit(db, user.employee, "员工转为ADMIN" if conversion else "创建ADMIN", "admin_grant",
                employee.id, after=config, ip_address=client_ip(request))


@router.get("")
def accounts(db=Depends(get_db), user=Depends(highest)):
    rows = (db.query(AdminGrant, Employee, UserAccount)
            .join(Employee, Employee.id == AdminGrant.employee_id)
            .join(UserAccount, UserAccount.employee_id == Employee.id)
            .order_by(Employee.employee_no).all())
    # Read current scopes once for the entire list; login options may be stale.
    active = db.query(Attraction.id, Attraction.name).filter_by(
        active=True, employee_circle=True).order_by(Attraction.id).all() if rows else []
    return {"active_circles": [{"id": cid, "name": name} for cid, name in active],
            "items": [{**details(grant, employee, account), "employee_active": employee.is_active}
                      for grant, employee, account in rows]}


@router.put("/{employee_id}")
def update(employee_id: int, payload: dict, request: Request, db=Depends(get_db), user=Depends(highest)):
    reserve_writer(db)
    row = db.get(AdminGrant, employee_id)
    role = base_role_at(db, employee_id)
    employee = db.get(Employee, employee_id)
    account = db.query(UserAccount).filter_by(employee_id=employee_id).first()
    if not row or not role or role.code != "ADMIN" or not account or user.id == employee_id:
        raise HTTPException(404, "ADMIN 账号不存在")
    if type(payload.get("revision")) is not int or payload["revision"] != row.revision:
        raise HTTPException(409, "此账号已发生变化，请刷新后再操作")
    before = details(row, employee, account)
    action = payload.get("action")
    if action == "grant":
        config = validate(db, payload)
        row.features = json.dumps(config["features"])
        row.circles = json.dumps(config["circles"])
        label = "修改ADMIN授权"
    elif action == "reset":
        from app.routers.accounts import resolved_reset_password
        account.password_hash = hash_password(resolved_reset_password(account))
        account.failed_attempts = 0
        account.locked_until = account.password_changed_at = None
        account.must_change_password = account.credential_initialized = True
        revoke_sessions(db, account)
        label = "重置ADMIN密码"
    elif action in ("enable", "disable"):
        from app.services.employee_types import is_due
        if action == "enable" and (not employee.is_active or is_due(employee.employee_type, employee.internship_ends_on)):
            raise HTTPException(409, "非在职或实习已到期，无法启用")
        account.enabled = action == "enable"
        account.disabled_at = None if account.enabled else datetime.now()
        revoke_sessions(db, account)
        label = "启用ADMIN" if account.enabled else "停用ADMIN"
    else:
        raise HTTPException(400, "无效操作")
    row.revision += 1
    after = details(row, employee, account)
    write_audit(db, user.employee, label, "admin_grant", employee_id,
                before=before, after=after, ip_address=client_ip(request))
    db.commit()
    invalidate_data_caches()
    return after
