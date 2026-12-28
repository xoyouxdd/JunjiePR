"""Formal rotation: authenticated employee identity, scoped data, real clock only."""
from app.database.connection import reserve_writer
from app.employee_numbers import employee_number
import asyncio
from collections import Counter
from datetime import datetime, timedelta
from io import BytesIO
import json
import zipfile
from typing import Literal
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session
from app.v2_auth import V2User, current_user
from app.database.connection import RotationSession as SessionLocal, get_db
from app.v2_models import Employee
from app.rotation import contacts, screen_messages
from app.rotation import service as S
from app.rotation import daily as D
from app.rotation import forecast as F
from app.rotation import records
from app.rotation.analytics import AnalysisRequest, analyze
from app.rotation.access import RotationActor, ROTATION_ATTRACTION_NAME, rotation_attraction_id
from app.rotation.namespace import runtime_for
from app.rotation.request_lanes import RotationRoute, rotation_slot
from app.rotation.roster import classify, parse_any
from app.date_utils import parse_iso_date
from app.routers.rotation_screen import can_manage_screen_accounts

router = APIRouter(prefix='/rotation-board', tags=['rotation-board'], route_class=RotationRoute)
MANAGERS = {'SUPERVISOR', 'TA_SUPERVISOR', 'GSM', 'TA_GSM'}
ROLES = MANAGERS | {'CM', 'TR'}


def capabilities(user, db=None):
    if user.rotation_temporary:
        return dict.fromkeys(('can_operate','can_manage','can_records','can_settings',
                              'can_view_post_rotation_time','screen_account_admin','rotation_contacts'),False)
    if user.base_role.code == 'ADMIN':
        return dict(can_operate=user.delegated('live'), can_manage=True,
                    admin_tabs=[tab for tab, keys in (('week',('weekly',)), ('roster',('weekly',)),
                                ('draft',('forecast',)), ('records',('history',)),
                                ('settings',('settings','screen'))) if user.delegated(*keys)],
                    admin_revision=user.admin_revision,
                    can_records=user.delegated('history'), can_settings=user.delegated('settings'),
                    can_view_post_rotation_time=user.delegated('history'),
                    screen_account_admin=user.delegated('screen'), rotation_contacts=user.delegated('live'))
    codes = set(user.role_codes)
    manage = bool(codes & MANAGERS)
    local_tr = 'TR' in codes and getattr(user.employee.attraction, 'name', None) == ROTATION_ATTRACTION_NAME
    return {'can_operate': manage or local_tr, 'can_manage': manage,
            'can_records': manage, 'can_settings': manage,
            'can_view_post_rotation_time': user.base_role.code == 'GSM',
            'screen_account_admin': db is not None and can_manage_screen_accounts(db, user),
            'rotation_contacts': bool(codes & ROLES)}


def board_attraction_id(db, user):
    """All managers and local TR operate the same Heat Pursuit board."""
    return rotation_attraction_id(db) if 'ADMIN' in user.role_codes or capabilities(user)['can_operate'] else user.employee.attraction_id


def can_enter(user, db=None):
    if user.rotation_temporary: return True
    if 'ADMIN' in user.role_codes:
        return user.delegated('live','weekly','forecast','history','screen','settings') and (
            user.admin_circles is None or db is not None and rotation_attraction_id(db) in user.admin_circles)
    if set(user.role_codes) & MANAGERS: return True
    if (set(user.role_codes) & ROLES and user.employee.attraction_id
            and user.employee.attraction and user.employee.attraction.active
            and user.employee.attraction.employee_circle):
        return True
    if db is not None:
        from app.rotation.participation import contexts
        if contexts(db,user.employee.employee_no,include_metadata=False):return True
    return False


async def formal_db(db: Session = Depends(get_db)):
    # Authentication and formal operations share the request's connection.
    # Two independent sessions per request can exhaust the pool when many
    # phones poll together, before any request can release its auth session.
    previous = db.info.get('rotation_formal', False)
    db.info['rotation_formal'] = True
    try:
        yield db
    finally:
        db.info['rotation_formal'] = previous



def staff(user: V2User = Depends(current_user), db: Session = Depends(formal_db)):
    if not can_enter(user, db): raise HTTPException(403, '没有本景点圈轮岗权限')
    return user


def manager(user: V2User = Depends(staff)):
    if not capabilities(user)['can_manage']: raise HTTPException(403, '仅主管、TA主管、经理和TA经理可使用此功能')
    return user


def can_maintain_week(db, user):
    if 'ADMIN' in user.role_codes:
        return user.delegated('weekly')
    if capabilities(user)['can_manage']:
        return True
    if user.rotation_temporary or user.base_role.code not in {'CM','TR'}:
        return False
    from app.v2_models import TemporaryRecognitionQualification as Grant
    return db.query(Grant.id).filter_by(employee_id=user.id, qualified_on=datetime.now().date().isoformat(),
                                        status='active').first() is not None


