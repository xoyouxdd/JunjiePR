"""轮岗运行：时钟、名单、当天状态的加载与保存、后台推进、待办同步、页面数据。

所有修改当天状态的操作都在 RUNTIME.lock 内进行；后台线程每秒按时钟推进一次。
时间一律用当天零点起的分钟数；后台按当前规则的时间边界推进。
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import sqlite3
import threading
import time
from time import monotonic
from contextlib import ExitStack, contextmanager, nullcontext
from copy import deepcopy
from datetime import date as Date, datetime, timedelta
from functools import lru_cache, wraps
from uuid import uuid4

from sqlalchemy import bindparam, case, event, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.rotation import engine as E, screen_messages
from app.rotation.batch_preview import BatchPreviews, upcoming_batches
from app.rotation.models import (
    RotationConfig,
    RotationDay,
    RotationDuty,
    RotationEvent,
    RotationNotice,
    RotationRosterEntry,
    RotationRosterUpload,
    RotationSegment,
    RotationSnapshot,
)
from app.rotation.roster import SICK_LEAVE_RE, classify
from app.rotation.update_signal import UpdateSignal
from app.rotation.namespace import tables_for, runtime_for, runtime_for_row
from app.database.connection import RotationSession, SessionLocal, read_transaction
from app.activity_priority import (
    clock_write_priority, rotation_priority, schedule_clock_hint, set_clock_retry, take_clock_release,
    note_shift_deadline, shift_delay, clear_shift_deadlines,
)
from app.runtime_environment import environment_kind


logger = logging.getLogger(__name__)

DAY_END = 24 * 60
PREARRANGE_MINUTE = 60
ActionError = E.ActionError


class ConfirmationConflict(ActionError):
    """The arrangement shown at confirmation time is no longer current."""


LEGACY_READ_ONLY = '旧版轮岗记录仅供查看，无法继续确认或调整'
ROTATION_CONTACTS_SETTING = 'rotationContacts'


class Runtime:
    def __init__(self):
        self.lock = threading.RLock()
        self.projection_lock = threading.Lock()
        self.version = 0
        self.draft_version = 0
        self.sync_epoch = uuid4().hex
        self.cache: dict[tuple[int, str], tuple[int, dict]] = {}
        self.projections: dict[tuple, tuple[tuple, dict]] = {}
        self.pending_days: dict[tuple, tuple[str, dict]] = {}
        self.personal_views: dict[tuple[int, str], dict] = {}
        self.personal_versions: dict[str, int] = {}
        self.updates = UpdateSignal()
        self.batch_previews = BatchPreviews(self)

    def bump(self, *, affects_drafts=True):
        # Publish the hint before the SSE version. A reader seeing a new
        # board version must also see all draft invalidations through it.
        if affects_drafts:
            self.draft_version = self.version + 1
        self.version += 1
        with self.projection_lock:
            self.projections.clear()
            self.pending_days.clear()


RUNTIME = Runtime()

_TRANSACTION_KEY = "rotation_transaction"


@contextmanager
def transaction(db: Session):
    """Serialize a complete rotation transaction, including commit and cache publication.

    Nested operations (prearrangement and test reset) share the outer commit. A
    failed operation rolls back its events, duties, notices and private state;
    no uncommitted state or version is ever exposed to another request.
    """
    RUNTIME = runtime_for(db)
    with RUNTIME.lock:
        if _TRANSACTION_KEY in db.info:
            yield
            return
        pending = {"days": {}, "personal_views": {}, "people": set(), "changed": False, "affects_drafts": False,
                   "batch_inputs": {}, "clock_from": {}}
        db.info[_TRANSACTION_KEY] = pending
        try:
            yield
            db.commit()
        except BaseException:
            db.rollback()
            raise
        else:
            for key, saved in pending["days"].items():
                if saved is None:
                    RUNTIME.cache.pop(key, None)
                    pending["people"].update(RUNTIME.personal_views.pop(key, {}))
                else:
                    version, serialized = saved
                    RUNTIME.cache[key] = (version, json.loads(serialized))
                try:
                    starts, settings = pending['batch_inputs'].get(key, ((), None))
                    retired = RUNTIME.batch_previews.committed(
                        (id(db.get_bind()), *key), saved, starts, settings,
                        pending['clock_from'].get(key), _batch_history_reader(db, key))
                    pending['people'].update(retired)
                except Exception:
                    # A display failure must never turn a committed check-in into a failed response.
                    logger.exception('Cannot schedule batch forecast for %s', key)
            if pending["changed"]:
                RUNTIME.bump(affects_drafts=pending["affects_drafts"])
                for key, (before, after) in pending["personal_views"].items():
                    pending["people"].update(pid for pid in before.keys() | after.keys() if before.get(pid) != after.get(pid))
                    RUNTIME.personal_views[key] = after
                for attraction in {key[0] for key in pending["personal_views"]}:
                    days = sorted((key for key in RUNTIME.personal_views if key[0] == attraction), reverse=True)
                    for expired in days[2:]:
                        RUNTIME.personal_views.pop(expired)
                for pid in pending["people"]:
                    RUNTIME.personal_versions[pid] = RUNTIME.version
                RUNTIME.updates.publish(pending["people"])
        finally:
            db.info.pop(_TRANSACTION_KEY, None)


def transactional(fn):
    @wraps(fn)
    def wrapped(db: Session, *args, **kwargs):
        RUNTIME = runtime_for(db)
        with RUNTIME.lock:
            with transaction(db):
                result = fn(db, *args, **kwargs)
            if isinstance(result, dict) and "version" in result:
                result["version"] = RUNTIME.version
        return result
    return wrapped


def mark_changed(db: Session, *, affects_drafts: bool = True) -> None:
    pending = db.info[_TRANSACTION_KEY]
    pending["changed"] = True
    # A live save in the same transaction must not mask a roster/config edit.
    if affects_drafts:
        pending["affects_drafts"] = True


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- 配置与时钟

# Cache statement construction for the two table namespaces only. Values,
# permissions and ORM rows always come from the requesting session.
@lru_cache(maxsize=2)
def _config_select(model):
    return select(model).where(model.attraction_id == bindparam("circle")).limit(1)


@lru_cache(maxsize=2)
def _day_select(model):
    return select(model).where(
        model.attraction_id == bindparam("circle"), model.work_date == bindparam("day"),
    ).limit(1)


@lru_cache(maxsize=2)
def _notices_select(model):
    return select(model).where(
        model.attraction_id == bindparam("circle"), model.employee_no == bindparam("person"),
        model.work_date == bindparam("day"),
    ).order_by(model.status.desc(), model.updated_at.desc(), model.id.desc()).limit(30)


def load_config(db: Session, attraction_id: int, *, read_only: bool = False) -> RotationConfig:
    RotationConfig = tables_for(db).RotationConfig
    if read_only:
        found = db.info.get('rotation_read_snapshot', {}).get((RotationConfig, attraction_id))
        if found is not None:
            return found
    query = _config_select(RotationConfig)
    refresh = not read_only and not db.dirty
    if refresh:
        query = query.execution_options(populate_existing=True)
    cfg = db.scalars(query, {"circle": attraction_id}).first()
    if not cfg:
        baseline = None
        if db.info.get('rotation_formal'):
            from app.rotation.namespace import TEST_TABLES
            baseline = db.query(TEST_TABLES.RotationConfig).filter_by(attraction_id=attraction_id).first()
        cfg = RotationConfig(
            attraction_id=attraction_id,
            lines_json=baseline.lines_json if baseline else _dumps(E.DEFAULT_LINES),
            settings_json=baseline.settings_json if baseline else _dumps({}),
            clock_json=_dumps({"mode": "real"}),
        )
        if not read_only:
            db.add(cfg)
            db.flush()
    elif not read_only and not refresh and cfg not in db.dirty:
        # Dependencies or a caller may have loaded this row before taking the lock.
        db.refresh(cfg)
    return cfg


def settings_of(cfg: RotationConfig) -> dict:
    saved = json.loads(cfg.settings_json or "{}")
    return {**E.DEFAULT_SETTINGS, **{k: v for k, v in saved.items()
                                    if k in E.DEFAULT_SETTINGS or k == 'lateShiftsByDay'}}


def lines_of(cfg: RotationConfig, work_date: str | None = None) -> list[dict]:
    lines = json.loads(cfg.lines_json)
    E.trim_unused_spares({'lines': lines})
    if E.seven_post_priorities(lines) is E.SEVEN_1126_PRIORITY:
        for line in lines:
            for post in line['posts']:
                if post['name'].strip() == '铁马出口':
                    post['seven'] = E.SEVEN_1126_PRIORITY['铁马出口']
    return E.initial_lines_for_date(lines, work_date) if work_date else lines


def clock_state(cfg: RotationConfig) -> dict:
    state = json.loads(cfg.clock_json or '{"mode": "real"}')
    # Old sandbox dates can be paused in production databases. After removing
    # the sandbox clock controls, read the real clock without rewriting the row.
    if state.get("mode") == "sim" and isinstance(cfg, RotationConfig) and environment_kind() == "production":
        return {"mode": "real"}
    return state


def clock_now(cfg: RotationConfig) -> tuple[str, float]:
    """轮岗工作日和分钟。跨夜运营时分钟数可超过 1440。"""
    state = clock_state(cfg)
    if state.get("mode") != "sim":
        now = datetime.now()
        from app.rotation.forecast_service import work_clock
        return work_clock(cfg, now.date().isoformat(), now.hour * 60 + now.minute + now.second / 60)
    minute = float(state["minute"])
    if not state.get("paused"):
        minute += (time.time() - float(state["real_ts"])) * float(state.get("speed", 1)) / 60
    from app.rotation.forecast_service import work_clock
    return work_clock(cfg, state['date'], min(minute, 3 * DAY_END))


def set_sim_clock(cfg: RotationConfig, day: str, minute: float, *, speed: float | None = None, paused: bool | None = None) -> None:
    state = clock_state(cfg)
    cfg.clock_json = _dumps({
        "mode": "sim",
        "date": day,
        "minute": min(float(minute), 3 * DAY_END),
        "real_ts": time.time(),
        "speed": float(speed if speed is not None else state.get("speed", 1)),
        "paused": bool(paused if paused is not None else state.get("paused", False)),
    })


def clock_payload(cfg: RotationConfig) -> dict:
    state = clock_state(cfg)
    day, minute = clock_now(cfg)
    sim = state.get("mode") == "sim"
    return {
        "mode": state.get("mode", "real"),
        "date": day,
        "minute": minute,
        "speed": float(state.get("speed", 1)) if sim else 1.0,
        "paused": bool(state.get("paused")) if sim else False,
        "server_ts": time.time(),
    }


# ---------------------------------------------------------------- 名单

def week_bounds(day: str) -> tuple[str, str]:
    """周日到周六，与 ZTP 周班表一致。"""
    d = Date.fromisoformat(day)
    start = d - timedelta(days=(d.weekday() + 1) % 7)
    return start.isoformat(), (start + timedelta(days=6)).isoformat()


def roster_upload_for(db: Session, attraction_id: int, day: str) -> RotationRosterUpload | None:
    """某天使用的名单：按天上传的优先，其次按周上传的，同类取最新一次。"""
    RotationRosterEntry = tables_for(db).RotationRosterEntry
    RotationRosterUpload = tables_for(db).RotationRosterUpload
    base = db.query(RotationRosterUpload).filter(
        RotationRosterUpload.attraction_id == attraction_id,
        RotationRosterUpload.start_date <= day,
        RotationRosterUpload.end_date >= day,
    )
    return (
        base.filter(RotationRosterUpload.scope.in_(("day", "week")))
        .join(RotationRosterEntry, RotationRosterEntry.upload_id == RotationRosterUpload.id)
        .filter(RotationRosterEntry.work_date == day)
        .order_by(RotationRosterUpload.scope.asc(), RotationRosterUpload.id.desc())
        .first()
    )


def draft_roster_changed(db: Session, attraction_id: int, day: str, state: dict) -> bool:
    upload = roster_upload_for(db, attraction_id, day)
    return upload is not None and state.get('rosterUploadId') != upload.id


def weekly_day_cells(db, upload, day):
    if not db.info.get('rotation_formal') or upload.scope != 'week':
        return {}
    from app.rotation.weekly import overrides_for_day
    return overrides_for_day(db, upload, day)


def display_roster_upload(db, attraction_id, day):
    row = day_row(db, attraction_id, day)
    if row and (row.status != 'draft' or day < clock_now(load_config(db, attraction_id,read_only=True))[0]):
        uid = json.loads(row.state_json).get('rosterUploadId')
        if uid:
            return db.get(tables_for(db).RotationRosterUpload, uid)
    return roster_upload_for(db, attraction_id, day)


def roster_for(db: Session, attraction_id: int, day: str, *, upload=None) -> dict | None:
    """把某天的名单转成引擎使用的结构。"""
    RotationRosterEntry = tables_for(db).RotationRosterEntry
    if upload is None:
        upload = roster_upload_for(db, attraction_id, day)
    if not upload:
        return None
    rows = db.query(RotationRosterEntry).filter(RotationRosterEntry.upload_id == upload.id, RotationRosterEntry.work_date == day).all()
    hours = json.loads(upload.hours_json or "{}")
    return {
        "people": {r.employee_no: {"pid": r.employee_no, "name": r.name, "type": r.person_type,
                                   "mark": r.mark, "name_remark": r.name_remark} for r in rows},
        "days": {day: {r.employee_no: r.cell_raw for r in rows}},
        "hours": {day: hours[day]} if day in hours else {},
        "weekly": weekly_day_cells(db, upload, day),
    }


@transactional
def save_roster(db: Session, attraction_id: int, parsed: dict, *, scope: str, file_name: str, uploader_id: int | None, uploader_name: str, only_date: str | None = None) -> RotationRosterUpload:
    RotationRosterEntry = tables_for(db).RotationRosterEntry
    RotationRosterUpload = tables_for(db).RotationRosterUpload
    if scope not in ("week", "day"):
        raise ActionError("上传范围只能是按周或按天")
    dates = sorted(parsed["days"])
    if scope == "day":
        if only_date is None:
            if len(dates) != 1:
                raise ActionError("按天上传请选择要导入的日期")
            only_date = dates[0]
        if only_date not in parsed["days"]:
            raise ActionError(f"名单里没有 {only_date} 这一天")
        dates = [only_date]
    if not dates:
        raise ActionError("名单里没有任何日期")
    upload = RotationRosterUpload(
        attraction_id=attraction_id,
        scope=scope,
        start_date=dates[0],
        end_date=dates[-1],
        file_name=file_name[:255],
        hours_json=_dumps({d: parsed.get("hours", {}).get(d) for d in dates if parsed.get("hours", {}).get(d)}),
        uploaded_by_id=uploader_id,
        uploaded_by_name=uploader_name[:100],
    )
    db.add(upload)
    db.flush()
    name_remarks = parsed.get("name_remarks", {})
    count = 0
    for d in dates:
        for no, cell in parsed["days"][d].items():
            person = parsed["people"].get(no, {})
            db.add(RotationRosterEntry(
                upload_id=upload.id,
                attraction_id=attraction_id,
                work_date=d,
                employee_no=no,
                name=person.get("name", no),
                person_type=(person.get("type") or "")[:30],
                mark=(person.get("mark") or "")[:30],
                cell_raw=(cell or "")[:255],
                name_remark=name_remarks.get(d, {}).get(no, ""),
            ))
            count += 1
    upload.entry_count = count
    if scope == 'week' and db.info.get('rotation_formal'):
        from app.rotation.weekly import initialize_duties
        initialize_duties(db, upload, parsed, dates)
    mark_changed(db)
    return upload


def roster_upload_history(db: Session, attraction_id: int, before_id: int | None, limit: int) -> dict:
    Upload = tables_for(db).RotationRosterUpload
    query = db.query(Upload.id, Upload.uploaded_by_name, Upload.created_at, Upload.file_name,
                     Upload.start_date, Upload.end_date).filter(Upload.attraction_id == attraction_id)
    if before_id is not None:
        query = query.filter(Upload.id < before_id)
    rows = query.order_by(Upload.id.desc()).limit(limit + 1).all()
    return {
        "items": [
            {"uploaded_by_name": row.uploaded_by_name, "uploaded_at": row.created_at.isoformat(timespec="seconds"),
             "file_name": row.file_name, "start_date": row.start_date, "end_date": row.end_date}
            for row in rows[:limit]
        ],
        "next_before_id": rows[limit - 1].id if len(rows) > limit else None,
    }


def _roster_versions(upload, day, roster):
    # 重传同名文件也会生成新的上传记录。周表调整只影响对应日期。
    weekly = roster['weekly']
    sync = hashlib.sha256(_dumps(weekly).encode()).hexdigest() if weekly else ''
    return {'weekly_sync': sync, 'revision': f'{day}:{upload.id}:{sync}'}


def roster_summary(db: Session, attraction_id: int, day: str, *, upload_id=None) -> dict:
    upload = (db.get(tables_for(db).RotationRosterUpload, upload_id) if upload_id
              else roster_upload_for(db, attraction_id, day))
    if not upload:
        return {"date": day, "available": False, "people": []}
    entry = tables_for(db).RotationRosterEntry
    rows = db.query(entry.employee_no, entry.name, entry.name_remark, entry.cell_raw).filter(
        entry.upload_id == upload.id, entry.work_date == day)
    # Preserve the roster's last entry per employee and stable name ordering.
    by_person = {no: (name, remark, cell) for no, name, remark, cell in rows}
    overrides = weekly_day_cells(db, upload, day)
    people = []
    for no, (name, remark, cell) in sorted(by_person.items(), key=lambda kv: kv[1][0]):
        weekly = overrides.get(no, {})
        cell = weekly.get('shift', cell)
        info = classify(cell)
        people.append({"employee_no": no, "name": name, "name_remark": remark,
                       "cell": cell, "kind": info["kind"], "label": info.get("label", ""),
                       **({"weekly": weekly} if weekly else {})})
    return {
        "date": day,
        "available": True,
        "scope": upload.scope,
        "file_name": upload.file_name,
        "hours": json.loads(upload.hours_json or "{}").get(day),
        "people": people,
        **_roster_versions(upload, day, {"weekly": overrides}),
    }


def add_excluded_roster_remarks(db: Session, state: dict, people: list[dict]) -> None:
    upload_id = state.get('rosterUploadId')
    excluded = {p['pid']: p for p in people if p.get('role') == 'excluded'}
    if not upload_id or not excluded:
        return
    entry = tables_for(db).RotationRosterEntry
    rows = db.query(entry.employee_no, entry.name_remark).filter(
        entry.upload_id == upload_id, entry.work_date == state['date'],
        entry.employee_no.in_(excluded), entry.name_remark != '',
    )
    for pid, remark in rows:
        excluded[pid]['rosterNameRemark'] = remark


def off_people_view(db: Session, attraction_id: int, state: dict) -> list[dict]:
    off = state.get('off', [])
    missing_shifts = {p['pid'] for p in off if SICK_LEAVE_RE.search(p['label']) and 'start' not in p}
    upload_id = state.get('rosterUploadId')
    if not missing_shifts or not upload_id:
        return off
    entry = tables_for(db).RotationRosterEntry
    rows = db.query(entry.employee_no, entry.cell_raw).filter(
        entry.attraction_id == attraction_id, entry.upload_id == upload_id,
        entry.work_date == state['date'], entry.employee_no.in_(missing_shifts),
    )
    shifts = {}
    for pid, cell in rows:
        shift = classify(cell)
        if shift.get('label') == '病假' and 'start' in shift:
            shifts[pid] = {'start': shift['start'], 'end': shift['end']}
    return [{**p, **shifts.get(p['pid'], {})} for p in off]


# ---------------------------------------------------------------- 本周统计

def week_minutes(db: Session, attraction_id: int, day: str) -> dict:
    RotationSegment = tables_for(db).RotationSegment
    start, end = week_bounds(day)
    out: dict = {}
    rows = (
        db.query(RotationSegment.employee_no, RotationSegment.line, func.sum(RotationSegment.minutes))
        .filter(RotationSegment.attraction_id == attraction_id, RotationSegment.work_date >= start, RotationSegment.work_date <= end)
        .group_by(RotationSegment.employee_no, RotationSegment.line)
        .all()
    )
    for no, line, minutes in rows:
        out.setdefault(no, {})[line] = float(minutes or 0)
    return out


def duty_counts(db: Session, attraction_id: int, day: str) -> dict:
    RotationDuty = tables_for(db).RotationDuty
    start, end = week_bounds(day)
    out: dict = {}
    rows = (
        db.query(RotationDuty.employee_no, RotationDuty.kind, func.count(RotationDuty.id))
        .filter(RotationDuty.attraction_id == attraction_id, RotationDuty.work_date >= start, RotationDuty.work_date <= end, RotationDuty.work_date != day)
        .group_by(RotationDuty.employee_no, RotationDuty.kind)
        .all()
    )
    for no, kind, n in rows:
        out.setdefault(no, {})[kind] = n
    return out


def completed_push7(db: Session, attraction_id: int, day: str) -> dict:
    """Read actual executions, including older workflow logs, in workday order."""
    from app.employee_numbers import employee_number
    from app.rotation.history import reverted_legacy_push7
    from sqlalchemy import and_, or_

    event = tables_for(db).RotationEvent
    purpose = func.json_extract(event.detail_json, '$.purpose')
    rows = db.query(event.id, event.employee_no, event.work_date, event.minute, event.event_type, event.line,
                    event.detail_json).filter(
        event.attraction_id == attraction_id, event.work_date <= day,
        or_(event.event_type == 'push7',
            and_(event.event_type.in_(('depart', 'manual_forecast_complete')), purpose == 'push7'),
            event.event_type == 'workflow_restore'),
    ).order_by(event.id)
    undone, checkpoints, events = set(), {}, []
    for row in rows:
        detail = json.loads(row.detail_json or '{}')
        if row.event_type == 'workflow_restore':
            undone.update(detail.get('reverted_push7', []))
            if detail.get('checkpoints'):
                checkpoints.setdefault(row.work_date, set()).update(detail['checkpoints'])
        elif row.employee_no and not row.employee_no.startswith('temporary:'):
            events.append((row, detail))
    legacy_undone = reverted_legacy_push7(db, attraction_id, events, checkpoints)
    history = {}
    seen = set()
    for row, detail in events:
        if row.id in legacy_undone:
            continue
        execution = detail.get('push7_execution')
        # New same-day executions are read from the live state, including undo.
        if execution:
            if row.work_date == day or execution in undone or execution in seen:
                continue
            seen.add(execution)
        pid = employee_number(row.employee_no)
        count, last_day, last_minute = E.push7_rank(history, pid)
        history[pid] = [count + 1, *max((last_day, last_minute), (row.work_date, row.minute))]
    return history


def _batch_history_reader(db, day_key):
    """Keep only the engine and scope. A worker must never reuse the request session."""
    engine = db.get_bind().engine
    formal = bool(db.info.get('rotation_formal'))

    def read():
        with Session(bind=engine, autoflush=False, info={'rotation_formal': formal}) as reader:
            with read_transaction(reader):
                return completed_push7(reader, *day_key)

    return read


def write_lost_property_duties(db: Session, attraction_id: int, day: str, plan: dict) -> None:
    RotationDuty = tables_for(db).RotationDuty
    db.query(RotationDuty).filter(RotationDuty.attraction_id == attraction_id, RotationDuty.work_date == day).delete(synchronize_session=False)
    for no in dict.fromkeys(plan.get("lost", [])):
        db.add(RotationDuty(attraction_id=attraction_id, work_date=day, employee_no=no, kind="lost"))


# ---------------------------------------------------------------- 引擎挂钩

class DbHooks:
    """引擎写日志、在线段，读本周累计。"""

    def __init__(self, db: Session, attraction_id: int, day: str, *, identity_state=None):
        self.db = db
        self.attraction_id = attraction_id
        self.day = day
        self.identity_state = identity_state
        self.now = 0.0
        self._week = None

    def log(self, typ, actor, pid, line, post, detail):
        RotationEvent = tables_for(self.db).RotationEvent
        self.db.add(RotationEvent(**self.event_values(typ, actor, pid, line, post, detail)))

    def event_values(self, typ, actor, pid, line, post, detail):
        # Future recommendations depend on completed_push7, including batch
        # inserts (which bypass log) and corrections of previous executions.
        if typ in ('push7', 'workflow_restore') or (
                typ in ('depart', 'manual_forecast_complete') and (detail or {}).get('purpose') == 'push7'):
            pending = self.db.info.get(_TRANSACTION_KEY)
            if pending is not None:
                pending['affects_drafts'] = True
        if hasattr(actor, "kind"):
            actor_type = 'employee' if getattr(actor, 'formal', False) and getattr(actor, 'entered_by', None) else actor.kind
            actor_id, actor_name = actor.actor_id, actor.name
            if getattr(actor,'formal',False) and getattr(actor,'temporary',False): actor_type='temporary'
            if getattr(actor, 'formal', False):
                number = getattr(actor, 'member_employee_no', None) or getattr(getattr(actor, 'account', None), 'login_account', None)
                if number:
                    detail = {**(detail or {}), 'rotation_actor_no': number}
        else:
            actor_type, actor_id, actor_name = "system", None, "系统" if actor == "system" else str(actor)
        if self.db.info.get('rotation_formal') and pid:
            from app.rotation.participation import record_identity
            metadata=record_identity(self.db,self.attraction_id,self.day,pid,state=self.identity_state)
            if metadata:detail={**(detail or {}),'rotation_identity':metadata}
            from app.rotation.temporary import was_temporary
            if metadata.get('temporary') or not metadata and was_temporary(self.db,self.attraction_id,pid,datetime.now()):
                detail={**(detail or {}),'rotation_temporary':True}
        return dict(
            attraction_id=self.attraction_id,
            work_date=self.day,
            minute=self.now,
            actor_type=actor_type,
            actor_id=actor_id,
            actor_name=actor_name,
            event_type=typ,
            employee_no=pid,
            line=line,
            post=post,
            detail_json=_dumps(detail) if detail else None,
        )

    def segment(self, pid, line, start, end):
        RotationSegment = tables_for(self.db).RotationSegment
        self.db.add(RotationSegment(**self.segment_values(pid, line, start, end)))
        self.invalidate_week_minutes()

    def invalidate_week_minutes(self):
        self._week = None

    def segment_values(self, pid, line, start, end):
        return dict(
            attraction_id=self.attraction_id, work_date=self.day, employee_no=pid, line=line,
            start_min=start, end_min=end, minutes=max(0.0, end - start),
        )

    def week_minutes(self):
        if self._week is None:
            self.db.flush()
            self._week = week_minutes(self.db, self.attraction_id, self.day)
        return self._week

    def push7_history(self):
        return completed_push7(self.db, self.attraction_id, self.day)


# ---------------------------------------------------------------- 当天状态

def day_row(db: Session, attraction_id: int, day: str) -> RotationDay | None:
    RotationDay = tables_for(db).RotationDay
    query = _day_select(RotationDay)
    params = {"circle": attraction_id, "day": day}
    if not db.dirty:
        return db.scalars(query.execution_options(populate_existing=True), params).first()
    row = db.scalars(query, params).first()
    if row is not None and row not in db.dirty:
        db.refresh(row)
    return row


def day_state(row: RotationDay, *, use_cache: bool = True, decoded=None) -> dict:
    """Return a private copy; engines must never mutate the committed cache."""
    RUNTIME = runtime_for_row(row)
    key = (row.attraction_id, row.work_date)
    cached = RUNTIME.cache.get(key) if use_cache else None
    if cached and cached[0] == row.version:
        # The committed cache was decoded from JSON. It has no shared mutable
        # references or cycles, so the view copier also gives a private tree.
        state = _copy_view(cached[1])
    elif not use_cache and decoded is not None and row.state_json in decoded:
        # The personal view is the last consumer and owns this private copy.
        state = decoded.pop(row.state_json)
    else:
        state = json.loads(row.state_json)
    if state.get('ruleVersion') == 2:
        from app.rotation.forecast import upgrade_opening_requests
        upgrade_opening_requests(state)
        if state['status'] in ('draft', 'live'):
            if 'openingOp' not in state:
                from sqlalchemy.orm import object_session
                from app.rotation.opening_op import prepare
                prepare(object_session(row), state)
            E.clear_retired_101(state)
            E.trim_unused_spares(state)
            if state.get('initialDraft'):
                E.trim_unused_spares(state['initialDraft'])
    return state


def retired_draft(state: dict) -> bool:
    return state['status'] == 'draft' and state.get('ruleVersion') != 2


def display_day_status(row, workday):
    # 旧规则记录不再写入。工作日已切换后，日历和看板不能同时显示两天运行中。
    if row.status == 'live' and row.work_date < workday and json.loads(row.state_json).get('ruleVersion') != 2:
        return 'ended'
    return row.status


def personal_update_views(state, settings, now, hooks, *, reuse_previews=None, batch_starts=None):
    """Compare what a personal page can show, excluding its locally ticking timer."""
    if state['status'] == 'draft':
        return {}
    if state.get('ruleVersion') != 2:
        return {pid: (state['status'], person) for pid, person in state['persons'].items()}

    from app.rotation import forecast as F
    from app.rotation.forecast_service import person_view

    eng = E.Engine(dict(state), settings, hooks)
    eng._read_projection = {}
    if reuse_previews is not None:
        # A regular arrival only records attendance. The 20-minute tentative
        # planner does not use it. Any clock/roster changes were staged first.
        eng._read_projection['shift_previews'] = {
            pid: old[2]['previewAssign'] for pid, old in reuse_previews.items()
            if len(old) > 2 and old[2].get('previewAssign')
        }
    eng._batch_previews = {}  # Never forecast a batch inside a write transaction.
    # Entering the check-in window retires the old individual route even if
    # the first batch projection fails. Compare the same view a reader sees.
    eng._pending_batches = upcoming_batches(state, now) if batch_starts is None else batch_starts
    lines = {line['id']: line for line in lines_view(eng, now=now)}
    views = {}
    reserve = None
    for pid, person in eng.P.items():
        meal_control = person['state'] in F.WAITING_TO_REST or F.can_reenter(person, now)
        if meal_control and reserve is None:
            reserve = frozenset(eng.meal_reserve(now))
        view = person_view(eng, person, now, include_meal_options=meal_control, personal=True, reserve=reserve)
        view.pop('continuousMinutes', None)
        task = view['task']
        if (task and task['deadlineAt'] is not None and task['deadlineAt'] >= now
                and (state.get('forecastPausedAt') is not None or 'boardingPausedAt' in person)):
            task['deadlineAt'] = round(task['deadlineAt'] - now, 5)
        line = person.get('line') or (view.get('assign') or {}).get('line')
        views[pid] = (state['status'], state.get('confirmationEpoch'), view, lines.get(line))
    return views


def stage_personal_updates(db, row, state, settings, now, *, previous_settings=None, ordinary_check_in=False,
                           batch_starts=None):
    published = db.info[_TRANSACTION_KEY]['personal_views']
    day_key = (row.attraction_id, row.work_date)
    hooks = DbHooks(db, row.attraction_id, row.work_date)
    if day_key in published:
        before, latest = published[day_key]
    elif previous_settings is not None:
        before = latest = personal_update_views(state, previous_settings, now, hooks)
    else:
        before = runtime_for(db).personal_views.get(day_key)
        if before is None:
            # A restart loses the cached view, but published tasks still have a baseline.
            prior = day_state(row) if row.state_json and row.status in ('live', 'ended') else None
            before = personal_update_views(prior, settings, float(prior.get('lastTick', 240)), hooks,
                                           reuse_previews={} if ordinary_check_in else None) if prior else {}
        latest = before
    published[day_key] = before, personal_update_views(
        state, settings, now, hooks, reuse_previews=latest if ordinary_check_in else None, batch_starts=batch_starts)


def save_day(db: Session, row: RotationDay, state: dict, *, notify: bool = True, clock_only=False,
             ordinary_check_in=False) -> None:
    if state.get('ruleVersion') == 2 and state['status'] in ('draft', 'live'):
        from app.rotation.opening_op import prepare
        prepare(db, state)
        # 每次保存都核对稳定岗位标识，涵盖批量、互换、跨线和已启用的班前调整。
        if state.get('weeklyVacancies') and state.get('weeklyVacanciesTracked'):
            from app.rotation.weekly_plan import pending_vacancies
            state['weeklyVacancies'] = [key for key, _, _ in pending_vacancies(state)]
    state.setdefault("confirmationEpoch", uuid4().hex)
    pending = db.info[_TRANSACTION_KEY]
    day_key = (row.attraction_id, row.work_date)
    if clock_only and day_key not in pending['days']:
        pending['clock_from'][day_key] = (row.version, row.state_json)
    if notify and state['status'] in ('live', 'ended'):
        settings = settings_of(load_config(db, row.attraction_id))
        pending['clock_from'].pop(day_key, None)
        now = float(state.get('lastTick', 240))
        starts = upcoming_batches(state, now)
        pending['batch_inputs'][day_key] = starts, settings
        stage_personal_updates(db, row, state, settings, now, ordinary_check_in=ordinary_check_in, batch_starts=starts)
    _store_day(db, row, state)
    if notify:
        if state['status'] in ('live', 'ended'):
            from app.rotation.daily import capture_snapshot
            capture_snapshot(db, row.attraction_id, state, settings, now)
        mark_changed(db, affects_drafts=state['status'] == 'draft')


def _store_day(db: Session, row: RotationDay, state: dict) -> None:
    row.state_json = _dumps(state)
    row.status = state["status"]
    row.version += 1
    row.updated_at = datetime.now()
    db.info[_TRANSACTION_KEY]['days'][(row.attraction_id, row.work_date)] = (row.version, row.state_json)


def require_current_rules(state: dict) -> None:
    if state.get('ruleVersion') != 2:
        raise ConfirmationConflict(LEGACY_READ_ONLY)


def engine_for(db: Session, cfg: RotationConfig, row: RotationDay, state: dict) -> tuple[E.Engine, DbHooks]:
    require_current_rules(state)
    # The day was already loaded. Preserve the roster identity view from
    # before this engine's mutations when adding an audit event.
    identities = {'rosterIdentities': dict(state.get('rosterIdentities', {}))}
    hooks = DbHooks(db, row.attraction_id, row.work_date, identity_state=identities)
    return E.Engine(state, settings_of(cfg), hooks), hooks


def advance(db: Session, cfg: RotationConfig, row: RotationDay, state: dict, target: float) -> bool:
    """把采用当前规则的运行班表推进到指定分钟。"""
    if state.get('status') != 'live' or state.get('ruleVersion') != 2:
        return False
    from app.rotation.forecast_service import advance as advance_forecast
    return advance_forecast(db, cfg, row, state, target)


def end_stale_days(db: Session, cfg: RotationConfig, attraction_id: int, today: str) -> None:
    """时钟已经到了新的一天，前面还在运行的轮岗按 24:00 收尾。"""
    RotationDay = tables_for(db).RotationDay
    for row in db.query(RotationDay).filter(RotationDay.attraction_id == attraction_id, RotationDay.status == "live", RotationDay.work_date < today).all():
        state = day_state(row)
        advance(db, cfg, row, state, DAY_END)


class _RefreshClock(Exception):
    """The writer is busy and only an uncommitted clock sample is pending."""


def _reserve_clock_write(db: Session, deadline: float | None):
    # A plain lastTick can queue behind a bulk write for many seconds. While
    # blocked, the ticker cannot see a new handoff and signal action priority.
    # Resample before the first write only, within the original SQLite timeout.
    if not db.info[_TRANSACTION_KEY].get("days"):
        return
    conn = db.connection()
    if conn.dialect.name != "sqlite":
        return
    raw = conn.connection.driver_connection
    if raw.in_transaction:
        return
    original = raw.execute("PRAGMA busy_timeout").fetchone()[0]
    if deadline is None:
        deadline = monotonic() + original / 1000
    remaining = max(0, int((deadline - monotonic()) * 1000))
    # A background probe holds the runtime lock. A phone waiting for it
    # must not inherit the full lock wait of a background reconciliation.
    window = 45 if db.info.get("rotation_scheduled_probe") else 750
    try:
        raw.execute(f"PRAGMA busy_timeout={min(window, remaining)}")
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    except OperationalError as exc:
        if (getattr(exc.orig, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY
                and remaining > window and not raw.in_transaction):
            raise _RefreshClock(deadline) from exc
        raise
    finally:
        raw.execute(f"PRAGMA busy_timeout={original}")


@contextmanager
def _prioritize_tick_writes(db: Session, deadline=None):
    """Signal pending writes through commit or rollback. Idle reads claim nothing."""
    with ExitStack() as priority:
        clock = action = False

        def claim_action():
            nonlocal action
            if not action:
                priority.enter_context(rotation_priority(
                    action=True, automatic=bool(db.info.get("rotation_scheduled_probe"))))
                action = True

        def before_flush(session, *_):
            nonlocal clock
            if action:
                return
            # A later flush can introduce an event after an initial clock write.
            # Do not restart a large job on every plain lastTick update.
            if session.info[_TRANSACTION_KEY]["changed"] or session.new or session.deleted:
                claim_action()
            elif not clock:
                priority.enter_context(clock_write_priority())
                clock = True
                if len(session.dirty) == 1 and isinstance(next(iter(session.dirty)), tables_for(session).RotationDay):
                    _reserve_clock_write(session, deadline)

        event.listen(db, "before_flush", before_flush)
        db.info["rotation_batch_priority"] = claim_action
        try:
            yield
        finally:
            db.info.pop("rotation_batch_priority", None)
            event.remove(db, "before_flush", before_flush)


@rotation_priority()
def tick_attraction(attraction_id: int, *, formal=False, scheduled=False, deadline=None) -> None:
    """Synchronous callers wait for the write. Only the scheduler can resample later."""
    while True:
        try:
            return _tick_once(attraction_id, formal, deadline, scheduled)
        except _RefreshClock as retry:
            # The transaction, runtime lock and checkout are released. Reload
            # the committed state and let the normal planner handle boundaries.
            if scheduled:
                raise
            deadline = retry.args[0]


def _shift_delay(cfg, day, minute, state):
    """Estimate the next start for scheduling, never decide who goes on duty."""
    start = min((p['start'] for p in state['persons'].values()
                 if p.get('state') == 'notyet' and isinstance(p.get('start'), (int, float))
                 and minute < p['start'] <= 3 * DAY_END), default=None)
    if start is None:
        return None
    clock = clock_state(cfg)
    if clock.get('mode') == 'sim':
        speed = float(clock.get('speed', 1))
        if clock.get('paused') or speed <= 0:
            return None
        offset = (Date.fromisoformat(day) - Date.fromisoformat(clock['date'])).days
        remaining = (start + offset * DAY_END - float(clock['minute'])) * 60 / speed
        seconds = float(clock['real_ts']) + remaining - time.time()
    else:
        boundary = datetime.fromisoformat(day) + timedelta(minutes=start)
        seconds = (boundary - datetime.now()).total_seconds()
    return max(.001, seconds)


def _tick_once(attraction_id, formal, deadline, scheduled=False):
    with (RotationSession() if formal else SessionLocal()) as db:
        db.info["rotation_formal"] = formal
        db.info["rotation_scheduled_probe"] = scheduled
        with (_prioritize_tick_writes(db, deadline) if formal else nullcontext()), transaction(db):
            Config = tables_for(db).RotationConfig
            cfg = db.query(Config).filter(Config.attraction_id == attraction_id).first()
            if cfg is None:
                if scheduled and formal:
                    note_shift_deadline(attraction_id, None)
                return
            day, minute = clock_now(cfg)
            end_stale_days(db, cfg, attraction_id, day)
            db.flush()
            day, minute = sync_prearranged_clock(db, cfg, attraction_id, day, minute)
            row = day_row(db, attraction_id, day)
            if scheduled and formal and (not row or row.status != "live"):
                note_shift_deadline(attraction_id, None)
            if row and row.status == "live":
                state = day_state(row)
                if scheduled and formal:
                    seconds = None
                    if state.get('ruleVersion') == 2:
                        try:
                            seconds = _shift_delay(cfg, day, minute, state)
                        except (ValueError, TypeError, OverflowError, KeyError):
                            # A malformed optional hint must not skip normal advancement.
                            logger.warning("Invalid rotation start hint for attraction %s", attraction_id)
                    note_shift_deadline(attraction_id, seconds)
                if state.get('ruleVersion') != 2:
                    return
                needs_epoch = "confirmationEpoch" not in state
                advance(db, cfg, row, state, minute)
                if needs_epoch and "confirmationEpoch" not in state:
                    save_day(db, row, state)


_ticker_started = False
_ticker_stop = threading.Event()


def _run_ticker(stop):
    try:
        _schedule_ticks(stop)
    finally:
        schedule_clock_hint(None)
        clear_shift_deadlines()
        set_clock_retry(False)


def _schedule_ticks(stop):
    from app.rotation.namespace import FORMAL_TABLES

    # Deadlines are relative to the start of each check. Retry only the
    # affected scope, without delaying the next scope or replaying missed
    # iterations in a tight loop. Real work still uses the business clock.
    refresh = monotonic() + 1.0
    due = {}
    retries = {}
    while True:
        delay = max(0.0, min(refresh, min(due.values(), default=refresh)) - monotonic())
        # Only during a failed write, observe explicit commit/rollback
        # notifications within 50 ms. No checkout or SQL just for polling.
        if stop.wait(min(delay, .05) if retries else delay):
            return
        now = monotonic()
        if retries and take_clock_release():
            for aid, (_, earliest) in retries.items():
                due[aid] = min(due[aid], earliest)
        if now >= refresh:
            refresh = now + 1.0
            try:
                with RotationSession() as db:
                    ids = db.query(FORMAL_TABLES.RotationConfig.attraction_id).all()
                due = {aid: due.get(aid, now) for aid, in ids}
            except Exception:
                logger.exception("formal rotation scopes unavailable")
                due.clear()
            clear_shift_deadlines(due)
            for removed in retries.keys() - due.keys():
                del retries[removed]
            set_clock_retry(bool(retries))
        for aid, deadline in due.items():
            started = monotonic()
            if started < deadline:
                continue
            interval = 1.0
            try:
                pending = retries.pop(aid, None)
                tick_attraction(aid, formal=True, scheduled=True, deadline=pending[0] if pending else None)
            except _RefreshClock as retry:
                # No change, notice or event was pending. The next check
                # advances from the persisted lastTick, including all boundaries.
                # Preserve the original SQLite wait budget across passes.
                retries[aid] = (retry.args[0], monotonic() + 0.05)
                interval = 0.30
            except Exception:
                note_shift_deadline(aid, None)
                logger.exception("formal rotation tick failed for attraction %s", aid)
            set_clock_retry(bool(retries))
            # Keep normal cadence, but do not sleep through an imminent
            # start while the last quiet sample waits for the SQLite writer.
            next_start = shift_delay(aid)
            now = monotonic()
            planned = started + interval
            if next_start is not None:
                planned = min(planned, now + next_start)
            due[aid] = max(planned, now + 0.05)
        schedule_clock_hint(min(due.values()) - monotonic() if due else None)


def start_rotation_ticker() -> None:
    global _ticker_started
    if _ticker_started:
        return
    _ticker_started = True
    threading.Thread(target=_run_ticker, args=(_ticker_stop,), name="rotation-ticker", daemon=True).start()
    from app.rotation.analysis_store import start_summary_worker
    from app.rotation.observations import start_capacity_worker
    start_capacity_worker(SessionLocal, _ticker_stop)
    start_summary_worker(SessionLocal, _ticker_stop)


# ---------------------------------------------------------------- 待办（测试阶段只在轮岗页显示）

def display_time(minute: float) -> str:
    """Presentation only: keep clock minutes and fractional task seconds consistent."""
    whole = math.floor(minute)
    seconds = math.floor((minute - whole) * 60 + 1e-6)
    value = f"{(whole // 60) % 24:02d}:{whole % 60:02d}"
    return value + (f":{seconds:02d}" if seconds else "")


def desired_notices(eng: E.Engine, now: float) -> dict:
    from app.rotation.forecast_service import notices
    return notices(eng, now)


def sync_notices(db: Session, attraction_id: int, state: dict, eng: E.Engine, now: float) -> None:
    RotationNotice = tables_for(db).RotationNotice
    day = state["date"]
    desired = desired_notices(eng, now)
    stamp = datetime.now()
    existing = {
        (n.employee_no, n.slot): n
        for n in db.query(RotationNotice).filter(
            RotationNotice.attraction_id == attraction_id, RotationNotice.work_date == day, RotationNotice.status == "open"
        ).all()
    }
    for key, row in existing.items():
        want = desired.get(key)
        if want is None:
            row.status = "done"
            row.closed_at = stamp
        elif (row.kind, row.title, row.body) != want:
            if row.kind != want[0] or row.title != want[1]:
                # 进入下一步：旧的一条完成，另起一条
                row.status = "done"
                row.closed_at = stamp
                existing[key] = None
            else:
                row.body = want[2]
                row.updated_at = stamp
    for key, want in desired.items():
        if existing.get(key) is not None:
            continue
        db.add(RotationNotice(
            attraction_id=attraction_id, work_date=day, employee_no=key[0], slot=key[1],
            kind=want[0], title=want[1], body=want[2], status="open", created_at=stamp, updated_at=stamp,
        ))


# ---------------------------------------------------------------- 页面数据

def assignment_view(eng: E.Engine, p: dict, task: dict | None = None) -> dict | None:
    a = p.get("assign")
    if not a:
        return None
    av = dict(a)
    L = eng.line(a["line"])
    target = eng.P.get(a.get("target"))
    TL, ti = eng.find_post(a.get("target")) if target else (None, None)
    if target:
        av.update(targetName=target["name"], targetLine=TL["id"] if TL else None,
                  targetPost=TL["posts"][ti]["name"] if TL else None)
    if a.get("forecast") and eng.d["status"] == "live":
        av["entryPost"] = task["entryPost"] if task else None
        return av
    indexes = eng.rotation_posts(L)
    entry = ti if a.get("mode") == "push7" and TL is L else (indexes[0] if indexes else None)
    av["entryPost"] = L["posts"][entry]["name"] if entry is not None else None
    return av


def _read_projection_cache(db: Session, cfg: RotationConfig, row: RotationDay, now: float, *,
                           lookup_only=False) -> dict:
    """Share only committed, exact-clock read projections; never an engine/session."""
    runtime = runtime_for_row(row)
    day_key = (row.attraction_id, row.work_date)
    if day_key in db.info.get(_TRANSACTION_KEY, {}).get('days', {}):
        return {'live_lock': threading.Lock()}
    key = (id(db.get_bind()), *day_key)
    signature = (row.version, row.state_json, runtime.version, cfg.settings_json, cfg.lines_json, float(now))
    with runtime.projection_lock:
        saved = runtime.projections.get(key)
        if saved and saved[0] == signature:
            return saved[1]
        if lookup_only:
            return {}
        if len(runtime.projections) >= 8:
            runtime.projections.clear()
        result = {'live_lock': threading.Lock()}
        runtime.projections[key] = (signature, result)
        return result


def lines_view(eng: E.Engine, *, line_id: str | None = None, now: float | None = None) -> list[dict]:
    from app.rotation.replay import lines_view as project_lines
    from app.rotation import forecast as F

    from app.rotation.daily import prestart

    # Live transfer clients retain the executed withdrawal time. Planning views only expose pending times.
    operating = now is not None and eng.d['status'] == 'live' and not prestart(eng.d, now)
    lines = project_lines(eng.d, line_id=line_id, retain_completed_times=operating)
    if now is not None and eng.d.get('ruleVersion') == 2 and eng.d['status'] == 'live':
        for line in lines:
            for post in line['posts']:
                worker = eng.P.get(post['occ'])
                if not worker:
                    continue
                if F.missed_check_in(worker, now, assigned_post=True):
                    post['missedCheckIn'] = True
                elif (worker['start'] in (F.SEVEN_SHIFT, F.RELIEF_SHIFT)
                      and F.can_check_in(eng, worker, now) and not F.attendance_recorded(worker)):
                    post['pendingCheckIn'] = True
    return lines


_VIEW_SCALARS = frozenset((str, int, float, bool, type(None)))


def _copy_view(value):
    """Copy a JSON view without sharing mutable fields across permission scopes."""
    if type(value) is dict:
        result = value.copy()
        for key, item in value.items():
            if type(item) not in _VIEW_SCALARS:
                result[key] = _copy_view(item)
        return result
    if type(value) is list:
        return [item if type(item) in _VIEW_SCALARS else _copy_view(item) for item in value]
    if type(value) in _VIEW_SCALARS:
        return value
    return deepcopy(value)


def live_view(db: Session, cfg: RotationConfig, row: RotationDay, now: float, *, committed_only: bool = False,
              state=None, include_operation_previews: bool = True) -> dict:
    if state is None:
        state = day_state(row, use_cache=not committed_only)
    if state.get('ruleVersion') != 2:
        from app.rotation.replay import board_view
        result = board_view(state, state.get('lastTick', now), off_people_view(db, row.attraction_id, state))
        add_excluded_roster_remarks(db, state, result['persons'])
        return result
    if not committed_only and "confirmationEpoch" not in state:
        save_day(db, row, state, notify=False)
    projection = _read_projection_cache(db, cfg, row, now)
    with projection['live_lock']:
        cached = projection.get('live')
        if cached is None:
            result = _project_live_view(db, cfg, row, now, state, projection)
            projection['live'] = _copy_view(result)
    if cached is not None:
        runtime_for(db).batch_previews.retry_start()
        result = _copy_view(cached)
    if include_operation_previews and state['status'] == 'live':
        from app.rotation.forecast import closure_previews
        from app.rotation.post_transfer import transfer_options

        # Manager previews are computed outside the shared display lock so
        # screens can render the same committed personnel view immediately.
        previews = projection.get('operation_previews')
        if previews is None:
            eng, _ = engine_for(db, cfg, row, state)
            previews = {'closurePreviews': closure_previews(eng, now),
                        'postTransferOptions': transfer_options(eng, now)}
            projection['operation_previews'] = previews
        result.update(_copy_view(previews))
        if result.get('prestartPlanRevision'):
            # Attach editing metadata only to the manager copy, never the shared display cache.
            for line, source in zip(result['lines'], state['lines']):
                for index, post in enumerate(line['posts']):
                    if not post['occ']:
                        continue
                    key = f"{line['id']}#{index}"
                    for kind in ('seven', 'crew'):
                        if state['plan'][kind].get(key) == post['occ']:
                            post['planKind'] = kind
                            break
                    hold = source['posts'][index].get('draftHold')
                    if hold:
                        post['plannedHoldReason'] = hold.get('reason', '')
    return result


def _attach_batch_previews(db, row, eng, now):
    day_key = (row.attraction_id, row.work_date)
    if day_key in db.info.get(_TRANSACTION_KEY, {}).get('days', {}) or eng.d.get('status') != 'live':
        eng._batch_previews, eng._pending_batches = {}, upcoming_batches(eng.d, now)
    else:
        eng._batch_previews, eng._pending_batches = runtime_for(db).batch_previews.lookup(
            (id(db.get_bind()), *day_key), (row.version, row.state_json), eng.S, eng.d, now,
            _batch_history_reader(db, day_key))


def _project_live_view(db, cfg, row, now, state, projection):
    from app.rotation import daily as D
    from app.rotation.forecast_service import person_view, rank_boarding_queue
    from app.rotation.manual import fingerprint
    from app.rotation.staffing import warnings as staffing_warnings
    from app.rotation.opening_op import revision as opening_revision

    eng, _ = engine_for(db, cfg, row, state)
    eng._read_projection = projection
    _attach_batch_previews(db, row, eng, now)
    reserve = frozenset(eng.meal_reserve(now))
    persons = [person_view(eng, p, now, reserve=reserve) for p in state['persons'].values()]
    rank_boarding_queue(persons)
    result = {
        "date": state["date"], "status": state["status"],
        "ruleVersion": state.get('ruleVersion', 1),
        "forecastSnapshot": fingerprint(state),
        "closurePreviews": {},
        "openingRevision": opening_revision(state),
        "prestartPlanRevision": D.plan_revision(state) if D.prestart(state, now) else None,
        "timeoutCases": [],
        "timeoutWaitingMatch": [],
        "lines": lines_view(eng, now=now),
        "persons": persons,
        "personNameMarks": deepcopy(state.get('personNameMarks', {})),
        "completedShiftBatches": state.get("completedShiftBatches", {}),
        "off": off_people_view(db, row.attraction_id, state),
        "rosterSickPoolMoves": state['status'] == 'live',
        "exceptionReports": deepcopy(state.get("exceptionReports", [])),
        "staffingWarnings": staffing_warnings(eng, now),
        "postTransferAvailable": state["status"] == "live",
        "postTransferFairnessAvailable": state["status"] == "live",
        "postTransferOptions": {},
        "alerts": eng.alerts(now) if state["status"] == "live" else [],
        "notices": state.get("notices", [])[-10:],
        "plan": state["plan"],
        "draftAlerts": state.get("draftAlerts", []),
        "openTime": state.get("openTime"), "closeAt": state.get("closeAt"), "closed": state.get("closed", False),
        "rotationEnd": E.rotation_end(state),
        "taskWorkflow": state.get('taskWorkflow'), "mode101Active": bool(state.get('mode101Active')),
    }

    add_excluded_roster_remarks(db, state, result['persons'])
    return result


def save_generated_draft(db, row, state):
    """记录本次生成完成后的版本。之后的人员、岗位或周表调整不更新此基线。"""
    state['generatedRevision'] = row.version + 1
    save_day(db, row, state)


def _unchanged_since_generation(db, row, state):
    if 'generatedRevision' in state:
        return row.version == state['generatedRevision']
    # 旧版本首次生成写入一次，每日/周班表再写一次 dailyAutoStart。
    if row.version == (2 if 'dailyAutoStart' in state else 1):
        return True
    # 旧版正式库重生成会归档上次操作，并记录新一轮的起点。只有能确认
    # 之后没有编辑才切换。周表同步记录可能写在别的工作日，另查草稿标记。
    if (not db.info.get('rotation_formal') or 'dailyAutoStart' not in state or 'weeklyVacancies' in state
            or 'push7Targets' in state['plan']):
        return False
    event = tables_for(db).RotationEvent
    latest = (db.query(event.id, event.event_type, event.detail_json)
              .filter_by(attraction_id=row.attraction_id, work_date=row.work_date)
              .order_by(event.id.desc()).first())
    if (not latest or latest.event_type != 'draft_regenerate'
            or json.loads(latest.detail_json or '{}').get('previous_status') != 'draft'):
        return False
    # 旧版每日/周表每轮生成固定保存两次。只有历次生成能解释全部版本号时
    # 才能换模板。仅看最后一条日志会漏掉未记日志的人工调整。
    from app.rotation.namespace import FORMAL_OPERATION_ARCHIVE as archive
    history = (db.query(archive.c.event_type)
               .filter(archive.c.attraction_id == row.attraction_id, archive.c.work_date == row.work_date,
                       archive.c.event_type.in_(('draft_generate', 'draft_regenerate', 'draft_discard', 'draft_reopen')))
               .order_by(archive.c.id).all())
    if (not history or history[0].event_type != 'draft_generate'
            or any(e.event_type != 'draft_regenerate' for e in history[1:])
            or row.version != 2 * (len(history) + 1)):
        return False
    # 有 05:00/05:15 人员的周表导入就会写入 openingCleared（可为空）。
    # 区分导入自带职责与重新生成后在其他工作日保存的周表调整。
    if 'openingCleared' in state:
        changes = (db.query(event.detail_json)
                   .filter_by(attraction_id=row.attraction_id, event_type='weekly_save')
                   .filter(event.id > latest.id))
        for (detail,) in changes:
            days = json.loads(detail or '{}').get('days')
            if not isinstance(days, dict) or row.work_date in days:
                return False
    return True


def _draft_post_sources(db, row, lines):
    """在临时列表上倒推本轮操作。原岗指向当前岗位对象，不回放人员操作。"""
    event = tables_for(db).RotationEvent
    actions = ('draft_rename_post', 'draft_swap_posts', 'draft_post_transfer', 'draft_post_create', 'draft_post_delete')
    changes = (db.query(event.event_type, event.post, event.detail_json)
               .filter_by(attraction_id=row.attraction_id, work_date=row.work_date)
               .filter(event.event_type.in_(actions))
               .order_by(event.id.desc()))
    slots = E.post_sources(lines)

    def position(value):
        lid, index = value.split('#')
        if not index.isdecimal() or int(index) > len(slots[lid]):
            raise ValueError('岗位位置与草稿不一致')
        return slots[lid], int(index)

    try:
        for action, name, raw in changes:
            change = json.loads(raw or '{}')
            if action == 'draft_swap_posts':
                left, i = position(change['source'])
                right, j = position(change['target'])
                left[i], right[j] = right[j], left[i]
            elif action == 'draft_post_transfer':
                source, target = slots[change['fromLine']], slots[change['toLine']]
                i, j = change['fromPosition'] - 1, change['toPosition'] - 1
                if not 0 <= i <= len(source) or not 0 <= j < len(target):
                    return None
                post = target[j][2]
                if post is not None and post.get('key') != change['postKey']:
                    return None
                source.insert(i, target.pop(j))
            else:
                posts, i = position(change['post'])
                if action == 'draft_post_delete':
                    # 只恢复原名与位置，不继承被删除的人员或定岗。
                    if not isinstance(name, str):
                        return None
                    posts.insert(i, (None, name, None))
                elif action == 'draft_post_create':
                    # 尚存的手工新增岗属于自定义布局，不能将其当作原岗或静默删除。
                    if posts.pop(i)[0] not in (None, 'E'):
                        return None
                else:
                    current, alias, post = posts[i]
                    if alias != change['to'] or not isinstance(change['from'], str):
                        return None
                    posts[i] = current, change['from'], post
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        # 历史记录不完整时不能按同名岗位猜测人员归属。
        return None
    return slots


def _draft_template(db, row, lines):
    count = sum(len(line['posts']) for line in lines if line['id'] != 'E')
    if not 37 <= count <= 39:
        return lines
    # 改名后可能恰好命中另一套旧模板，即便岗位名称全部匹配也要核对来源。
    sources = _draft_post_sources(db, row, lines)
    if sources is None:
        return lines
    return E.initial_lines_for_date(lines, row.work_date, sources=sources)


def pending_initial_template(db, row, state):
    """只切换当前名单的未启用旧预排，已切换后的人工增减岗不再次套用模板。"""
    if (row.status != 'draft' or row.work_date < E.POST_TEMPLATE_DATE
            or state.get('status') != 'draft' or state.get('date') != row.work_date
            or state.get('initialPostTemplate') == E.POST_TEMPLATE_DATE
            or state.get('ruleVersion') != 2 or state.get('initialDraft') or state.get('dailyOpening')):
        return None
    if state.get('version') != 1:
        return None
    lines = state['lines']
    template = _draft_template(db, row, lines)
    if template is lines:
        return None
    upload = roster_upload_for(db, row.attraction_id, row.work_date)
    if not upload or upload.id != state.get('rosterUploadId'):
        return None
    return template


def _move_draft_assignments(engine, template):
    """按稳定岗位标识移动已有预排。撤掉的岗位释放人员，不重新分配或补人工空岗。"""
    from app.rotation import daily
    from app.rotation.post_transfer import release_reservation

    state = engine.d
    conflicts = daily.opening_conflicts(state)
    assignments = E.post_plan_by_key(state)
    assigned = assignments['crew'].keys() | assignments['seven'].keys()
    disabled = {p['key'] for line in state['lines'] if line.get('standby') for p in line['posts']}
    retained = set()
    for line in template:
        # 停用线接收有人岗位时，只恢复转入的安排。原停用岗位随原岗保持关闭。
        if line.get('standby') and any(p['key'] in assigned for p in line['posts']):
            line.update(standby=False, active=True)
        for post in line['posts']:
            if line.get('standby'):
                continue
            if post['key'] in disabled and not post.get('openRequest'):
                post.update(draftClosed=True, open=False, opened=True, manual=True)
            if not post.get('draftClosed'):
                retained.add(post['key'])
    released = [pid for seats in assignments.values() for key, pid in seats.items() if key not in retained]
    for key in assigned - retained:
        release_reservation(state, assignments, key)
    state['lines'] = template
    E.remap_post_plan(state, assignments)
    # 仅清掉座位会将早班人员归入预排休息区，且可能被周表自动补位。
    for pid in released:
        daily.plan_pool(engine, pid, 'pool', {'pool': 'other'}, 'system')
    daily.validate_plan(state, conflicts)


def upgrade_initial_posts(db, cfg, row, state):
    """在当前事务内只更新预排，不清空日志、名单、早班职责或历史快照。"""
    template = pending_initial_template(db, row, state)
    if template is None:
        return
    aid, day = row.attraction_id, row.work_date
    settings = settings_of(cfg)
    from app.rotation.forecast import initialize
    engine = E.Engine(state, settings, None)
    pristine = (_unchanged_since_generation(db, row, state)
                and not any(p.get('draftHold') or p.get('hold') for line in state['lines'] for p in line['posts']))
    if pristine:
        state.update(E.initial_plan(state['persons'], template, settings, duty_counts(db, aid, day),
                                    push7_history=completed_push7(db, aid, day)))
        initialize(engine)
    else:
        # 老记录可能尚无稳定标识。先给原岗补齐，再把这些标识带到新位置。
        if initialize(engine):
            template = _draft_template(db, row, state['lines'])
        _move_draft_assignments(engine, template)
    state['initialPostTemplate'] = E.POST_TEMPLATE_DATE
    state['confirmationEpoch'] = uuid4().hex
    state.pop('confirmations', None)
    if pristine:
        save_generated_draft(db, row, state)
    else:
        save_day(db, row, state)


def sync_prearranged_clock(db, cfg, attraction_id, day, minute):
    """同一事务先结束跨夜运营，再按新工作日启用预排，避免两个看板之间出现空档。"""
    if minute >= DAY_END:
        row = day_row(db, attraction_id, day)
        if row and row.status == 'live':
            state = day_state(row)
            if state.get('ruleVersion') == 2 and minute >= E.rotation_end(state):
                advance(db, cfg, row, state, minute)
                db.flush()
                day, minute = clock_now(cfg)
    ensure_prearranged_day(db, cfg, attraction_id, day, minute)
    return day, minute


def scheduled_rotation_end(db, cfg, attraction_id, day, state):
    """只读计算末班时间。旧记录缺少班次时用绑定名单补足，不推进旧规则引擎。"""
    if state and state.get('ruleVersion') == 2:
        return E.rotation_end(state)
    people = (state or {}).get('persons') or {}
    known = {pid: p for pid, p in people.items() if isinstance(p.get('end'), (int, float))}
    if known and len(known) == len(people):
        return E.rotation_end(state)
    upload_id = (state or {}).get('rosterUploadId')
    upload = db.get(tables_for(db).RotationRosterUpload, upload_id) if upload_id else None
    if upload and upload.attraction_id != attraction_id:
        upload = None
    roster = roster_for(db, attraction_id, day, upload=upload)
    if roster:
        planned, _ = E.roster_people(day, roster, E._m(settings_of(cfg)['lineOpenAt']))
        known = {**planned, **known}
    return E.rotation_end({'persons': known})


def prearrange_minute(db, cfg, attraction_id, day, *, automatic=True):
    """按目标日期折算末班时间。手动启用也须等待收班，自动同步最早 01:00。"""
    target = Date.fromisoformat(day)
    start = PREARRANGE_MINUTE if automatic else 0
    # shift_values 允许次日起班再跨午夜。导入的原始名单只会跨一次午夜。
    for offset in (1, 2):
        previous = (target - timedelta(days=offset)).isoformat()
        row = day_row(db, attraction_id, previous)
        state = json.loads(row.state_json) if row else None
        if offset == 2 and state is None:
            continue
        end = scheduled_rotation_end(db, cfg, attraction_id, previous, state)
        if (offset == 1 and row and row.status == 'draft'
                and draft_roster_changed(db, attraction_id, previous, state)):
            # 过期草稿不能发布，但重新核对前不能丢失可能由主管延长的末班。
            # 新名单也可能更晚。已启用的工作日只按实际班次收班。
            end = max(end, scheduled_rotation_end(db, cfg, attraction_id, previous, None))
        start = max(start, end - offset * DAY_END)
    return start


@transactional
def ensure_prearranged_day(db: Session, cfg: RotationConfig, attraction_id: int, day: str, minute: float) -> None:
    """未到同步时刻不生成、不发布。首班开始前仅展示岗位，不计时。"""
    RUNTIME = runtime_for(db)
    with RUNTIME.lock:
        row=day_row(db,attraction_id,day)
        if minute < PREARRANGE_MINUTE or (row and (row.status != 'draft' or not day_state(row).get('dailyAutoStart'))) or not roster_for(db, attraction_id, day):
            return
        start = prearrange_minute(db, cfg, attraction_id, day)
        if minute < start:
            return
        if row is None:
            do_draft_action(db, attraction_id, 'system', {"action": "draft_generate", "date": day})
            row = day_row(db, attraction_id, day)
        state = day_state(row)
        if retired_draft(state) or draft_roster_changed(db, attraction_id, day, state):
            # Never run a superseded roster or silently overwrite manual adjustments.
            return
        upgrade_initial_posts(db, cfg, row, state)
        remember_initial_draft(state, cfg)
        eng, hooks = engine_for(db, cfg, row, state)
        hooks.now = start
        eng.publish(start, 'system')
        state["lastTick"] = start
        write_lost_property_duties(db, attraction_id, day, state["plan"])
        save_day(db, row, state)
        advance(db, cfg, row, state, minute)


@contextmanager
def committed_read(db):
    """Transient ORM rows belong to one pinned, read-only SQLite snapshot."""
    with read_transaction(db):
        db.info['rotation_read_snapshot'] = {}
        try:
            yield
        finally:
            db.info.pop('rotation_read_snapshot', None)


def committed_display_payload(db: Session, attraction_id: int, *, screen: bool = False) -> dict:
    """Read both live displays from SQLite without acquiring the runtime write lock."""
    project = _screen_payload if screen else _board_payload
    with committed_read(db):
        return project(db, attraction_id, committed_only=True)


@transactional
def board_payload(db: Session, attraction_id: int, *, committed_only: bool = False) -> dict:
    return _board_payload(db, attraction_id, committed_only=committed_only)


@lru_cache(maxsize=2)
def _display_dates(model):
    # Only earlier still-live days need their rule version checked. Do not
    # fetch thirty personnel snapshots for the date menu.
    older = (model.status == 'live') & (model.work_date < bindparam('today'))
    return select(model.work_date, model.status, case((older, model.state_json)).label('state_json')).where(
        model.attraction_id == bindparam('circle')).order_by(model.work_date.desc()).limit(30)


def _board_payload(db: Session, attraction_id: int, *, committed_only: bool) -> dict:
    RotationDay = tables_for(db).RotationDay
    RotationRosterEntry = tables_for(db).RotationRosterEntry
    RUNTIME = runtime_for(db)
    version = RUNTIME.version
    cfg = load_config(db, attraction_id, read_only=committed_only)
    day, minute = clock_now(cfg)
    if not committed_only:
        day, minute = sync_prearranged_clock(db, cfg, attraction_id, day, minute)
    row = day_row(db, attraction_id, day)
    active = day_state(row, use_cache=not committed_only) if row and row.status in ('live','ended') else None
    out = {
        "clock": clock_payload(cfg),
        "version": version,
        "draftVersion": RUNTIME.draft_version,
        "syncEpoch": RUNTIME.sync_epoch,
        "settings": settings_of(cfg),
        "lines": lines_of(cfg, day),
        "structuralPosts": True,
        "roster": roster_summary(db, attraction_id, day, upload_id=active.get('rosterUploadId') if active else None),
        "rosterDates": [d for (d,) in db.query(RotationRosterEntry.work_date).filter(RotationRosterEntry.attraction_id == attraction_id).distinct().order_by(RotationRosterEntry.work_date.asc()).all()],
        "days": [{"date": r.work_date, "status": display_day_status(r, day)} for r in
                 (db.execute(_display_dates(RotationDay), {'circle': attraction_id, 'today': day})
                  if committed_only else db.query(RotationDay).filter(RotationDay.attraction_id == attraction_id)
                  .order_by(RotationDay.work_date.desc()).limit(30).all())],
        "day": None,
        "draft": None,
    }
    if row and row.status in ("live", "ended"):
        out["day"] = live_view(db, cfg, row, minute, committed_only=committed_only,state=active)
    elif row and row.status == "draft":
        out["draft"] = day_state(row)
        out["roster_changed"] = draft_roster_changed(db, attraction_id, day, out["draft"])
        out["requires_current_rules"] = retired_draft(out["draft"])
    return out


@transactional
def screen_payload(db: Session, attraction_id: int, *, committed_only: bool = False) -> dict:
    return _screen_payload(db, attraction_id, committed_only=committed_only)


def _screen_payload(db: Session, attraction_id: int, *, committed_only: bool) -> dict:
    from app.rotation import forecast as F

    RUNTIME = runtime_for(db)
    version = RUNTIME.version
    cfg = load_config(db, attraction_id, read_only=committed_only)
    day, minute = clock_now(cfg)
    if not committed_only:
        day, minute = sync_prearranged_clock(db, cfg, attraction_id, day, minute)
    row = day_row(db, attraction_id, day)
    out = {"clock": clock_payload(cfg), "version": version, "syncEpoch": RUNTIME.sync_epoch, "day": None,
           "settings": {"departEarly": settings_of(cfg)["departEarly"]}}
    state = None
    if row and row.status in ("live", "ended"):
        state = day_state(row, use_cache=not committed_only)
        view = live_view(db, cfg, row, minute, committed_only=committed_only, state=state,
                         include_operation_previews=False)
        if state.get('ruleVersion') == 2 and state['status'] == 'live':
            for person in view['persons']:
                current = state['persons'][person['pid']]
                if F.rest_to_meal_source(current, minute):
                    person['confirmationTokens']['rest_to_meal'] = F.confirmation_token(state, current, 'rest_to_meal')
        view.pop("alerts", None)
        view.pop("plan", None)
        view.pop("draftAlerts", None)
        view.pop("exceptionReports", None)
        out["day"] = view
    if db.info.get('rotation_formal'):
        out['screenTicker'] = screen_messages.display(cfg, state, out['clock']['server_ts'])
    return out


@transactional
def member_payload(db: Session, attraction_id: int, employee_no: str) -> dict:
    return _member_payload(db, attraction_id, employee_no, committed_only=False)


def committed_member_payload(db: Session, attraction_id: int, employee_no: str, *, todo_scopes=None, decoded=None) -> dict:
    """Project the mobile view from the caller's SQLite read snapshot."""
    return _member_payload(db, attraction_id, employee_no, committed_only=True, todo_scopes=todo_scopes, decoded=decoded)


