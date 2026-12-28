"""Formal rotation for a rest-room display authenticated as a screen device."""
from __future__ import annotations

from datetime import datetime
from time import monotonic

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.database.connection import RotationSession as SessionLocal, get_db
from app.http_utils import client_ip
from app.rotation import service
from app.rotation.access import (
    revoke_screen_session,
    KIND_SCREEN,
    SCREEN_LABEL,
    ROTATION_ATTRACTION_NAME,
    RotationActor,
    require_screen_device,
    rotation_attraction_id,
    validate_account_password,
)
from app.rotation.models import RotationAccount, RotationAccountSession
from app.rotation.namespace import runtime_for
from app.rotation.request_lanes import RotationRoute, rotation_slot
from app.services.audit import write_audit
from app.services.organization import managed_attraction_ids
from app.v2_auth import V2User, current_user
from app.v2_crypto import hash_password


router = APIRouter(prefix="/rotation-screen", tags=["rotation-screen"], route_class=RotationRoute)


def _action_error(exc: service.ActionError) -> HTTPException:
    return HTTPException(409 if isinstance(exc, service.ConfirmationConflict) else 400, str(exc))


@router.get("/me")
def me(db: Session = Depends(get_db), actor: RotationActor = Depends(require_screen_device)):
    aid = rotation_attraction_id(db)
    return {"name": actor.name, "attraction_name": ROTATION_ATTRACTION_NAME, "device_id": actor.actor_id,
            "attraction_id": aid, "work_date": service.clock_now(service.load_config(db, aid, read_only=True))[0]}


@router.get("/state")
def state(request: Request):
    # RotationRoute has already admitted this read to the screen lane.
    # Open and close the dedicated session in this same worker, as for the
    # stream checks, so queued screens do not wait for two extra dispatches.
    with SessionLocal() as db:
        actor = require_screen_device(request, db)
        attraction_id = rotation_attraction_id(db)
        device_id = actor.actor_id
        payload = service.committed_display_payload(db, attraction_id, screen=True)
        payload.update(formal=True, device_id=device_id, attraction_id=attraction_id)
        return JSONResponse(payload)


_ACTION_FIELDS = frozenset({
    "action", "pid", "confirmation_token", "meal_choice", "expected_line", "use_current_route", "accept_latest_route",
    "expected_push7", "expected_opening", "expected_kind", "expected_route", "expected_arrival_outcome",
})


@router.post("/act")
def act(payload: dict, db: Session = Depends(get_db), actor: RotationActor = Depends(require_screen_device)):
    action = payload.get("action")
    if not isinstance(action, str):
        raise HTTPException(400, "操作类型必须是字符串")
    if action not in service.SCREEN_ACTIONS:
        raise HTTPException(403, "大屏只可确认轮岗待办和处理当前异常")
    if not payload.get("confirmation_token"):
        raise HTTPException(400, "请刷新后重新确认")
    body = {key: value for key, value in payload.items() if key in _ACTION_FIELDS}
    if action == 'resolve_exception':
        body['reason'] = payload.get('reason')
        if 'expected_recovery' in payload:
            body['expected_recovery'] = payload['expected_recovery']
    try:
        return service.do_live_action(db, rotation_attraction_id(db), actor, body)
    except service.ActionError as exc:
        raise _action_error(exc) from exc


@router.get("/confirmation", dependencies=[Depends(require_screen_device)])
def confirmation(token: str, date: str, depart_pid: str | None = None, db: Session = Depends(get_db)):
    if len(token) != 64:
        raise HTTPException(400, "确认任务无效")
    try:
        return service.confirmation_status(db, rotation_attraction_id(db), date, token, None, depart_pid)
    except service.ActionError as exc:
        raise _action_error(exc) from exc


@router.get("/stream")
async def stream(request: Request):
    """Use short device authentication sessions, including on revalidation."""
    def check_access():
        with SessionLocal() as db:
            actor = require_screen_device(request, db)
            return actor.actor_id

    async def checked_identity(scope=None):
        async with rotation_slot('signal', scope):
            return await run_in_threadpool(check_access)

    identity = await checked_identity(getattr(request, 'scope', None))
    runtime = runtime_for(formal=True)

    async def events():
        last, sent_at = None, monotonic()
        next_check = monotonic() + 15
        while not await request.is_disconnected():
            if monotonic() >= next_check:
                try:
                    if await checked_identity() != identity:
                        break
                except HTTPException:
                    break
                next_check = monotonic() + 15
            version = runtime.version
            if version != last:
                last, sent_at = version, monotonic()
                yield f"data: {version}\n\n"
            elif monotonic() - sent_at >= 15:
                sent_at = monotonic()
                yield ": ping\n\n"
            await runtime.updates.wait(None, lambda: runtime.version != last, 0.5)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    revoke_screen_session(db, request, response)
    db.commit()
    return {"ok": True}


def can_manage_screen_accounts(db: Session, user: V2User) -> bool:
    if not user.rotation_temporary and user.base_role.code == "ADMIN":
        return user.delegated("screen") and (user.admin_circles is None or rotation_attraction_id(db) in user.admin_circles)
    if user.rotation_temporary or user.base_role.code != "GSM":
        return False
    attraction_id = rotation_attraction_id(db)
    return user.employee.attraction_id == attraction_id or attraction_id in managed_attraction_ids(db, user.id)


def _require_account_manager(db: Session = Depends(get_db), user: V2User = Depends(current_user)) -> V2User:
    if not can_manage_screen_accounts(db, user):
        raise HTTPException(403, "只有负责热力追踪的正式 GSM 可以管理休息室大屏账号")
    return user


def _screen_accounts(db: Session):
    return db.query(RotationAccount).filter_by(kind=KIND_SCREEN, attraction_id=rotation_attraction_id(db))


def _format_time(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else None


@router.get("/accounts", dependencies=[Depends(_require_account_manager)])
def accounts(db: Session = Depends(get_db)):
    rows = _screen_accounts(db).order_by(RotationAccount.login_account).all()
    now = datetime.now()
    return {"items": [{
        "login_account": account.login_account,
        "kind": account.kind,
        "kind_label": SCREEN_LABEL,
        "name": account.name,
        "enabled": account.enabled,
        "last_login_at": _format_time(account.last_login_at),
        "password_changed_at": _format_time(account.password_changed_at),
        "locked": bool(account.locked_until and account.locked_until > now),
    } for account in rows]}


@router.post("/accounts/{login_account}/password")
def reset_screen_password(
    login_account: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: V2User = Depends(_require_account_manager),
):
    password = validate_account_password(payload.get("new_password"))
    account = _screen_accounts(db).filter_by(login_account=login_account).first()
    if not account:
        raise HTTPException(404, "账号不存在")
    account.password_hash = hash_password(password)
    account.password_changed_at = datetime.now()
    account.failed_attempts = 0
    account.locked_until = None
    db.query(RotationAccountSession).filter_by(account_id=account.id).delete(synchronize_session=False)
    write_audit(
        db, user.employee, f"重置{SCREEN_LABEL}密码", "rotation_account", account.id,
        after={"account": account.login_account, "operator": user.name}, ip_address=client_ip(request),
    )
    db.commit()
    return {"ok": True, "message": f"{account.name}密码已重置，原有登录已失效"}
