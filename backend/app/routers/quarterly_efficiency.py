"""Quarterly efficiency imports, independent of ordinary recognition awards."""
from calendar import monthrange
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path, PurePath
from typing import Literal
from uuid import uuid4
import json
import re

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.activity_points_models import ActivityPointsEntry
from app.data_cache import invalidate_data_caches
from app.database.connection import get_db, read_transaction, write_transaction
from app.employee_numbers import employee_number_aliases
from app.http_utils import client_ip
from app.json_digest import json_digest
from app.month_closure import ensure_employee_month_open
from app.quarterly_efficiency_models import (
    EFFICIENCY_SOURCE, EFFICIENCY_TYPE, QuarterlyEfficiencyBatch, QuarterlyEfficiencyFile, QuarterlyEfficiencyMonth,
)
from app.quarterly_efficiency_xlsx import FILE_LIMIT, FILE_LIMIT_MB, read_workbook
from app.role_constants import FRONTLINE_CODES
from app.routers.sick_leave_import import _import_name_matches
from app.score_policy import loa_month_exclusion
from app.services.activities import available_points_for_employees
from app.services.audit import write_audit
from app.services.identity import base_roles_at, duties_at_bulk
from app.services.quarterly_efficiency_points import excluded_employees, loa_unrecovered, quarterly_adjustment
from app.v2_auth import V2User, can_correct_archived_scores, require_roles, revalidate_user
from app.v2_models import Attraction, Employee, EmployeeMonthOrganizationSnapshot, RecognitionRecord, RecognitionType, Role


router = APIRouter(prefix="/quarterly-efficiency")
issuer = require_roles("GSM", "TA_GSM", "SYSTEM_ADMIN", "ADMIN")
editor = require_roles("SUPERVISOR", "GSM", "TA_GSM", "SYSTEM_ADMIN", "ADMIN")
SLOTS = {
    "frontline": {"heat": "热力", "dwarf": "矮人", "bear": "小熊", "pot": "罐子"},
    "supervisor": {"supervisors": "主管名单"},
}
IMPORT_TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "quarterly-efficiency-import.xlsx"


class ImportPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quarter: str
    entry: str
    files: dict[str, str]
    month: str | None = None


class ImportConfirmation(ImportPlan):
    confirmation: str = Field(min_length=64, max_length=64)
    reason: str = Field(default="", max_length=500)


class IssueDecision(BaseModel):
    choice: Literal["skip", "use"]
    fingerprint: str = Field(min_length=64, max_length=64)


class FileReview(BaseModel):
    quarter: str
    entry: str
    token: str
    decisions: dict[int, IssueDecision]
    month: str | None = None


class MonthSelection(BaseModel):
    quarter: str
    entry: str
    month: str
    previous_month: str


def _default_month(quarter: str, entry: str) -> str:
    match = re.fullmatch(r"(20[0-9]{2})-Q([1-4])", quarter)
    if not match or entry not in SLOTS:
        raise HTTPException(400, "请选择有效的年份、季度和导入入口。")
    year, q = map(int, match.groups())
    return f"{year}-{q * 3:02d}"


def _configured_month(db, quarter, entry):
    default = _default_month(quarter, entry)
    selection = db.get(QuarterlyEfficiencyMonth, (quarter, entry))
    return selection.month if selection else default


def _close_date(month):
    year, number = map(int, month.split("-"))
    return date(year, number, monthrange(year, number)[1]).isoformat()


def _check_month(expected, actual):
    if expected is not None and expected != actual:
        raise HTTPException(409, "计入月份已变化，请刷新后再操作。")


def latest_batch(db, quarter, entry):
    return db.query(QuarterlyEfficiencyBatch).filter_by(quarter=quarter, entry=entry).order_by(QuarterlyEfficiencyBatch.revision.desc()).first()


