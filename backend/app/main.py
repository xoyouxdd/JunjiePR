from __future__ import annotations

from urllib.parse import urlsplit
import base64
import hashlib
import json
import re
import secrets
from html import escape

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.datastructures import MutableHeaders
from fastapi.staticfiles import StaticFiles

from app.routers import v2
from app.routers import rotation_board, rotation_screen
from app.v2_auth import current_user
from app.version import APP_VERSION, STATIC_CACHE_VERSION
from app.database.connection import BASE_DIR
from app.database.bootstrap import init_db
from app.v2_models import Employee, UserAccount, UserSession
from app.v2_crypto import token_hash
from app.services.role_lifecycle import process_role_expirations
from app.services.audit import write_audit
from app.deduction_materials import start_deduction_material_worker, stop_deduction_material_worker
from app.rotation.service import start_rotation_ticker
from app.periodic_worker import start_worker as start_periodic_worker, stop_worker as stop_periodic_worker
from app.database.connection import SessionLocal
from app.video_worker import start_worker as start_video_worker, stop_worker as stop_video_worker
from app.security import SECURITY_HEADERS, request_is_https, request_origin_root
from app.runtime_environment import environment_kind, environment_label, validate_runtime_paths
from app.recognition_timing import RecognitionTimingMiddleware
from app.request_timing import RequestTimingMiddleware
from app.workbench_reads import WorkbenchReadGate
from app.activity_priority import ActivityAdmission
from app.services.background_admission import BackgroundAdmission
from app.static_compression import StaticTextGZipMiddleware
from app.http_utils import client_ip

# Starlette 0.47+ streams file parts to a spooled temp file. The 1MB
# max_part_size only caps non-file form fields; 100MB materials are files.
# Starlette 0.49.1+ bounds FileResponse/StaticFiles Range parsing (GHSA-7f5h-v6xp-fcq8).


app = FastAPI(title="FZ团队工作台", version=APP_VERSION)
app.add_middleware(RecognitionTimingMiddleware)
app.add_middleware(WorkbenchReadGate)
app.add_middleware(RequestTimingMiddleware)
app.add_middleware(StaticTextGZipMiddleware)

_STATIC_PAGE_CACHE: dict[str, tuple[float, bytes]] = {}


def render_static_page(path) -> HTMLResponse:
    """Serve an app-shell page with the shared static-cache version injected.

    Rendered bytes are cached per file and invalidated by mtime, so a
    deployment that rewrites the page is picked up without a restart. The
    HTML itself is never cached so clients always revalidate the shell.
    """
    stat = path.stat()
    cached = _STATIC_PAGE_CACHE.get(str(path))
    if not cached or cached[0] != stat.st_mtime:
        html = path.read_bytes().replace(b"__STATIC_CACHE_VERSION__", STATIC_CACHE_VERSION.encode("ascii"))
        _STATIC_PAGE_CACHE[str(path)] = (stat.st_mtime, html)
    else:
        html = cached[1]
    # Keep the shared file cache environment-neutral; no scripts/inline styles needed.
    label = environment_label()
    if label:
        banner = ('<aside class="environment-banner" role="note" aria-label="运行环境">'
                  + escape(label) + ' · 模拟操作，请勿用于正式业务</aside>').encode("utf-8")
        html = re.sub(rb'<body\b([^>]*)>', lambda match: b'<body' + match[1]
                      + b' data-runtime-environment="' + environment_kind().encode("ascii") + b'">' + banner,
                      html, count=1)
    headers = {"Cache-Control": "no-cache, no-store, must-revalidate"}
    import_map = re.search(rb'<script\s+type="importmap"\s*>(.*?)</script\s*>', html, re.DOTALL)
    if import_map:
        # CSP hashes use the parsed script text: HTML normalizes CR/CRLF to LF.
        content = import_map.group(1).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        digest = base64.b64encode(hashlib.sha256(content).digest()).decode("ascii")
        headers["Content-Security-Policy"] = SECURITY_HEADERS["Content-Security-Policy"].replace(
            "script-src 'self'", f"script-src 'self' 'sha256-{digest}'", 1,
        )
    return HTMLResponse(content=html, headers=headers)


SICK_LEAVE_VALIDATION_MESSAGES = {
    "employee_id": "缺勤员工未成功提交，请重新选择员工后提交。",
    "leave_start_date": "开始日期未成功提交，请重新选择日期后提交。",
    "leave_end_date": "结束日期未成功提交，请重新选择日期后提交。",
    "leave_days": "缺勤天数未成功提交，请重新填写后提交。",
    "proof": "缺勤证明未成功上传，请重新选择文件后提交。",
}

RECOGNITION_VALIDATION_MESSAGES = {
    "image": "认可图片未成功上传，请重新选择图片后提交。",
}