def weekly_manager(user: V2User = Depends(staff), db: Session = Depends(formal_db)):
    if not can_maintain_week(db,user):
        raise HTTPException(403,'仅主管、当日临时主管及以上可维护周班表')
    return user


def operator(user: V2User = Depends(staff)):
    if not capabilities(user)['can_operate'] and not ('ADMIN' in user.role_codes and user.delegated('weekly','forecast')): raise HTTPException(403, 'CM只可查看看板并确认自己的待办')
    return user




def can_broadcast(user):
    return (not user.rotation_temporary and not user.rotation_identity_temporary
            and 'ADMIN' not in user.role_codes and capabilities(user)['can_operate'])


def actor(user, *, personal=False):
    return RotationActor('member' if personal else 'supervisor', user.name,
                         member_employee_no=user.employee.employee_no,
                         entered_by=user.employee, formal=True, temporary=user.rotation_identity_temporary,
                         can_broadcast=not personal and can_broadcast(user))


def _log_management_action(db, aid, clock, user, kind, detail):
    work_date, minute = clock
    hooks = S.DbHooks(db, aid, work_date)
    hooks.now = minute
    hooks.log(kind, actor(user), None, None, None, detail)


def identity(user):
    return {'kind':'supervisor' if capabilities(user)['can_operate'] else 'member',
            'kind_label':user.display_role_name,'name':user.name,'employee_no':user.employee.employee_no,
            'attraction_name':ROTATION_ATTRACTION_NAME if 'ADMIN' in user.role_codes or capabilities(user)['can_operate'] else user.employee.attraction.name}


def call(fn, *args, **kwargs):
    try: return fn(*args, **kwargs)
    except S.ActionError as exc:
        raise HTTPException(409 if isinstance(exc, S.ConfirmationConflict) else 400, str(exc)) from exc


@router.get('/whoami')
def whoami(db: Session = Depends(formal_db), user: V2User = Depends(staff)):
    if not set(user.role_codes)&(ROLES | {'ADMIN'}):raise HTTPException(403,'此身份只可使用本人轮岗待办')
    aid = board_attraction_id(db, user)
    work_date = S.clock_now(S.load_config(db, aid, read_only=True))[0] if aid else None
    return {'kind': 'supervisor' if capabilities(user)['can_operate'] else 'member',
            'kind_label': user.display_role_name, 'name': user.name, 'employee_no': user.employee.employee_no,
            'attraction_name': identity(user)['attraction_name'], 'formal': True, 'attraction_id': aid, 'work_date': work_date,
            'capabilities': {**capabilities(user, db), 'can_maintain_week':can_maintain_week(db,user)}}


def _live_session():
    # These routes already have a RotationRoute slot. Create and close the
    # dedicated session in the handler's worker, including on auth failure.
    return SessionLocal(info={'rotation_formal': True})


@router.get('/board')
def board(request: Request):
    with _live_session() as db:
        return _board(request, db)


def _board(request: Request, db: Session):
    # Authenticate and read in the same worker so peak requests do not
    # repeatedly queue for a worker between the permission check and the read.
    user = staff(current_user(request, db), db)
    if not set(user.role_codes)&(ROLES | {'ADMIN'}):raise HTTPException(403,'此身份只可使用本人轮岗待办')
    aid = board_attraction_id(db,user)
    capabilities_view = {**capabilities(user, db), 'can_maintain_week': can_maintain_week(db, user)}
    member_identity = identity(user)
    data = call(S.committed_display_payload, db, aid)
    data.update(attraction_id=aid, capabilities=capabilities_view, identity=member_identity)
    if not capabilities_view['can_manage'] or ('ADMIN' in user.role_codes and not user.delegated('weekly','forecast','live')):
        for key in ('roster','rosterDates','days','draft','draftVersion'): data.pop(key, None)
        data['settings']={'departEarly':data['settings']['departEarly']}
        if data['day']:
            data['day'].pop('exceptionReports', None)
    if data['day'] and not capabilities_view['can_operate']:
        for p in data['day']['persons']:
            tokens = p.pop('confirmationTokens', {})
            if p['pid'] == member_identity['employee_no'] and 'resolve_exception' in tokens:
                p['confirmationTokens'] = {'resolve_exception': tokens['resolve_exception']}
    return JSONResponse(data)


@router.get('/contacts')
def rotation_contacts(db: Session = Depends(formal_db), user: V2User = Depends(staff)):
    if not capabilities(user)['rotation_contacts']:
        raise HTTPException(403, '当前身份无法查看轮岗联系人')
    db.rollback()
    db.connection().exec_driver_sql('BEGIN')
    try:
        aid = rotation_attraction_id(db)
        cfg = S.load_config(db, aid, read_only=True)
        return contacts.directory(db, aid, cfg, editable=contacts.can_edit(db, aid, user))
    finally:
        db.rollback()