def _member_payload(db: Session, attraction_id: int, employee_no: str, *, committed_only: bool, todo_scopes=None, decoded=None) -> dict:
    RotationNotice = tables_for(db).RotationNotice
    RotationSegment = tables_for(db).RotationSegment
    RUNTIME = runtime_for(db)
    cfg = load_config(db, attraction_id, read_only=committed_only)
    clock = clock_payload(cfg)
    day, minute = clock["date"], clock["minute"]
    if committed_only:
        RotationDay = tables_for(db).RotationDay
        row = db.info.get('rotation_read_snapshot', {}).get((RotationDay, attraction_id, day))
        if row is None:
            row = db.scalars(_day_select(RotationDay), {"circle": attraction_id, "day": day}).first()
    else:
        day, minute = sync_prearranged_clock(db, cfg, attraction_id, day, minute)
        if day != clock['date']:
            clock = clock_payload(cfg)
        row = day_row(db, attraction_id, day)
    notices = db.scalars(_notices_select(RotationNotice), {
        "circle": attraction_id, "person": employee_no, "day": day,
    }).all()
    out = {
        "clock": clock,
        "version": RUNTIME.version,
        "syncEpoch": RUNTIME.sync_epoch,
        "employee_no": employee_no,
        "settings": {"departEarly": settings_of(cfg)["departEarly"]},
        "person": None,
        "line": None,
        "confirmations": [],
        "notices": [{
            "id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "status": n.status,
            "updated_at": n.updated_at.strftime("%H:%M:%S") if n.updated_at else None,
        } for n in notices],
    }
    if not committed_only:
        out["week_minutes"] = week_minutes(db, attraction_id, day).get(employee_no, {})
    if todo_scopes is not None:
        from app.rotation.participation import pending_formal_steps

        out['rotation_todo_count'] = pending_formal_steps(
            db, employee_no, None, attraction_ids=todo_scopes, current_day=(attraction_id, cfg, minute, row), decoded=decoded)
    if not row or row.status not in ("live", "ended"):
        return out
    state = day_state(row, use_cache=not committed_only, decoded=decoded)
    p = state["persons"].get(employee_no)
    if not p:
        return out
    out['ruleVersion'] = state.get('ruleVersion', 1)
    out['taskWorkflow'] = bool(state.get('taskWorkflow'))
    current_rules = state.get('ruleVersion') == 2
    if current_rules:
        from app.rotation.forecast_service import notices as published_notices, person_view
        if not committed_only and "confirmationEpoch" not in state:
            save_day(db, row, state, notify=False)
        eng, _ = engine_for(db, cfg, row, state)
        # A mobile read may borrow a completed exact-clock preview, never
        # evict the board or publish a partial plan for a single employee.
        eng._read_projection = _read_projection_cache(db, cfg, row, minute, lookup_only=committed_only)
        _attach_batch_previews(db, row, eng, minute)
        desired = published_notices(eng, minute, person=p)
        current_notices = []
        for notice, view in zip(notices, out['notices']):
            if notice.status == 'open':
                current = desired.get((employee_no, notice.slot))
                if current is None:
                    continue
                view.update(zip(('kind', 'title', 'body'), current))
            current_notices.append(view)
        out['notices'] = current_notices
        out["person"] = person_view(eng, p, minute, personal=True, single_preview=committed_only)
        incident = p.get("exception")
        if p["state"] == "exception" and incident and incident.get("at") is not None:
            # The submission token may rotate after a shift edit within the same incident.
            identity = [state.get("confirmationEpoch"), day, employee_no, incident["at"]]
            out["person"]["exceptionId"] = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    else:
        from app.rotation.replay import person_view as replay_person
        out['readOnly'] = True
        out["person"] = replay_person(state, p, state.get('lastTick', minute))
        out["person"]["confirmationTokens"] = {}
    out["confirmations"] = [r for r in reversed(list(state.get("confirmations", {}).values()))
                            if r["pid"] == employee_no][:20]
    visible = out["person"] if current_rules else p
    lid = p.get("line") or (visible.get("assign") or {}).get("line")
    if current_rules:
        out["line"] = next(iter(lines_view(eng, line_id=lid, now=minute)), None) if lid else None
    L = next((line for line in state['lines'] if line['id'] == lid), None)
    if L and not current_rules:
        out["line"] = {
            "id": L["id"],
            "posts": [{"name": x["name"], "open": x.get("open"), "occ": x.get("occ"),
                       "occName": state["persons"][x["occ"]]["name"] if x.get("occ") in state["persons"] else None,
                       "since": x.get("since"), "hold": x.get("hold")} for x in L["posts"]],
        }
    if committed_only:
        return out
    segs = (
        db.query(RotationSegment)
        .filter(RotationSegment.attraction_id == attraction_id, RotationSegment.work_date == day, RotationSegment.employee_no == employee_no)
        .order_by(RotationSegment.start_min.asc())
        .all()
    )
    out["today"] = [{"line": s.line, "start": s.start_min, "end": s.end_min, "minutes": s.minutes} for s in segs]
    return out