def browser_family(user_agent: str) -> str:
    value = (user_agent or "").lower()
    if "ucbrowser" in value or "ucweb" in value:
        return "uc"
    if "baiduboxapp" in value or "baidu" in value:
        return "baidu"
    if "micromessenger" in value:
        return "wechat"
    if "mqqbrowser" in value or "qqbrowser" in value:
        return "qq"
    if "huaweibrowser" in value:
        return "huawei"
    if any(marker in value for marker in ("edg/", "edga/", "edgios/")):
        return "edge"
    if "firefox/" in value or "fxios/" in value:
        return "firefox"
    if "chrome" in value or "crios/" in value:
        return "chrome"
    if "safari" in value:
        return "safari"
    return "other"


@app.exception_handler(RequestValidationError)
async def validation_error_response(request: Request, exc: RequestValidationError):
    supported_paths = {
        "/api/sick-leave-imports/single": {
            "code": "SICK_LEAVE_VALIDATION_ERROR",
            "messages": {**SICK_LEAVE_VALIDATION_MESSAGES, "leave_type": "病假类型未成功提交，请重新选择后提交。"},
            "audit_action": "单人备用病假校验失败",
            "entity_type": "sick_leave_submission",
            "fallback": "提交内容不完整，请检查单人病假表单后重试。",
        },
        "/api/sick-leaves": {
            "code": "SICK_LEAVE_VALIDATION_ERROR",
            "messages": SICK_LEAVE_VALIDATION_MESSAGES,
            "audit_action": "缺勤登记校验失败",
            "entity_type": "sick_leave_submission",
            "fallback": "提交内容不完整，请检查缺勤登记表单后重试。",
        },
        "/api/recognitions": {
            "code": "RECOGNITION_IMAGE_VALIDATION_ERROR",
            "messages": RECOGNITION_VALIDATION_MESSAGES,
            "audit_action": "认可图片接收失败",
            "entity_type": "recognition_submission",
            "fallback": "提交内容不完整，请检查认可登记表单后重试。",
        },
    }
    supported_paths["/api/recognitions/batch"] = supported_paths["/api/recognitions"]
    recognition_upload = request.url.path in {"/api/recognitions", "/api/recognitions/batch"}
    config = supported_paths.get(request.url.path)
    if request.method != "POST" or not config:
        return await request_validation_exception_handler(request, exc)
    client_image_ready = False
    if recognition_upload:
        try:
            form = await request.form()
            client_image_ready = str(form.get("image_client_ready", "")).strip() == "1"
        except Exception:
            client_image_ready = False
    fields = []
    for error in exc.errors():
        location = error.get("loc", ())
        field = str(location[-1]) if location else "unknown"
        message = config["messages"].get(field, config["fallback"])
        if recognition_upload and field == "image" and client_image_ready:
            message = "当前浏览器不支持本次图片上传，请更换浏览器后重新选择图片；如需继续使用，请上报浏览器兼容问题。"
        fields.append({"field": field, "message": message})
    unique_fields = []
    for item in fields:
        if item["field"] not in {existing["field"] for existing in unique_fields}:
            unique_fields.append(item)
    db = SessionLocal()
    try:
        raw_token = request.cookies.get("rc_v2_session")
        operator = None
        if raw_token:
            session = db.query(UserSession).filter(UserSession.token_hash == token_hash(raw_token)).first()
            account = db.get(UserAccount, session.account_id) if session else None
            operator = db.get(Employee, account.employee_id) if account else None
        ip_address = client_ip(request)
        write_audit(
            db,
            operator,
            config["audit_action"],
            config["entity_type"],
            after={"http_status": 422, "fields": [item["field"] for item in unique_fields], "browser": browser_family(request.headers.get("user-agent", "")), "client_image_ready": client_image_ready},
            ip_address=ip_address,
        )
        db.commit()
    finally:
        db.close()
    response_code = config["code"]
    has_image_failure = any(item["field"] == "image" for item in unique_fields)
    if recognition_upload and has_image_failure and client_image_ready:
        response_code = "RECOGNITION_IMAGE_BROWSER_INCOMPATIBLE"
    elif recognition_upload and not has_image_failure:
        response_code = "RECOGNITION_VALIDATION_ERROR"
    return JSONResponse(status_code=422, content={"detail": {"code": response_code, "fields": unique_fields}})


ROTATION_SESSION_MARKER = 'rc_rotation_session_change'


