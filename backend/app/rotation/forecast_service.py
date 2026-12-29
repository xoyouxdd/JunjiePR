"""Persistence/API adapter for the live forecast core; never deletes history."""
from copy import deepcopy
from functools import lru_cache
import math
from uuid import uuid4

from sqlalchemy import bindparam, insert, select

from app.rotation import forecast as F, screen_messages
from app.rotation.batch_preview import upcoming_batches
from app.rotation.engine import ActionError, Engine
from app.rotation.namespace import tables_for
from app.rotation.roster import SICK_LEAVE_RE


@lru_cache(maxsize=2)
def _earlier_live_days(day_model):
    # Reuse only the SQL expression. Each call still reads its own session,
    # including any overnight changes since the previous clock sample.
    return select(day_model).where(
        day_model.attraction_id == bindparam("circle"),
        day_model.status == "live", day_model.work_date < bindparam("today"),
    ).order_by(day_model.work_date)


def work_clock(cfg, day, minute):
    """Keep a still-live overnight workday addressable without editing its clock."""
    from datetime import date, timedelta
    from app.rotation.service import scheduled_rotation_end
    from sqlalchemy.orm import object_session
    from app.rotation.namespace import tables_for
    db = object_session(cfg)
    if db is not None:
        # Simulated jumps may keep the original date and count minutes past
        # midnight. Follow the next roster after closing, without losing the
        # final display of a stand-alone simulation with no next roster.
        if minute >= 1440:
            from app.rotation.service import roster_upload_for
            offset, local = divmod(minute, 1440)
            calendar_day = (date.fromisoformat(day) + timedelta(days=int(offset))).isoformat()
            if roster_upload_for(db, cfg.attraction_id, calendar_day):
                day, minute = calendar_day, local
        Day = tables_for(db).RotationDay
        snapshot = db.info.get('rotation_read_snapshot')
        key = ('earlier', Day, cfg.attraction_id, day)
        rows = snapshot.get(key) if snapshot is not None else None
        if rows is None:
            rows = db.scalars(_earlier_live_days(Day), {"circle": cfg.attraction_id, "today": day}).all()
            if snapshot is not None:
                snapshot[key] = rows
        import json
        for row in rows:
            state = json.loads(row.state_json)
            end = scheduled_rotation_end(db, cfg, cfg.attraction_id, row.work_date, state)
            if end <= 1440:
                continue
            elapsed = (date.fromisoformat(day) - date.fromisoformat(row.work_date)).days * 1440 + minute
            # 当前规则由写事务收班。旧快照只读，末班结束后不再占用工作日。
            if state.get('ruleVersion') == 2 or elapsed < end:
                return row.work_date, elapsed
    return day, minute


class BatchRecords:
    def __init__(self, hooks):
        self.events = []
        self.segments = []
        self.push7_history = hooks.push7_history

    def log(self, typ, actor, pid, line, post, detail):
        self.events.append((typ, actor, pid, line, post, deepcopy(detail)))

    def segment(self, pid, line, start, end):
        self.segments.append((pid, line, start, end))


def apply_batch(eng, now, start, booked):
    """Calculate on a private copy, then persist final state and ordered records."""
    hooks = eng.h
    records = BatchRecords(hooks)
    trial = Engine(deepcopy(eng.d), eng.S, records)
    placed = F.run_batch(trial, now, start, [trial.P[p['pid']] for p in booked])

    db = hooks.db
    tables = tables_for(db)
    if records.events or records.segments:
        # Core inserts bypass the ORM before_flush hook on a clean session.
        # A formal ticker must claim the same priority through commit/rollback.
        claim_action = db.info.get("rotation_batch_priority")
        if claim_action is not None:
            claim_action()
        # Preserve the order of already queued records, such as a due closure.
        db.flush()
        connection = db.connection()
        if records.events:
            connection.execute(insert(tables.RotationEvent.__table__),
                               [hooks.event_values(*entry) for entry in records.events])
        if records.segments:
            connection.execute(insert(tables.RotationSegment.__table__),
                               [hooks.segment_values(*entry) for entry in records.segments])
            hooks.invalidate_week_minutes()
    eng.d.update(trial.d)
    return placed


def advance_clock(eng, target, *, execute_batch, on_change=None):
    """Use the same ordered boundaries for the live clock and private batch forecasts."""
    from app.rotation.engine import _m, rotation_end
    state, hooks = eng.d, eng.h
    previous = min(float(state.get('lastTick', target)), target)
    t = previous
    changed = False
    while True:
        hooks.now = t
        step_changed = F.tick(eng, t, advance_batches=True, execute_batch=execute_batch, batch_target=target)
        changed = step_changed or changed
        if step_changed and on_change is not None:
            on_change(t)
        if state['status'] == 'ended' or t >= target:
            break
        boundaries = [rotation_end(state), F.RELIEF_SHIFT]
        close = F.park_close_minute(eng)
        if close is not None:
            boundaries.append(close)
        for p in eng.P.values():
            boundaries.extend([p['start'], p['end'] - 30, p['end'] - 25, p['end']])
            if F.attendance_candidate(p):
                boundaries.extend([p['start'] - F.BATCH_CHECK_IN_MINUTES,
                                   F.batch_check_in_deadline(p['start'])])
            if F.morning_rest(p) and F.checked_in(p):
                boundaries.append(F.batch_dispatch_at(F.MORNING_REST_END))
            assignment = p.get('assign')
            if assignment and eng.d.get('forecastPausedAt') is None:
                boundaries.append(assignment.get('notBefore', 0))
                if 'boardingPausedAt' not in p:
                    boundaries.append(F.deadline(eng, p, t, assignment.get('notBefore', 0)))
            if p.get('readyAt') is not None:
                boundaries.append(p['readyAt'])
                if p['state'] == 'meal':
                    boundaries.append(p['readyAt'] - F.MEAL_TO_REST_MINUTES)
            for a in p.get('absences', []):
                boundaries.extend([a['start'] - eng.S['offLead'], a['start'], a['end']])
                if p['state'] == 'exception' and not a.get('done'):
                    boundaries.extend(start for start, _ in F.kapa_periods(a))
        boundaries.append(_m(eng.S['opReleaseAt']))
        for line in state['lines']:
            for post in line['posts']:
                boundaries.extend(_m(post[k]) for k in ('openAt', 'closeAt') if post.get(k))
        # A computed readyAt can be just below the wall clock by less than EPS.
        # Only filter intermediate boundaries; never skip past the requested time.
        t = min((value for value in boundaries if t + F.EPS < value < target), default=target)
    state['lastTick'] = t
    return previous, t, changed