def batch_summary(batch, month, db=None):
    rows = json.loads(batch.records_json)
    score = sum(row.get("score", row["points"] / 2) for row in rows)
    if db is not None and rows:
        score = float(db.query(func.sum(RecognitionRecord.credited_fraction)).filter(
            RecognitionRecord.id.in_([row["recognition_id"] for row in rows]), RecognitionRecord.status == "confirmed",
            ~loa_month_exclusion(RecognitionRecord.employee_id, RecognitionRecord.recognition_month)).scalar() or 0)
    return {"id": batch.id, "revision": batch.revision, "month": month, "count": len(rows),
            "score": score, "operator": batch.operator_name,
            "created_at": batch.created_at.isoformat()}


def _can_post(user):
    return user.has_role("GSM", "TA_GSM") or user.delegated("quarter")


def _check_file_scope(user, entry):
    if not (_can_post(user) or can_correct_archived_scores(user) or (entry == "frontline" and user.has_role("SUPERVISOR"))):
        raise HTTPException(403, "当前账号没有本入口的文件处理权限。")


def _require_archived_batch(db, user, quarter, entry):
    if user.base_role.code == "SYSTEM_ADMIN":
        if not can_correct_archived_scores(user) or not latest_batch(db, quarter, entry):
            raise HTTPException(403, "最高管理员仅可更正已入账的季度名单")


def _shared_files(db, quarter, entry):
    return {item.slot: item for item in db.query(QuarterlyEfficiencyFile).filter_by(quarter=quarter, entry=entry)}


def _file_summary(item, issues):
    return {
        "token": item.token, "name": item.name, "count": len(json.loads(item.rows_json)), "issues": issues,
        "uploader": item.uploader_name, "uploaded_at": item.uploaded_at.isoformat(),
        "reviewer": item.reviewer_name, "reviewed_at": item.reviewed_at.isoformat() if item.reviewed_at else None,
        "posted": item.posted_batch_id is not None,
    }


def _number_candidates(number):
    direct = employee_number_aliases(number)
    fallback = {alias for part in (number[:7], number[-7:]) for alias in employee_number_aliases(part)} if len(number) == 8 else set()
    return direct, fallback


def _match_files(db, entry, close_date, files, decisions):
    numbers = {row["number"]: _number_candidates(row["number"]) for rows in files.values() for row in rows}
    aliases = {alias for direct, fallback in numbers.values() for alias in (*direct, *fallback)}
    employees = db.query(Employee).filter(Employee.employee_no.in_(aliases)).all() if aliases else []
    employees_by_number = {}
    for employee in employees:
        employees_by_number.setdefault(employee.employee_no, []).append(employee)
    ids = [employee.id for employee in employees]
    roles = base_roles_at(db, ids, close_date)
    duties = duties_at_bulk(db, ids, close_date)
    snapshots = {row.employee_id: row for row in db.query(EmployeeMonthOrganizationSnapshot).filter(
        EmployeeMonthOrganizationSnapshot.score_month == close_date[:7], EmployeeMonthOrganizationSnapshot.employee_id.in_(ids))} if ids else {}
    frozen_codes = {row.base_role_code for row in snapshots.values() if row.base_role_code}
    frozen_roles = {role.code: role for role in db.query(Role).filter(Role.code.in_(frozen_codes))} if frozen_codes else {}
    circles = {row.id: row.name for row in db.query(Attraction).filter_by(active=True, employee_circle=True)}
    matches, issues = {}, []
    for slot in SLOTS[entry]:
        for row in files.get(slot, []):
            direct, fallback = numbers[row["number"]]
            candidates = [emp for alias in direct for emp in employees_by_number.get(alias, [])]
            if not candidates:
                candidates = [emp for alias in fallback for emp in employees_by_number.get(alias, [])]
            employee = candidates[0] if len(candidates) == 1 else None
            role = roles.get(employee.id) if employee else None
            snapshot = snapshots.get(employee.id) if employee else None
            circle_id = (snapshot.attraction_id if snapshot else None) or (employee.attraction_id if employee else None)
            if snapshot and snapshot.base_role_code in frozen_roles:
                role = frozen_roles[snapshot.base_role_code]
            duty = next(iter(duties.get(employee.id, [])), None) if employee else None
            is_ta_supervisor = bool(role and role.code in FRONTLINE_CODES and duty and duty.code == "TA_SUPERVISOR")
            can_use = False
            if not employee:
                issue = "工号对应多个档案" if candidates else "未找到员工"
            elif not employee.is_active or circle_id not in circles or not role:
                issue = "员工未在职或没有有效的景点圈及本职身份"
            elif entry == "frontline" and role.code not in FRONTLINE_CODES:
                issue = "该员工应使用主管名单入口"
            elif entry == "supervisor" and not (is_ta_supervisor or role.code == "SUPERVISOR"):
                issue = "该员工不属于主管或 TA 主管名单"
            elif entry == "supervisor" and employee.id in matches:
                issue = "同一工号已在主管名单中出现"
            elif not _import_name_matches(employee.name, row["name"]):
                issue, can_use = "姓名不一致", True
            else:
                issue = ""
            if issue:
                details = {"slot": slot, **row, "reason": issue, "can_use": can_use,
                           "system_name": employee.name if employee else "", "system_number": employee.employee_no if employee else ""}
                fingerprint = json_digest({**details, "employee_id": employee.id if employee else None})
                saved = decisions.get(slot, {}).get(str(row["line"]), {})
                decision = saved.get("choice") if saved.get("fingerprint") == fingerprint else None
                handled = decision == "skip" or (can_use and decision == "use")
                issues.append({**details, "fingerprint": fingerprint, "handled": handled, "decision": decision if handled else None})
                if not handled or decision == "skip":
                    continue
            label = "TA主管效率加分" if entry == "supervisor" and is_ta_supervisor else "效率加分"
            known = matches.get(employee.id)
            candidate = {"employee_id": employee.id, "number": employee.employee_no, "name": employee.name,
                         "role": role.code, "role_name": role.name, "duty": duty.code if duty else None,
                         "population": "CM/TR" if role.code in FRONTLINE_CODES else "主管", "label": label,
                         "circle_id": circle_id, "circle": circles[circle_id],
                         "source": SLOTS[entry][slot], "points": row["points"]}
            if known is None or candidate["points"] > known["points"]:
                matches[employee.id] = candidate
    return matches, issues


