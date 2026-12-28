"""HR administration: audit log, health, alerts and score rules."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session
from app.v2_auth import V2User, current_user, require_permissions
from app.database.connection import get_db, read_transaction
from app.services import scoring_policies
from app.services.score_config_transactions import begin_edit, commit_edit
from app.v2_models import Attraction, AuditLog, CircleTransferRequest, RecognitionRecord, RecognitionScoreRule, Role, StoredFile, SystemAlert
from app.role_constants import RECOGNIZER_CODES
from app.services.role_lifecycle import process_role_expirations
from app.services.audit import write_audit
from app.operations_health import backup_health_payload
from app.http_utils import client_ip
from app.month_closure import month_closure_payload
from app.date_utils import parse_iso_date
from app.access_policy import scoped_hr_attraction_ids, visible_system_alerts

router = APIRouter()


@router.get("/admin/operations-health")
def operations_health(db: Session = Depends(get_db), user: V2User = Depends(require_permissions("SYSTEM_ADMIN", "ADMIN_OPERATIONS"))):
    health = backup_health_payload()
    month = date.today().strftime("%Y-%m")
    circles = db.query(Attraction).filter(Attraction.active.is_(True), Attraction.employee_circle.is_(True)).order_by(Attraction.name).all()
    closures = [month_closure_payload(db, month, circle.id, user) for circle in circles]
    return {
        "backup": health,
        "month": month,
        "month_closures": closures,
        "open_system_alerts": db.query(SystemAlert).filter(SystemAlert.status == "open").count(),
        "pending_circle_transfers": db.query(CircleTransferRequest).filter(CircleTransferRequest.status == "pending").count(),
        "governance": {
            "overdue_recognition_reviews": db.query(RecognitionRecord).filter(RecognitionRecord.status == "pending", RecognitionRecord.submitted_at < datetime.now() - timedelta(hours=48)).count(),
            "retention_review_files": db.query(StoredFile).filter(StoredFile.status == "active", StoredFile.uploaded_at < datetime.now() - timedelta(days=730)).count(),
        },
    }


@router.get("/hr/alerts")
def hr_alerts(db: Session = Depends(get_db), user: V2User = Depends(require_permissions("HR_MANAGE"))):
    process_role_expirations(db)
    rows = visible_system_alerts(db, user)
    return [
        {"id": row.id, "type": row.alert_type, "message": row.message, "due_date": row.due_date or "", "status": row.status, "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S")}
        for row in rows
    ]


@router.get("/hr/score-rules")
def hr_score_rules(response: Response, db: Session = Depends(get_db), user: V2User = Depends(require_permissions("HR_MANAGE"))):
    with read_transaction(db):
        revision = scoring_policies.revision(db)
        response.headers["ETag"] = f'"{revision}"'
        response.headers["Cache-Control"] = "no-store"
        return _role_rules(db, revision)


def _role_rules(db, revision):
    result = []
    for role_code in RECOGNIZER_CODES:
        role = db.query(Role).filter(Role.code == role_code).one()
        rule = db.query(RecognitionScoreRule).filter_by(role_id=role.id, active=True).order_by(RecognitionScoreRule.effective_date.desc()).first()
        result.append({"role_id": role.id, "role_code": role.code, "role_name": role.name, "score": float(rule.score) if rule else 0, "effective_date": rule.effective_date if rule else "", "revision": revision})
    return sorted(result, key=lambda item: item["role_id"])


@router.post("/hr/score-rules")
def update_score_rule(payload: dict, request: Request, response: Response, db: Session = Depends(get_db), user: V2User = Depends(require_permissions("HR_MANAGE"))):
    if user.role.code != "SYSTEM_ADMIN" and not user.delegated("score_edit"):
        raise HTTPException(403, "认可角色分值是全局规则，仅最高管理员可调整")
    role = db.query(Role).filter(Role.code == str(payload.get("role_code") or "")).first()
    if not role or role.code not in RECOGNIZER_CODES:
        raise HTTPException(400, "认可人角色无效")
    try:
        score = Decimal(str(payload.get("score"))).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise HTTPException(400, "分值格式错误") from exc
    if not score.is_finite() or score < 0:
        raise HTTPException(400, "分值必须是大于或等于0的有效数字")
    effective_date = str(payload.get("effective_date") or date.today().isoformat())
    parse_iso_date(effective_date, "生效日期")
    # Older integrations can retain the original JSON shape. Never infer a
    # version from the current DB or from another tab's most recent GET.
    expected = payload.get("revision")
    tags = request.headers.getlist("if-match")
    if tags:
        tag = tags[0].strip()
        if len(tags) != 1 or len(tag) != 66 or tag[0] != '"' or tag[-1] != '"':
            raise HTTPException(409, "请使用读取角色分值时返回的完整 ETag")
        if "revision" in payload and expected != tag[1:-1]:
            raise HTTPException(409, "角色分值版本不一致，请重新读取后核对")
        expected = tag[1:-1]
    if not expected:
        raise HTTPException(409, "请先读取角色分值，保存时提交 revision 或通过 If-Match 传回 ETag")
    user = begin_edit(db, request, expected)
    rule = db.query(RecognitionScoreRule).filter_by(role_id=role.id, effective_date=effective_date).first()
    if rule and rule.active and rule.score == score:
        db.rollback()
        response.headers["ETag"] = f'"{expected}"'
        return {"ok": True, "revision": expected}
    before = {"score": float(rule.score), "active": rule.active} if rule else None
    if rule:
        rule.score = score
        rule.active = True
    else:
        rule = RecognitionScoreRule(role_id=role.id, score=score, effective_date=effective_date, active=True)
        db.add(rule)
    write_audit(db, user.employee, "修改认可角色分值", "recognition_score_rule", role.id, before=before, after={"role": role.name, "score": float(score), "effective_date": effective_date}, ip_address=client_ip(request))
    saved = commit_edit(db)
    response.headers["ETag"] = f'"{saved}"'
    return {"ok": True, "revision": saved}


@router.get("/admin/logs")
def admin_logs(limit: int = Query(300, ge=1, le=1000), db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    """Summary-only audit trail. Circle HR is restricted to local CM/TR/Lead;
    manager operators and employee targets are excluded by the server."""
    query = db.query(AuditLog)
    if "SYSTEM_ADMIN" in user.permissions or user.has_role("HR_ADMIN") or (user.delegated("logs") and user.admin_circles is None):
        pass
    elif user.has_role("HR_CIRCLE","ADMIN"):
        from app.services.audit_visibility import circle_hr_logs
        circles = scoped_hr_attraction_ids(db, user) or set()
        rows = circle_hr_logs(db, circles, limit)
    else:
        raise HTTPException(403, "没有查看审计日志的权限")
    if "SYSTEM_ADMIN" in user.permissions or user.has_role("HR_ADMIN") or (user.delegated("logs") and user.admin_circles is None):
        rows = query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit).all()
    from app.services.audit import audit_summary
    return [audit_summary(row) for row in rows]