def advance(db, cfg, row, state, target):
    """Jump between meaningful boundaries, not 15-second replay steps."""
    from app.rotation import service as S, daily as D
    eng, _ = S.engine_for(db, cfg, row, state)
    previous, t, changed = advance_clock(
        eng, target, execute_batch=apply_batch,
        on_change=lambda minute: D.capture_snapshot(db, row.attraction_id, state, S.settings_of(cfg), minute))
    if not changed and state['status'] == 'live':
        # Both preparation windows can open without changing a person's state.
        changed = any((eng.preparing_shift_end(p, t) and not eng.preparing_shift_end(p, previous))
                      or (F.can_check_in(eng, p, t) != F.can_check_in(eng, p, previous))
                      or (F.preparing_shift_start(p, t) and not F.preparing_shift_start(p, previous))
                      or (F.can_reenter(p, t) != F.can_reenter(p, previous))
                      or (p.get('assign') and not F.boarding_time_reached(p, p['assign'], previous)
                          and F.boarding_time_reached(p, p['assign'], t))
                      or (batch_presentation(eng, p, t)['notice'] != batch_presentation(eng, p, previous)['notice'])
                      for p in eng.P.values())
    if not changed and state['status'] == 'live' and any(p.get('batchResult') for p in eng.P.values()):
        # An older deployment may have left an expired notification open before lastTick.
        Notice = tables_for(db).RotationNotice
        active = [p['pid'] for p in eng.P.values() if batch_presentation(eng, p, t)['notice']]
        changed = db.query(Notice.id).filter(
            Notice.attraction_id == row.attraction_id, Notice.work_date == state['date'],
            Notice.kind == 'batch_result', Notice.status == 'open',
            Notice.employee_no.notin_(active),
        ).first() is not None
    if changed:
        S.sync_notices(db, row.attraction_id, state, eng, t)
    if changed or t != previous:
        S.save_day(db, row, state, notify=changed, clock_only=not changed)
    return changed


def batch_result_view(result):
    if not result.get('line'):
        return result
    title = f"{result['line']}线 · {result['post']}"
    if 'handoff' not in result:
        if result.get('pushes'):
            title += f" · {result['pushes']}推"
        return {**result, 'heading': title, 'instruction': '、'.join(result.get('special', []))}
    handoff = result['handoff']
    if handoff:
        outcome = handoff['outcome']
        if outcome == 'post' and handoff['steps'] > 0:
            title += f" · {handoff['steps']}推"
        elif outcome == 'done':
            title += ' · 推下班'

    chain = result.get('handoffChain') or ([handoff] if handoff else [])
    openings = result.get('openingPosts', [])
    destinations = {step.get('destinationKey') for step in chain} | {result.get('postKey')}
    own_openings = [opening for opening in openings if opening['key'] in destinations]
    instruction = F.handoff_instruction(chain, {opening['key'] for opening in own_openings})
    if not chain and own_openings:
        direct = f"本人去加{own_openings[0]['name']}"
        instruction = {'instruction': direct, 'instructionParts': [{'text': direct, 'emphasis': True}]}
    stored_shift_end_posts = result.get('shiftEndPosts')
    shift_end_posts = [] if stored_shift_end_posts is None else stored_shift_end_posts
    if stored_shift_end_posts is None:
        for step in chain:
            if step['outcome'] == 'done':
                if step.get('postKey'):
                    shift_end_posts.append(step['postKey'])
                else:
                    # Earlier batches only stored the direct handoff.
                    shift_end_posts.extend(p['key'] for p in result.get('beforePosts', [])
                                           if p['name'] == step['post'] and p['occName'] == step['name'])
    special_tasks = []
    for key, label in (('push7', '推7点'), ('sick', '推病假'), ('away', '推出圈')):
        if any(key in (step.get('kind'), step['outcome']) for step in chain):
            special_tasks.append(label)
    return {**result, **instruction, 'heading': title, 'ownOpeningPosts': own_openings,
            'shiftEndPosts': shift_end_posts, 'specialTasks': special_tasks}


def personal_batch_result_view(eng, result):
    view = batch_result_view(deepcopy(result))
    start = result.get('start')
    if not result.get('line') or start is None or 'linePushes' in result:
        return view
    # Older records have per-person handoffs. Read only matching receipts
    # from the original batch snapshot, even after the live lineup changes.
    before = result.get('beforePosts')
    after = result.get('afterPosts')
    pushes = F.batch_handoff_pushes(result)
    for post in after or ():
        peer = eng.P.get(post.get('occ'), {}).get('batchResult') or {}
        if (peer.get('start') == start and peer.get('line') == result['line']
                and peer.get('beforePosts') == before and peer.get('afterPosts') == after):
            line_pushes = peer.get('linePushes')
            pushes = max(pushes, F.batch_handoff_pushes(peer) if line_pushes is None else line_pushes)
    view['linePushes'] = pushes
    return view


def batch_presentation(eng, p, now):
    """Keep historical snapshots; only the unchanged current placement is actionable UI."""
    result = p.get('batchResult') or {}
    at = eng.d.get('completedShiftBatches', {}).get(str(round(result.get('start', -1) * 60)))
    if at is not None:
        at = result.get('dispatchedAt', at)
    current = (eng.d.get('status') == 'live' and isinstance(at, (int, float))
               and now >= at and not result.get('superseded') and not p.get('assign'))
    if current and result.get('line'):
        line, index = eng.find_post(p['pid'])
        current = (p['state'] == 'onpost' and p.get('batchOnPost') == result['start']
                   and line is not None and line['id'] == result['line']
                   and (line['posts'][index]['key'] == result['postKey'] if result.get('postKey')
                        else line['posts'][index]['name'] == result.get('post')))
    elif current:
        current = (p['state'] in ('rest', 'notyet') and result.get('restUntil') is not None
                   and p.get('readyAt') == result['restUntil'] and now < result['restUntil'])
    until = at + 5 if isinstance(at, (int, float)) else None
    return {'current': bool(current), 'notice': bool(current and now < until), 'at': at, 'expiresAt': until}


def away_notice(p):
    manual = (p.get('away') or {}).get('manual')
    if p['state'] != 'away' or not manual:
        return None
    message = f"{manual['actorName']}将你推出圈"
    return f"{message}：{manual['reason']}" if manual['reason'] else message


def manual_away(body, actor):
    reason = body.get('reason')
    if reason is None:
        reason = ''
    if not isinstance(reason, str) or len(reason) > 500:
        raise ActionError('出圈原因须为500字以内的文字')
    manual = {'actorName': getattr(actor, 'name', None) or str(actor), 'reason': reason.strip()}
    screen_messages.stamp(manual, actor)
    return {'reason': '出圈', 'until': None, 'manual': manual}


def pending_away_request(p):
    if p['state'] != 'onpost' or p.get('requestedExit') != 'out' or p.get('weeklyExitRequested'):
        return None
    manual = (p.get('requestedAway') or {}).get('manual') or {}
    return manual.get('requestId') or 'legacy'


def pending_sick_request(p):
    if p['state'] == 'onpost' and p.get('requestedExit') == 'sick':
        return p.get('requestedSickId') or 'legacy'
    return None


def current_batch_preview(eng, p, now):
    shared = getattr(eng, '_batch_previews', None)
    preview = shared.get(p['pid']) if shared else None
    if preview and preview['start'] - F.BATCH_CHECK_IN_MINUTES <= now < preview['departAt']:
        return preview
    return None


