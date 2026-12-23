"""Explicit offline operation, never invoked during startup. Default is read-only."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.date_utils import add_calendar_months, subtract_calendar_months
from app.deduction_policy import RETIRED_CLOCK_CODES, unused_statement_upgrade_filters, upgrade_type_codes
from app.services.audit import write_audit
from app.v2_models import (
    AuditLog, DeductionLevel, DeductionOriginalUpgrade, DeductionRecord,
    DeductionType, DeductionUpgradeRequest,
)

EARLY = "ATT_EARLY_CLOCK"
LATE = "ATT_LATE_CLOCK"
LEAVE = "ATT_EARLY_LEAVE_WITHIN_30"
TARDY = "ATT_LATE_WITHIN_30"
MISSING = "ATT_MISSING_CLOCK"
PLAN = {
    27: ("2026-09-09", EARLY, LEAVE),
    100: ("2026-10-19", EARLY, LEAVE),
    153: ("2026-11-03", EARLY, LEAVE),
    188: ("2026-11-14", LATE, MISSING),
    209: ("2026-11-20", EARLY, LEAVE),
    223: ("2026-11-23", EARLY, LEAVE),
    313: ("2026-12-16", LATE, TARDY),
    318: ("2026-12-21", LATE, TARDY),
    321: ("2026-12-22", LATE, TARDY),
    322: ("2026-12-22", LATE, TARDY),
}
# Verify the ordered registration names without distributing a staff roster.
NAME_DIGEST = "a2e5b7f433eea70617c5184b2b4c66245e8bf0c32a4eeebbdf420981473aaa0c"
APPLY = "合并考勤声明类型-v1"
UNDO = "撤回考勤声明类型合并-v1"


def _snapshot(row):
    fields = {c.name: getattr(row, c.name) for c in row.__table__.columns}
    encoded = json.dumps(fields, sort_keys=True, default=str).encode()
    return dict(type_id=row.deduction_type_id, type_name=row.deduction_type_name,
                fingerprint=hashlib.sha256(encoded).hexdigest())


def _plan(db, undo):
    types = {t.code: t for t in db.query(DeductionType)}
    statement = db.query(DeductionLevel).filter_by(code="STATEMENT", active=True).one()
    rows = {r.id: r for r in db.query(DeductionRecord).filter(DeductionRecord.id.in_(PLAN))}
    if rows.keys() != PLAN.keys() or len({r.employee_id for r in rows.values()}) != len(PLAN):
        raise ValueError("声明清单缺失或人员重复")
    names = "|".join(rows[i].employee_name for i in PLAN)
    if hashlib.sha256(names.encode()).hexdigest() != NAME_DIGEST:
        raise ValueError("声明人员与清单不符")
    extra = db.query(DeductionRecord.id).filter(
        DeductionRecord.deduction_type_id.in_([types[c].id for c in RETIRED_CLOCK_CODES]),
        DeductionRecord.status != "void", ~DeductionRecord.id.in_(PLAN)).all()
    if extra:
        raise ValueError(f"存在清单外的旧类型记录，请复核 {extra}")
    changes = []
    for key, (day, old, new) in PLAN.items():
        row = rows[key]
        log = db.query(AuditLog).filter_by(entity_type="deduction", entity_id=str(key)).filter(
            AuditLog.action.in_([APPLY, UNDO])).order_by(AuditLog.id.desc()).first()
        applied = bool(log and log.action == APPLY)
        if log and _snapshot(row) != json.loads(log.after_json):
            raise ValueError(f"#{key} 自上次操作后已有变动，不能覆盖")
        if applied != undo:
            continue
        source, target = (new, old) if undo else (old, new)
        if (row.incident_date != day or row.deduction_type_id != types[source].id
                or row.material_status != "ready" or db.get(DeductionOriginalUpgrade, key)
                or not db.query(DeductionRecord.id).filter(
                    DeductionRecord.id == key, *unused_statement_upgrade_filters(statement.id)).first()):
            raise ValueError(f"#{key} 日期、类型、材料或升级资格已变化")
        if not undo and not types[target].active:
            raise ValueError(f"#{key} 目标类型已停用")
        if db.query(DeductionUpgradeRequest.id).filter(
                (DeductionUpgradeRequest.first_deduction_id == key) |
                (DeductionUpgradeRequest.second_deduction_id == key),
                ~DeductionUpgradeRequest.status.in_(["rejected", "reclassified"])).first():
            raise ValueError(f"#{key} 已有关联升级工单")
        event = date.fromisoformat(day)
        group = upgrade_type_codes(new)
        matches = db.query(DeductionRecord.id).join(DeductionType).filter(
            DeductionRecord.employee_id == row.employee_id, DeductionRecord.id != key,
            DeductionType.code.in_(group), *unused_statement_upgrade_filters(statement.id),
            DeductionRecord.incident_date.between(subtract_calendar_months(event, 3).isoformat(),
                                                 add_calendar_months(event, 3).isoformat())).all()
        if matches:
            raise ValueError(f"#{key} 可能与 {matches} 配对，请先复核")
        name = json.loads(log.before_json)["type_name"] if undo else types[target].name
        changes.append((row, types[target].id, name))
    if changes and len(changes) != len(PLAN):
        raise ValueError("迁移审计状态不完整")
    return changes


def run(path: Path, mode="check"):
    if mode not in {"check", "apply", "undo"}:
        raise ValueError(mode)
    uri = path.resolve(strict=True).as_uri() + ("?mode=ro" if mode == "check" else "?mode=rw")
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    try:
        with Session(engine) as db:
            db.execute(text("PRAGMA foreign_keys=ON"))
            db.execute(text("BEGIN" if mode == "check" else "BEGIN IMMEDIATE"))
            changes = _plan(db, mode == "undo")
            ids = [row.id for row, _, _ in changes]
            if mode == "check" or not changes:
                return ids
            for row, target_id, name in changes:
                before = _snapshot(row)
                row.deduction_type_id, row.deduction_type_name = target_id, name
                after = _snapshot(row)
                db.flush()
                db.refresh(row)
                if _snapshot(row) != after:
                    raise ValueError(f"#{row.id} 写入校验失败")
                write_audit(db, None, UNDO if mode == "undo" else APPLY, "deduction", row.id,
                            before=before, after=after, reason="考勤类型统一，保留原事件、分值和规则快照")
            db.commit()
            return ids
    finally:
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--mode", choices=["check", "apply", "undo"], default="check")
    args = parser.parse_args()
    print(args.mode, run(args.database, args.mode))