@router.put('/contacts')
def update_rotation_contacts(payload: contacts.ContactOrder, db: Session = Depends(formal_db),
                             user: V2User = Depends(staff)):
    if user.rotation_temporary or user.base_role.code != 'GSM':
        raise HTTPException(403, '只有负责热力追踪的 GSM 可以编辑轮岗联系人')
    with S.transaction(db):
        reserve_writer(db)
        aid = rotation_attraction_id(db)
        if not contacts.can_edit(db, aid, user):
            raise HTTPException(403, '只有负责热力追踪的 GSM 可以编辑轮岗联系人')
        cfg = S.load_config(db, aid)
        saved = call(contacts.save_order, db, aid, cfg, payload, user.id)
        _log_management_action(db, aid, S.clock_now(cfg), user, 'contacts_save', {
            'contact_count': len(saved['items']), 'pinned_count': sum(item['pinned'] for item in saved['items']),
        })
        return saved


@router.get('/me')
def me(request: Request, attraction_id: int | None = None):
    with _live_session() as db:
        return _me(request, attraction_id, db)


def _me(request: Request, attraction_id: int | None, db: Session):
    from app.rotation.participation import personal_scope
    user = staff(current_user(request, db), db)
    member_no = user.employee.employee_no
    home = user.employee.attraction_id
    member_identity = identity(user)
    member_capabilities = capabilities(user, db)
    version = runtime_for(db).version
    # Keep the scope, state and notices on a single committed snapshot.
    with S.committed_read(db):
        decoded = {}
        aid, choices = personal_scope(db, user, attraction_id, decoded=decoded)
        scopes = {choice['id'] for choice in choices}
        if home:
            scopes.add(home)
        data = call(S.committed_member_payload, db, aid, member_no, todo_scopes=scopes, decoded=decoded)
    member_identity['attraction_name'] = next(c['name'] for c in choices if c['id'] == aid)
    data.update(version=version, capabilities=member_capabilities, identity=member_identity,
                attraction_id=aid, rotation_circles=choices)
    return JSONResponse(data)


@router.get('/todo-count')
def todo_count(request: Request):
    from app.rotation.participation import pending_formal_steps

    with _live_session() as db:
        user = staff(current_user(request, db), db)
        employee_no, home = user.employee.employee_no, user.employee.attraction_id
        with S.committed_read(db):
            return {'rotation_todo_count': pending_formal_steps(db, employee_no, home)}


@router.post('/me/act', name='me_act')
def confirm_personal(payload: dict, request: Request):
    with _live_session() as db:
        return me_act(payload, request, db)


def me_act(payload: dict, request: Request, db: Session):
    from app.rotation.participation import personal_scope
    user = staff(current_user(request, db), db)
    if payload.get('group_confirm'):
        raise HTTPException(403,'个人待办只能确认本人到位，不能整组代确认')
    if employee_number(payload.get('pid',user.employee.employee_no)) != user.employee.employee_no:
        raise HTTPException(403, '只能确认本人待办')
    action = payload.get('action')
    if not isinstance(action, str) or action not in S.PERSONAL_ACTIONS:
        raise HTTPException(403, '只可确认本人轮岗待办')
    if not payload.get('confirmation_token'): raise HTTPException(400, '请刷新待办后重新确认')
    with runtime_for(db).lock:
        try:
            if user.rotation_temporary:
                from app.rotation.temporary import current
                reserve_writer(db)
                user=current(db,request)
            selected=payload.get('attraction_id')
            if selected is not None and (not isinstance(selected,int) or isinstance(selected,bool)):
                raise HTTPException(400,'轮岗景点圈无效')
            decoded = {}
            aid,_=personal_scope(db,user,selected,decoded=decoded)
            return call(S.do_live_action, db, aid, actor(user, personal=True),
                        {**payload, 'pid': user.employee.employee_no}, decoded=decoded)
        except Exception:
            db.rollback()
            raise


@router.post('/post-transfer-preview')
def post_transfer_preview(payload: dict, db: Session = Depends(formal_db), user: V2User = Depends(operator)):
    from app.rotation.transfer_preview import payload as build_preview
    return call(build_preview, db, board_attraction_id(db, user), payload)


@router.post('/act')
def act(payload: dict, request: Request):
    with _live_session() as db:
        return _act(payload, request, db)