def pending_batch_return(eng, p, now):
    """Hide a provisional individual route until the batch or its receipt is visible."""
    if p['state'] not in ('rest', 'meal', 'ready') or not p.get('assign'):
        return False
    starts = getattr(eng, '_pending_batches', ())
    # The wall clock may already allow departure while the committed roster
    # still predates dispatch. Cover that gap even on a cold, read-only server.
    last = eng.d.get('lastTick', now)
    if last < now and last < F.readiness(p) and F.batch_dispatch_at(F.readiness(p)) <= now:
        if not hasattr(eng, '_dispatching_batches'):
            eng._dispatching_batches = upcoming_batches(eng.d, now, awaiting_commit=True)
        starts = eng._dispatching_batches + starts
    for start in starts:
        dispatch = F.batch_dispatch_at(start)
        if now < start - F.BATCH_CHECK_IN_MINUTES or last >= dispatch:
            continue
        booked = start != F.MORNING_REST_END or any(
            q['start'] == start and F.batch_member(q) for q in eng.P.values())
        if F.returning_for_batch(eng, p, dispatch, start, booked):
            if p['assign'].get('kind') != 'out' or p['pid'] not in F.timed_relief_owners(eng, dispatch).values():
                return True
    return False


def notices(eng, now, *, person=None):
    from app.rotation.service import display_time

    if eng.d.get('status') != 'live':
        return {}
    out = {}
    for p in (person,) if person is not None else eng.P.values():
        state = p['state']
        a = p.get('assign')
        if F.can_check_in(eng, p, now) and not F.attendance_recorded(p):
            cutoff = display_time(F.batch_check_in_deadline(p['start']))
            out[(p['pid'], 'step')] = ('batch_check_in', '请确认已到', f'请在 {cutoff} 前签到。')
        if batch_presentation(eng, p, now)['notice']:
            result = batch_result_view(p['batchResult'])
            text = '。'.join(filter(None, (result['heading'], result['instruction']))) if result.get('line') else '本批岗位已排满，自动休息15分钟。'
            title = '07:30 上岗安排' if result.get('reportAt') else '批量上岗结果'
            out[(p['pid'], 'batch')] = ('batch_result', title, text)
        exit_notice = away_notice(p)
        if F.can_reenter(p, now):
            out[(p['pid'], 'step')] = ('reenter', '圈外 · 可手动进圈',
                                      exit_notice or (p.get('away') or {}).get('reason') or '出圈')
        elif exit_notice:
            out[(p['pid'], 'step')] = ('away', '已出圈', exit_notice)
        elif state in F.WAITING_TO_REST:
            out[(p['pid'], 'step')] = ('arrive', '请选择休息或吃饭', '确认后开始餐休并显示预计线路。')
        elif F.morning_rest(p) and now < F.MORNING_REST_END:
            batch_at = display_time(F.batch_dispatch_at(F.MORNING_REST_END))
            text = f'系统将在 {batch_at} 安排岗位。' if F.checked_in(p) else '休息至 07:30 后请本人确认上岗。'
            out[(p['pid'], 'step')] = ('rest', '07:30 上岗', text)
        elif state in {'rest', 'meal', 'ready'} and a:
            ready = F.boarding_time_reached(p, a, now)
            if pending_batch_return(eng, p, now) or (not ready and current_batch_preview(eng, p, now)):
                continue
            out[(p['pid'], 'step')] = ('depart' if ready else 'rest',
                                      ('可上岗 · ' if ready else '预计去 ') + a['line'],
                                      '确认上岗时按最新站位安排，请按回执路线接替。')
        elif state == 'exception':
            can_resolve = F.can_resolve_exception(eng, p, now)
            out[(p['pid'], 'step')] = ('resolve_exception' if can_resolve else 'rest', '上岗超时 · 请提交异常原因',
                '填写原因结束异常后，查看新的接岗任务并确认上岗。' if can_resolve
                else '请联系现场负责人处理，异常记录继续保留。')
    return out


def clock_value(value):
    if not isinstance(value, str):
        raise ActionError('请输入时:分或时:分:秒')
    parts = value.split(':')
    if len(parts) not in (2, 3) or any(not x.isdigit() for x in parts):
        raise ActionError('时间格式不正确')
    h, m = map(int, parts[:2])
    s = int(parts[2]) if len(parts) == 3 else 0
    if not 0 <= h <= 23 or not 0 <= m < 60 or not 0 <= s < 60:
        raise ActionError('时间超出范围')
    return h * 60 + m + s / 60


def shift_values(body):
    from app.rotation.roster import shift_end
    offset = body.get('start_day_offset', 0)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset not in (0, 1):
        raise ActionError('班次开始日期不正确')
    start = clock_value(body.get('start')) + offset * 1440
    return start, shift_end(start, clock_value(body.get('end')))


def scheduled_value(body, key):
    offset = body.get('day_offset', 0)
    if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 2:
        raise ActionError('岗位计划日期不正确')
    at = clock_value(body[key]) + offset * 1440
    seconds = round(at * 60)
    text = body[key] if not offset else f'{seconds//3600:02d}:{seconds//60%60:02d}:{seconds%60:02d}'
    return at, text