# ---------------------------------------------------------------- 操作

@transactional
def confirmation_status(db: Session, attraction_id: int, work_date: str, token: str, employee_no: str | None,
                        depart_pid: str | None = None) -> dict:
    try:
        Date.fromisoformat(work_date)
    except ValueError as exc:
        raise ActionError("日期格式需为 YYYY-MM-DD") from exc
    row = day_row(db, attraction_id, work_date)
    if depart_pid and employee_no is not None and depart_pid != employee_no:
        raise ActionError("只能查看自己的确认结果")
    state = day_state(row) if row else {}
    result = state.get("confirmations", {}).get(token)
    if depart_pid and not result:
        from app.rotation.forecast import confirmation_token
        person = state.get("persons", {}).get(depart_pid)
        current = (state.get("status") == "live" and state.get("ruleVersion") == 2 and person is not None
                   and confirmation_token(state, person, "depart") == token)
        return {"confirmed": False, "result": None, "status": "pending" if current else "obsolete"}
    if result and employee_no is not None and result["pid"] != employee_no:
        raise ActionError("只能查看自己的确认结果")
    return {"confirmed": bool(result) and result.get('status') not in ('reversed','superseded'), "result": result}

PERSONAL_ACTIONS = {"arrive", "depart", "batch_check_in", "correct_check_in", "resolve_exception", "reenter"}
SCREEN_ACTIONS = (PERSONAL_ACTIONS - {"reenter"}) | {"rest_to_meal"}
CONFIRMATION_ACTIONS = PERSONAL_ACTIONS | SCREEN_ACTIONS
LIVE_ACTIONS = CONFIRMATION_ACTIONS | {
    "post", "line", "away", "cancel_pending_away", "back", "leave", "set_close", "add_person", "plan_place", "move",
    "post_order", "post_transfer", "post_create", "post_delete", "post_hold", "rename_post", "mode101", "mode101_target", "mode101_swap", "pool", "break_time",
    "shift", "sort_time", "place", "sick", "cancel_pending_sick", "set_name_mark",
}
DRAFT_ACTIONS = {"draft_generate", "draft_set", "draft_list", "draft_close", "draft_role", "draft_discard", "publish"}