def add_security_headers(request: Request, status: int, headers: MutableHeaders):
    if (request.method == 'POST' and status == 200 and
            getattr(request.scope.get('route'), 'path', '') in ('/api/login','/api/logout','/api/rotation-screen/logout')):
        # Public change notification only. Access still requires the HttpOnly session.
        marker = Response()
        marker.set_cookie(ROTATION_SESSION_MARKER, secrets.token_hex(16), secure=request_is_https(request),
                          samesite='lax', max_age=365 * 86400)
        headers.append('set-cookie', marker.headers['set-cookie'])
    for name, value in SECURITY_HEADERS.items():
        headers.setdefault(name, value)
    if request.url.path.startswith('/static/images/avatars/') and status == 200:
        headers.setdefault('Cache-Control', 'no-cache' if request.url.path.endswith('/catalog.json') else 'public, max-age=3600')
    elif request.url.path.startswith('/static/images/attendance-medals/') and status == 200:
        # Content-addressed, public artwork only; no employee data is cached here.
        headers.setdefault('Cache-Control', 'public, max-age=31536000, immutable')
        if request.url.path.endswith('.webp'):
            # Windows registry MIME associations may otherwise report text/plain.
            headers['Content-Type'] = 'image/webp'
    if request_is_https(request):
        headers.setdefault("Strict-Transport-Security", "max-age=31536000")


CSRF_PROTECTED_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def reject_cross_site_state_changes(request: Request):
    """Defence-in-depth against CSRF on cookie-authenticated API writes.

    SameSite=Lax cookies already stop most cross-site posts; this additionally
    rejects any state-changing /api request whose Origin or Referer names a
    different site. Requests without either header pass through unchanged.
    """
    if request.url.path.startswith("/api/") and request.method in CSRF_PROTECTED_METHODS:
        supplied = request.headers.get("origin") or request.headers.get("referer")
        if supplied:
            expected = request_origin_root(request)
            parts = urlsplit(supplied)
            actual = f"{parts.scheme}://{parts.netloc}".lower()
            if actual != expected:
                return JSONResponse(status_code=403, content={"detail": "跨站请求已被拒绝"})
    return None


class RequestSecurity:
    """Check the origin before dispatch and decorate the original response start.

    Avoid two request/response relay tasks per queued phone. No buffering of
    uploads, downloads or the rotation event stream.
    """
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        request = Request(scope)
        rejection = reject_cross_site_state_changes(request)
        if rejection is not None:
            return await rejection(scope, receive, send)

        async def secured_send(message):
            if message['type'] == 'http.response.start':
                add_security_headers(request, message['status'], MutableHeaders(scope=message))
            await send(message)

        return await self.app(scope, receive, secured_send)


app.add_middleware(RequestSecurity)
# Queue bursts before authentication checks out a shared DB connection.
app.add_middleware(BackgroundAdmission)
app.add_middleware(ActivityAdmission)


@app.on_event("startup")
def startup() -> None:
    validate_runtime_paths()
    init_db()
    if recap.enabled():
        recap.initialize()
    start_periodic_worker()
    start_deduction_material_worker()
    start_rotation_ticker()
    start_video_worker()
    db = SessionLocal()
    try:
        process_role_expirations(db)
    finally:
        db.close()


@app.on_event("shutdown")
def shutdown_workers():
    stop_deduction_material_worker()
    stop_periodic_worker()
    stop_video_worker()


app.include_router(v2.router)
from app.routers import recap
if recap.enabled():
    app.include_router(recap.router)
app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")


@app.get("/")
def root():
    return render_static_page(BASE_DIR / "app" / "static" / "index.html")


@app.get("/login")
def login_page():
    return render_static_page(BASE_DIR / "app" / "static" / "login.html")


@app.get("/rotation-board")
def formal_rotation_page(request: Request, db=Depends(rotation_board.formal_db)):
    scope = None
    try:
        user = current_user(request, db)
        if rotation_board.capabilities(user)['can_operate']:
            rotation_board.staff(user, db)
            scope = [user.employee.employee_no, rotation_board.board_attraction_id(db, user)]
    except HTTPException as exc:
        if exc.status_code not in (401, 403):
            raise
    return rotation_page_with_scope("rotation-board.html", scope, request)


@app.get("/rotation/screen")
def rotation_screen_page(request: Request, db=Depends(rotation_board.formal_db)):
    """休息室大屏。"""
    scope = None
    try:
        device = rotation_screen.require_screen_device(request, db)
        scope = [device.actor_id, rotation_screen.rotation_attraction_id(db)]
    except HTTPException as exc:
        if exc.status_code not in (401, 403):
            raise
    return rotation_page_with_scope("rotation-screen.html", scope, request)


def rotation_page_with_scope(filename, scope, request):
    response = render_static_page(BASE_DIR / "app" / "static" / filename)
    marker = escape(request.cookies.get(ROTATION_SESSION_MARKER, '')).encode('utf-8')
    attrs = b' data-receipt-session="' + marker + b'"'
    if scope:
        # Personalize only this no-store response, never the shared HTML template.
        value = escape(json.dumps(scope, separators=(',', ':'))).encode('utf-8')
        attrs += b' data-receipt-scope="' + value + b'"'
    response.body = response.body.replace(b'<body ', b'<body' + attrs + b' ', 1)
    response.headers['content-length'] = str(len(response.body))
    return response


@app.get("/health")
def health():
    return {"ok": True, "version": APP_VERSION, "environment": environment_kind()}