def person_view(eng, p, now, *, include_meal_options=True, personal=False, reserve=None, single_preview=False):
    from app.rotation import service as S
    L, i = eng.find_post(p['pid']) if p['state'] == 'onpost' else (None, None)
    waiting_for_batch = pending_batch_return(eng, p, now)
    task = F.task_view(eng, p, now) if eng.d['status'] == 'live' and not waiting_for_batch else None
    can = F.can_depart(eng, p, now, has_task=bool(task))
    actions = ['arrive'] if p['state'] in F.WAITING_TO_REST else ['depart'] if task else []
    if eng.d['status'] == 'live' and F.can_reenter(p, now):
        actions.append('reenter')
    check_in = F.can_check_in(eng, p, now) and not F.attendance_recorded(p)
    if check_in:
        actions.append('batch_check_in')
    correct_check_in = (eng.d['status'] == 'live' and F.missed_check_in(p, now, assigned_post=True)
                        and (L is not None or eng.find_post(p['pid'])[0] is not None))
    if correct_check_in:
        actions.append('correct_check_in')
    resolve_exception = F.can_resolve_exception(eng, p, now)
    if eng.d.get('status') == 'live' and p.get('state') == 'exception':
        actions.append('resolve_exception')
    flags = [flag for flag in p.get('flags', []) if flag not in ('推7点', '7点岗')]
    if F.seven_target(p):
        flags.append('7点岗')
    if task and p['assign']['kind'] == 'push7':
        flags.append('推7点')
    preparing = {'sick': '推病假', 'out': '推出圈'}.get(p.get('requestedExit'))
    if eng.d['status'] == 'live' and L and eng.preparing_shift_end(p, now) and p.get('requestedExit') != 'sick':
        preparing = '推下班'
    upcoming = eng.d['status'] == 'live' and F.preparing_shift_start(p, now)
    morning_rest = F.morning_rest(p) and now < F.MORNING_REST_END
    # The normal task remains authoritative for confirmation, timing and tokens.
    # Only the displayed destination may come from a completed batch projection.
    shared = getattr(eng, '_batch_previews', None)
    batch_preview = None if can else current_batch_preview(eng, p, now)
    checking_in = (shared is not None and upcoming and F.batch_member(p)
                   and now >= p['start'] - F.BATCH_CHECK_IN_MINUTES)
    preview = None
    if checking_in:
        if batch_preview and batch_preview.get('line'):
            preview = batch_preview
    elif upcoming and single_preview:
        # Do not wait on a display under construction. Only take the
        # current employee's forecast and copy it into their private view.
        projection = getattr(eng, '_read_projection', {})
        previews = projection.get('shift_previews') if 'live' in projection else None
        if previews is None:
            previews = F.shift_previews(eng, now, only_pid=p['pid'])
        preview = previews.get(p['pid'])
    elif upcoming:
        projection = getattr(eng, '_read_projection', {})
        if 'shift_previews' not in projection:
            projection['shift_previews'] = F.shift_previews(eng, now)
        preview = projection['shift_previews'].get(p['pid'])
    person = S._copy_view(p)
    person.pop('requestedAway', None)
    person.pop('initialAway', None)
    person.pop('requestedSickId', None)
    if not personal and eng.d['status'] == 'live' and (request := pending_away_request(p)):
        person['pendingAwayRequest'] = request
    if not personal and eng.d['status'] == 'live' and (request := pending_sick_request(p)):
        person['pendingSickRequest'] = request
    if not personal and L and L['posts'][i].get('mode101') and eng.d['status'] == 'live':
        post = L['posts'][i]
        kind = 'swap' if post['mode101']['phase'] == 'fixed' else F.tower_relief_kind(eng, post, p, now)
        if kind:
            outcome = F.tower_exit_outcome(eng, post, p, now, kind)
            person['towerRelief'] = {'kind': kind, 'outcome': F.exit_outcome(eng, p, {'outcome': outcome}, now)}
    if person.get('away'):
        person['away'].pop('manual', None)
    if personal and (exit_notice := away_notice(p)):
        person['awayNotice'] = exit_notice
    batch = p.get('batchResult')
    batch_view = None
    if batch:
        batch_view = personal_batch_result_view(eng, batch) if personal else batch_result_view(S._copy_view(batch))
    return {**person, 'flags': flags, 'task': task, 'taskTimeout': None, 'timeoutCase': None, 'timeoutPending': None,
            'batchResult': batch_view,
            'batchPreview': S._copy_view(batch_preview),
            'batchPresentation': batch_presentation(eng, p, now),
            'entryHold': None, 'entryGroup': None, 'assignmentLocked': False,
            'post': L['posts'][i]['name'] if L else None, 'postIndex': i,
            'postHold': L['posts'][i].get('hold') if L else None,
            'canDepart': can, 'canArrive': p['state'] in F.WAITING_TO_REST,
            'departureRoutes': task['routes'] if task else [], 'departureBlocked': None,
            'previewAssign': S._copy_view(preview), 'upcomingShift': upcoming,
            'awaitingShiftEntry': eng.d['status'] == 'live' and F.awaiting_shift_entry(p),
            'canBatchCheckIn': check_in,
            'canCorrectCheckIn': correct_check_in,
            'canResolveException': resolve_exception,
            'canReportException': eng.d.get('status') == 'live' and p.get('state') == 'exception',
            'batchCheckInDeadline': F.batch_check_in_deadline(p['start']) if check_in else None,
            'batchCheckedIn': F.checked_in(p), 'arrivalOutcome': None,
            'missedCheckIn': eng.d['status'] == 'live' and F.missed_check_in(p, now),
            'morningRest': morning_rest,
            'morningRestBatchAt': F.batch_dispatch_at(F.MORNING_REST_END) if morning_rest and F.checked_in(p) else None,
            'preparing': preparing,
            'continuousMinutes': max(0, now - p['continuousStart']) if p.get('continuousStart') is not None and L else 0,
            'mealEligible': eng.meal_eligible(p), 'canMarkUnclaimedMeal': eng.can_mark_unclaimed_meal(p),
            'mealOptions': eng.meal_options(p, now, reserve=reserve) if include_meal_options else None,
            'confirmationTokens': {a: F.token(eng, p, a) for a in actions},
            'assign': S.assignment_view(eng, p, task) if p.get('assign') and not waiting_for_batch else None}


def rank_boarding_queue(people):
    def order(person):
        planned_at = person['boardingAt']
        available_at = F.readiness(person) if planned_at is None else planned_at
        return (not person['canDepart'], planned_at is None, round(available_at * 60, 6), F.candidate_order(person))

    for person in people:
        planned = person['task'] or person['previewAssign']
        allowed_at = planned.get('allowedAt', person['start']) if planned else None
        person['boardingAt'] = max(F.readiness(person), allowed_at) if allowed_at is not None else None
    for index, person in enumerate(sorted(people, key=order)):
        person['boardingOrder'] = index


def add_person(db, eng, body, now, actor, identity=None):
    from app.rotation.service import _require
    from app.v2_models import Employee
    _require(body, 'start', 'end')
    start, end = shift_values(body)
    temporary = body.get('temporary') is True
    if identity is not None:
        pid, name = body['pid'], identity['name']
        temporary = identity['temporary']
    elif temporary:
        name = str(body.get('name') or '').strip()
        if not name or len(name) > 100:
            raise ActionError('临时人员姓名须为1至100字')
        pid = 'temporary:' + uuid4().hex
    else:
        employee = db.query(Employee).filter(Employee.employee_no == body.get('pid'), Employee.is_active.is_(True)).first()
        from app.v2_models import AdminGrant
        if employee and db.get(AdminGrant, employee.id):
            raise ActionError('ADMIN 不参与轮岗')
        if not employee:
            raise ActionError('未找到有效员工')
        pid, name = employee.employee_no, employee.name
    add_live_person(eng, pid, name, start, end, now, actor, temporary=temporary)
    if identity is not None:
        eng.d.setdefault('rosterIdentities', {})[pid] = identity


def add_live_person(eng, pid, name, start, end, now, actor, *, temporary=False):
    eng.act_add_person({'pid': pid, 'name': name, 'type': '', 'mark': '', 'start': start, 'end': end}, now, actor)
    p = eng.P[pid]
    p.update(temporary=temporary, continuousStart=None, forecastOrder=uuid4().hex,
             state='notyet' if now < start else 'pending' if now < end else 'other',
             manualPaused=now >= end)
    eng.__dict__.pop('_forecast_shift_counts', None)


def restore_roster_sick(db, eng, pid, correction, now, actor):
    from app.rotation import service as S

    if not isinstance(correction, dict) or correction.get('date') != eng.d['date'] or pid in eng.P:
        raise S.ConfirmationConflict('病假人员状态或轮岗日期已变化，请刷新后重新操作')
    sick = next((p for p in S.off_people_view(db, eng.h.attraction_id, eng.d)
                 if p['pid'] == pid and SICK_LEAVE_RE.search(p['label'])), None)
    if sick is None:
        raise S.ConfirmationConflict('此人已不在当天的班表病假名单中')
    if 'start' in sick and 'end' in sick:
        start, end = sick['start'], sick['end']
    else:
        S._require(correction, 'start', 'end')
        start, end = shift_values(correction)
    identity = eng.d.get('rosterIdentities', {}).get(pid) or {}
    add_live_person(eng, pid, sick['name'], start, end, now, actor, temporary=identity.get('temporary', False))
    eng.P[pid]['note'] = ''