def _act(payload: dict, request: Request, db: Session):
    user = operator(staff(current_user(request, db), db))
    if not capabilities(user)['can_manage'] and payload.get('action') in ('set_close',):
        raise HTTPException(403, '此操作需要主管或经理权限')
    action = payload.get('action')
    if isinstance(action, str) and action in S.SCREEN_ACTIONS and not payload.get('confirmation_token'):
        raise HTTPException(400, '请刷新看板后重新确认')
    if payload.get('action') in ('post','move','post_order') and not payload.get('expected_snapshot'):
        raise HTTPException(400,'请先预览当日调整影响')
    if action == 'post_transfer':
        preview = payload.get('expected_preview')
        if not isinstance(preview, str) or len(preview) != 64:
            raise HTTPException(409, '请重新打开移岗预览后确认')
    if payload.get('action') == 'line' and not isinstance(payload.get('line_context'), dict):
        raise HTTPException(409,'请刷新看板后重新确认开停线')
    aid = board_attraction_id(db, user)
    entered_by = actor(user)
    if (payload.get('action') == 'add_person' and payload.get('temporary') is True
            and payload.get('pid') not in (None, '')):
        return add_numbered_person(db, aid, entered_by, payload)
    return call(S.do_live_action, db, aid, entered_by, payload)


def numbered_person_identity(db, aid, no, payload):
    from app.rotation.forecast_service import shift_values
    from app.rotation.temporary import TemporaryMember, preflight

    name = payload.get('name')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
        raise HTTPException(400, '临时人员姓名须为1至100字')
    start, end = call(shift_values, payload)
    cfg = S.load_config(db, aid)
    day, _ = S.clock_now(cfg)
    row = S.day_row(db, aid, day)
    state = S.day_state(row) if row else {}
    if state.get('status') != 'live' or state.get('ruleVersion') != 2:
        raise HTTPException(400, '请先发布当天轮岗')
    if no in state['persons']:
        raise HTTPException(409, '该工号今天已在轮岗名单中')
    # The identity digest covers the work date and full shift, including overnight offsets.
    parsed = {'people': {no: {'name': name.strip()}}, 'days': {day: {no: [start, end]}}}
    batch = preflight(db, parsed, aid, 'day', day)
    identity = batch['identities'][no]
    if identity['temporary'] and batch['reuse']:
        member = db.query(TemporaryMember).filter_by(employee_no=no).one()
        if not member.enabled or member.adopted_at:
            raise HTTPException(409, '该工号的临时轮岗账号不可用，请先核对账号状态')
    return batch, day, end


def numbered_person_no(payload):
    if not isinstance(payload.get('pid'), str):
        raise HTTPException(400, '工号须为7位数字')
    no = employee_number(payload['pid'])
    if len(no) != 7 or not no.isascii() or not no.isdecimal():
        raise HTTPException(400, '工号须为7位数字')
    return no


@router.post('/people-preview')
def people_preview(payload: dict, db: Session = Depends(formal_db), user: V2User = Depends(operator)):
    no = numbered_person_no(payload)
    batch, _, _ = numbered_person_identity(db, board_attraction_id(db, user), no, payload)
    new = batch['new']
    return {'digest': batch['digest'], 'identity': batch['identities'][no],
            'initial_pin': bool(new and new[0]['credential_source'] == 'suffix'),
            'reuse_account': bool(batch['reuse'])}


def add_numbered_person(db, aid, entered_by, payload):
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    from app.rotation.temporary import provision_member
    from app.v2_crypto import hash_password

    no = numbered_person_no(payload)
    preliminary, _, _ = numbered_person_identity(db, aid, no, payload)
    if payload.get('expected_identity') != preliminary['digest']:
        raise HTTPException(409, '人员身份或班时已变化，请重新核对')
    if preliminary['warnings'] and payload.get('confirm_exceptions') is not True:
        raise HTTPException(409, '请先确认该工号的账号异常')
    db.rollback()
    passwords = {no: hash_password(no[-4:])} if preliminary['new'] else {}
    try:
        with S.transaction(db):
            # Serialize identity provisioning against HR registration, as roster import does.
            db.execute(text('BEGIN IMMEDIATE'))
            batch, day, end = numbered_person_identity(db, aid, no, payload)
            if batch['digest'] != preliminary['digest']:
                raise HTTPException(409, '人员身份或班时已变化，请重新核对')
            identity = batch['identities'][no]
            if batch['new'] or batch['reuse']:
                until = datetime.fromisoformat(day) + timedelta(minutes=max(1440, end))
                provision_member(db, aid, no, identity['name'], until, passwords)
                db.flush()
            return call(S.do_live_action, db, aid, entered_by, {**payload, 'pid': no}, add_identity=(day, identity))
    except IntegrityError as exc:
        raise HTTPException(409, '人员身份刚刚变化，请重新核对') from exc


@router.get('/people-search')
def people_search(q: str = '', db: Session = Depends(formal_db), user: V2User = Depends(operator)):
    from app.rotation.forecast_service import search_people
    return {'people': search_people(db, q)}