def _require(body: dict, *keys):
    for key in keys:
        if body.get(key) in (None, ""):
            raise ActionError(f"缺少参数：{key}")


def action_boolean(body: dict, key: str) -> bool:
    value = body.get(key)
    if not isinstance(value, bool):
        raise ActionError(f"参数 {key} 必须是布尔值")
    return value


def action_time(value) -> int:
    try:
        hours, minutes = str(value).split(":")
        h, m = int(hours), int(minutes)
        if not hours.isdecimal() or not minutes.isdecimal() or not 0 <= h <= 24 or not 0 <= m < 60 or (h == 24 and m != 0):
            raise ValueError()
        return h * 60 + m
    except (ValueError, TypeError) as exc:
        raise ActionError("时间格式需为 HH:MM") from exc


def _set_person_name_mark(db: Session, cfg: RotationConfig, row: RotationDay, body: dict) -> dict:
    if body.get('date') != row.work_date:
        raise ConfirmationConflict('轮岗工作日已变化，请刷新看板')
    if row.status != 'live':
        raise ActionError('仅可修改进行中的轮岗看板标记')
    # Keep this display-only write separate from clock advancement and business-state preparation.
    state = json.loads(row.state_json)
    require_current_rules(state)
    pid = body['pid']
    if body.get('mark') != 'meal':
        raise ActionError('无效的现场标记')
    person = state['persons'].get(pid)
    if person is None:
        raise ActionError('此人不在当天轮岗看板')
    visible = action_boolean(body, 'visible')
    if visible and not E.Engine(state, settings_of(cfg), None).can_mark_unclaimed_meal(person):
        raise ActionError('此人当前不能添加未休饭，请查看最新餐休状态')
    marks = state.setdefault('personNameMarks', {}).setdefault(pid, {})
    if marks.get('meal') is not visible:
        marks['meal'] = visible
        _store_day(db, row, state)
        mark_changed(db, affects_drafts=False)
    return {'ok': True}


