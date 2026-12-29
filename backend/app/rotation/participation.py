"""Roster-authorized participation, independent of HR ownership and workbench roles."""
from datetime import datetime
from functools import lru_cache
from contextlib import contextmanager
import json

from fastapi import HTTPException
from sqlalchemy import ForeignKey, Integer, String, Text, bindparam, select
from sqlalchemy.orm import Mapped, mapped_column
from app.database.connection import Base
from app.v2_models import Attraction, UserAccount


class RosterIdentity(Base):
    __tablename__ = 'formal_rotation_roster_identities'
    upload_id: Mapped[int] = mapped_column(ForeignKey('formal_rotation_roster_uploads.id'),primary_key=True)
    employee_no: Mapped[str] = mapped_column(String(7),primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    metadata_json: Mapped[str] = mapped_column(Text)


def account_issues(db, employee, *, rotation=True):
    from app.services.employee_types import is_due
    from app.services.identity import base_role_at
    account=db.query(UserAccount).filter_by(employee_id=employee.id).first()
    issues=[]
    if employee.account_deleted_at: issues.append('已删除留档')
    if not employee.is_active: issues.append('人员非在职')
    if not account: issues.append('无登录账号')
    elif not account.enabled: issues.append('账号停用')
    if is_due(employee.employee_type,employee.internship_ends_on): issues.append('实习已到期')
    role = base_role_at(db,employee.id) if account else None
    if rotation and role and role.code == 'ADMIN':
        raise HTTPException(403, 'ADMIN 不参与轮岗，请从班表移除')
    if account and not role: issues.append('未配置有效角色')
    return issues,account


def roster_metadata(db,aid,day,upload_id=None,*,employee_no=None):
    from app.rotation import service as S
    if not db.info.get('rotation_formal'): return {}
    upload=S.roster_upload_for(db,aid,day) if upload_id is None else None
    uid=upload_id or (upload.id if upload else None)
    if not uid:return {}
    query=db.query(RosterIdentity).filter_by(upload_id=uid)
    if employee_no is not None:
        query=query.filter_by(employee_no=employee_no)
    return {r.employee_no:json.loads(r.metadata_json) for r in query}


@contextmanager
def formal_scope(db):
    previous=db.info.get('rotation_formal')
    db.info['rotation_formal']=True
    try:yield
    finally:
        if previous is None:db.info.pop('rotation_formal',None)
        else:db.info['rotation_formal']=previous


def contexts(db,no,day=None,*,include_metadata=True,decoded=None):
    with formal_scope(db):
        return _contexts(db,no,day,include_metadata=include_metadata,decoded=decoded)


def _pending_day(db, row):
    """Read-only input for task counts, never for actions, identity or rendering."""
    from app.rotation.namespace import runtime_for

    raw = row.state_json
    # A caller with a write in progress owns its private state. A reader
    # always reads SQLite first, including on a day reset reusing a version.
    if (db.new or db.dirty or db.deleted or db.info.get("rotation_transaction")
            or db.get_bind().dialect.name != "sqlite"
            or ('rotation_read_snapshot' not in db.info
                and db.connection().connection.driver_connection.in_transaction)):
        return json.loads(raw)
    runtime = runtime_for(db)
    key = (id(db.get_bind()), row.attraction_id, row.work_date)
    with runtime.projection_lock:
        entry = runtime.pending_days.get(key)
        if entry and entry[0] == raw:
            return entry[1]
    value = json.loads(raw)
    with runtime.projection_lock:
        if key not in runtime.pending_days and len(runtime.pending_days) >= 4:
            runtime.pending_days.clear()
        runtime.pending_days[key] = (raw, value)
    return value


@lru_cache(maxsize=1)
def _context_queries():
    from app.rotation.namespace import FORMAL_TABLES as F
    entry, live = F.RotationRosterEntry, F.RotationDay
    roster = select(entry.attraction_id).where(
        entry.employee_no == bindparam("person"), entry.work_date == bindparam("today"))
    running = select(live).where(live.work_date <= bindparam("today"), live.status == 'live')
    config = F.RotationConfig
    return roster, running, running.add_columns(config).outerjoin(config, config.attraction_id == live.attraction_id)


def _contexts(db,no,day=None,*,include_metadata=True,decoded=None,pending_only=False):
    """Only the effective roster (day overrides week), or a currently running board."""
    from app.rotation import service as S
    from app.rotation.namespace import FORMAL_TABLES as F
    day=day or datetime.now().date().isoformat()
    roster, running, joined = _context_queries()
    snapshot = db.info.get('rotation_read_snapshot')
    aids = set(db.scalars(roster, {"person": no, "today": day}))
    live={}
    if snapshot is None:
        rows = db.scalars(running, {"today": day})
    else:
        # Personal scope and its task count read the same pinned snapshot.
        # Do not reuse these rows in the action or standalone auth paths.
        rows = []
        for row, cfg in db.execute(joined, {"today": day}):
            rows.append(row)
            snapshot[(F.RotationDay, row.attraction_id, row.work_date)] = row
            if cfg is not None:
                snapshot[(F.RotationConfig, row.attraction_id)] = cfg
    for row in rows:
        state = _pending_day(db, row) if pending_only else json.loads(row.state_json)
        if decoded is not None:
            # Only this request may reuse the decoded state. Match the exact
            # stored text, even across a day rebuild with a reused version.
            decoded[row.state_json] = state
        if row.work_date != day:
            if state.get('ruleVersion') != 2:
                continue
            cfg=S.load_config(db,row.attraction_id,read_only=True)
            if S.clock_now(cfg)[0] != row.work_date:
                continue
        if no in state.get('persons',{}):
            aids.add(row.attraction_id);live[row.attraction_id]=state.get('rosterIdentities',{}).get(no)
    out=[]
    for aid in sorted(aids):
        metadata={} if not include_metadata and aid in live else live.get(aid)
        if metadata is None:
            upload=S.roster_upload_for(db,aid,day)
            entry=(db.query(F.RotationRosterEntry.id).filter_by(
                upload_id=upload.id,work_date=day,employee_no=no).first() if upload else None)
            if entry:
                metadata=roster_metadata(db,aid,day,upload.id,employee_no=no).get(no,{}) if include_metadata else {}
            elif aid not in live:
                continue
        circle=db.get(Attraction,aid)
        if not circle or not circle.active or not circle.employee_circle:continue
        out.append({'id':aid,'name':circle.name,'metadata':metadata if metadata is not None else {}})
    return out


def pending_formal_steps(db, employee_no, home_attraction_id, *, attraction_ids=None, current_day=None, decoded=None):
    """Count committed tasks using the same formal workday and clock as the personal board."""
    from app.rotation import forecast as F, service as S
    from app.rotation.engine import Engine
    from app.rotation.forecast_service import pending_batch_return
    from app.rotation.namespace import FORMAL_TABLES
    with formal_scope(db):
        pending_only = decoded is None and current_day is None
        if decoded is None:
            decoded = {}
        aids = ({choice['id'] for choice in _contexts(
                    db, employee_no, include_metadata=False, decoded=decoded, pending_only=pending_only)}
                if attraction_ids is None else set(attraction_ids))
        if home_attraction_id:
            aids.add(home_attraction_id)
        count = 0
        for aid in sorted(aids):
            if current_day is not None and aid == current_day[0]:
                _, cfg, minute, row = current_day
            else:
                cfg = S.load_config(db, aid, read_only=True)
                day, minute = S.clock_now(cfg)
                model = FORMAL_TABLES.RotationDay
                row = db.info.get('rotation_read_snapshot', {}).get((model, aid, day))
                if row is None:
                    row = db.query(model).filter_by(attraction_id=aid, work_date=day, status='live').first()
            if row is None or row.status != 'live':
                continue
            if row.state_json not in decoded:
                decoded[row.state_json] = _pending_day(db, row) if pending_only else json.loads(row.state_json)
            state = decoded[row.state_json]
            person = state.get('persons', {}).get(employee_no)
            if state.get('ruleVersion') != 2 or not person:
                continue
            if F.can_check_in_for_day(state, person, minute) and not F.attendance_recorded(person):
                count += 1
                continue
            if F.can_reenter(person, minute) or person['state'] in ('walkback', 'pending'):
                count += 1
            elif person.get('assign'):
                eng = Engine(state, S.settings_of(cfg), None)
                if F.can_depart(eng, person, minute) and not pending_batch_return(eng, person, minute):
                    count += 1
        return count


def personal_scope(db,user,selected=None,*,decoded=None):
    choices=contexts(db,user.employee.employee_no,getattr(user,'rotation_work_day',None),include_metadata=False,decoded=decoded)
    home=user.employee.attraction_id
    if not choices and not user.rotation_temporary and home:
        circle=db.get(Attraction,home)
        if circle and circle.active and circle.employee_circle:
            # Home-circle personal access predates roster-specific authorization.
            choices.append({'id':home,'name':circle.name,'metadata':{}})
    if not choices:raise HTTPException(403,'当日没有可用的本人轮岗安排')
    if selected is not None:
        choice=next((c for c in choices if c['id']==selected),None)
        if not choice:raise HTTPException(403,'该景点圈没有本人当日轮岗安排')
    else:
        choice=choices[0]
    return choice['id'],[{'id':c['id'],'name':c['name']} for c in choices]


def save_metadata(db,upload,batch):
    for no,metadata in batch['identities'].items():
        db.add(RosterIdentity(upload_id=upload.id,employee_no=no,name=metadata['name'],
                             metadata_json=json.dumps(metadata,ensure_ascii=False)))


def record_identity(db,aid,day,no,state=None):
    if not db.info.get('rotation_formal') or not no:return {}
    if state is None:
        from app.rotation import service as S
        row=S.day_row(db,aid,day)
        state=S.day_state(row) if row else {}
    return state.get('rosterIdentities',{}).get(no) or roster_metadata(db,aid,day,employee_no=no).get(no,{})


def labels(metadata):
    out=[]
    if metadata.get('cross_circle'):out.append('跨圈支援·原属'+metadata.get('origin_name','未归属'))
    if metadata.get('temporary'):out.append('临时')
    out.extend(metadata.get('issues',[]))
    return out