def _match_shared(db, entry, close_date, files):
    return _match_files(db, entry, close_date,
                        {slot: json.loads(file.rows_json) for slot, file in files.items()},
                        {slot: json.loads(file.decisions_json) for slot, file in files.items()})


def _plan(db, user, payload, shared, month):
    _check_month(payload.month, month)
    close_date = _close_date(month)
    if set(shared) != set(SLOTS[payload.entry]):
        raise HTTPException(400, "请先提交当前入口要求的全部文件。")
    if payload.files != {slot: file.token for slot, file in shared.items()}:
        raise HTTPException(409, "共享文件或异常处理已更新，请刷新后重新预览。")
    if all(file.posted_batch_id for file in shared.values()):
        raise HTTPException(409, "这批文件已经入账。请先提交要更新的文件。")
    current = latest_batch(db, payload.quarter, payload.entry)
    previous = {row["employee_id"]: row for row in json.loads(current.records_json)} if current else {}
    upcoming, issues = _match_shared(db, payload.entry, close_date, shared)
    pending = sum(not item["handled"] for item in issues)
    if pending:
        return {"issues": issues, "pending": pending, "month": month}
    if not upcoming and not previous:
        raise HTTPException(400, "当前名单没有可入账的员工。")
    affected = previous.keys() | upcoming.keys()
    circles = {row["circle_id"] for row in [*previous.values(), *upcoming.values()]}
    ensure_employee_month_open(db, month, affected, circles, "导入季度效率加分")
    excluded = excluded_employees(db, month, affected)
    previous_credits = {r.id: r for r in db.query(
        RecognitionRecord.id, RecognitionRecord.credited_fraction, RecognitionRecord.scoring_policy_json
    ).filter(RecognitionRecord.id.in_([row["recognition_id"] for row in previous.values()]))} if previous else {}
    old_points = {eid: int(2 * previous_credits[row["recognition_id"]].credited_fraction)
                  for eid, row in previous.items()}
    # A replacement file may omit a person and later put them back. Carry only
    # unresolved LOA offsets from the latest batch of this quarter and entry.
    omitted = {r["employee_id"]: r["loa_unrecovered"] for r in json.loads(current.adjustment_json)
               if r.get("removed") and r.get("loa_unrecovered")} if current else {}
    new_points = {employee_id: 0 if employee_id in excluded else row["points"] for employee_id, row in upcoming.items()}
    decreases = {employee_id for employee_id, value in old_points.items() if value > new_points.get(employee_id, 0)}
    available = available_points_for_employees(db, decreases)
    changes = []
    for employee_id in sorted(affected):
        old, new = previous.get(employee_id), upcoming.get(employee_id)
        old_credit, new_credit = old_points.get(employee_id, 0), new_points.get(employee_id, 0)
        delta = new_credit - old_credit
        pending = (loa_unrecovered(previous_credits[old["recognition_id"]].scoring_policy_json)
                   if old else omitted.pop(employee_id, 0))
        adjustment = quarterly_adjustment(delta, available.get(employee_id, 0), pending,
                                          excluded=employee_id in excluded)
        changes.append({**(new or old), "removed": new is None,
                        "old_score": 0 if employee_id in excluded else old_credit / 2,
                        "file_score": (new or old)["points"] / 2, "loa_excluded": new is not None and employee_id in excluded,
                        "score": new_credit / 2, "credited_points": new_credit, **adjustment})
    confirmation = json_digest({"owner": user.id, "quarter": payload.quarter, "entry": payload.entry, "month": month,
                                "prior": current.id if current else None, "files": payload.files, "issues": issues, "rows": changes})
    return {"month": month, "close_date": close_date, "confirmation": confirmation, "pending": 0,
            "issues": issues, "rows": changes, "previous": batch_summary(current, month, db) if current else None,
            "count": len(upcoming), "total_score": sum(new_points.values()) / 2,
            "points_delta": sum(row["points_delta"] for row in changes), "_omitted": omitted}