@transactional
def do_live_action(db: Session, attraction_id: int, actor, body: dict, *,
                   add_identity: tuple[str, dict] | None = None, decoded=None) -> dict | None:
    from app.employee_numbers import employee_number
    if isinstance(body.get('pid'), str):
        body = {**body, 'pid': employee_number(body['pid'])}
    RUNTIME = runtime_for(db)
    act = body.get("action")
    if not isinstance(act, str) or act not in LIVE_ACTIONS:
        raise ActionError("不支持的操作")
    if getattr(actor, 'kind', None) == 'screen' and act not in SCREEN_ACTIONS:
        raise ActionError('休息室大屏只可确认去休息或去轮岗')
    if act == 'set_name_mark' and getattr(actor, 'kind', None) == 'member':
        raise ActionError('仅看板操作人员可修改现场标记')
    if act == 'rest_to_meal' and getattr(actor, 'kind', None) != 'screen':
        raise ActionError('请使用休息室大屏操作')
    if act=='move' and body.get('force') is True and not body.get('expected_snapshot'):
        raise ActionError('强制安排必须先预览影响并确认')
    if act not in {"post", "post_order", "post_transfer", "post_create", "post_delete", "line", "set_close", "rename_post",
                   "mode101", "mode101_target", "mode101_swap", "sort_time", "add_person"}:
        _require(body, "pid")
        if not isinstance(body["pid"], str):
            raise ActionError("工号必须是字符串")
    with RUNTIME.lock:
        cfg = load_config(db, attraction_id)
        day, now = clock_now(cfg)
        row = day_row(db, attraction_id, day)
        if not row:
            raise ActionError("今天的轮岗还没有发布")
        if act == 'set_name_mark':
            return _set_person_name_mark(db, cfg, row, body)
        # A personal scope check can already own a private decode of this
        # exact row. day_state compares the full stored text before consuming it.
        state = day_state(row, use_cache=not decoded, decoded=decoded)
        token = body.get("confirmation_token")
        if token is not None:
            if act not in CONFIRMATION_ACTIONS or not isinstance(token, str) or len(token) != 64:
                raise ActionError("请刷新后重新确认")
            completed = state.get("confirmations", {}).get(token)
            if completed:
                if completed.get('status') in ('reversed','superseded'):
                    raise ConfirmationConflict('原确认已撤销，请查看最新安排')
                if completed["pid"] != body.get("pid") or completed["action"] != act:
                    raise ActionError("确认任务与人员不匹配")
                return {"ok": True, "duplicate": True, "result": completed}
        require_current_rules(state)
        if add_identity is not None and add_identity[0] != day:
            raise ConfirmationConflict('轮岗工作日已变化，请重新核对')
        if row.status != "live":
            raise ActionError("今天的轮岗还没有发布")
        expected = body.get('expected_snapshot')
        if not expected and (act in {'post_transfer', 'post_create', 'post_delete', 'mode101', 'mode101_target', 'mode101_swap'}
                             or act == 'post' and body.get('cancel_opening') is True):
            raise ConfirmationConflict('请刷新看板后重新确认岗位安排')
        if expected:
            from app.rotation.manual import fingerprint
            if expected != fingerprint(state):
                raise ConfirmationConflict('安排已变化，请重新预览后提交')
        advance(db, cfg, row, state, now)
        if state['status'] != 'live':
            raise ActionError('今天的轮岗已结束')
        if expected and expected != fingerprint(state):
            raise ConfirmationConflict('安排已变化，请重新预览后提交')
        eng, hooks = engine_for(db, cfg, row, state)
        hooks.now = now
        from app.rotation.forecast_service import action as forecast_action
        return forecast_action(db, cfg, row, eng, body, now, actor,
                               add_identity=add_identity[1] if add_identity is not None else None)


