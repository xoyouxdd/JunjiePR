"""Login, session, password and changelog endpoints."""
from __future__ import annotations

from datetime import datetime, timedelta
from app.routers import recap
from app.employee_numbers import employee_number, employee_number_aliases
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import or_
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session
from app.v2_auth import V2User, current_user
from app.v2_crypto import hash_password, new_session_token, token_hash, verify_password
from app.database.connection import get_db
from app.v2_models import Employee, ReleaseAnnouncementRead, UserAccount, UserSession
from app.services.organization import (
    current_group_for_employee,
    current_leader_for_employee,
    direct_member_ids,
    groups_assigned_to,
)
from app.admin_policy import session_fields
from app.services.identity import role_at
from app.services.audit import write_audit
from app.changelog import RELEASES, recorded_version_count, visible_releases
from app.version import APP_VERSION
from app.security import password_policy_error, request_is_https
from app.http_utils import client_ip
from app.organization_queries import group_display_metadata_bulk
from app.rotation.access import find_screen_account, revoke_screen_session, rotation_login
from app.routers.rotation_board import can_enter as can_enter_formal_rotation
from app.services.avatars import own_avatar
from app.warehouse.access import can_access as can_enter_warehouse
from app.guest_letters.access import grant_payload as guest_letter_permissions

router = APIRouter()


def user_payload(db: Session, user: V2User) -> dict:
    if user.rotation_temporary:
        return {'id':user.id,'name':user.name,'employee_no':user.employee.employee_no,
                'attraction_name':user.employee.attraction.name,'rotation_entry':True,
                'rotation_temporary':True,'must_change_password':False,'permissions':[]}
    from app.announcements import grant_config, committed_summary as announcement_summary
    announcement_access = grant_config(db, user.id)
    announcement_counts = announcement_summary(db, user)
    leader = current_leader_for_employee(db, user.id)
    group = current_group_for_employee(db, user.id)
    led = groups_assigned_to(db, user.id)
    display = group_display_metadata_bulk(db, [*([group.id] if group else []), *(row.id for row in led)])
    own = display.get(group.id, {}) if group else {}
    return {
        "id": user.id,
        "employee_no": user.employee.employee_no,
        "name": user.name,
        **own_avatar(db, user.id),
        "role_code": user.role.code,
        "role_name": user.role.name,
        "base_role_code": user.base_role.code,
        "base_role_name": user.base_role.name,
        "duty_role_codes": [role.code for role in user.duty_roles],
        "role_codes": sorted(user.role_codes),
        "recap_entry": recap.allowed(user),
        "role_label": user.display_role_name,
        "attraction_id": user.employee.attraction_id,
        "attraction_name": user.employee.attraction.name if user.employee.attraction else "",
        # Who reviews this employee's own submissions.
        "leader_name": leader.name if leader else "未设置",
        "group_name": group.name if group else "",
        "group_leader_label": own.get("label", ""),
        # Groups this employee is 主管 or 代理主管 of.
        "led_groups": [
            {
                "id": row.id,
                "name": row.name,
                "leader_type": "acting" if display.get(row.id, {}).get("acting_leader_id") == user.id else "formal",
            }
            for row in led
        ],
        **session_fields(user),
        "permissions": sorted(user.permissions),
        "announcement_publisher": bool(announcement_access["circles"] or announcement_access["projects"]),
        "announcement_counts": announcement_counts,
        "member_count": len(direct_member_ids(db, user.id, include_archived=False)),
        "must_change_password": user.account.must_change_password,
        # 正式轮岗入口按当前有效角色及班表参与资格判断。
        "rotation_entry": can_enter_formal_rotation(user, db),
        "warehouse_entry": can_enter_warehouse(user),
        **guest_letter_permissions(db, user),
    }