@router.get("/status")
def status(quarter: str, entry: str, db: Session = Depends(get_db), user: V2User = Depends(editor)):
    _check_file_scope(user, entry)
    with read_transaction(db):
        month = _configured_month(db, quarter, entry)
        batch = latest_batch(db, quarter, entry)
        if can_correct_archived_scores(user) and not batch:
            return {"month": month, "file_limit_mb": FILE_LIMIT_MB, "batch": None, "files": {}}
        files = _shared_files(db, quarter, entry)
        _, issues = _match_shared(db, entry, _close_date(month), files)
        return {"month": month, "file_limit_mb": FILE_LIMIT_MB, "batch": batch_summary(batch, month, db) if batch else None,
                "files": {slot: _file_summary(item, [issue for issue in issues if issue["slot"] == slot]) for slot, item in files.items()}}


@router.put("/month")
def set_month(payload: MonthSelection, request: Request, db: Session = Depends(get_db), user: V2User = Depends(issuer)):
    if not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", payload.month):
        raise HTTPException(400, "请选择有效的计入月份。")
    with write_transaction(db):
        user = revalidate_user(db, request)
        if not _can_post(user):
            raise HTTPException(403, "当前账号没有调整计入月份的权限。")
        current = _configured_month(db, payload.quarter, payload.entry)
        if current != payload.month:
            _check_month(payload.previous_month, current)
            if latest_batch(db, payload.quarter, payload.entry):
                raise HTTPException(409, "该入口已入账，计入月份已锁定。")
            selection = db.get(QuarterlyEfficiencyMonth, (payload.quarter, payload.entry))
            if selection is None:
                selection = QuarterlyEfficiencyMonth(quarter=payload.quarter, entry=payload.entry)
                db.add(selection)
            selection.month = payload.month
            write_audit(db, user.employee, "调整季度效率计入月份", EFFICIENCY_SOURCE, None,
                        before={"month": current},
                        after={"quarter": payload.quarter, "entry": payload.entry, "month": payload.month},
                        ip_address=client_ip(request))
        db.commit()
    return {"month": payload.month}