def remember_initial_draft(state: dict, cfg: RotationConfig) -> None:
    """Save the pristine pre-publication state once, without recursive snapshots."""
    if "initialDraft" not in state:
        state["initialDraft"] = json.loads(_dumps(state))
        state["initialSettings"] = settings_of(cfg)


def _discarded_revision(db, attraction_id, day):
    """Read before generation archives the discard event and its last version."""
    event = tables_for(db).RotationEvent
    last = (db.query(event.detail_json)
            .filter_by(attraction_id=attraction_id, work_date=day, event_type='draft_discard')
            .order_by(event.id.desc()).first())
    if not last:
        return 0
    # Older discard events did not retain the counter. Start beyond legacy
    # counters when rebuilding a draft discarded before this upgrade.
    return json.loads(last.detail_json or '{}').get('discarded_revision', 1 << 31)


def _record_draft_boundary(db, attraction_id, day, actor, row, action, minute):
    event = tables_for(db).RotationEvent
    previous = db.query(event).filter_by(attraction_id=attraction_id, work_date=day)
    hooks = DbHooks(db, attraction_id, day)
    hooks.now = minute
    detail = {'previous_status': row.status if row else None}
    if action == 'draft_discard':
        detail['discarded_revision'] = row.version
    if not db.info.get('rotation_formal'):
        if action == 'draft_discard':
            hooks.log(action, actor, None, None, None, detail)
        elif row:
            previous.delete(synchronize_session=False)
        return
    from app.rotation.namespace import FORMAL_OPERATION_ARCHIVE

    if not row or action == 'draft_discard':
        # A roster upload or settings edit can precede and outlive several drafts.
        previous = previous.filter(event.event_type.startswith('draft_', autoescape=True) |
                                   (event.event_type == 'plan_place'))
        if not row and not hasattr(actor, 'kind') and previous.with_entities(event.id).first() is None:
            return
    # Reserve the new run's first ID before deleting its predecessor. Current and
    # archived operations keep the same stable IDs across resets and pagination.
    db.flush()
    values = hooks.event_values(action, actor, None, None, None, detail)
    marker_id = db.execute(event.__table__.insert().values(**values)).inserted_primary_key[0]
    previous = previous.filter(event.id < marker_id)
    source = previous.filter(event.actor_type != 'system', event.event_type != 'workflow_checkpoint').statement
    db.execute(FORMAL_OPERATION_ARCHIVE.insert().from_select(FORMAL_OPERATION_ARCHIVE.columns.keys(), source))
    previous.delete(synchronize_session=False)