def require_person_context(eng, pid, expected, *, retry='重新选择'):
    from app.rotation.service import ConfirmationConflict

    if not isinstance(expected, dict):
        raise ActionError('人员状态信息无效，请重新选择')
    p = eng.person(pid)
    line, index = eng.find_post(pid) if p['state'] == 'onpost' else (None, None)
    context = {'state': p['state'], 'readyAt': p.get('readyAt'),
               'sequence': p.get('confirmationSequence', 0), 'line': line['id'] if line else None,
               'postIndex': index}
    if 'date' in expected:
        context['date'] = eng.d['date']
    if 'plannedSeat' in expected:
        from app.rotation import daily
        context['plannedSeat'] = None
        if not daily.prestart(eng.d, eng.h.now):
            raise ConfirmationConflict('预排已结束，请刷新看板')
        for line in eng.d['lines']:
            for i, post in enumerate(line['posts']):
                key = f"{line['id']}#{i}"
                if any(eng.d['plan'][kind].get(key) == pid for kind in ('seven', 'crew')):
                    context['plannedSeat'] = [key, post['key']]
    for key in ('requestedExit', 'role', 'start', 'end', 'initialPool', 'plannedOther', 'manualPaused'):
        if key in expected:
            context[key] = bool(p.get(key)) if key == 'manualPaused' else p.get(key)
    if context != expected:
        raise ConfirmationConflict(f'人员状态或岗位已变化，请{retry}')