@router.get("/history")
def history(quarter: str, db: Session = Depends(get_db), user: V2User = Depends(editor)):
    _check_file_scope(user, "frontline")
    entries = tuple(SLOTS) if _can_post(user) or can_correct_archived_scores(user) else ("frontline",)
    with read_transaction(db):
        months = {entry: _configured_month(db, quarter, entry) for entry in entries}
        batches = db.query(QuarterlyEfficiencyBatch).filter(
            QuarterlyEfficiencyBatch.quarter == quarter, QuarterlyEfficiencyBatch.entry.in_(entries)
        ).order_by(QuarterlyEfficiencyBatch.id.desc()).all()
        latest_revision = {}
        for batch in batches:
            latest_revision[batch.entry] = max(batch.revision, latest_revision.get(batch.entry, 0))
        records = [
            {**batch_summary(batch, months[batch.entry]), "entry": batch.entry,
             "effective": batch.revision == latest_revision[batch.entry]}
            for batch in batches
        ]
    return {"month": months["frontline"], "records": records}


@router.get("/template")
def download_template(entry: str, user: V2User = Depends(editor)):
    if entry not in SLOTS:
        raise HTTPException(400, "请选择有效的导入入口。")
    _check_file_scope(user, entry)
    label = "CM-TR" if entry == "frontline" else "主管及TA主管"
    return FileResponse(
        IMPORT_TEMPLATE, filename=f"{label}季度效率加分导入模板.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.post("/files")
def check_file(request: Request, quarter: str = Form(), entry: str = Form(), slot: str = Form(), file: UploadFile = File(),
               previous_token: str = Form(""), month: str | None = Form(None),
               db: Session = Depends(get_db), user: V2User = Depends(editor)):
    _default_month(quarter, entry)
    _check_file_scope(user, entry)
    if slot not in SLOTS[entry]:
        raise HTTPException(400, "请选择当前入口对应的文件位置。")
    data = file.file.read(FILE_LIMIT + 1)
    name = PurePath((file.filename or "").replace("\\", "/")).name[:240]
    rows = read_workbook(data, name.rpartition(".")[-1].lower())
    with write_transaction(db):
        user = revalidate_user(db, request)
        _check_file_scope(user, entry)
        _require_archived_batch(db, user, quarter, entry)
        current_month = _configured_month(db, quarter, entry)
        _check_month(month, current_month)
        stored = db.get(QuarterlyEfficiencyFile, (quarter, entry, slot))
        if (stored.token if stored else "") != previous_token:
            raise HTTPException(409, "这份文件刚被其他账号更新，请刷新后再提交。")
        before = _file_audit(stored) if stored else None
        if stored is None:
            stored = QuarterlyEfficiencyFile(quarter=quarter, entry=entry, slot=slot)
            db.add(stored)
        stored.token, stored.name = uuid4().hex, name
        stored.rows_json, stored.decisions_json = json.dumps(rows, ensure_ascii=False), "{}"
        stored.uploader_id, stored.uploader_name, stored.uploaded_at = user.id, user.name, datetime.now()
        stored.reviewer_name = stored.reviewed_at = stored.posted_batch_id = None
        _, issues = _match_files(db, entry, _close_date(current_month), {slot: rows}, {})
        result = _file_summary(stored, issues)
        _audit_file(db, request, user, stored, "覆盖季度效率文件" if before else "提交季度效率文件", before)
        db.commit()
    return result


def _file_audit(stored):
    return {"quarter": stored.quarter, "entry": stored.entry, "slot": stored.slot, "name": stored.name,
            "uploader_id": stored.uploader_id, "uploader": stored.uploader_name, "uploaded_at": stored.uploaded_at.isoformat(),
            "reviewer": stored.reviewer_name, "reviewed_at": stored.reviewed_at.isoformat() if stored.reviewed_at else None}


def _audit_file(db, request, user, stored, action, before):
    write_audit(db, user.employee, action, "quarterly_efficiency_file", None,
                before=before, after=_file_audit(stored), ip_address=client_ip(request))


@router.post("/files/{slot}/review")
def review_file(slot: str, payload: FileReview, request: Request, db: Session = Depends(get_db), user: V2User = Depends(editor)):
    _default_month(payload.quarter, payload.entry)
    _check_file_scope(user, payload.entry)
    if slot not in SLOTS[payload.entry]:
        raise HTTPException(400, "请选择当前入口对应的文件位置。")
    with write_transaction(db):
        user = revalidate_user(db, request)
        _check_file_scope(user, payload.entry)
        _require_archived_batch(db, user, payload.quarter, payload.entry)
        month = _configured_month(db, payload.quarter, payload.entry)
        _check_month(payload.month, month)
        close_date = _close_date(month)
        stored = db.get(QuarterlyEfficiencyFile, (payload.quarter, payload.entry, slot))
        if not stored or stored.token != payload.token:
            raise HTTPException(409, "文件或异常处理刚被更新，请刷新后重新核对。")
        rows = json.loads(stored.rows_json)
        old = json.loads(stored.decisions_json)
        _, issues = _match_files(db, payload.entry, close_date, {slot: rows}, {slot: old})
        by_line = {issue["line"]: issue for issue in issues}
        if not payload.decisions or set(payload.decisions) != set(by_line):
            raise HTTPException(409, "异常清单已变化，请刷新后重新核对。")
        for line, decision in payload.decisions.items():
            issue = by_line[line]
            if decision.fingerprint != issue["fingerprint"] or (decision.choice == "use" and not issue["can_use"]):
                raise HTTPException(409, "异常清单已变化，请刷新后重新核对。")
        decisions = {str(line): decision.model_dump() for line, decision in payload.decisions.items()}
        if old != decisions:
            before = _file_audit(stored)
            stored.decisions_json = json.dumps(decisions)
            stored.token, stored.reviewer_name, stored.reviewed_at = uuid4().hex, user.name, datetime.now()
            stored.posted_batch_id = None
            _audit_file(db, request, user, stored, "核对季度效率文件异常", before)
        _, issues = _match_files(db, payload.entry, close_date, {slot: rows}, {slot: decisions})
        result = _file_summary(stored, issues)
        db.commit()
    return result


@router.post("/preview")
def preview(payload: ImportPlan, db: Session = Depends(get_db), user: V2User = Depends(issuer)):
    with read_transaction(db):
        _require_archived_batch(db, user, payload.quarter, payload.entry)
        month = _configured_month(db, payload.quarter, payload.entry)
        plan = _plan(db, user, payload, _shared_files(db, payload.quarter, payload.entry), month)
        plan.pop("_omitted", None)
        return plan


def _recognition(row, user, kind, month, close_date, quarter):
    score = Decimal(row["points"]) / 2
    return RecognitionRecord(
        employee_id=row["employee_id"], employee_no=row["number"], employee_name=row["name"],
        employee_role_snapshot=row["role_name"], employee_role_code_snapshot=row["role"],
        employee_acting_duty_code=row["duty"], home_attraction_id=row["circle_id"], home_attraction_name=row["circle"],
        occurred_attraction_id=row["circle_id"], recognition_date=close_date, recognition_month=month,
        recognition_type_id=kind.id, recognition_type_name=row["label"], content=f"{quarter} · {row['source']}",
        recognizer_employee_id=user.id, recognizer_name=user.name, recognizer_role_snapshot=user.role.name,
        recognizer_role_code_snapshot=user.role.code, recognizer_base_role_code_snapshot=user.base_role.code,
        operator_employee_id=user.id, operator_name=user.name, operator_role_snapshot=user.role.name,
        operator_role_code_snapshot=user.role.code, operator_base_role_code_snapshot=user.base_role.code,
        source=EFFICIENCY_SOURCE, fraction=score, credited_fraction=Decimal(row["credited_points"]) / 2,
        status="confirmed", monthly_cap_rule_code="configured_category",
        scoring_policy_json=json.dumps({"configured": True, "loa_excluded": row["loa_excluded"],
                                        "points_delta": row["points_delta"], "points_due": row["points_due"],
                                        "shortfall": row["shortfall"], "loa_unrecovered": row["loa_unrecovered"],
                                        "loa_offset": row["loa_offset"]}),
    )


@router.post("/commit")
def commit(payload: ImportConfirmation, request: Request, db: Session = Depends(get_db), user: V2User = Depends(issuer)):
    with write_transaction(db):
        user = revalidate_user(db, request)
        if not (_can_post(user) or can_correct_archived_scores(user)):
            raise HTTPException(403, "当前账号没有季度效率加分权限。")
        _require_archived_batch(db, user, payload.quarter, payload.entry)
        if can_correct_archived_scores(user) and not payload.reason.strip():
            raise HTTPException(400, "请填写更正已入账名单的原因")
        month = _configured_month(db, payload.quarter, payload.entry)
        _check_month(payload.month, month)
        receipt = db.query(QuarterlyEfficiencyBatch).filter_by(confirmation=payload.confirmation, operator_id=user.id,
                                                               quarter=payload.quarter, entry=payload.entry).first()
        if receipt:
            result = batch_summary(receipt, month)
            db.rollback()
            return result
        shared = _shared_files(db, payload.quarter, payload.entry)
        plan = _plan(db, user, payload, shared, month)
        if not plan.get("confirmation") or plan["confirmation"] != payload.confirmation:
            raise HTTPException(409, "名单、上一批记录或可用积点已变化，请重新预览确认。")
        old = latest_batch(db, payload.quarter, payload.entry)
        kind = db.query(RecognitionType).filter_by(code=EFFICIENCY_TYPE).one_or_none()
        if kind is None:
            kind = RecognitionType(code=EFFICIENCY_TYPE, name="季度效率加分", active=False)
            db.add(kind)
            db.flush()
        if old:
            old_ids = [row["recognition_id"] for row in json.loads(old.records_json)]
            db.query(RecognitionRecord).filter(RecognitionRecord.id.in_(old_ids)).update({
                "status": "void", "voided_at": datetime.now(), "voided_by": user.id,
                "voided_by_name": user.name, "voided_from_status": "confirmed", "void_reason": "季度效率名单覆盖",
            }, synchronize_session=False)
        batch = QuarterlyEfficiencyBatch(quarter=payload.quarter, entry=payload.entry,
                                         revision=(old.revision + 1 if old else 1), confirmation=payload.confirmation,
                                         operator_id=user.id, operator_name=user.name,
                                         records_json="[]", adjustment_json="[]")
        db.add(batch)
        active = []
        for row in plan["rows"]:
            if not row["removed"]:
                record = _recognition(row, user, kind, plan["month"], plan["close_date"], payload.quarter)
                db.add(record)
                active.append((row, record))
        db.flush()
        batch.records_json = json.dumps([{**row, "recognition_id": record.id} for row, record in active], ensure_ascii=False)
        carry = [{"employee_id": eid, "removed": True, "loa_unrecovered": points}
                 for eid, points in plan["_omitted"].items()]
        batch.adjustment_json = json.dumps(plan["rows"] + carry, ensure_ascii=False)
        for row in plan["rows"]:
            if not row["points_due"]:
                continue
            db.add(ActivityPointsEntry(
                employee_id=row["employee_id"], recognition_id=None, revision=batch.revision,
                delta=row["points_delta"], kind=EFFICIENCY_SOURCE, origin=EFFICIENCY_SOURCE,
                business_date=plan["close_date"], detail_json=json.dumps({
                    "category": row["label"], "signer_name": user.name, "source": row["source"],
                    "quarter": payload.quarter, "score_month": plan["month"], "batch_id": batch.id,
                    "points_due": row["points_due"], "shortfall": row["shortfall"], "loa_offset": row["loa_offset"],
                    "overwritten": old is not None,
                }, ensure_ascii=False),
            ))
        result = batch_summary(batch, month)
        for item in shared.values():
            item.posted_batch_id = batch.id
            item.token = uuid4().hex
        write_audit(db, user.employee, "覆盖季度效率加分" if old else "导入季度效率加分", EFFICIENCY_SOURCE, batch.id,
                    before=plan["previous"], after={**result, "files": [_file_audit(item) for item in shared.values()]},
                    ip_address=client_ip(request), reason=payload.reason.strip() or None)
        db.commit()
    invalidate_data_caches()
    return result