@transactional
def do_draft_action(db: Session, attraction_id: int, actor, body: dict, *, audit_minute=None) -> None:
    from app.employee_numbers import employee_number
    if isinstance(body.get('pid'), str):
        body = {**body, 'pid': employee_number(body['pid'])}
    RotationDay = tables_for(db).RotationDay
    RotationDuty = tables_for(db).RotationDuty
    RotationNotice = tables_for(db).RotationNotice
    RotationSegment = tables_for(db).RotationSegment
    RotationSnapshot = tables_for(db).RotationSnapshot
    RUNTIME = runtime_for(db)
    act = body.get("action")
    if not isinstance(act, str) or act not in DRAFT_ACTIONS:
        raise ActionError("不支持的操作")
    with RUNTIME.lock:
        cfg = load_config(db, attraction_id)
        clock_day, now = clock_now(cfg)
        day = str(body.get("date") or clock_day)
        try:
            Date.fromisoformat(day)
        except ValueError as exc:
            raise ActionError("日期格式需为 YYYY-MM-DD") from exc
        row = day_row(db, attraction_id, day)
        if row and row.status == 'draft' and day < clock_day and act != 'publish' and not body.get('force'):
            raise ActionError('往日班表只读，不能修改')
        if act == "draft_generate":
            prior = day_state(row) if row is not None else {}
            if row is not None and row.status != 'draft':
                require_current_rules(prior)
            if prior.get('ruleVersion') == 2 and any(x.get('hold') for L in prior['lines'] for x in L['posts']):
                raise ActionError('当日还有定岗人员，请先取消定岗再重新生成班表')
            if body.get("restore_initial") and prior.get("initialDraft"):
                require_current_rules(prior['initialDraft'])
            if row and row.status in ("live", "ended") and not body.get("force"):
                raise ActionError(f"{day} 已经发布过轮岗，不能重新生成")
            upload = roster_upload_for(db, attraction_id, day)
            if not upload:
                raise ActionError(f"{day} 还没有上传名单")
            roster = roster_for(db, attraction_id, day, upload=upload)
            if ('roster_revision' in body
                    and body['roster_revision'] != _roster_versions(upload, day, roster)['revision']):
                raise ConfirmationConflict('名单已更新，原预排已保留，请重新核对名单后再生成')
            minute = audit_minute if audit_minute is not None else now if day == clock_day else 0
            action = 'draft_generate'
            if row:
                action = 'draft_reopen' if body.get('restore_initial') else 'draft_regenerate'
            else:
                # Keep revision 0 for "absent", but never reuse a deleted
                # draft's edit versions, even for revision-only clients.
                baseline = _discarded_revision(db, attraction_id, day)
            _record_draft_boundary(db, attraction_id, day, actor, row, action, minute)
            if row is not None:
                # 必须先清掉当日计时，避免重新预排仍被刚撤回的本周累计影响。
                for model in (RotationSegment, RotationNotice, RotationDuty, RotationSnapshot,
                              tables_for(db).RotationCapacitySample, tables_for(db).RotationAnalysisDay):
                    db.query(model).filter(model.attraction_id == attraction_id, model.work_date == day).delete(synchronize_session=False)
            if body.get("restore_initial") and prior.get("initialDraft"):
                state = json.loads(_dumps(prior["initialDraft"]))
                state["initialDraft"] = json.loads(_dumps(prior["initialDraft"]))
                state["initialSettings"] = dict(prior.get("initialSettings") or settings_of(cfg))
            else:
                # Close out prior days before reading push7 and lost-property
                # history for today's plan (autoflush is disabled).
                if day == clock_day:
                    end_stale_days(db, cfg, attraction_id, day)
                db.flush()
                state = E.build_draft(day, roster, {"lines": lines_of(cfg)}, settings_of(cfg),
                                      duty_counts(db, attraction_id, day),
                                      push7_history=completed_push7(db, attraction_id, day))
                from app.rotation.opening_op import seed
                seed(state, roster.get('weekly', {}))
                from app.rotation.forecast import initialize as initialize_forecast
                initialize_forecast(E.Engine(state, settings_of(cfg), None))
            state['rosterUploadId']=upload.id
            if db.info.get('rotation_formal'):
                from app.rotation.participation import roster_metadata
                state['rosterIdentities']=roster_metadata(db,attraction_id,day,upload.id)
            # A reset starts a new run, even when the first plan is identical.
            state["confirmationEpoch"] = uuid4().hex
            state.pop("confirmations", None)
            if row is None:
                row = RotationDay(attraction_id=attraction_id, work_date=day, status="draft", state_json="{}", version=baseline)
                db.add(row)
                db.flush()
            save_generated_draft(db, row, state)
            return
        if not row or row.status != "draft":
            raise ActionError("没有正在编辑的草稿，请先生成")
        state = day_state(row)
        if act != 'draft_discard' and retired_draft(state):
            raise ConfirmationConflict('旧版未启用预排仅供查看。请重新生成并核对后启用')
        def record_edit(detail, pid=None, line=None, post=None):
            if hasattr(actor, 'kind'):
                hooks = DbHooks(db, attraction_id, day, identity_state=state)
                hooks.now = now if day == clock_day else 0
                hooks.log(act, actor, pid, line, post, detail)

        plan = state["plan"]
        from app.rotation.daily import seven_relief_slots, normalize_seven_assignments
        previous_relief=seven_relief_slots(state) if 'push7Targets' in plan else None
        if act == "draft_set":
            _require(body, "kind", "key")
            kind, key, pid = body["kind"], body["key"], body.get("pid") or None
            if kind not in ("crew", "seven"):
                raise ActionError("只能设置开园岗位或 7 点岗位")
            line, _, post = E.Engine(state, settings_of(cfg), None).plan_post(key)
            # 主管明确保留空岗时，即使本来就空着，也不再交给周表补位。
            if not pid and post.get('key') in state.get('weeklyVacancies', ()):
                state['weeklyVacancies'].remove(post['key'])
            previous = plan['crew'].get(key) or plan['seven'].get(key)
            if pid is not None and not isinstance(pid, str):
                raise ActionError("工号必须是字符串")
            if pid and pid not in state["persons"]:
                raise ActionError("名单里没有这个人")
            for k in ("crew", "seven"):
                for kk in list(plan[k]):
                    if kk==key or pid and plan[k][kk] == pid:
                        del plan[k][kk]
            if pid:
                from app.rotation.daily import restore_planned_person
                restore_planned_person(state, pid)
                plan[kind][key] = pid
                if pid in plan["push7"]:
                    plan["push7"].remove(pid)
            else:
                plan[kind].pop(key, None)
            record_edit({'kind': kind, 'before': previous, 'after': pid,
                         'involved_people': list(dict.fromkeys(no for no in (previous, pid) if no))},
                        pid or previous, line['id'], post['name'])
        elif act == "draft_list":
            _require(body, "kind")
            if body["kind"] not in ("push7", "lost"):
                raise ActionError("只能设置推 7 点或送失物")
            if not isinstance(body.get("pids", []), list):
                raise ActionError("人员名单必须是列表")
            pids = list(dict.fromkeys(x for x in body.get("pids", []) if isinstance(x, str) and x))
            if any(not isinstance(x, str) for x in body.get("pids", [])):
                raise ActionError("工号必须是字符串")
            for x in pids:
                if x not in state["persons"]:
                    raise ActionError("名单里没有这个人")
            previous = plan[body["kind"]]
            plan[body["kind"]] = pids
            if body['kind']=='push7' and 'targets' in body:
                from app.rotation.daily import push7_target_slots
                targets=body['targets']
                expected=list(push7_target_slots(state).values())
                if targets!=expected or len(targets)!=len(body.get('pids',[])):
                    raise ConfirmationConflict('7点岗位或接替对象已变化，请刷新预排')
                bindings={}
                for pid,target in zip(body['pids'],targets):
                    if pid and pid not in bindings:bindings[pid]=target
                plan['push7Targets']=bindings
            involved = list(dict.fromkeys(previous + pids))
            record_edit({'kind': body['kind'], 'before': previous, 'after': pids, 'involved_people': involved},
                        involved[0] if len(involved) == 1 else None)
        elif act == "draft_close":
            _require(body, "close")
            action_time(body["close"])
            record_edit({'before': state.get('closeAt'), 'after': body['close']})
            state["closeAt"] = str(body["close"])
        elif act == "draft_role":
            _require(body, "pid", "role")
            if not isinstance(body["pid"], str):
                raise ActionError("工号必须是字符串")
            if body["role"] not in ("rotation", "op", "excluded"):
                raise ActionError("角色只能是轮岗、OP 或不轮岗")
            p = state["persons"].get(body["pid"])
            if not p:
                raise ActionError("名单里没有这个人")
            record_edit({'before': p['role'], 'after': body['role']}, body['pid'])
            p["role"] = body["role"]
            state.setdefault('manualRoles', {})[p['pid']] = p['role']
            if p["role"] == "excluded":
                for field in ("initialPool", "initialAway", "initialPoolRemaining", "manualPaused"):
                    p.pop(field, None)
            if p["role"] != "rotation":
                p.pop("plannedOther", None)
            if p["role"] != "rotation":
                plan['push7'] = [pid for pid in plan['push7'] if pid != p['pid']]
                plan.get('push7Targets', {}).pop(p['pid'], None)
                for k in ("crew", "seven"):
                    for kk in list(plan[k]):
                        if plan[k][kk] == p["pid"]:
                            del plan[k][kk]
        elif act == "draft_discard":
            _record_draft_boundary(db, attraction_id, day, actor, row, act, now if day == clock_day else 0)
            db.delete(row)
            db.info[_TRANSACTION_KEY]["days"][(attraction_id, day)] = None
            mark_changed(db)
            return
        elif act == "publish":
            if day != clock_day:
                raise ActionError(f"只能发布当天（{clock_day}）的轮岗；测试时请先把测试时钟调到 {day}")
            if now < prearrange_minute(db, cfg, attraction_id, day, automatic=False):
                raise ActionError('上一工作日跨夜运营尚未结束，请在末班结束后启用')
            if draft_roster_changed(db, attraction_id, day, state):
                raise ActionError('上传班表已更新，旧预排已过期。请重新生成并核对预排后启用')
            if pending_initial_template(db, row, state) is not None:
                raise ConfirmationConflict('初始岗位已更新，请刷新每日班表并核对后启用')
            hooks = DbHooks(db, attraction_id, day)
            hooks.now = now
            remember_initial_draft(state, cfg)
            eng = E.Engine(state, state["initialSettings"], hooks)
            eng.publish(now, actor)
            state["lastTick"] = now
            write_lost_property_duties(db, attraction_id, day, plan)
            sync_notices(db, attraction_id, state, eng, now)
        if previous_relief is not None:
            if act=='draft_list' and body.get('kind')=='push7' and 'targets' not in body:plan.pop('push7Targets',None)
            elif act in ('draft_set','draft_role'):normalize_seven_assignments(state,previous_relief)
        save_day(db, row, state)