@router.post("/login")
def login(payload: dict, request: Request, response: Response, db: Session = Depends(get_db)):
    login_name = employee_number(payload.get("employee_no"))
    password = str(payload.get("password") or "")
    candidates = employee_number_aliases(login_name)
    accounts = (
        db.query(UserAccount)
        .join(Employee, Employee.id == UserAccount.employee_id)
        .filter(or_(UserAccount.login_account.in_(candidates), Employee.employee_no.in_(candidates)))
        .limit(2).all()
    )
    if len(accounts) > 1:
        raise HTTPException(401, "账号或密码/PIN不正确")
    account = accounts[0] if accounts else None
    if not account:
        rotation_account = find_screen_account(db, login_name)
        if rotation_account:
            return rotation_login(db, request, response, rotation_account, password)
        from app.rotation.temporary import TemporaryMember, login as temporary_login
        member=db.query(TemporaryMember).filter_by(employee_no=login_name).first()
        if member: return temporary_login(db,request,response,member,password)
    elif account:
        from app.rotation.participation import account_issues
        from app.rotation.temporary import TemporaryMember, login as temporary_login
        if account_issues(db,account.employee,rotation=False)[0]:
            member=db.query(TemporaryMember).filter_by(employee_no=account.employee.employee_no).first()
            if member:return temporary_login(db,request,response,member,password)
    if account and account.enabled:
        from app.services.employee_types import enforce_account_expiry
        if enforce_account_expiry(db, account.employee_id):
            raise HTTPException(401, '实习已到期，账号已停用')
    if not account or not account.enabled:
        raise HTTPException(401, "账号或密码/PIN不正确")
    if account.locked_until and account.locked_until > datetime.now():
        raise HTTPException(423, "登录失败次数过多，请稍后再试")
    if not verify_password(password, account.password_hash):
        account.failed_attempts += 1
        if account.failed_attempts >= 5:
            account.locked_until = datetime.now() + timedelta(minutes=15)
            account.failed_attempts = 0
        db.commit()
        raise HTTPException(401, "账号或密码/PIN不正确")
    employee = account.employee
    if not employee.is_active:
        raise HTTPException(403, "员工账号已停用")
    role = role_at(db, employee.id)
    if not role:
        raise HTTPException(403, "当前未配置有效角色")
    account.failed_attempts = 0
    account.locked_until = None
    account.last_login_at = datetime.now()
    raw_token = new_session_token()
    db.add(
        UserSession(
            account_id=account.id,
            token_hash=token_hash(raw_token),
            expires_at=datetime.now() + timedelta(hours=12),
        )
    )
    write_audit(db, employee, "登录", "user_account", account.id, ip_address=client_ip(request))
    revoke_screen_session(db, request, response)
    db.commit()
    from app.rotation.temporary import COOKIE
    response.delete_cookie(COOKIE,secure=request_is_https(request),httponly=True,samesite='lax')
    response.set_cookie(
        "rc_v2_session",
        raw_token,
        httponly=True,
        samesite="lax",
        secure=request_is_https(request),
        max_age=12 * 3600,
    )
    return {"ok": True, "role": role.name}


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    from app.rotation.temporary import TemporarySession, COOKIE
    revoke_screen_session(db, request, response)
    temporary_raw=request.cookies.get(COOKIE)
    if temporary_raw:
        db.query(TemporarySession).filter_by(token_hash=token_hash(temporary_raw)).delete(synchronize_session=False)
    response.delete_cookie(COOKIE,secure=request_is_https(request),httponly=True,samesite='lax')
    raw_token = request.cookies.get("rc_v2_session")
    if raw_token:
        db.query(UserSession).filter(UserSession.token_hash == token_hash(raw_token)).delete(synchronize_session=False)
    db.commit()
    response.delete_cookie("rc_v2_session", secure=request_is_https(request), httponly=True, samesite="lax")
    return {"ok": True}


@router.get("/me")
def me(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    return user_payload(db, user)


@router.get("/changelog")
def changelog(user: V2User = Depends(current_user)):
    return {
        "app_version": APP_VERSION,
        "version_count": recorded_version_count(),
        "role_code": user.role.code,
        "role_name": user.role.name,
        "releases": visible_releases(user.role_codes, user.permissions),
    }


def current_announcement(user: V2User) -> dict | None:
    releases = visible_releases(user.role_codes, user.permissions)
    current = next((release for release in releases if release["version"] == APP_VERSION), None)
    if not current:
        return None
    patch = next((release for release in RELEASES if release["version"] == APP_VERSION), None)
    source_version = patch.get("announcement_items_from") if patch else None
    if not source_version:
        return current
    source = next((release for release in releases if release["version"] == source_version), None)
    if not source:
        return None
    return {**current, "items": source["items"], "content_version": source_version}


@router.get("/changelog/announcement")
def changelog_announcement(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    release = current_announcement(user)
    if not release:
        return {"release": None, "read": True}
    read = db.query(ReleaseAnnouncementRead.id).filter_by(
        account_id=user.account.id, version=APP_VERSION, role_code=user.role.code,
    ).first() is not None
    return {"release": release, "read": read}


@router.post("/changelog/announcement/read")
def mark_changelog_announcement_read(payload: dict, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    if str(payload.get("version") or "") != APP_VERSION:
        raise HTTPException(409, "公告版本已更新，请重新登录查看")
    if not current_announcement(user):
        raise HTTPException(404, "当前角色没有本版本公告")
    db.execute(
        sqlite_insert(ReleaseAnnouncementRead)
        .values(account_id=user.account.id, version=APP_VERSION, role_code=user.role.code)
        .on_conflict_do_nothing(index_elements=["account_id", "version", "role_code"])
    )
    db.commit()
    return {"ok": True, "version": APP_VERSION}


@router.post("/password")
def change_password(payload: dict, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    current = str(payload.get("current_password") or "")
    new = str(payload.get("new_password") or "")
    confirm = str(payload.get("confirm_password") or "")
    if not verify_password(current, user.account.password_hash):
        raise HTTPException(400, "当前密码/PIN不正确")
    if new != confirm:
        raise HTTPException(400, "两次输入的新密码必须一致")
    policy_error = password_policy_error(new, user.role.code)
    if policy_error:
        raise HTTPException(400, policy_error)
    user.account.password_hash = hash_password(new)
    user.account.must_change_password = False
    user.account.credential_initialized = True
    user.account.password_changed_at = datetime.now()
    current_raw_token = request.cookies.get("rc_v2_session")
    current_token_hash = token_hash(current_raw_token) if current_raw_token else ""
    db.query(UserSession).filter(
        UserSession.account_id == user.account.id,
        UserSession.token_hash != current_token_hash,
    ).delete(synchronize_session=False)
    write_audit(db, user.employee, "修改密码", "user_account", user.account.id, ip_address=client_ip(request))
    db.commit()
    return {"ok": True}


@router.post("/security/screenshot-event")
def record_screenshot_event(request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    write_audit(
        db,
        user.employee,
        "检测到截图按键",
        "user_account",
        user.account.id,
        after={"employee_no": user.employee.employee_no, "detection": "print_screen_key"},
        ip_address=client_ip(request),
    )
    db.commit()
    return {"ok": True, "message": "系统已记录截图按键事件；页面访问和导出均受审计，请勿分享敏感数据。"}