@router.get('/confirmation')
def confirmation(token: str, date: str, depart_pid: str | None = None, attraction_id: int | None = None, db: Session = Depends(formal_db), user: V2User = Depends(staff)):
    from app.rotation.participation import personal_scope
    board_aid=board_attraction_id(db,user)
    if capabilities(user)['can_operate'] and attraction_id in (None,board_aid):
        aid=board_aid
    else:
        aid,_=personal_scope(db,user,attraction_id)
    if len(token)!=64: raise HTTPException(400, '确认标识无效')
    work_day,_=S.clock_now(S.load_config(db,aid))
    if parse_iso_date(date).isoformat()!=work_day: raise HTTPException(400, '仅可核对当前工作日确认')
    return call(S.confirmation_status, db, aid, date, token,
                None if capabilities(user)['can_operate'] and aid==board_aid else user.employee.employee_no, depart_pid)


@router.get('/weeks')
def weeks(db: Session = Depends(formal_db), user: V2User = Depends(weekly_manager)):
    from app.rotation import weekly
    return weekly.catalog(db,rotation_attraction_id(db))


@router.get('/day-notes/{day}')
def board_notes(day: str, db: Session = Depends(formal_db), user: V2User = Depends(staff)):
    from app.rotation import weekly
    if not set(user.role_codes) & (ROLES | {'ADMIN'}):
        raise HTTPException(403, '没有看板权限')
    return call(weekly.day_notes, db, board_attraction_id(db,user), parse_iso_date(day).isoformat())


@router.post('/day-notes/{day}/delete')
def delete_board_note(day: str, payload: dict, db: Session = Depends(formal_db), user: V2User = Depends(operator)):
    from app.rotation import weekly
    return call(weekly.delete_note, db, board_attraction_id(db,user), parse_iso_date(day).isoformat(), payload, user, actor(user))


@router.get('/weeks/{anchor}')
def read_week(anchor: str, db: Session = Depends(formal_db), user: V2User = Depends(weekly_manager)):
    from app.rotation import weekly
    with runtime_for(db).lock:
        return call(weekly.read,db,rotation_attraction_id(db),anchor)


@router.get('/weeks/{anchor}/status')
def week_status(anchor: str, db: Session = Depends(formal_db), user: V2User = Depends(weekly_manager)):
    from app.rotation import weekly
    return call(weekly.status,db,rotation_attraction_id(db),anchor)


@router.post('/weeks/{anchor}')
def edit_week(anchor: str, payload: dict, db: Session = Depends(formal_db), user: V2User = Depends(weekly_manager)):
    from app.rotation import weekly
    return call(weekly.action,db,rotation_attraction_id(db),anchor,payload,user,actor(user),
                authorize=lambda: weekly_manager(user,db))