# ---------------------------------------------------------------- 记录

def day_log(db: Session, attraction_id: int, day: str, limit: int = 500) -> list[dict]:
    RotationEvent = tables_for(db).RotationEvent
    rows = (
        db.query(RotationEvent)
        .filter(RotationEvent.attraction_id == attraction_id, RotationEvent.work_date == day)
        .filter(RotationEvent.event_type != 'workflow_checkpoint')
        .order_by(RotationEvent.id.desc())
        .limit(limit)
        .all()
    )
    names = {}
    roster = roster_for(db, attraction_id, day)
    if roster:
        names = {no: p["name"] for no, p in roster["people"].items()}
    if db.info.get('rotation_formal'):
        from app.rotation.temporary import TemporaryMember
        for member in db.query(TemporaryMember).filter_by(attraction_id=attraction_id):
            names.setdefault(member.employee_no,member.name)
    return [event_record(row, json.loads(row.detail_json or '{}'), names) for row in rows]


def event_record(row, detail, names):
    identity = detail.get('rotation_identity', {})
    return {
        'id': row.id, 'minute': row.minute, 'time': display_time(row.minute),
        'actor': row.actor_name, 'actor_type': row.actor_type, 'type': row.event_type,
        'employee_no': row.employee_no, 'name': identity.get('name') or names.get(row.employee_no, row.employee_no),
        'line': row.line, 'post': row.post, 'detail': detail if row.detail_json else None,
        'temporary': bool(detail.get('rotation_temporary')), 'actor_temporary': row.actor_type == 'temporary',
        'identity_labels': _identity_labels(identity),
    }


def person_record(db: Session, attraction_id: int, employee_no: str, day: str) -> dict:
    RotationDuty = tables_for(db).RotationDuty
    RotationEvent = tables_for(db).RotationEvent
    RotationSegment = tables_for(db).RotationSegment
    start, end = week_bounds(day)
    segs = (
        db.query(RotationSegment)
        .filter(RotationSegment.attraction_id == attraction_id, RotationSegment.employee_no == employee_no,
                RotationSegment.work_date >= start, RotationSegment.work_date <= end)
        .order_by(RotationSegment.work_date.asc(), RotationSegment.start_min.asc())
        .all()
    )
    totals: dict = {}
    for s in segs:
        totals[s.line] = totals.get(s.line, 0) + s.minutes
    duties = (
        db.query(RotationDuty)
        .filter(RotationDuty.attraction_id == attraction_id, RotationDuty.employee_no == employee_no,
                RotationDuty.work_date >= start, RotationDuty.work_date <= end)
        .all()
    )
    events = (
        db.query(RotationEvent)
        .filter(RotationEvent.attraction_id == attraction_id, RotationEvent.employee_no == employee_no,
                RotationEvent.work_date >= start, RotationEvent.work_date <= end)
        .order_by(RotationEvent.work_date.asc(), RotationEvent.minute.asc(), RotationEvent.id.asc())
        .all()
    )
    member=None
    if db.info.get('rotation_formal'):
        from app.rotation.temporary import TemporaryMember
        member=db.query(TemporaryMember).filter_by(attraction_id=attraction_id,employee_no=employee_no).first()
    def temporary_segment(segment):
        if not member: return False
        start_at=datetime.fromisoformat(segment.work_date)+timedelta(minutes=segment.start_min)
        end_at=datetime.fromisoformat(segment.work_date)+timedelta(minutes=segment.end_min)
        return member.created_at<=end_at and (not member.adopted_at or start_at<member.adopted_at)
    identity_by_day={}
    if db.info.get('rotation_formal'):
        from app.rotation.participation import record_identity
        identity_by_day={d:record_identity(db,attraction_id,d,employee_no) for d in {s.work_date for s in segs}}
    return {
        "employee_no": employee_no,
        "week": [start, end],
        "segments": [{"date": s.work_date, "line": s.line, "start": s.start_min, "end": s.end_min, "minutes": s.minutes,
                      "temporary":identity_by_day.get(s.work_date,{}).get('temporary',temporary_segment(s)),
                      "identity_labels":_identity_labels(identity_by_day.get(s.work_date,{}))} for s in segs],
        "totals": totals,
        "duties": [{"date": d.work_date, "kind": d.kind} for d in duties],
        "events": [{"date": e.work_date, "time": display_time(e.minute), "type": e.event_type, "actor": e.actor_name, "line": e.line, "post": e.post,
                    "temporary":bool(json.loads(e.detail_json or '{}').get('rotation_temporary')),
                    "actor_temporary":e.actor_type=='temporary',
                    "identity_labels":_identity_labels(json.loads(e.detail_json or '{}').get('rotation_identity',{})),
                    "detail": json.loads(e.detail_json) if e.detail_json else None} for e in events],
    }


def _identity_labels(metadata):
    from app.rotation.participation import labels
    return labels(metadata)


def update_config(cfg: RotationConfig, lines, settings, employee_id: int | None) -> None:
    if lines is not None:
        if not isinstance(lines, list) or not lines:
            raise ActionError("线配置必须是非空列表")
        seen = set()
        for L in lines:
            if not isinstance(L, dict) or not L.get("id") or not isinstance(L.get("posts"), list) or not L["posts"]:
                raise ActionError("每条线需要 id 和至少一个岗位")
            if not isinstance(L["id"], str) or L["id"] != L["id"].strip() or "#" in L["id"] or len(L["id"]) > 20:
                raise ActionError("线 id 必须是不含 # 的非空字符串，最多 20 字")
            if L["id"] in seen:
                raise ActionError(f"线 {L['id']} 重复")
            seen.add(L["id"])
            if L.get("walk") is not None:
                try:
                    walk = float(L["walk"])
                except (TypeError, ValueError) as exc:
                    raise ActionError("路程必须是非负数字") from exc
                if isinstance(L["walk"], bool) or not math.isfinite(walk) or walk < 0:
                    raise ActionError("路程必须是非负数字")
            if "standby" in L and not isinstance(L["standby"], bool):
                raise ActionError("备用线标记必须是布尔值")
            for x in L["posts"]:
                if not isinstance(x, dict) or not x.get("name"):
                    raise ActionError(f"{L['id']} 线有岗位缺少名称")
                if not isinstance(x["name"], str) or not x["name"].strip() or len(x["name"]) > 50:
                    raise ActionError("岗位名称必须是非空字符串，最多 50 字")
                if x.get("seven") is not None and (isinstance(x["seven"], bool) or not isinstance(x["seven"], int) or x["seven"] < 1):
                    raise ActionError("7 点岗顺序必须是正整数")
                for key in ("openAt", "closeAt"):
                    if x.get(key):
                        action_time(x[key])
        cfg.lines_json = _dumps(lines)
    if settings is not None:
        if not isinstance(settings, dict):
            raise ActionError("参数格式不正确")
        merged = settings_of(cfg)
        for key, value in settings.items():
            if key not in E.DEFAULT_SETTINGS:
                continue
            default = E.DEFAULT_SETTINGS[key]
            if isinstance(default, str):
                action_time(value)
                merged[key] = str(value)
            else:
                try:
                    number = float(value)
                    if isinstance(value, bool) or not math.isfinite(number) or number < 0 or not number.is_integer():
                        raise ValueError()
                    merged[key] = type(default)(number)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ActionError(f"参数 {key} 必须是非负整数") from exc
                if key == 'mealThreshold' and number < E.MIN_MEAL_SHIFT_MINUTES:
                    raise ActionError('用餐工时门槛至少为390分钟')
        if merged['mealReserveMinPeople'] < 1:
            raise ActionError('允许自选吃饭所需的储备人数至少为1人')
        saved = {k: v for k, v in merged.items() if v != E.DEFAULT_SETTINGS.get(k)}
        prior = json.loads(cfg.settings_json or '{}')
        for key in (ROTATION_CONTACTS_SETTING, screen_messages.SETTING):
            if key in prior:
                saved[key] = prior[key]
        cfg.settings_json = _dumps(saved)
    cfg.updated_by_id = employee_id
    cfg.updated_at = datetime.now()