def action(db, cfg, row, eng, body, now, actor, *, add_identity=None):
    from app.rotation import service as S, mode101
    from app.rotation import daily
    act = body['action']
    pid = body.get('pid')
    if act == 'resolve_exception' and getattr(actor, 'kind', None) not in ('member', 'supervisor', 'screen'):
        raise ActionError('异常原因须由本人、现场负责人或休息室大屏提交')
    if getattr(actor, 'kind', None) == 'screen' and act not in S.SCREEN_ACTIONS:
        raise ActionError('休息室大屏只可确认去休息或去轮岗')
    if getattr(actor, 'kind', None) == 'member':
        if act not in S.PERSONAL_ACTIONS or actor.member_employee_no != pid:
            raise ActionError('只能确认本人轮岗')
    planning = daily.prestart(eng.d, now)
    check_plan = act in ('post', 'post_order', 'post_transfer', 'shift', 'line')
    conflicts = daily.opening_conflicts(eng.d) if check_plan else None
    if act in ('sick', 'leave', 'away', 'back', 'pool', 'shift', 'move', 'plan_place', 'place') and pid and any(
            (post.get('draftHold') or {}).get('pid') == pid for line in eng.d['lines'] for post in line['posts']):
        raise ActionError('请先取消预予定岗')
    token = body.get('confirmation_token')
    if act == 'reenter' and getattr(actor, 'kind', None) != 'member':
        raise ActionError('请在本人待办确认进圈')
    if act in {'away', 'back', 'sick', 'post_hold'} and body.get('person_context') is not None:
        require_person_context(eng, pid, body['person_context'])
    if act in S.CONFIRMATION_ACTIONS:
        p = eng.person(pid)
        if not isinstance(token, str) or token != F.token(eng, p, act):
            raise S.ConfirmationConflict('人员状态已变化，请刷新后重新确认')
    if act == 'correct_check_in':
        line, index = eng.find_post(pid)
        if line is None or not F.missed_check_in(p, now, assigned_post=True):
            raise S.ConfirmationConflict('此人当前没有可补记的在岗未答到记录')
        post = line['posts'][index]['name']
        p['batchCheckInCorrectionFor'] = p['start']
        eng.h.log('correct_check_in', actor, pid, line['id'], post, {'start': p['start']})
        receipt = {'pid': pid, 'action': act, 'status': 'executed', 'token': token,
                   'minute': now, 'date': eng.d['date'], 'state': p['state'],
                   'source': getattr(actor, 'kind', 'manager'), 'line': line['id'], 'post': post}
        eng.d.setdefault('confirmations', {})[token] = receipt
        S.sync_notices(db, row.attraction_id, eng.d, eng, now)
        S.save_day(db, row, eng.d)
        return {'ok': True, 'executed': True, 'result': receipt}
    result = {'ok': True, 'executed': True}
    if planning and act in ('pool', 'sick', 'leave', 'away', 'back') and not (act == 'pool' and 'roster_sick' in body):
        operation = 'sick' if act == 'leave' else act
        if act == 'pool' and body.get('person_context') is not None:
            require_person_context(eng, pid, body['person_context'], retry='重新拖拽')
        previous = daily.seven_relief_slots(eng.d)
        daily.plan_pool(eng, pid, operation, body, actor)
        daily.normalize_seven_assignments(eng.d, previous)
        daily.validate_plan(eng.d)
        daily.sync_prestart(eng.d)
        detail = {'operation': operation, 'pool': body.get('pool') if act == 'pool' else eng.person(pid).get('initialPool')}
        if eng.person(pid).get('initialAway'):
            detail['reason'] = eng.person(pid)['initialAway']['manual']['reason']
        eng.h.log('draft_person', actor, pid, None, None, detail)
    elif act == 'resolve_exception':
        if p.get('state') != 'exception' or not p.get('exception'):
            raise S.ConfirmationConflict('当前没有待提交的异常，请刷新')
        recover = F.can_resolve_exception(eng, p, now)
        if 'expected_recovery' in body and body['expected_recovery'] is not recover:
            raise S.ConfirmationConflict('上岗条件已变化，请重新打开当前异常')
        result['recovered'] = recover
        reason = body.get('reason')
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
            raise ActionError('请填写异常原因，最多500字')
        evidence = deepcopy(p['exception'])
        reports = eng.d.setdefault('exceptionReports', [])
        report = next((item for item in reversed(reports) if item['pid'] == pid and item['at'] == evidence['at']), None)
        if report is None:
            report = {'pid': pid, 'name': p['name'], 'at': evidence['at'],
                      'line': evidence.get('assignment', {}).get('line')}
            reports.append(report)
        report.update(reason=reason.strip(), status=('self_resolved' if actor.kind == 'member' else 'manager_resolved') if recover else 'reported', reportedAt=now)
        if recover:
            report['resolvedAt'] = now
        eng.h.log('exception_report', actor, pid, report.get('line'), None, deepcopy(report))
        if recover:
            F.pool(eng, pid, 'rest', now, actor, remaining=0)
    elif act == 'batch_check_in':
        if not F.can_check_in(eng, p, now) or F.attendance_recorded(p):
            raise ActionError('当前不在本班次签到时间内')
        p['batchCheckedInFor'] = p['start']
        eng.h.log('batch_check_in', actor, pid, None, None, {'start': p['start']})
    elif act == 'depart':
        if body.get('group_confirm'):
            raise ActionError('多人预排必须逐人确认上岗')
        # Cached one-click clients automatically resubmit a changed route. Require a fresh page.
        if body.get('use_current_route') is True:
            raise S.ConfirmationConflict('上岗确认流程已更新，请刷新页面后重新确认')
        result = F.execute(eng, pid, now, actor, body.get('expected_line'),
                           body.get('expected_push7', F.UNSPECIFIED_ROUTE), expected_kind=body.get('expected_kind'),
                           expected_opening=body.get('expected_opening', F.UNSPECIFIED_ROUTE),
                           expected_route=body.get('expected_route', F.UNSPECIFIED_ROUTE),
                           accept_latest_route=body.get('accept_latest_route') is True)
        if result.get('line_changed'):
            return result
    elif act in ('arrive', 'reenter'):
        choice = body.get('meal_choice') or 'rest'
        if choice not in {'rest', 'meal'}:
            raise ActionError('请选择休息或吃饭')
        if act == 'reenter' and not F.can_reenter(p, now):
            raise S.ConfirmationConflict('当前无法进圈，请刷新待办')
        if act == 'arrive' and p['state'] not in F.WAITING_TO_REST:
            raise ActionError('此人不在待确定休息')
        options = eng.meal_options(eng.person(pid), now)
        if options['forced']:
            if act == 'reenter' and choice != 'meal':
                raise S.ConfirmationConflict('用餐条件已更新，请重新选择')
            choice = 'meal'
        elif choice == 'meal' and not options['canChoose']:
            raise ActionError('当前不满足吃饭条件或轮岗储备不足；人工安排请拖入吃饭区')
        F.pool(eng, pid, choice, now, actor,
               repeat_meal=act == 'arrive' and body.get('repeat_meal') is True, confirmed=True)
    elif act == 'rest_to_meal':
        if not F.rest_to_meal_source(p, now):
            raise S.ConfirmationConflict('此人当前不在可转入吃饭区的休息状态，请刷新后重试')
        F.pool(eng, pid, 'meal', now, actor)
    elif act == 'pool':
        if 'roster_sick' in body:
            restore_roster_sick(db, eng, pid, body['roster_sick'], now, actor)
        elif body.get('person_context') is not None:
            require_person_context(eng, pid, body['person_context'], retry='重新拖拽')
        destination = body.get('pool')
        F.pool(eng, pid, destination, now, actor, repeat_meal=body.get('repeat_meal') is True,
               manual_away=manual_away(body, actor) if destination == 'away' else None)
    elif act == 'break_time':
        p = eng.person(pid)
        if p['state'] not in {'rest', 'meal', 'ready'}:
            raise ActionError('只能修改餐休区的剩余时间')
        value = body.get('remaining')
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ActionError('请输入有效剩余分钟数')
        kind = p.get('breakKind')
        break_start, arrive_anchor = p.get('breakStart'), p.get('arriveAnchor')
        F.pool(eng, pid, 'meal' if kind == 'meal' else 'rest', now, actor, remaining=value, repeat_meal=True)
        if break_start is not None:
            p['breakStart'] = break_start
        if arrive_anchor is not None:
            p['arriveAnchor'] = arrive_anchor
        if kind == 'meal_rest':
            p['breakKind'] = kind
    elif act in {'sick', 'leave', 'away'}:
        p = eng.person(pid)
        purpose = 'out' if act == 'away' else 'sick'
        detail = {}
        if eng.held(pid):
            line, i = eng.find_post(pid)
            post = line['posts'][i]
            if (purpose != 'out' or not mode101.fixed(post) or not eng.d.get('mode101Active')
                    or p['state'] != 'onpost' or post.get('hold') or post.get('closeAfterRelief')
                    or i not in F.indexes(line, now, include_fixed=(post['key'],))):
                raise ActionError('请先解除定岗')
            if not body.get('expected_snapshot') or p.get('requestedExit'):
                raise S.ConfirmationConflict('安排已变化，请重新预览后提交')
        away = manual_away(body, actor) if purpose == 'out' else None
        if away and away['manual']['reason']:
            detail['reason'] = away['manual']['reason']
        if p['state'] == 'onpost':
            p['requestedExit'] = purpose
            if purpose == 'sick':
                p['requestedSickId'] = uuid4().hex
            else:
                p.pop('requestedSickId', None)
            if away:
                away['manual']['requestId'] = uuid4().hex
                p['requestedAway'] = away
            else:
                p.pop('requestedAway', None)
        elif purpose == 'out':
            F.pool(eng, pid, 'away', now, actor, manual_away=away)
        else:
            F.remove(eng, p, now)
            p.update(state='sick', manualPaused=True, away=None, readyAt=None,
                     breakStart=None, breakKind=None, timeoutAt=None)
            ended_exception = p.pop('exception', None)
            F.resolve_exception_report(eng, p, ended_exception, now)
            p.pop('requestedExit', None)
            if ended_exception:
                detail['endedException'] = ended_exception
        eng.h.log('request_' + purpose, actor, pid, p.get('line'), None, detail)
    elif act in {'cancel_pending_away', 'cancel_pending_sick'}:
        sick = act == 'cancel_pending_sick'
        label = '病假' if sick else '出圈'
        expected = body.get('person_context')
        if not isinstance(expected, dict) or expected.get('date') != eng.d['date']:
            raise S.ConfirmationConflict(f'请刷新看板后取消{label}安排')
        require_person_context(eng, pid, expected)
        p = eng.person(pid)
        request = pending_sick_request(p) if sick else pending_away_request(p)
        if not request or body.get('expected_request') != request:
            raise S.ConfirmationConflict(f'{label}安排已变化，请刷新看板')
        p.pop('requestedExit', None)
        p.pop('requestedAway', None)
        p.pop('requestedSickId', None)
        eng.h.log(act, actor, pid, p.get('line'), None, {})
    elif act == 'back':
        if eng.person(pid)['state'] != 'away':
            raise ActionError('此人不在圈外')
        F.pool(eng, pid, 'rest', now, actor, remaining=15)
    elif act == 'shift':
        if planning and not body.get('expected_snapshot'):
            raise S.ConfirmationConflict('请刷新看板后重新修改预排班次')
        if body.get('person_context') is not None:
            require_person_context(eng, pid, body['person_context'])
        p = eng.person(pid)
        start, end = shift_values(body)
        old = [p['start'], p['end']]
        from app.rotation.opening_op import active_tr, change_shift
        if planning:
            daily.change_planned_shift(eng, p, start, end)
            daily.validate_plan(eng.d, conflicts)
            daily.sync_prestart(eng.d)
        elif p['state'] in ('notyet', 'op', 'pending') or active_tr(p):
            change_shift(p, start, end)
        else:
            p.update(start=start, end=end)
        if not planning:
            daily.check_planned_meal(eng, p)
        eng.__dict__.pop('_forecast_shift_counts', None)
        if not planning:
            daily.update_shift_confirmation(p, old[0])
        if p['state'] in {'rest', 'meal', 'ready'} and start > F.readiness(p):
            p['readyAt'] = start
            F.save_boarding_deadline(p, start + F.BOARDING_TIMEOUT_MINUTES)
        if start <= now < end:
            p['manualRestored'] = False
        if not planning and p['state'] in {'notyet', 'other', 'done'} and not p.get('manualPaused'):
            p['state'] = 'notyet' if now < start else 'pending' if now < end else 'done'
        eng.h.log('shift_edit', actor, pid, None, None, {'before': old, 'after': [start, end]})
    elif act == 'sort_time':
        L = eng.line(body.get('line'))
        old = F.sort_time(L)
        offset = body.get('day_offset', 0)
        if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 2:
            raise ActionError('排序时间日期不正确')
        F.set_sort_time(L, clock_value(body.get('time')) + offset * 1440)
        eng.h.log('sort_time', actor, None, L['id'], None, {'before': old, 'after': L['sortAt']})
    elif act == 'place':
        # A shared snapshot protects against duplicate drag submissions and stale previews.
        if body.get('expected_snapshot') != snapshot(eng):
            raise S.ConfirmationConflict('站位已变化，请重新选择人员和岗位')
        L = eng.line(body.get('line'))
        i = body.get('i')
        if isinstance(i, bool) or not isinstance(i, int):
            raise ActionError('岗位位置不正确')
        update_sort_time = body.get('update_sort_time', False)
        if not isinstance(update_sort_time, bool):
            raise ActionError('是否更新表头轮岗时间必须为布尔值')
        F.manual_place(eng, pid, L['id'], i, body.get('place_mode'), now, actor, update_sort_time=update_sort_time)
    elif act in {'move', 'plan_place'}:
        from app.rotation.daily import prestart
        if not prestart(eng.d, now) or eng.person(pid)['state'] != 'notyet':
            raise ActionError('运行中请使用顺推或交换安排人员')
        eng.act_plan_place(pid, body.get('line'), body.get('i'), now, actor)
    elif act == 'post_transfer':
        from app.rotation.post_transfer import transfer
        from app.rotation.transfer_preview import digest
        preview_snapshot = snapshot(eng) if body.get('expected_preview') else None
        effect = transfer(eng, body, now, actor)
        if preview_snapshot and body['expected_preview'] != digest(eng, body, preview_snapshot, effect):
            raise S.ConfirmationConflict('移岗预览已变化，请重新核对')
    elif act == 'post_delete':
        L, i, post = eng.post(body.get('line'), body.get('i'))
        if body.get('post_key') != post.get('key'):
            raise S.ConfirmationConflict('岗位顺序已变化，请重新选择')
        S.E.delete_empty_post(eng.d, L, i)
        eng.h.log(act, actor, None, L['id'], post['name'], {'position': i + 1})
    elif act in ('post', 'post_create'):
        from app.rotation.engine import rotation_end
        cancel_opening = S.action_boolean(body, 'cancel_opening') if 'cancel_opening' in body else False
        if act == 'post_create':
            if cancel_opening:
                raise ActionError('新建岗位不能取消待加岗')
            L, i = eng.line(body.get('line')), body.get('i')
            post = S.E.add_line_post(eng.d, L, i, body.get('name'))
            opened = True
        else:
            L, i, post = eng.post(body.get('line'), body.get('i'))
            if (cancel_opening or body.get('post_key') is not None) and body.get('post_key') != post.get('key'):
                raise S.ConfirmationConflict('岗位顺序已变化，请重新选择')
            opened = S.action_boolean(body, 'open')
        close_mode = body.get('close_mode')
        if post.get('hold') or post.get('draftHold') or post.get('mode101'):
            raise ActionError('请先解除定岗')
        if not opened and close_mode is not None:
            if close_mode not in F.WITHDRAWAL_MODES:
                raise ActionError('请选择顺推或原岗人员下线')
            if not post.get('open'):
                raise S.ConfirmationConflict('岗位已撤，请刷新看板')
        cancelled_at = cancelled_close = None
        if body.get('cancel_close') is not None and S.action_boolean(body, 'cancel_close'):
            if opened or cancel_opening or close_mode or body.get('closeAt') or not post.get('closeAt') or post.get('closedAuto'):
                raise S.ConfirmationConflict('待撤岗安排已变化，请刷新看板')
            if not body.get('expected_snapshot') or post.get('closeAfterRelief'):
                raise S.ConfirmationConflict('请刷新看板后核对撤岗状态')
            cancelled_close = S.E._m(post['closeAt'])
            post.update(closeAt=None, closedAuto=False)
            post.pop('closeMode', None)
        elif cancel_opening:
            if opened or body.get('closeAt') or close_mode is not None:
                raise ActionError('取消待加岗不能同时安排开撤岗时间或顺推')
            if post.get('open') or post.get('openExpired') or not F.scheduled_opening(post):
                raise S.ConfirmationConflict('待加岗安排已变化，请刷新看板')
            # Old prestart records may still mirror a reservation on an unopened seat.
            if planning and post.get('occ') and post.get('occ') == S.E.reserved_post_pid(eng.d, L['id'], i):
                daily.sync_prestart(eng.d)
            if post.get('draftHold') or post.get('occ'):
                raise S.ConfirmationConflict('岗位已有人员或定岗安排，请刷新看板')
            cancelled_at = S.E._m(post['openAt'])
            if S.E.reserved_post_pid(eng.d, L['id'], i):
                slot = f"{L['id']}#{i}"
                for kind in ('crew', 'seven'):
                    eng.d['plan'][kind].pop(slot, None)
            F.close_post(eng, L, i, now, actor, update_sort=False)
            post.update(openAt=None, opened=True, closeAt=None)
            for key in ('closeMode', 'resumeOpen', 'resumeScheduled'):
                post.pop(key, None)
        elif opened:
            at, time_text = scheduled_value(body, 'openAt') if body.get('openAt') else (now, None)
            if at < now - F.EPS or at >= rotation_end(eng.d):
                raise ActionError('加岗时间须在当前时间至轮岗结束之前')
            if post.get('closeAt') and not post.get('closedAuto') and at >= S.E._m(post['closeAt']):
                raise ActionError('加岗时间须早于撤岗时间')
            immediate = time_text is None
            if planning:
                daily.set_planned_opening(post, L, time_text)
            else:
                post.update(openAt=time_text, opened=immediate, manual=False, open=immediate, openRequest=True)
                for flag in ('draftClosed', 'openExpired', 'resumeOpen', 'resumeScheduled'):
                    post.pop(flag, None)
            if post.get('closedAuto') or not post.get('closeAt'):
                post.update(closeAt=None, closedAuto=False)
                post.pop('closeMode', None)
            post.pop('closeAfterRelief', None)
            if immediate:
                if planning and L.get('standby'):
                    daily.set_prestart_line(eng.d, L['id'], True, settings=eng.S, now=now,
                                            read_history=lambda: S.completed_push7(db, row.attraction_id, row.work_date))
                else:
                    L['active'] = True
        elif body.get('closeAt'):
            at, time_text = scheduled_value(body, 'closeAt')
            if at <= now or at >= rotation_end(eng.d):
                raise ActionError('计划撤岗时间须晚于当前时间且早于轮岗结束')
            if F.scheduled_opening(post) and at <= S.E._m(post['openAt']):
                raise ActionError('撤岗时间须晚于加岗时间')
            post.update(closeAt=time_text, closedAuto=False)
            post.pop('closeAfterRelief', None)
            if close_mode is None:
                post.pop('closeMode', None)
            else:
                post['closeMode'] = close_mode
        elif planning:
            previous = daily.seven_relief_slots(eng.d)
            daily.configure_post(eng.d, {'post': f"{L['id']}#{i}", 'change': 'close'}, now, actor)
            daily.normalize_seven_assignments(eng.d, previous)
            daily.sync_prestart(eng.d)
        else:
            post.pop('resumeOpen', None)
            post.pop('resumeScheduled', None)
            if close_mode is None:
                F.close_post(eng, L, i, now, actor)
            else:
                plan = None
                if close_mode != 'rest':
                    plan = F.closure_plan(eng, L, i, now, close_mode)
                    if body.get('expected_closure') != plan['signature']:
                        raise S.ConfirmationConflict('撤岗顺推路线已变化，请刷新看板后重新确认')
                F.withdraw_post(eng, L, i, now, actor, close_mode, plan)
        detail = {'open': opened, 'position': i + 1,
                  'effective_at': at if opened or body.get('closeAt') else now}
        if cancelled_close is not None:
            detail['cancelled_close_at'] = cancelled_close
        if cancelled_at is not None:
            detail['cancelled_open_at'] = cancelled_at
        eng.h.log('post_create' if act == 'post_create' else 'post_schedule',
                   actor, None, L['id'], post['name'], detail)
    elif act == 'line':
        L = eng.line(body.get('line'))
        from app.rotation import daily as D
        context = {'date': eng.d['date'], 'active': L['active'],
                   'planRevision': D.plan_revision(eng.d) if D.prestart(eng.d, now) else None}
        if body.get('line_context') is not None and body['line_context'] != context:
            raise S.ConfirmationConflict('日期或线路安排已变化，请重新确认开停线')
        active = S.action_boolean(body, 'active')
        if D.prestart(eng.d, now):
            eng.act_line(L['id'], active, now, actor)
        elif active:
            for post in L['posts']:
                F.resume_line_post(post, now)
            L['active'] = True
        elif L['active']:
            if any(post.get('hold') or post.get('mode101') for post in L['posts']):
                raise ActionError('请先解除本线路的定岗')
            for i in range(len(L['posts'])):
                post = L['posts'][i]
                post['resumeOpen'] = bool(post.get('open'))
                post['resumeScheduled'] = F.scheduled_opening(post)
                F.close_post(eng, L, i, now, actor)
            L['active'] = False
        eng.h.log('line_change', actor, None, L['id'], None, {'active': L['active']})
    elif act == 'add_person':
        add_person(db, eng, body, now, actor, add_identity)
    elif act == 'post_hold':
        _, _, post = eng.post(body['line'], body['i'])
        previous = post.get('hold')
        if 'expected_hold' in body and previous != body['expected_hold']:
            raise S.ConfirmationConflict('持续定岗已变化，请刷新看板')
        on = S.action_boolean(body, 'on')
        reason = body.get('reason') or ''
        if not isinstance(reason, str) or len(reason.strip()) > 100:
            raise ActionError('定岗说明须在100字以内')
        eng.act_post_hold(body['line'], body['i'], pid, on, reason.strip(), now, actor)
        if on and not previous and reason.strip():
            screen_messages.stamp(post['hold'], actor)
    elif act == 'rename_post':
        L, _, post = F.locate_post(eng, body.get('post_key'))
        if not post:
            raise S.ConfirmationConflict('岗位已变化，请刷新后重新改名')
        if 'expected_name' in body and body['expected_name'] != post['name']:
            raise S.ConfirmationConflict('岗位名称已变化，请刷新后重新改名')
        if not isinstance(body.get('name'), str):
            raise ActionError('岗位名称须为1至40字')
        name = body['name'].strip()
        if not 1 <= len(name) <= 40 or any(x is not post and x['name'] == name for x in L['posts']):
            raise ActionError('岗位名称无效或重复')
        old = post['name']
        post['name'] = name
        eng.h.log('rename_post', actor, None, L['id'], name, {'key': post['key'], 'from': old, 'to': name})
    elif act == 'post_order':
        update_sort_time = body.get('update_sort_time', False)
        if not isinstance(update_sort_time, bool):
            raise ActionError('是否更新表头轮岗时间必须为布尔值')
        before_heads = F.head_occupants(eng, now)
        for key, line, index in [('source_post_key', body['line'], body['i']),
                                 ('target_post_key', body.get('target_line') or body['line'], body['target_i'])]:
            if key in body and eng.post(line, index)[2].get('key') != body[key]:
                raise S.ConfirmationConflict('岗位顺序已变化，请重新拖拽')
        eng.act_post_order(body['line'], body['i'], body['target_i'], now, actor,
                           swap_mode=body.get('swapMode'), target_lid=body.get('target_line'))
        F.update_manual_sort_times(eng, before_heads, now, actor, update_sort_time and body.get('swapMode') == 'with_people')
    elif act == 'mode101':
        mode101.toggle(eng, S.action_boolean(body, 'on'), now, actor)
    elif act in {'mode101_target', 'mode101_swap'}:
        from app.rotation.commands import configure_mode101
        configure_mode101(eng, body, now, actor)
    elif act == 'set_close':
        clock_value(body.get('close'))
        eng.act_set_close(body['close'], now, actor)
    else:
        raise ActionError('新预排流程不支持此旧任务操作')
    if check_plan:
        daily.check_openings(eng.d, conflicts)
    if planning and act in ('post', 'post_create'):
        daily.sync_prestart(eng.d)
    F.tick(eng, now)
    if act in S.CONFIRMATION_ACTIONS:
        if act not in {'depart', 'rest_to_meal'}:
            eng.P[pid]['confirmationSequence'] = eng.P[pid].get('confirmationSequence', 0) + 1
        p = eng.P[pid]
        L, i = eng.find_post(pid)
        receipt = {'pid': pid, 'action': act, 'status': 'executed', 'token': token,
                   'minute': now, 'date': eng.d['date'], 'state': p['state'],
                   'source': getattr(actor, 'kind', 'manager'), 'readyAt': p.get('readyAt'),
                   'sequence': p.get('confirmationSequence', 0),
                   'line': L['id'] if L else None, 'post': L['posts'][i]['name'] if L else None}
        task = result.pop('task', None)
        route_adjustment = result.pop('route_adjustment', None)
        if route_adjustment is not None:
            receipt['route_adjustment'] = route_adjustment
        if task:
            receipt['task'] = {key: task[key] for key in (
                'status', 'line', 'entryPost', 'kind', 'reason', 'sortAt', 'participatingPosts',
                'pushes', 'instruction', 'instructionParts',
                'opening', 'shiftEndPosts', 'beforePosts', 'afterPosts',
                'routes', 'departures', 'handoffChain', 'openingPosts', 'routeChange',
                'routeSignature', 'openingRoute', 'push7Route') if key in task}
        eng.d.setdefault('confirmations', {})[token] = receipt
        result['result'] = receipt
    eng.d['lastTick'] = now
    S.sync_notices(db, row.attraction_id, eng.d, eng, now)
    S.save_day(db, row, eng.d, ordinary_check_in=act == 'batch_check_in' and F.batch_member(p))
    return result


def snapshot(eng):
    from app.rotation.manual import fingerprint
    return fingerprint(eng.d)


def search_people(db, query):
    from sqlalchemy import or_
    from app.v2_models import Employee, Attraction
    from app.employee_numbers import employee_number
    query = employee_number(str(query or '').strip()[:100])
    if not query:
        return []
    escaped = query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    from app.v2_models import AdminGrant
    rows = (db.query(Employee.employee_no, Employee.name, Attraction.name.label('attraction'))
            .filter(~Employee.id.in_(db.query(AdminGrant.employee_id)))
            .outerjoin(Attraction, Employee.attraction_id == Attraction.id)
            .filter(Employee.is_active.is_(True), or_(Employee.employee_no.like('%' + escaped + '%', escape='\\'),
                                                       Employee.name.like('%' + escaped + '%', escape='\\')))
            .order_by(Employee.employee_no != query, Employee.employee_no).limit(3).all())
    return [{'pid': r.employee_no, 'name': r.name, 'attraction': r.attraction} for r in rows]
