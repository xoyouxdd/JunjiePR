"""Daily plans and recorded history. Reads never simulate or advance a historical day."""
import base64
from copy import deepcopy
from datetime import date
import hashlib
import json
import zlib
from app.date_utils import month_bounds as calendar_month_bounds
from app.rotation import replay, screen_messages, service as S
from app.rotation.namespace import tables_for
from app.rotation.policies import scheduled_opening
from app.rotation.models import RotationDay, RotationRosterEntry, RotationSnapshot


def capture_snapshot(db,attraction_id,state,settings,minute):
    RotationSnapshot = tables_for(db).RotationSnapshot
    if state.get('status') not in ('live','ended'):return
    clean={k:v for k,v in state.items() if k not in ('initialDraft','initialSettings','confirmations','lastTick','dailyOpening','push7History','weeklyPlanSnapshotId','personNameMarks')}
    encoded=json.dumps({'state':clean,'settings':settings},ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
    digest=hashlib.sha256(encoded).hexdigest()
    db.flush()
    prior=db.query(RotationSnapshot.id,RotationSnapshot.fingerprint).filter_by(attraction_id=attraction_id,work_date=state['date']).order_by(RotationSnapshot.id.desc()).first()
    if prior and prior.fingerprint==digest:return prior
    snapshot=RotationSnapshot(attraction_id=attraction_id,work_date=state['date'],minute=minute,
                              fingerprint=digest,payload=base64.b64encode(zlib.compress(encoded)).decode('ascii'))
    db.add(snapshot)
    return snapshot


def month_bounds(month):
    try:
        first,last=calendar_month_bounds(month)
    except ValueError:raise S.ActionError('月份格式需为 YYYY-MM')
    return first.isoformat(),last.isoformat()


def read_config(db, attraction_id):
    model = tables_for(db).RotationConfig
    return db.query(model).filter_by(attraction_id=attraction_id).first() or model(attraction_id=attraction_id)


@S.transactional
def month_payload(db,attraction_id,month):
    RotationDay = tables_for(db).RotationDay
    RotationRosterEntry = tables_for(db).RotationRosterEntry
    first,last=month_bounds(month)
    cfg=read_config(db,attraction_id);today,_=S.clock_now(cfg)
    roster={r[0] for r in db.query(RotationRosterEntry.work_date).filter(RotationRosterEntry.attraction_id==attraction_id,RotationRosterEntry.work_date>=first,RotationRosterEntry.work_date<=last).distinct()}
    rows={r.work_date:r for r in db.query(RotationDay).filter(RotationDay.attraction_id==attraction_id,RotationDay.work_date>=first,RotationDay.work_date<=last)}
    return {'month':month,'today':today,'days':[{'date':f'{month}-{n:02d}','has_roster':f'{month}-{n:02d}' in roster,
        'status':S.display_day_status(rows[f'{month}-{n:02d}'],today) if f'{month}-{n:02d}' in rows else None} for n in range(1,int(last[-2:])+1)]}


def present(db, attraction_id, state, minute, *, opening=False):
    if opening:
        state = deepcopy(state)
        S.E.trim_unused_spares(state)
    result = replay.board_view(state, minute, S.off_people_view(db, attraction_id, state))
    S.add_excluded_roster_remarks(db, state, result['persons'])
    return result


def first_start(state):
    return min((p['start'] for p in state.get('persons', {}).values()), default=1440)


def showing_opening_plan(state, now):
    return state.get('status') == 'live' and not state.get('dailyOpening') and now < first_start(state)


def prestart(state, now):
    return showing_opening_plan(state, now) and all(
        p['state'] in ('notyet', 'excluded') for p in state['persons'].values())


def plan_revision(state):
    # Prestart edits can tolerate live ticks, but not a new run with identical assignments.
    content = {'confirmationEpoch': state.get('confirmationEpoch'),
               'openingCleared':state.get('openingCleared', []), 'lines': state['lines'], 'plan': state['plan'], 'openingOp': state.get('openingOp', {}), 'closeAt': state.get('closeAt'),
               'persons': {pid: {k: p.get(k) for k in (
                   'role', 'start', 'end', 'state', 'plannedOther', 'initialPool', 'initialPoolRemaining', 'initialAway', 'manualPaused')}
                   for pid, p in state['persons'].items()}}
    for field in ('weeklyVacancies', 'manualRoles'):
        if state.get(field):
            content[field] = state[field]
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def planned_view(db, attraction_id, state):
    return present(db, attraction_id, replay.planned_state(state), min(S.PREARRANGE_MINUTE, first_start(state) - 1))


@S.transactional
def day_payload(db,attraction_id,work_date,at=None):
    RotationSnapshot = tables_for(db).RotationSnapshot
    try:date.fromisoformat(work_date)
    except ValueError:raise S.ActionError('日期格式需为 YYYY-MM-DD')
    cfg=read_config(db,attraction_id);today,now=S.clock_now(cfg)
    minute=S.action_time(at) if at is not None else None
    row=S.day_row(db,attraction_id,work_date)
    state=S.day_state(row) if row else None
    if row and at is None and work_date >= today:
        S.upgrade_initial_posts(db, cfg, row, state)
    bound_roster=state.get('rosterUploadId') if row and (row.status!='draft' or work_date<today) else None
    roster=S.roster_summary(db,attraction_id,work_date,upload_id=bound_roster)
    current_rules = bool(state and state.get('ruleVersion') == 2)
    retired = bool(row and row.status == 'draft' and not current_rules)
    if current_rules and at is None and work_date==today and row.status=='live' and not db.info.get('rotation_formal'):
        S.advance(db,cfg,row,state,now)
    query=db.query(RotationSnapshot).filter_by(attraction_id=attraction_id,work_date=work_date)
    snapshots=query.with_entities(RotationSnapshot.id,RotationSnapshot.minute).order_by(RotationSnapshot.minute,RotationSnapshot.id).all()
    latest=(query.filter(RotationSnapshot.minute<=minute) if minute is not None else query).order_by(RotationSnapshot.minute.desc(),RotationSnapshot.id.desc()).first()
    runtime = S.runtime_for(db)
    result={'date':work_date,'today':today,'clock':S.clock_payload(cfg),'roster':roster,'revision':row.version if row else 0,
            'version':runtime.version,'syncEpoch':runtime.sync_epoch,
            'can_edit':bool(at is None and current_rules and row.status=='draft' and work_date>=today),
            'can_generate':bool(at is None and roster['available'] and work_date>=today and (not row or row.status=='draft')),
            'draft':state if at is None and row and row.status=='draft' else None,'day':None,
            'times':[{'id':s.id,'minute':s.minute} for s in snapshots], 'as_of':latest.minute if latest else None,'requested_time':at,
            'legacy_history':bool(row and row.status!='draft' and not snapshots),'roster_changed':False,
            'requires_current_rules':retired}
    if row and row.status=='draft':
        result['roster_changed'] = S.draft_roster_changed(db, attraction_id, work_date, state)
    if latest and (at is not None or state is None):
        saved=json.loads(zlib.decompress(base64.b64decode(latest.payload)))
        result['day']=present(db,attraction_id,saved['state'],minute if minute is not None else latest.minute,
                              opening=minute is None)
    elif state and row.status!='draft' and minute is None and not state.get('dailyOpening') and not state.get('initialDraft'):
        result['day']=present(db,attraction_id,state,float(state.get('lastTick',now)),opening=True)
    result['first_start'] = first_start(state) if state else None
    result['plan_revision'] = plan_revision(state) if state else None
    result['frozen'] = False
    result['opening_source'] = None
    if at is None and current_rules and work_date >= today and row.status in ('draft', 'live'):
        from app.rotation.opening_op import candidates, editable, revision as opening_revision
        result['opening_revision'] = opening_revision(state)
        result['opening_duties'] = [
            {'pid': pid, 'name': state['persons'][pid]['name'], 'duty': duty,
             'editable': bool(editable(state['persons'][pid]) and not result['roster_changed'])}
            for pid, duty in state.get('openingOp', {}).items()]
        result['op_tr_candidates'] = [{'pid': pid, 'name': state['persons'][pid]['name']}
                                      for pid in candidates(state, db=db)]
        duties = state.get('openingOp', {})
        if len(duties) == 8 and 'TR' not in duties.values() and not result['op_tr_candidates']:
            result['op_tr_warning'] = '早班尚未安排 TR，当前没有符合条件的可选人员，请主管核对。'
    if at is None and state:
        opening_live = current_rules and work_date == today and showing_opening_plan(state, now)
        editable_live = opening_live and prestart(state, now)
        result['can_edit'] = result['can_edit'] or editable_live
        result['can_generate'] = result['can_generate'] and (result['can_edit'] or retired)
        result['can_publish'] = row.status == 'draft' and work_date == today and not (retired or result['roster_changed'])
        if result['can_publish']:
            result['can_publish'] = now >= S.prearrange_minute(db, cfg, attraction_id, work_date, automatic=False)
        if opening_live:
            result['day'] = S.live_view(db, cfg, row, now, committed_only=True)
            result['prestart_live'] = True
        if result['can_edit']:
            result['draft'] = deepcopy(state)
            if not opening_live:
                result['day'] = planned_view(db, attraction_id, state)
            if state.get('ruleVersion') == 2:
                from app.rotation.forecast import opening_push7_candidates
                eng = S.E.Engine(deepcopy(state), S.settings_of(cfg), S.DbHooks(db, attraction_id, work_date))
                candidates = opening_push7_candidates(eng, planned=True)
                by_target = {target: relay for relay, target in candidates.items()}
                result['push7_recommendations'] = [
                    {'target': pid, 'candidate': by_target.get(pid)} for pid in push7_target_slots(state).values()
                ]
        elif not opening_live:
            result['frozen'] = True
            opening = state.get('dailyOpening')
            if opening:
                result['day'] = present(db, attraction_id, opening['state'], opening['minute'], opening=True)
                result['as_of'] = opening.get('captured_at', opening['minute']) if opening.get('late_publish') else opening['minute']
                result['opening_source'] = 'late_publish' if opening.get('late_publish') else 'opening'
                if state.get('weeklyPlanSnapshotId'):
                    effective=query.filter_by(id=state['weeklyPlanSnapshotId']).one_or_none()
                    if effective:
                        saved=json.loads(zlib.decompress(base64.b64decode(effective.payload)))
                        result['opening_day']=result['day']
                        result['day']=present(db,attraction_id,saved['state'],effective.minute)
                        result.update(as_of=effective.minute,opening_source='weekly_sync')
            elif row.status=='draft':
                result['day'] = planned_view(db,attraction_id,state)
                result['opening_source'] = 'unstarted_draft'
            elif state.get('initialDraft'):
                result['day'] = planned_view(db, attraction_id, state['initialDraft'])
                result['as_of'] = None
                result['opening_source'] = 'initial_draft'
            else:
                earliest = query.order_by(RotationSnapshot.minute, RotationSnapshot.id).first()
                if earliest:
                    saved = json.loads(zlib.decompress(base64.b64decode(earliest.payload)))
                    result['day'] = present(db, attraction_id, saved['state'], earliest.minute, opening=True)
                    result['as_of'] = earliest.minute
                    result['opening_source'] = 'earliest_record'
                else:
                    result['opening_source'] = 'legacy_last'
    return result


def slot(state,key, *, allow_standby=False):
    try:
        lid,num=key.split('#');i=int(num)
        line=next(l for l in state['lines'] if l['id']==lid)
        if i<0 or i>=len(line['posts']) or (line.get('standby') and not allow_standby):raise ValueError()
    except (ValueError,TypeError,AttributeError,StopIteration):raise S.ActionError('岗位不存在或不可安排')
    kind='seven' if line['posts'][i].get('seven') or key in state['plan']['seven'] else 'crew'
    return line,i,kind


def seven_relief_slots(state):
    plan=state['plan']
    if 'push7Targets' in plan:
        positions={pid:key for key,pid in push7_target_slots(state).items()}
        return {positions[target]:pid for pid,target in plan['push7Targets'].items() if target in positions and pid in plan['push7']}
    order=seven_slot_order(state)
    return dict(zip(order,plan['push7']))


def seven_slot_order(state):
    def priority(key):
        # A live line can retain its template standby flag after being enabled.
        line, index, _ = slot(state, key, allow_standby=True)
        return line['posts'][index].get('seven') or 9

    return sorted(state['plan']['seven'], key=priority)


def push7_target_slots(state):
    """Keep configured slots first, then other posts with a planned 07:00 worker."""
    plan = state['plan']
    targets = {key: plan['seven'][key] for key in seven_slot_order(state)}
    if state.get('ruleVersion') == 2:
        for line in state['lines']:
            for i, _ in enumerate(line['posts']):
                key = f"{line['id']}#{i}"
                pid = plan['crew'].get(key)
                p = state['persons'].get(pid)
                if p and p['start'] == 420 and p['role'] == 'rotation' and not p.get('initialPool'):
                    targets[key] = pid
    return targets


def normalize_seven_assignments(state, previous_slots=None):
    """The slot retains its early-post marker; a later worker remains regular crew."""
    plan=state['plan']
    removed=[key for key,pid in plan['seven'].items() if state['persons'].get(pid,{}).get('start')!=420]
    lost_slot = previous_slots is not None and any(key not in plan['seven'] for key in previous_slots)
    if not removed and not lost_slot and 'push7Targets' not in plan:return False
    before=deepcopy(plan)
    previous_slots=seven_relief_slots(state) if previous_slots is None else previous_slots
    for key in removed:plan['crew'][key]=plan['seven'].pop(key)
    # Bind remaining duties to their own early posts instead of shifting the
    # remaining list onto a different target when an intermediate post changes.
    assigned=set(plan['seven'].values())|set(plan['crew'].values())
    targets={previous_slots[key]:target for key,target in plan['seven'].items() if key in previous_slots}
    ordinary_targets = {pid for key, pid in push7_target_slots(state).items() if key in plan['crew']}
    targets.update({relay: target for relay, target in plan.get('push7Targets', {}).items() if target in ordinary_targets})
    plan['push7']=[pid for pid in plan['push7'] if pid not in assigned and pid in targets]
    plan['push7Targets']={pid:targets[pid] for pid in plan['push7']}
    return plan!=before


def fill_new_seven_slots(state, previous_slots, settings, read_history=None):
    if state.get('ruleVersion') != 2:
        return
    early_slots = S.E.open_seven_slots(state['lines'])
    plan = state['plan']
    assigned = set(plan['crew'].values()) | set(plan['seven'].values())
    early = [p for p in state['persons'].values() if S.E.seven_crew_candidate(p)]
    S.E.refresh_seven_configuration_alert(state.setdefault('draftAlerts', []), early_slots, len(early),
                                         S.E.seven_post_priorities(state['lines']))
    available = sorted((p for p in early if p['pid'] not in assigned),
                       key=lambda p: (-(p['end'] - p['start']), p['name'], p['pid']))
    free = [(rank, lid, i) for rank, lid, i in early_slots if (rank, lid, i) not in previous_slots
            and f'{lid}#{i}' not in plan['crew'] and f'{lid}#{i}' not in plan['seven']]
    if not available or not free:
        return
    prior_relief = seven_relief_slots(state)
    added = []
    for (rank, lid, i), p in zip(free, available):
        line = next(line for line in state['lines'] if line['id'] == lid)
        line['posts'][i]['seven'] = rank
        pid = p['pid']
        plan['seven'][f'{lid}#{i}'] = pid
        added.append(pid)
    assigned.update(added)
    history = read_history() if read_history else {}
    candidates = sorted((p for p in state['persons'].values() if p['role'] == 'rotation'
                         and p['start'] == S.E._m(settings['lineOpenAt']) and not p.get('absences')
                         and not p.get('initialPool') and p['pid'] not in assigned and p['pid'] not in plan['push7']),
                        key=lambda p: (S.E.push7_rank(history, p['pid']), p['name'], p['pid']))
    target_slots = push7_target_slots(state)
    bindings = {pid: target_slots[key] for key, pid in prior_relief.items()}
    for target, p in zip(added, candidates):
        plan['push7'].append(p['pid'])
        bindings[p['pid']] = target
    plan['push7Targets'] = bindings


def update_1126_opening_plan(state, settings, read_history):
    """Add the missing fourth early slot in a saved plan before it opens."""
    priorities = S.E.seven_post_priorities(state['lines'])
    if priorities is not S.E.SEVEN_1126_PRIORITY:
        return False
    slots = S.E.open_seven_slots(state['lines'])
    rank = priorities['铁马出口']
    exit_slot = next((slot for slot in slots if slot[0] == rank), None)
    if not exit_slot:
        return False
    _, lid, index = exit_slot
    line = next(line for line in state['lines'] if line['id'] == lid)
    post = line['posts'][index]
    if post.get('seven') == rank:
        return False
    if post.get('occ') and state['persons'][post['occ']]['state'] != 'notyet':
        return False
    key = f'{lid}#{index}'
    plan = state['plan']
    assigned = set(plan['crew'].values()) | set(plan['seven'].values())
    has_waiting_early = any(p['pid'] not in assigned and S.E.seven_crew_candidate(p) for p in state['persons'].values())
    displaced = plan['crew'].pop(key, None) if has_waiting_early and not post.get('draftHold') else None
    post['seven'] = rank
    fill_new_seven_slots(state, [slot for slot in slots if slot != exit_slot], settings, read_history)
    if key in plan['seven'] and state['status'] == 'live':
        post['occ'] = plan['seven'][key] if line.get('active') and post.get('open') else None
    elif displaced is not None and key not in plan['seven']:
        plan['crew'][key] = displaced
    return True


def set_prestart_line(state,lid,active, *, settings=None, read_history=None, now=None):
    if not isinstance(lid,str) or type(active) is not bool:raise S.ActionError('线路或启用状态无效')
    line=next((line for line in state['lines'] if line['id']==lid),None)
    if line is None:raise S.ActionError('线路不存在')
    if not active and any(post.get('hold') or post.get('draftHold') for post in line['posts']):
        raise S.ActionError('本线还有定岗人员，请先取消定岗再停用')
    if (not line.get('standby',False))==active and line.get('active',active)==active:return False
    previous=seven_relief_slots(state)
    previous_open=S.E.open_seven_slots(state['lines']) if state.get('ruleVersion') == 2 else ()
    enabling_forecast = active and state.get('ruleVersion') == 2
    if enabling_forecast:
        from app.rotation.forecast import expire_closed_line_opening, resume_line_post
        if now is not None:
            for post in line['posts']:
                expire_closed_line_opening(line, post, now)
    line.update(standby=not active,active=active)
    if not active:
        had_seven=any(key.startswith(lid+'#') for key in state['plan']['seven'])
        for kind in ('crew','seven'):
            for key in list(state['plan'][kind]):
                if key.startswith(lid+'#'):state['plan'][kind].pop(key)
        if had_seven:state['plan'].setdefault('push7Targets',{})
        normalize_seven_assignments(state,previous)
    for post in line['posts']:
        post.update(open=active and not post.get('openAt') and not post.get('draftClosed'),
                    opened=bool(post.get('openExpired') or not post.get('openAt')),
                    occ=None,since=None,manual=bool(post.get('draftClosed')))
        if enabling_forecast and state['status'] == 'live':
            resume_line_post(post, now)
            if post['open']:
                post['opened'] = True
    fill_new_seven_slots(state, previous_open, settings or S.E.DEFAULT_SETTINGS, read_history)
    sync_prestart(state);validate_plan(state)
    return True


def restore_planned_person(state, pid):
    """An explicit placement replaces the person's deferred starting pool."""
    person = state['persons'].get(pid)
    if not person or person['role'] != 'rotation':
        raise S.ActionError('只能安排本日轮岗人员')
    person.pop('plannedOther', None)
    person.pop('initialPool', None)
    person.pop('initialAway', None)
    person.pop('initialPoolRemaining', None)
    if person.get('manualPaused'):
        person['manualPaused'] = False


def unassign_person(state, pid):
    plan = state['plan']
    for kind in ('crew', 'seven'):
        plan[kind] = {key: value for key, value in plan[kind].items() if value != pid}
    plan['push7'] = [value for value in plan['push7'] if value != pid]
    plan.get('push7Targets', {}).pop(pid, None)


def check_planned_meal(eng, person):
    if person.get('initialPool') == 'meal' and not eng.meal_eligible(person):
        raise S.ActionError('新班次未达到用餐工时要求，请先调整人员池')


def plan_pool(eng, pid, operation, body, actor):
    from app.rotation.forecast_service import manual_away
    from app.rotation.policies import POOLS
    p = eng.person(pid)
    if p['role'] == 'excluded':
        raise S.ActionError('不轮岗人员请先修改当日角色')
    current = p.get('initialPool')
    destination = body.get('pool') if operation == 'pool' else operation
    if operation == 'pool' and p['role'] != 'rotation':
        raise S.ActionError('预排期间只能移动轮岗人员，请先核对当日角色')
    if operation == 'pool' and (not isinstance(destination, str) or destination not in POOLS):
        raise S.ActionError('人员池不正确')
    if operation == 'back' and current not in ('away', 'sick'):
        raise S.ActionError('只有出圈或病假人员可回圈')
    if destination in ('sick', 'away') and (current == destination or current == 'sick'):
        raise S.ActionError('该人员已出圈或病假，请先回圈')
    if destination == 'meal' and not eng.meal_eligible(p):
        raise S.ActionError('此人班次未达到用餐工时要求')
    reason = manual_away(body, actor) if destination == 'away' else None
    unassign_person(eng.d, pid)
    for key in ('plannedOther', 'initialPool', 'initialPoolRemaining', 'initialAway'):
        p.pop(key, None)
    if p.get('manualPaused'):
        p['manualPaused'] = False
    if destination == 'other':
        p['plannedOther'] = True
    else:
        p['initialPool'] = 'rest' if operation == 'back' else destination
    if reason:
        p['initialAway'] = reason
    if destination in ('rest', 'meal'):
        from app.rotation import forecast as F
        duration = eng.S['mealMin' if destination == 'meal' else 'breakMin']
        if destination == 'rest' and p['start'] == F.RELIEF_SHIFT:
            duration = F.MORNING_REST_END - F.RELIEF_SHIFT
        p['initialPoolRemaining'] = duration


def opens_by_shift(at, person):
    return at <= person['start']


def opening_conflicts(state):
    """按岗位身份对比，允许旧版班表逐项修正，插岗导致序号变化不算新冲突。"""
    result = set()
    for line in state['lines']:
        for i, post in enumerate(line['posts']):
            if not (post.get('openAt') or post.get('closeAt')):
                continue
            pid = S.E.reserved_post_pid(state, line['id'], i)
            person = state['persons'].get(pid)
            if not person:
                continue
            key = post.get('key') or f"{line['id']}#{i}"
            if scheduled_opening(post) and not opens_by_shift(S.E._m(post['openAt']), person):
                result.add(('open', key, pid, post['openAt'], person['start']))
            if not post.get('closedAuto') and S.E.closes_by_start(post, person['start']):
                result.add(('close', key, pid, post['closeAt'], person['start']))
    return result


def check_openings(state, previous):
    added = opening_conflicts(state) - previous
    if any(item[0] == 'close' for item in added):
        raise S.ActionError('撤岗时间须晚于预排人员的班次开始时间，请调整时间或先移回待安排区')
    if added:
        raise S.ActionError('加岗时间不能晚于预排人员的班次开始时间')


def update_shift_confirmation(p, old_start):
    # Check-in belongs to the start batch, independently of the shift end.
    if p['start'] != old_start:
        p.pop('batchCheckedInFor', None)
        p.pop('batchCheckInCorrectionFor', None)
    p['confirmationSequence'] = p.get('confirmationSequence', 0) + 1


def change_planned_shift(eng, p, start, end):
    from app.rotation.opening_op import change_shift
    previous = seven_relief_slots(eng.d)
    old_start = p['start']
    change_shift(p, start, end)
    update_shift_confirmation(p, old_start)
    check_planned_meal(eng, p)
    if p['role'] == 'op':
        unassign_person(eng.d, p['pid'])
    elif start == 420:
        plan = eng.d['plan']
        key = next((k for k, pid in plan['crew'].items() if pid == p['pid']), None)
        if key and slot(eng.d, key)[2] == 'seven':
            plan['seven'][key] = plan['crew'].pop(key)
    normalize_seven_assignments(eng.d, previous)


def validate_plan(state, previous_conflicts=None):
    used=[];posts=[]
    for kind in ('seven','crew'):
        for key,pid in state['plan'][kind].items():
            line,index,actual=slot(state,key)
            if line['posts'][index].get('draftClosed'):
                raise S.ActionError('该岗位已在预排中撤岗，请先加岗')
            p=state['persons'].get(pid)
            if not p or p['role']!='rotation':raise S.ActionError('只能安排本日轮岗人员')
            if p.get('initialPool') or p.get('manualPaused'):raise S.ActionError('人员仍有起始区域安排，请重新安排人员到岗')
            if kind=='seven' and p['start']!=420:raise S.ActionError('7点岗位只能安排07:00班次人员')
            if actual!=kind and not(kind=='crew' and actual=='seven' and p['start']!=420):raise S.ActionError('岗位类型与安排不一致')
            used.append(pid)
            posts.append(key)
    if previous_conflicts is not None:
        check_openings(state, previous_conflicts)
    if len(used)!=len(set(used)):raise S.ActionError('同一人员不能安排两个岗位')
    if len(posts)!=len(set(posts)):raise S.ActionError('同一岗位不能安排两个人员')
    for line in state['lines']:
        for index, post in enumerate(line['posts']):
            hold = post.get('draftHold')
            if hold:
                key = f"{line['id']}#{index}"
                pid = state['plan']['seven'].get(key) or state['plan']['crew'].get(key)
                if pid != hold['pid']:
                    raise S.ActionError('该岗位已有预予定岗，请先取消后再调整人员')


def set_planned_opening(post, line, text):
    immediate = text is None
    post.update(open=immediate and not line.get('standby'), opened=immediate, openAt=text,
                openRequest=not immediate, manual=False, draftClosed=False)
    for key in ('openExpired', 'resumeOpen', 'resumeScheduled', 'closeAfterRelief'):
        post.pop(key, None)


def configure_post(state, body, now, actor):
    key = body.get('post')
    line, index, _ = slot(state, key, allow_standby=True)
    if key != f"{line['id']}#{index}":
        raise S.ActionError('岗位标识格式不正确')
    post = line['posts'][index]
    change = body.get('change')
    pid = state['plan']['seven'].get(key) or state['plan']['crew'].get(key)
    # A standby seat without an opening time will open when its line is enabled.
    is_open = not post.get('draftClosed') and (
        post.get('open') if state['status'] == 'live' and not line.get('standby') else not post.get('openAt'))
    if change in ('hold', 'resume'):
        if change == 'resume':
            post.pop('draftHold', None)
        else:
            reason = body.get('reason', '')
            if not isinstance(reason, str) or len(reason.strip()) > 100:
                raise S.ActionError('定岗说明须在100字以内')
            if not pid or not is_open or post.get('closeAt'):
                raise S.ActionError('请在已有预排人员且无撤岗计划的开放岗位设置定岗')
            post['draftHold'] = {'pid': pid, 'reason': reason.strip() or '现场任务',
                                 'by': getattr(actor, 'name', str(actor))}
            if reason.strip():
                screen_messages.stamp(post['draftHold'], actor)
    elif change in ('open', 'close', 'cancel_close'):
        if post.get('draftHold') or post.get('hold'):
            raise S.ActionError('请先取消定岗再调整开撤岗')
        if change == 'cancel_close':
            if not post.get('closeAt') or post.get('closedAuto') or post.get('closeAfterRelief'):
                raise S.ConfirmationConflict('待撤岗安排已变化，请刷新班表')
            post.update(closeAt=None, closeMode='direct', closedAuto=False)
            return line, post
        from app.rotation.forecast_service import scheduled_value
        at, text = scheduled_value(body, 'time') if body.get('time') else (None, None)
        if body.get('cancel_opening') is True and (change != 'close' or at is not None or is_open or not post.get('openAt')):
            raise S.ConfirmationConflict('待加岗安排已变化，请刷新班表')
        if at is not None and (at < now or (change == 'close' and at == now) or at >= S.E.rotation_end(state)):
            raise S.ActionError('计划时间须在当前时间之后、轮岗结束之前')
        if change == 'open':
            if post.get('closedAuto'):
                post.update(closeAt=None, closedAuto=False)
                post.pop('closeMode', None)
            if at is not None:
                if pid and not opens_by_shift(at, state['persons'][pid]):
                    raise S.ActionError('加岗时间不能晚于预排人员的班次开始时间')
                if post.get('closeAt') and at >= S.E._m(post['closeAt']):
                    raise S.ActionError('加岗时间须早于撤岗时间')
            set_planned_opening(post, line, text)
        else:
            if at is not None:
                if not is_open and (not post.get('openAt') or at <= S.E._m(post['openAt'])):
                    raise S.ActionError('撤岗时间须晚于加岗时间')
                post.update(closeAt=text, closeMode='direct', closedAuto=False)
            else:
                if not is_open and post.get('openAt') and body.get('cancel_opening') is not True:
                    raise S.ActionError('请选择撤岗时间，或单独取消待加岗')
                if key in state['plan']['seven']:
                    state['plan'].setdefault('push7Targets', {})
                for kind in ('crew', 'seven'):
                    state['plan'][kind].pop(key, None)
                post.update(open=False, opened=True, openAt=None, closeAt=None, closeMode='direct',
                            closedAuto=False, openRequest=False, manual=True, draftClosed=True)
                for flag in ('openExpired', 'resumeOpen', 'resumeScheduled', 'closeAfterRelief'):
                    post.pop(flag, None)
    else:
        raise S.ActionError('不支持的预排岗位操作')
    return line, post


def apply_draft_transfer(state, settings, body, previous_conflicts):
    from app.rotation.post_transfer import transfer_destination, move_planned_post, release_reservation
    engine = S.E.Engine(state, settings, None)
    source, target, post, index = transfer_destination(engine, body)
    original = source['posts'].index(post)
    assignments = S.E.post_plan_by_key(state)
    pid = S.E.reserved_post_pid(state, source['id'], original)
    if target.get('standby'):
        release_reservation(state, assignments, post['key'])
        post.update(occ=None, since=None, open=False)
    move_planned_post(state, source, original, target, index, assignments)
    validate_plan(state, previous_conflicts)
    return source, target, post, index, original, pid


@S.transactional
def draft_transfer_preview(db, attraction_id, work_date, body):
    cfg = read_config(db, attraction_id)
    today, _ = S.clock_now(cfg)
    row = S.day_row(db, attraction_id, work_date)
    if work_date < today or not row or row.status != 'draft' or type(body.get('revision')) is not int or body['revision'] != row.version:
        raise S.ConfirmationConflict('班表已变化，请重新选择移岗位置')
    state = deepcopy(S.day_state(row))
    S.require_current_rules(state)
    _, target, post, index, _, pid = apply_draft_transfer(
        state, S.settings_of(cfg), body, opening_conflicts(state))
    active = not target.get('standby')
    status = ('scheduled' if scheduled_opening(post) else 'closed' if post.get('draftClosed')
              else 'open' if active else 'wait_line')
    return {'selectedIndex': index, 'effect': {
        'targetActive': active, 'postStatus': status, 'openAt': post.get('openAt'),
        'workerOutcome': ('reserved' if active else 'unassigned') if pid else None,
        'workerName': state['persons'][pid]['name'] if pid else None}}


@S.transactional
def edit(db,attraction_id,actor,work_date,body):
    cfg=S.load_config(db,attraction_id);today,now=S.clock_now(cfg)
    if work_date<today:raise S.ActionError('往日班表只读，不能修改')
    row=S.day_row(db,attraction_id,work_date)
    state=S.day_state(row) if row else None
    live_edit=bool(state and state.get('ruleVersion') == 2 and work_date==today and prestart(state,now))
    revision=body.get('revision')
    matches_row = type(revision) is int and revision == (row.version if row else 0)
    if state and 'plan_revision' in body and body['plan_revision'] != plan_revision(state):
        raise S.ConfirmationConflict('班表已更新，请刷新后重新调整')
    if not matches_row and not (live_edit and 'plan_revision' in body):
        raise S.ConfirmationConflict('班表已更新，请刷新后重新调整')
    action=body.get('action')
    if not isinstance(action,str):raise S.ActionError('操作必须是字符串')
    if (row and action not in ('draft_generate', 'draft_discard')
            and S.pending_initial_template(db, row, state) is not None):
        raise S.ConfirmationConflict('初始岗位已更新，请刷新每日班表并核对后调整')
    if action in ('opening_tr', 'opening_op'):
        from app.rotation import forecast
        from app.rotation.opening_op import adjust, prepare
        if not state or state.get('ruleVersion') != 2 or row.status not in ('draft', 'live'):
            raise S.ActionError('请先生成当天预排')
        if row.status == 'draft' and S.draft_roster_changed(db,attraction_id,work_date,state):
            raise S.ConfirmationConflict('班表已更新，请先重新生成预排')
        pid = body.get('pid')
        if not isinstance(pid, str) or not pid:
            raise S.ActionError('请选择一名早班人员')
        if row.status == 'live':
            S.advance(db,cfg,row,state,now)
        before = dict(state.get('openingOp', {}))
        if action == 'opening_tr':
            prepare(db,state,designated=pid)
        else:
            adjust(db,state,pid,body.get('duty'))
        hooks=S.DbHooks(db,attraction_id,work_date,identity_state=state)
        hooks.now=now if work_date==today else 0
        for member, duty in state['openingOp'].items():
            if before.get(member) != duty or member == pid:
                hooks.log(action,actor,member,None,None,{'before':before.get(member), 'duty':duty})
        if row.status == 'live':
            eng=S.E.Engine(state,S.settings_of(cfg),hooks)
            forecast.tick(eng,now)
            S.sync_notices(db,attraction_id,state,eng,now)
        S.save_day(db,row,state)
        return
    if action=='draft_batch':
        if not row or row.status!='draft' or work_date<=today or S.draft_roster_changed(db,attraction_id,work_date,state):
            raise S.ConfirmationConflict('此预排已变化，请重新打开')
        changes=body.get('changes')
        supported={'place','append','draft_swap_posts','draft_swap_people','draft_rename_post','draft_post','draft_post_create'}
        if not isinstance(changes,list) or not 1<=len(changes)<=60:
            raise S.ActionError('一次可保存 1 至 60 项岗位调整')
        for change in changes:
            if not isinstance(change,dict) or not isinstance(change.get('action'),str) or change['action'] not in supported:
                raise S.ActionError('不支持的批量岗位调整')
            if change['action'] in ('place','append'):
                latest=S.day_state(row)
                if change['action']=='place':
                    pid=change.get('pid')
                    if not isinstance(pid,str) or pid not in latest['persons']:
                        raise S.ActionError('人员不在当日班表')
                    plan=latest['plan']
                    source=next((k for kind in ('seven','crew') for k,v in plan[kind].items() if v==pid),'person:'+pid)
                    if source==change.get('post'):
                        continue
                    change={'action':'draft_swap_people','source':source,'target':change.get('post')}
                else:
                    line=next((l for l in latest['lines'] if l['id']==change.get('line')),None)
                    if not line:
                        raise S.ActionError('线路不存在')
                    change={'action':'draft_post_create','line':line['id'],'i':len(line['posts']),'name':change.get('name')}
            edit(db,attraction_id,actor,work_date,{**change,'revision':row.version})
        return
    if action=='draft_generate':
        if body.get('force'):raise S.ActionError('每日班表不支持清空运行记录')
        generate = {'action': action, 'date': work_date}
        if row and (body.get('confirm_regenerate') is True or 'roster_revision' in body):
            generate['roster_revision'] = body.get('roster_revision')
        S.do_draft_action(db,attraction_id,actor,generate)
        planned=S.day_row(db,attraction_id,work_date)
        state=S.day_state(planned)
        state['dailyAutoStart']=work_date>today
        S.save_generated_draft(db,planned,state)
        return
    if state and row.status != 'draft':
        S.require_current_rules(state)
    if not row or (row.status!='draft' and not live_edit):raise S.ActionError('首个班次已开始，每日班表已固定，请到看板处理现场调整')
    state=S.day_state(row)
    if action != 'draft_discard' and S.retired_draft(state):
        raise S.ConfirmationConflict('旧版未启用预排仅供查看。请重新生成并核对后启用')
    previous_slots=seven_relief_slots(state)
    previous_conflicts = opening_conflicts(state)
    hooks = S.DbHooks(db, attraction_id, work_date, identity_state=state)
    hooks.now = now if work_date == today else 0
    previous_open=S.E.open_seven_slots(state['lines']) if state.get('ruleVersion') == 2 and action in (
        'draft_rename_post', 'draft_post', 'draft_post_create', 'draft_post_delete') else ()
    def read_push7_history():
        return S.completed_push7(db, attraction_id, work_date)
    if action == 'draft_person':
        from app.rotation.forecast_service import shift_values
        pid = body.get('pid')
        if pid not in state['persons']:
            raise S.ActionError('班表中没有此人')
        p = state['persons'][pid]
        operation = body.get('operation')
        if any((post.get('draftHold') or {}).get('pid') == pid for line in state['lines'] for post in line['posts']):
            raise S.ActionError('请先取消预予定岗')
        if operation == 'shift':
            previous_shift = [p['start'], p['end']]
            start, end = shift_values(body)
            change_planned_shift(S.E.Engine(state, S.settings_of(cfg), None), p, start, end)
        elif operation in ('sick', 'away', 'back', 'pool'):
            plan_pool(S.E.Engine(state, S.settings_of(cfg), None), pid, operation, body, actor)
            normalize_seven_assignments(state, previous_slots)
        else:
            raise S.ActionError('不支持的人员调整')
        validate_plan(state, previous_conflicts)
        if live_edit:
            sync_prestart(state)
            if operation == 'shift' and not prestart(state, now):
                # Materialize the same opening snapshot and assignments as a board edit.
                S.E.Engine(state, S.settings_of(cfg), hooks).tick(now)
        S.save_day(db, row, state)
        detail = {'operation': operation, 'start': p['start'], 'end': p['end']}
        if operation == 'shift':
            detail['before'] = previous_shift
        if operation == 'pool':
            detail['pool'] = body['pool']
        if operation == 'away' or operation == 'pool' and body.get('pool') == 'away':
            detail['reason'] = p['initialAway']['manual']['reason']
        hooks.log('draft_person', actor, pid, None, None, detail)
        return
    if action=='draft_rename_post':
        engine=S.E.Engine(state,S.settings_of(cfg),None)
        line,index,post=engine.plan_post(body.get('post'))
        name=body.get('name')
        if not isinstance(name,str) or not 1<=len(name.strip())<=40:
            raise S.ActionError('岗位名称须为1至40字')
        name=name.strip()
        if body.get('expected_name')!=post['name']:
            raise S.ConfirmationConflict('岗位名称或位置已变化，请刷新后重新修改')
        if any(i!=index and p['name']==name for i,p in enumerate(line['posts'])):
            raise S.ActionError('本线路已有同名岗位')
        old=post['name']
        if old==name:return
        from app.rotation.forecast import initialize
        initialize(engine)  # Bind 101 identity before renaming the post.
        post['name']=name
        fill_new_seven_slots(state, previous_open, engine.S, read_push7_history)
        if live_edit:
            sync_prestart(state)
        if state.get('ruleVersion') == 2:
            validate_plan(state, previous_conflicts)
        S.save_day(db,row,state)
        hooks.log(action,actor,None,line['id'],name,{'from':old,'to':name,'post':body['post']})
        return
    if action=='draft_line':
        lid=body.get('line');active=body.get('active')
        if not set_prestart_line(state,lid,active,settings=S.settings_of(cfg),read_history=read_push7_history,
                                 now=now if live_edit else None):return
        check_openings(state, previous_conflicts)
        if live_edit:
            sync_prestart(state);S.write_lost_property_duties(db,attraction_id,work_date,state['plan'])
        S.save_day(db,row,state)
        hooks.log(action,actor,None,lid,None,{'active':active})
        return
    if action in ('draft_post', 'draft_post_create', 'draft_post_delete'):
        planning_time = now if work_date == today else 0
        if action == 'draft_post_create':
            engine = S.E.Engine(state, S.settings_of(cfg), None)
            line, index = engine.line(body.get('line')), body.get('i')
            S.E.add_line_post(state, line, index, body.get('name'))
            previous_slots = seven_relief_slots(state)
            previous_open = [item for item in S.E.open_seven_slots(state['lines']) if item[1:] != (line['id'], index)]
            body = {**body, 'post': f"{line['id']}#{index}", 'change': 'open'}
        if action == 'draft_post_delete':
            line, index, _ = slot(state, body.get('post'), allow_standby=True)
            post = S.E.delete_empty_post(state, line, index)
            previous_slots = seven_relief_slots(state)
            previous_open = S.E.open_seven_slots(state['lines'])
        else:
            line, post = configure_post(state, body, planning_time, actor)
            if line.get('standby') and body.get('change') == 'open' and not body.get('time'):
                set_prestart_line(state, line['id'], True, settings=S.settings_of(cfg), read_history=read_push7_history,
                                  now=now if live_edit else None)
        normalize_seven_assignments(state, previous_slots)
        fill_new_seven_slots(state, previous_open, S.settings_of(cfg), read_push7_history)
        validate_plan(state, previous_conflicts)
        if live_edit:
            sync_prestart(state)
            if body.get('change') == 'open' and post.get('openAt') and S.E._m(post['openAt']) <= now:
                S.E.Engine(state, S.settings_of(cfg), hooks).tick(now)
            S.write_lost_property_duties(db, attraction_id, work_date, state['plan'])
        S.save_day(db, row, state)
        hooks.log(action, actor, None, line['id'], post['name'],
                  {'change': body.get('change'), 'post': body['post']})
        return
    if action == 'draft_post_transfer':
        if live_edit:
            raise S.ActionError('今日看板已启用，请在看板跨线移岗')
        source, target, post, index, original, pid = apply_draft_transfer(
            state, S.settings_of(cfg), body, previous_conflicts)
        S.save_day(db, row, state)
        hooks.log(action, actor, pid, target['id'], post['name'],
                  {'postKey':post['key'], 'fromLine':source['id'], 'fromPosition':original+1,
                   'unassigned':bool(pid and target.get('standby')),
                   'toLine':target['id'], 'toPosition':index+1})
        return
    if action in ('draft_swap_people','draft_swap_posts'):
        source,target=body.get('source'),body.get('target')
        if action=='draft_swap_people' and isinstance(source,str) and source.startswith('person:'):
            pid=source[7:];right,j,other=slot(state,target)
            if pid not in state['persons'] or state['persons'][pid]['role']!='rotation':raise S.ActionError('只能安排本日轮岗人员')
            if any(pid in state['plan'][k].values() for k in ('crew','seven')):raise S.ActionError('人员安排已变化，请刷新后重试')
            previous = state['plan']['crew'].get(target) or state['plan']['seven'].get(target)
            restore_planned_person(state, pid)
            for k in ('crew','seven'):state['plan'][k].pop(target,None)
            state['plan'][other][target]=pid
            normalize_seven_assignments(state,previous_slots)
            validate_plan(state, previous_conflicts)
            state['plan']['push7']=[p for p in state['plan']['push7'] if p!=pid]
            if live_edit:
                sync_prestart(state);S.write_lost_property_duties(db,attraction_id,work_date,state['plan'])
            S.save_day(db,row,state)
            hooks.log(action,actor,pid,right['id'],right['posts'][j]['name'],
                      {'source':source,'target':target,'before':previous,'after':pid,
                       'involved_people':[no for no in (previous, pid) if no]})
            return
        left,i,kind=slot(state,source);right,j,other=slot(state,target)
        if source != f"{left['id']}#{i}" or target != f"{right['id']}#{j}":
            raise S.ActionError('岗位标识格式不正确')
        if source==target:return
        locations = {'source_label': left['id']+' · '+left['posts'][i]['name'],
                     'target_label': right['id']+' · '+right['posts'][j]['name']}
        involved = [state['plan']['seven'].get(key) or state['plan']['crew'].get(key) for key in (source, target)]
        if action=='draft_swap_posts':
            if left is not right and (any(n!=i and x['name']==right['posts'][j]['name'] for n,x in enumerate(left['posts'])) or any(n!=j and x['name']==left['posts'][i]['name'] for n,x in enumerate(right['posts']))):
                raise S.ActionError('交换后同一线路岗位名称重复')
            mode = body.get('swapMode', 'with_people')
            if mode not in ('posts', 'with_people'):
                raise S.ActionError('请选择岗位交换方式')
            locations['swapMode'] = mode
            first, second = left['posts'][i], right['posts'][j]
            if first.get('draftHold') or second.get('draftHold'):
                raise S.ActionError('请先取消预予定岗')
            if mode == 'posts':
                engine = S.E.Engine(state, S.settings_of(cfg), None)
                engine._swap_post_configs(left, i, right, j, now)
            else:
                left['posts'][i],right['posts'][j]=second,first
                a=previous_slots.pop(source,None);b=previous_slots.pop(target,None)
                if a:previous_slots[target]=a
                if b:previous_slots[source]=b
                for k in ('seven','crew'):
                    a=state['plan'][k].pop(source,None);b=state['plan'][k].pop(target,None)
                    if a:state['plan'][k][target]=a
                    if b:state['plan'][k][source]=b
        else:
            a=state['plan']['seven'].get(source) or state['plan']['crew'].get(source)
            b=state['plan']['seven'].get(target) or state['plan']['crew'].get(target)
            for k in ('seven','crew'):
                state['plan'][k].pop(source,None);state['plan'][k].pop(target,None)
            if a:state['plan'][other][target]=a
            if b:state['plan'][kind][source]=b
            for pid in (a, b):
                if pid:restore_planned_person(state, pid)
        normalize_seven_assignments(state,previous_slots)
        validate_plan(state, previous_conflicts)
        # Role changes and person swaps must not duplicate a push7 assignment.
        assigned=set(state['plan']['crew'].values())|set(state['plan']['seven'].values())
        state['plan']['push7']=[p for p in state['plan']['push7'] if p not in assigned]
        if live_edit:
            sync_prestart(state);S.write_lost_property_duties(db,attraction_id,work_date,state['plan'])
        S.save_day(db,row,state)
        people = [no for no in involved if no]
        hooks.log(action,actor,people[0] if people else None,None,None,
                  {'source':source,'target':target,**locations,'involved_people':people})
        return
    allowed={'draft_set','draft_list','draft_close','draft_role','draft_discard','publish'}
    if action not in allowed:raise S.ActionError('不支持的班表操作')
    if live_edit:
        if action in ('publish','draft_discard'):raise S.ActionError('今日看板已启用，请直接调整预排')
        state['status']='draft'
        S.save_day(db,row,state,notify=False)
    S.do_draft_action(db,attraction_id,actor,{**body,'date':work_date})
    updated=S.day_row(db,attraction_id,work_date)
    if updated and updated.status=='draft':
        state=S.day_state(updated)
        normalized=normalize_seven_assignments(state,None if action=='draft_list' and body.get('kind')=='push7' else previous_slots);validate_plan(state, previous_conflicts)
        if normalized:S.save_day(db,updated,state)
        if live_edit:
            state['status']='live';sync_prestart(state);S.write_lost_property_duties(db,attraction_id,work_date,state['plan']);S.save_day(db,updated,state)


def sync_prestart(state):
    for line in state['lines']:
        for i, post in enumerate(line['posts']):
            key = f"{line['id']}#{i}"
            pid = state['plan']['seven'].get(key) or state['plan']['crew'].get(key)
            post.update(occ=pid if line.get('active') and post.get('open') else None, since=None)
    for p in state['persons'].values():
        p['state'] = 'excluded' if p['role'] == 'excluded' else 'notyet'
