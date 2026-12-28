from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from threading import Lock
from time import monotonic

from fastapi import Depends, HTTPException, Request
from sqlalchemy import bindparam, select
from sqlalchemy.orm import Session

from app.v2_crypto import token_hash
from app.database.connection import get_db
from app.v2_models import Employee, Role, UserAccount, UserSession
from app.services.identity import base_role_at, duties_at, role_permissions
from app.services.organization import gsm_acting_groups
from app.services.role_lifecycle import process_role_expirations


ROLE_EXPIRATION_CHECK_INTERVAL_SECONDS = 300
SESSION_TOUCH_INTERVAL = timedelta(minutes=5)
_role_expiration_check_lock = Lock()
_last_role_expiration_check = monotonic()


def maybe_process_role_expirations(db: Session) -> None:
    global _last_role_expiration_check
    now = monotonic()
    if now - _last_role_expiration_check < ROLE_EXPIRATION_CHECK_INTERVAL_SECONDS:
        return
    with _role_expiration_check_lock:
        now = monotonic()
        if now - _last_role_expiration_check < ROLE_EXPIRATION_CHECK_INTERVAL_SECONDS:
            return
        process_role_expirations(db)
        _last_role_expiration_check = now


@dataclass
class V2User:
    """`role` is the role in use (an active duty, else the base identity).

    `base_role` decides self-registration and the scoring category;
    permissions are the union of the base identity and every active duty.
    """

    employee: Employee
    account: UserAccount
    role: Role
    permissions: set[str]
    base_role: Role | None = None
    duty_roles: list[Role] = field(default_factory=list)
    rotation_temporary: bool = False
    rotation_identity_temporary: bool = False
    admin_features: set[str] = field(default_factory=set)
    admin_circles: set[int] | None = field(default_factory=set)
    admin_revision: int = 0

    def delegated(self, *features):
        return self.base_role.code == "ADMIN" and not self.admin_features.isdisjoint(features)

    def __post_init__(self) -> None:
        if self.base_role is None:
            self.base_role = self.role

    @property
    def id(self):
        return self.employee.id

    @property
    def name(self):
        return self.employee.name

    @property
    def role_codes(self) -> set[str]:
        return {self.base_role.code, *(role.code for role in self.duty_roles)}

    def has_role(self, *codes: str) -> bool:
        return bool(self.role_codes.intersection(codes))

    @property
    def display_role_name(self) -> str:
        if self.duty_roles and self.base_role.code not in {role.code for role in self.duty_roles}:
            return f"{self.base_role.name} · 代理{self.duty_roles[0].name}"
        return self.role.name


def load_user_identity(db: Session, employee: Employee, account: UserAccount) -> V2User:
    """Read the effective role and permissions without writing to the session or committing."""
    base_role = base_role_at(db, employee.id)
    if base_role and base_role.code == "ADMIN":
        from app.admin_policy import load_grant
        return load_grant(db, V2User(employee, account, base_role, set()))
    duty_roles = duties_at(db, employee.id)
    role = duty_roles[0] if duty_roles else base_role
    if not role or not base_role:
        raise HTTPException(403, "当前未配置有效角色")
    permissions = set(role_permissions(db, base_role.id))
    for duty in duty_roles:
        permissions |= role_permissions(db, duty.id)
    if base_role.code == "GSM" and gsm_acting_groups(db, [employee.id]):
        permissions.update(("REVIEW_DIRECT", "MEMBER_RECORDS"))
    return V2User(employee, account, role, permissions, base_role, duty_roles)


def current_user(request: Request, db: Session = Depends(get_db)) -> V2User:
    raw_token = request.cookies.get("rc_v2_session")
    if not raw_token:
        from app.rotation.temporary import current, COOKIE
        if request.cookies.get(COOKIE): return current(db, request)
        raise HTTPException(401, "请先登录")
    from app.admin_policy import authorize
    return authorize(request, session_user(db, raw_token, request.url.path))


# Fetch the account on the same read as the session. The outer join keeps
# invalid sessions and disabled/missing accounts distinguishable.
_SESSION_ACCOUNT = (
    select(UserSession, UserAccount)
    .outerjoin(UserAccount, UserAccount.id == UserSession.account_id)
    .where(UserSession.token_hash == bindparam("session_hash"))
    .limit(1)
)


def session_user(db: Session, raw_token: str, path: str, *, maintain: bool = True) -> V2User:
    """Resolve a regular login without depending on a request or ASGI scope."""
    if not raw_token:
        raise HTTPException(401, "请先登录")
    result = db.execute(_SESSION_ACCOUNT, {"session_hash": token_hash(raw_token)}).first()
    if result is None or result[0].expires_at <= datetime.now():
        raise HTTPException(401, "登录已过期，请重新登录")
    session, account = result
    if maintain and account and account.enabled:
        from app.services.employee_types import enforce_account_expiry
        if enforce_account_expiry(db, account.employee_id):
            raise HTTPException(401, '实习已到期，账号已停用')
    if not account or not account.enabled:
        raise HTTPException(401, "账号不可用")
    employee = db.get(Employee, account.employee_id)
    if not employee or not employee.is_active:
        raise HTTPException(401, "员工账号已停用")
    if maintain:
        maybe_process_role_expirations(db)
    user = load_user_identity(db, employee, account)
    if account.must_change_password and path not in {"/api/me", "/api/password", "/api/logout"}:
        raise HTTPException(
            status_code=403,
            detail={"code": "PASSWORD_CHANGE_REQUIRED", "message": "请先修改密码后再使用系统功能"},
        )
    now = datetime.now()
    if maintain and (not session.last_seen_at or session.last_seen_at <= now - SESSION_TOUCH_INTERVAL):
        session.last_seen_at = now
        db.commit()
    return user


def revalidate_user(db: Session, request: Request) -> V2User:
    """Recheck a regular login inside a write transaction without committing it."""
    from app.admin_policy import authorize
    return authorize(request, session_user(db, request.cookies.get("rc_v2_session", ""), request.url.path, maintain=False))


def can_correct_archived_scores(user: V2User) -> bool:
    return ((user.base_role.code == "SYSTEM_ADMIN" or user.delegated("correct")) and "ARCHIVED_SCORE_CORRECT" in user.permissions
            and not user.rotation_temporary and not user.rotation_identity_temporary)


def archived_score_admin(user: V2User = Depends(current_user)) -> V2User:
    if not can_correct_archived_scores(user):
        raise HTTPException(403, "仅最高管理员可以更正已入档绩效")
    return user


def require_permissions(*permission_codes: str):
    def dependency(user: V2User = Depends(current_user)) -> V2User:
        if not any(code in user.permissions for code in permission_codes):
            raise HTTPException(403, "没有权限执行该操作")
        return user

    return dependency


def require_roles(*role_codes: str):
    def dependency(user: V2User = Depends(current_user)) -> V2User:
        if not user.has_role(*role_codes):
            raise HTTPException(403, "没有权限执行该操作")
        return user

    return dependency