@router.get('/daily')
def month(month: str, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    return call(D.month_payload, db, board_attraction_id(db,user), month)


@router.get('/daily/{day}')
def daily(day: str, at: str | None = None, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    return call(D.day_payload, db, board_attraction_id(db,user), parse_iso_date(day).isoformat(), at)


@router.post('/daily/{day}/post-transfer-preview')
def daily_transfer_preview(day: str, payload: dict, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    return call(D.draft_transfer_preview, db, board_attraction_id(db, user), parse_iso_date(day).isoformat(), payload)


@router.post('/daily/{day}')
def daily_edit(day: str, payload: dict, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    # 旧页面可能没有覆盖提示。首次生成仍以 revision=0 提交，D.edit 在事务内核对实际版本。
    if (payload.get('action') == 'draft_generate' and payload.get('revision') != 0
            and payload.get('confirm_regenerate') is not True):
        raise HTTPException(409, '重新生成会覆盖已有预排，请刷新页面并确认后再操作')
    call(D.edit, db, board_attraction_id(db,user), actor(user), parse_iso_date(day).isoformat(), payload)
    return {'ok': True}


@router.post('/draft')
def draft(payload: dict, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    if payload.get('force') or payload.get('restore_initial'): raise HTTPException(403, '正式轮岗不支持测试重置')
    raise HTTPException(400, '请通过每日班表并携带版本调整预排')


def late_shift_counts(db, aid, day, state):
    if state and state['status'] == 'live':
        return Counter(round(p['start'] * 60) for p in state['persons'].values())
    roster = S.roster_for(db, aid, day)
    return Counter(shift['start'] * 60 for cell in (roster['days'][day].values() if roster else ())
                   if (shift := classify(cell))['kind'] != 'off')


@router.get('/config')
def config(db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    with S.transaction(db):
        aid = board_attraction_id(db, user)
        cfg = S.load_config(db, aid)
        day, _ = S.clock_now(cfg)
        row = S.day_row(db, aid, day)
        counts = late_shift_counts(db, aid, day, S.day_state(row) if row else None)
        settings = S.settings_of(cfg)
        return {'lines':S.lines_of(cfg,day),'settings':settings,'defaults':S.E.DEFAULT_SETTINGS,
                'screenTicker': screen_messages.playback(cfg) if can_broadcast(user) else None,
                'late_shifts': {'date': day, 'options': sorted(counts.items()),
                                'defaults': F.default_late_shifts(counts),
                                'selected': settings.get('lateShiftsByDay', {}).get(day)}}


@router.put('/screen-ticker')
def save_screen_ticker(payload: screen_messages.Playback, db: Session = Depends(formal_db),
                       user: V2User = Depends(manager)):
    if not can_broadcast(user):
        raise HTTPException(403, '仅轮岗主管和经理可设置大屏播放时间')
    with S.transaction(db):
        reserve_writer(db)
        aid = board_attraction_id(db, user)
        cfg = S.load_config(db, aid)
        values = payload.model_dump()
        if screen_messages.playback(cfg) != values:
            saved = json.loads(cfg.settings_json or '{}')
            saved[screen_messages.SETTING] = values
            cfg.settings_json = S._dumps(saved)
            cfg.updated_by_id = user.id
            cfg.updated_at = datetime.now()
            _log_management_action(db, aid, S.clock_now(cfg), user, 'config_save', {'screenTicker': values})
            S.mark_changed(db, affects_drafts=False)
        return values


@router.put('/config')
def save_config(payload: dict, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    try:
        with S.transaction(db):
            aid = board_attraction_id(db, user)
            cfg = S.load_config(db, aid)
            before_settings = S.settings_of(cfg) if payload.get('settings') is not None else {}
            S.update_config(cfg,payload.get('lines'),payload.get('settings'),user.id)
            clock = S.clock_now(cfg)
            detail = {}
            if payload.get('settings') is not None:
                after_settings = S.settings_of(cfg)
                detail['setting_keys'] = sorted(key for key in S.E.DEFAULT_SETTINGS
                                                if before_settings.get(key) != after_settings.get(key))
                if detail['setting_keys']:
                    day, now = clock
                    row = S.day_row(db, aid, day)
                    if row and row.status == 'live':
                        state = S.day_state(row)
                        S.stage_personal_updates(db, row, state, after_settings, now, previous_settings=before_settings)
            if payload.get('lines') is not None:
                lines = S.lines_of(cfg)
                detail.update(line_count=len(lines), post_count=sum(len(line['posts']) for line in lines))
            if 'late_shifts' in payload:
                day, now = clock
                if payload.get('work_date') != day:
                    raise S.ActionError('轮岗工作日已变化，请刷新设置')
                row = S.day_row(db, aid, day)
                state = S.day_state(row) if row else None
                if row and row.status == 'ended':
                    raise S.ActionError('当天轮岗已结束')
                selected = payload['late_shifts']
                counts = late_shift_counts(db, aid, day, state)
                if selected is not None and (
                    not isinstance(selected, list) or not 1 <= len(selected) <= 4
                    or any(type(value) is not int or value not in counts for value in selected)
                    or len(set(selected)) != len(selected)
                ):
                    raise S.ActionError('请选择当天班表中 1 至 4 个不同开班时间')
                if row and row.status == 'live':
                    S.require_current_rules(state)
                    S.advance(db, cfg, row, state, now)
                    if state['status'] != 'live':
                        raise S.ActionError('当天轮岗已结束')
                saved = json.loads(cfg.settings_json or '{}')
                overrides = saved.setdefault('lateShiftsByDay', {})
                if selected is None:
                    overrides.pop(day, None)
                else:
                    overrides[day] = sorted(selected)
                if not overrides:
                    saved.pop('lateShiftsByDay')
                cfg.settings_json = S._dumps(saved)
                detail['late_shifts'] = overrides.get(day)
                if row and row.status == 'live':
                    eng, hooks = S.engine_for(db, cfg, row, state)
                    hooks.now = now
                    F.tick(eng, now)
                    S.sync_notices(db, aid, state, eng, now)
                    S.save_day(db, row, state)
            if detail:
                _log_management_action(db, aid, clock, user, 'config_save', detail)
            S.mark_changed(db)
    except S.ActionError as exc:
        raise HTTPException(409 if isinstance(exc, S.ConfirmationConflict) else 400, str(exc)) from exc
    return {'ok':True}


@router.get('/roster')
def roster(date: str, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    return S.roster_summary(db,board_attraction_id(db,user),parse_iso_date(date).isoformat())


@router.get('/roster/uploads')
def roster_uploads(before_id: int | None = Query(None, gt=0), limit: int = Query(5, ge=1, le=50),
                   db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    return S.roster_upload_history(db, board_attraction_id(db, user), before_id, limit)


@router.post('/roster/upload')
async def upload(file: UploadFile = File(...), scope: str = Form('week'), date: str = Form(''),
                 preview: bool = Form(False), expected_digest: str = Form(''),
                 confirm_exceptions: bool = Form(False), skip_employee_nos: str = Form('[]'),
                 db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    if not (file.filename or '').lower().endswith('.xlsx'): raise HTTPException(400,'请上传xlsx班表')
    content=await file.read(10*1024*1024+1)
    if not content or len(content)>10*1024*1024: raise HTTPException(400,'班表不能为空且不能超过10MB')
    from starlette.concurrency import run_in_threadpool
    try: parsed=await run_in_threadpool(parse_any, BytesIO(content))
    except (ValueError,KeyError,StopIteration,zipfile.BadZipFile) as exc: raise HTTPException(400,'班表无法识别') from exc
    import json
    try:
        skip=json.loads(skip_employee_nos)
        if not isinstance(skip,list) or any(not isinstance(no,str) for no in skip):raise ValueError()
    except (ValueError,TypeError):raise HTTPException(400,'跳过人员列表无效')
    skip=[employee_number(no) for no in skip]
    return await run_in_threadpool(_save_uploaded_roster, parsed, scope, date, preview, expected_digest, file.filename, db, user, confirm_exceptions, skip)


def _save_uploaded_roster(parsed, scope, date, preview, expected_digest, filename, db, user, confirm_exceptions=False, skip=None):
    from app.rotation.temporary import preflight, provision
    from app.rotation.participation import save_metadata
    from app.v2_crypto import hash_password
    aid=board_attraction_id(db,user)
    preliminary=preflight(db,parsed,aid,scope,date or None,skip)
    if preview:
        return {'ok': True, 'preview': True, **{key: value for key, value in preliminary.items() if key != 'name_remarks'}}
    if expected_digest and expected_digest!=preliminary['digest']:
        raise HTTPException(409,'班表或人员身份已变化，请重新预检')
    if preliminary['warnings'] and (not confirm_exceptions or not expected_digest):
        raise HTTPException(409,'含账号异常人员，请先预检并确认加入或跳过')
    if preliminary['new'] and not expected_digest:
        raise HTTPException(409,'含未注册人员，请预检并确认创建轮岗临时账号')
    # Password derivation is intentionally outside the rotation/database write locks.
    db.rollback()
    passwords={p['employee_no']:hash_password(p['employee_no'][-4:]) for p in preliminary['new']}
    with runtime_for(db).lock:
        from sqlalchemy.exc import IntegrityError
        try:
            # A writer reservation serializes roster provisioning against HR registration.
            reserve_writer(db)
            batch=preflight(db,parsed,aid,scope,date or None,skip)
            if preliminary['digest']!=batch['digest']:
                raise HTTPException(409,'班表或人员身份已变化，请重新预检')
            with S.transaction(db):
                from app.rotation.weekly import check_import_lock
                call(check_import_lock,db,aid,batch['dates'])
                provision(db,parsed,aid,batch,passwords)
                from copy import deepcopy
                selected=deepcopy(parsed)
                selected['name_remarks'] = batch['name_remarks']
                for no, identity in batch['identities'].items():
                    selected['people'][no]['name'] = identity['name']
                for day in batch['dates']:
                    selected['days'][day]={no:cell for no,cell in selected['days'][day].items() if no not in batch['skipped']}
                if not any(selected['days'][day] for day in batch['dates']):raise HTTPException(400,'跳过后没有可导入人员')
                row=call(S.save_roster,db,aid,selected,scope=scope,file_name=filename,
                         uploader_id=user.id,uploader_name=user.name,only_date=date or None)
                save_metadata(db,row,batch)
                db.flush()
                clock = S.clock_now(S.load_config(db, aid))
                today, _ = clock
                stale_draft_dates = []
                # Refresh only identity facts for an already-running participant.
                # Imported rosters never silently move posts or restart live shifts.
                for day in batch['dates']:
                    running=S.day_row(db,aid,day)
                    if running and running.status == 'draft' and day >= today:
                        effective = S.roster_upload_for(db, aid, day)
                        if effective and effective.id == row.id:
                            stale_draft_dates.append(day)
                    if running and running.status=='live':
                        state=S.day_state(running)
                        facts={no:metadata for no,metadata in batch['identities'].items()
                               if no in selected['days'][day] and no in state.get('persons',{})}
                        if facts:
                            state.setdefault('rosterIdentities',{}).update(facts)
                            S.save_day(db,running,state)
                _log_management_action(db, aid, clock, user, 'roster_import', {
                    'scope': row.scope, 'start_date': row.start_date, 'end_date': row.end_date,
                    'entry_count': row.entry_count, 'people_count': len(batch['identities']),
                    'skipped_count': len(batch['skipped']), 'temporary_created': len(batch['new']),
                })
            return {'ok':True,'scope':row.scope,'start_date':row.start_date,'end_date':row.end_date,
                    'entry_count':row.entry_count,'temporary_created':len(batch['new']),'skipped':batch['skipped'],
                    'stale_draft_dates':stale_draft_dates}
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(409,'人员身份刚刚变化，请重新预检班表') from exc
        except Exception:
            db.rollback()
            raise


@router.get('/review')
def review(date: str, response: Response, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    from app.rotation.review import payload
    response.headers['Cache-Control'] = 'private, no-store'
    return payload(db, board_attraction_id(db, user), parse_iso_date(date).isoformat())


@router.post('/analytics')
def rotation_analytics(query: AnalysisRequest, response: Response,
                       db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    response.headers['Cache-Control'] = 'private, no-store'
    return call(analyze, db, board_attraction_id(db, user), query)


@router.get('/log')
def log(date: str, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    return {'items':S.day_log(db,board_attraction_id(db,user),parse_iso_date(date).isoformat())}


@router.get('/records/posts')
def post_records(date: str, request: Request, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    from app.rotation.post_reader import read_posts
    day = parse_iso_date(date).isoformat()
    return read_posts(db, board_attraction_id(db, user), day, request)


@router.get('/records/events')
def record_events(date: str = '', scope: Literal['all', 'account'] = 'all', actor_key: str = Query('', max_length=150),
                  employee_no: str = Query('', max_length=50), before_id: int | None = Query(None, gt=0),
                  limit: int = Query(40, ge=1, le=100), db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    day = parse_iso_date(date).isoformat() if date or scope != 'account' else None
    return call(records.event_page, db, board_attraction_id(db, user), day,
                scope, actor_key, employee_number(employee_no), before_id, limit)


@router.get('/records/actors')
def record_actors(date: str = '', q: str = Query('', max_length=100), db: Session = Depends(formal_db),
                  user: V2User = Depends(manager)):
    return {'items': records.actors(db, board_attraction_id(db, user), parse_iso_date(date).isoformat() if date else None, q.strip())}


@router.get('/records/exceptions')
def record_exceptions(date: str, employee_no: str = Query('', max_length=50), group_people: bool = False,
                      status: Literal['', 'pending', 'reported', 'manager_resolved', 'self_resolved', 'unknown'] = '',
                      offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=100),
                      db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    return records.exception_page(db, board_attraction_id(db, user), parse_iso_date(date).isoformat(),
                                  employee_number(employee_no), status, offset, limit, group_people)


@router.get('/person')
def person(employee_no: str,date: str,db: Session = Depends(formal_db),user: V2User = Depends(manager)):
    return S.person_record(db,board_attraction_id(db,user),employee_number(employee_no),parse_iso_date(date).isoformat())


@router.get('/record-people')
def record_people(q: str, start: str, end: str, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    from app.rotation.person_insights import search
    return {'items': call(search, db, board_attraction_id(db, user), q, start, end)}


@router.get('/person-insights')
def person_insights(employee_no: str, start: str, end: str, db: Session = Depends(formal_db), user: V2User = Depends(manager)):
    from app.rotation.person_insights import read_isolated
    return call(read_isolated, db, board_attraction_id(db, user), employee_number(employee_no), start, end)


@router.get('/stream')
async def stream(request: Request, personal: bool = False):
    from starlette.concurrency import run_in_threadpool

    def check_access():
        # Release each short authentication session before yielding a long-lived stream.
        with SessionLocal() as db:
            fresh=current_user(request,db)
            if not can_enter(fresh,db): raise HTTPException(403,'没有轮岗权限')
            return fresh.id, fresh.employee.employee_no if personal else board_attraction_id(db, fresh)

    async def checked_identity(scope=None):
        async with rotation_slot('signal', scope):
            return await run_in_threadpool(check_access)

    identity = await checked_identity(getattr(request, 'scope', None))
    async def events():
        last = None
        loop = asyncio.get_running_loop()
        checked_at = sent_at = loop.time()
        runtime = runtime_for(formal=True)
        person = identity[1] if personal else None

        def current_version():
            return f'{runtime.sync_epoch}:{runtime.personal_versions.get(person, 0)}' if personal else runtime.version

        while not await request.is_disconnected():
            version = current_version()
            now = loop.time()
            if (last is not None and last != version) or now - checked_at >= 10:
                try:
                    if await checked_identity() != identity:
                        break
                except HTTPException:
                    break
                checked_at = now
            if last != version:
                last = version
                sent_at = now
                yield f'data: {version}\n\n'
            elif now - sent_at >= 15:
                sent_at = now
                yield ': ping\n\n'
            await runtime.updates.wait(person, lambda: current_version() != last, 1.0)
    return StreamingResponse(events(),media_type='text/event-stream',headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})
