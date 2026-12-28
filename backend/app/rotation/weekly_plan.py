"""Apply roster changes to the effective opening plan inside the weekly save transaction."""
from app.rotation import daily, engine as E, forecast, service as S
from app.rotation.roster import classify, shift_end


def weekly_people(state, roster, previous_cells, opening):
    """合并周表实际改动。比较周表保存前后，不拿每日班表的人工值当成周表旧值。"""
    from app.rotation.opening_op import active_tr
    day = state['date']
    old_times = {pid: (p['start'], p['end']) for pid in previous_cells if (p := state['persons'].get(pid))}
    # 按每日班表实际起班时刻识别默认 OP，避免把因改班自动进入 OP 的人员永久固定。
    previous, _ = E.roster_people(day, {**roster, 'weekly': previous_cells}, opening,
                                  only=previous_cells, shift_times=old_times)
    times = {}
    for pid, before in previous.items():
        old = state['persons'].get(pid)
        if not old:
            continue
        # 旧班表没有人工角色标记，保留与原班次默认角色不一致的指定角色。
        # 已完成 OP 属于运行状态，不能把它当作主管选择的角色。
        if not old.get('opCompleted'):
            if old['role'] != before['role']:
                state.setdefault('manualRoles', {})[pid] = old['role']
            elif (before['role'] != 'excluded' and not before.get('initialPool')
                  and state.get('manualRoles', {}).get(pid, old['role']) != old['role']):
                # 指定角色后又在日表改了起班时间，以最新生效的角色为准。
                state['manualRoles'].pop(pid)
        old_shift = previous_cells[pid]['shift']
        new_shift = roster['weekly'][pid]['shift']
        if new_shift == old_shift:
            times[pid] = old_times[pid]
            continue
        prior, after = classify(old_shift), classify(new_shift)
        if after['kind'] == 'off':
            continue
        start = old['start']
        if prior['start'] != after['start']:
            start = (start // S.DAY_END) * S.DAY_END + after['start']
        end = old['end'] if prior['end'] % S.DAY_END == after['end'] % S.DAY_END else after['end']
        times[pid] = start, shift_end(start, end % S.DAY_END)

    updated, off = E.roster_people(day, roster, opening, only=previous_cells, shift_times=times)
    for pid, person in updated.items():
        old = state['persons'].get(pid, {})
        role = state.get('manualRoles', {}).get(pid)
        if old.get('opCompleted') and not active_tr(old):
            person['role'] = old['role']
        elif role is not None and (person['role'] != 'excluded' or previous.get(pid, {}).get('role') == 'excluded'):
            person['role'] = role
        if old and pid in previous:
            # 单改班时不能撤销主管在预排中已做的回圈或手动上岗。
            if (previous[pid].get('initialPool') == person.get('initialPool') == 'away'
                    and previous[pid].get('weeklyMark') == person.get('weeklyMark')
                    and old.get('state') in (None, 'notyet') and old.get('initialPool') != 'away'):
                person.pop('initialPool')
            for field in ('name', 'type', 'mark', 'note', 'tags', 'label', 'absences'):
                if field in old and previous[pid].get(field) == person.get(field):
                    person[field] = old[field]
    return updated, off


def eligible(person, post, kind, opening, *, planning=True):
    if (not person or person['role']!='rotation' or person.get('manualPaused')
            or person.get('initialPool') or person.get('plannedOther')):
        return False
    if (planning or person.get('state') == 'notyet') and E.closes_by_start(post, person['start']):
        return False
    if kind == 'seven':
        return E.seven_crew_candidate(person) and E._m(post.get('openAt'), 420) <= 420
    if post.get('openAt'):
        at = E._m(post['openAt'])
        if planning:
            return daily.opens_by_shift(at, person) and not any(
                a['start'] <= person['start'] < a['end'] for a in (person.get('absences') or ()))
        return person['start']<=at<person['end'] and not any(a['start']<=at<a['end'] for a in person.get('absences',[]))
    return E.opening_crew_candidate(person, opening)


def update_live_person(eng, pid, incoming, minute, actor):
    """Merge the roster fields without replacing physical position, counters or receipts."""
    old = eng.P.get(pid)
    if old is None:
        if incoming:
            eng.initialize_participant(incoming)
            eng.P[pid] = incoming
        return
    if incoming is None and old['state'] not in ('onpost','exception'):
        forecast.remove(eng, old, minute)
        eng.P.pop(pid)
        return
    if incoming and incoming.get('role') != 'op':
        from app.rotation.opening_op import release_tr
        release_tr(old)
    old_start = old['start']
    weekly_away = old.get('weeklyMark') and (old.get('initialPool') == 'away' or old['state'] == 'away'
                                             or old.get('weeklyExitRequested'))
    if old.pop('weeklyExitRequested', False):
        old.pop('requestedExit', None)
        old.pop('requestedAway', None)
    if incoming:
        old_absences = old.get('absences', [])
        for absence in incoming['absences']:
            if any(a.get('done') and all(a.get(k)==absence.get(k) for k in ('start','end','label')) for a in old_absences):
                absence['done'] = True
        if old.get('weeklyMark') and old.get('initialPool') == 'away' and not old.get('initialAway'):
            old.pop('initialPool', None)
            old.pop('initialAway', None)
        old.pop('weeklyMark', None)
        old.update(incoming)
        daily.check_planned_meal(eng, old)
    else:
        old.update(weeklyMark='休息', initialPool='away')
    daily.update_shift_confirmation(old, old_start)
    if old_start != old['start']:
        old.pop('openingReliefTarget', None)
    unavailable = not incoming or incoming.get('initialPool') == 'away'
    outside_shift = not old['start'] <= minute < old['end']
    if old['state'] == 'onpost':
        if unavailable or outside_shift or old['role'] == 'excluded':
            old.update(requestedExit='out', weeklyExitRequested=True)
            old.pop('requestedAway', None)
            old.pop('requestedSickId', None)
            until=old['start'] if minute<old['start'] else old['end']
            if until>minute:
                old['absences'].insert(0,{'start':minute,'end':until,'label':old.get('weeklyMark') or '班次调整'})
        return
    if old['state'] == 'exception':
        return
    if unavailable and minute >= old['start'] and old['role'] != 'excluded':
        if old['state'] != 'away':
            forecast.pool(eng, pid, 'away', minute, actor, automatic=True)
        old.update(away={'reason': old['weeklyMark'], 'until': None})
    elif weekly_away or old['state'] in ('notyet','excluded','op','done') or outside_shift:
        old['state'] = 'excluded' if old['role']=='excluded' else 'notyet'
        old.update(assign=None, readyAt=None, away=None)


def pending_vacancies(state):
    """待补只跟随尚未处理的空岗。旧记录没有人工清空痕迹，不能据此自动补人。"""
    if not state.get('weeklyVacanciesTracked') or not state.get('weeklyVacancies'):
        return
    unresolved = set(state['weeklyVacancies'])
    plan = state['plan']
    for line in state['lines']:
        if line.get('standby'):
            continue
        for i, post in enumerate(line['posts']):
            if post.get('key') not in unresolved or post.get('draftClosed'):
                continue
            slot = f"{line['id']}#{i}"
            if slot not in plan['seven'] and slot not in plan['crew']:
                yield post['key'], slot, 'seven' if post.get('seven') else 'crew'


def refresh(db, aid, day, changed, cfg, uid, actor, *, minute, duties=None, restoring=False):
    row=S.day_row(db,aid,day)
    if not row:
        S.do_draft_action(db,aid,actor,{'action':'draft_generate','date':day})
        planned=S.day_row(db,aid,day)
        state=S.day_state(planned)
        state['dailyAutoStart']=True
        S.save_generated_draft(db,planned,state)
        workday,now=S.clock_now(cfg)
        if workday==day:
            S.ensure_prearranged_day(db,cfg,aid,day,now)
        return '已生成预排'
    state=S.day_state(row)
    if state.get('rosterUploadId')!=uid or state.get('ruleVersion')!=2:
        raise S.ConfirmationConflict(day+' 原预排使用另一份班表，请先核对并重新生成该日预排')
    if row.status == 'draft' and day >= S.clock_now(cfg)[0]:
        S.upgrade_initial_posts(db, cfg, row, state)
    settings=S.settings_of(cfg)
    live=row.status=='live'
    if live:
        if state.get('lastTick', 0) > minute:
            raise S.ConfirmationConflict(day+' 已有更晚的现场记录，请核对模拟时间')
        S.advance(db,cfg,row,state,minute)
    eng=E.Engine(state,settings,S.DbHooks(db,aid,day))
    eng.h.now=minute
    from app.rotation.opening_op import prepare, sync_duties
    if changed:
        planning = not live or daily.prestart(state, minute)
        opening=E._m(settings['lineOpenAt'])
        roster=S.roster_for(db,aid,day)
        minutes=S.week_minutes(db,aid,day)
        updated, off=weekly_people(state,roster,changed,opening)
        plan=state['plan']
        # 只保留尚未指定接替者的原目标，不把推荐候选写回人工留空的位置。
        unassigned = (set(daily.push7_target_slots(state).values()) - set(plan['push7Targets'].values())
                      if 'push7Targets' in plan else set())
        old_seats={**plan['seven'], **plan['crew']} if live else {}
        people=state['persons']
        priorities = E.seven_post_priorities(state['lines'])
        early_slots = {f'{lid}#{i}' for _, lid, i in E.open_seven_slots(state['lines'])}
        # Explicit morning assignments survive a roster sync. A newly changed
        # shift or a replacement must satisfy the same rule as initial seating.
        existing_early = {pid for pid in changed if people.get(pid, {}).get('start') == 420}
        for pid in changed:
            if live:
                update_live_person(eng,pid,updated.get(pid),minute,actor)
                continue
            old=people.get(pid,{})
            person=updated.get(pid)
            if person:
                if old.pop('weeklyMark', None) and old.get('initialPool') == 'away' and not old.get('initialAway'):
                    old.pop('initialPool')
                old.update(person)
                daily.check_planned_meal(eng, old)
                people[pid]=old
            else:
                people.pop(pid,None)
        state['off']=[p for p in state['off'] if p['pid'] not in changed]+[p for p in off if p['pid'] not in people]
        vacancies = {slot: kind for _, slot, kind in pending_vacancies(state)}
        for kind in ('seven','crew'):
            for key,pid in list(plan[kind].items()):
                if pid not in changed:
                    continue
                line,i,_=daily.slot(state,key)
                post=line['posts'][i]
                new_early_crew = (kind == 'crew' and pid not in existing_early
                                  and pid in updated and not E.automatic_crew_allowed(updated[pid], priorities))
                if new_early_crew or pid not in updated or not eligible(people.get(pid),post,kind,opening,planning=planning):
                    plan[kind].pop(key)
                    if (post.get('draftHold') or {}).get('pid')==pid:
                        post.pop('draftHold')
                    vacancies[key]=kind
        used=set(plan['seven'].values())|set(plan['crew'].values())
        if live:
            used.update(p['pid'] for p in people.values() if p['state'] != 'notyet')
        unresolved=[]
        for key,kind in sorted(vacancies.items(),key=lambda item:item[1]!='seven'):
            line,i,_=daily.slot(state,key)
            post=line['posts'][i]
            # OP may already be working at 05:00. The 07:00 / 07:15 vacancy
            # still belongs to the opening plan, even when prestart() is false.
            choices=[]
            for p in people.values():
                if p['pid'] in used:
                    continue
                target_kind = kind
                if kind == 'crew' and not E.automatic_crew_allowed(p, priorities):
                    # A genuine 7am slot may have been covered by 07:15 staff
                    # when the original roster did not have four early workers.
                    if key not in early_slots:
                        continue
                    target_kind = 'seven'
                if eligible(p,post,target_kind,opening,planning=planning):
                    choices.append(p)
            if not choices:
                unresolved.append(post['key'])
                continue
            candidate=min(choices,key=lambda p:(p['pid'] in plan['push7'], p['start']!=420,
                                                E.crew_rank(p,line['id'],minutes),p['pid']))
            pid=candidate['pid']
            used.add(pid)
            assign_as='seven' if post.get('seven') and candidate['start']==420 else kind
            plan[assign_as][key]=pid
        state['weeklyVacancies']=unresolved
        state['weeklyVacanciesTracked']=True
    prepare(db, state)
    skipped = sync_duties(db, state, duties or {}, restoring=restoring)
    if changed:
        plan['lost']=[pid for pid in plan.get('lost',[]) if pid not in changed or (
            pid in updated and updated[pid]['role']=='rotation' and not updated[pid].get('initialPool')
            and updated[pid]['start']>=720 and updated[pid]['end']-updated[pid]['start']>settings['mealThreshold'])]
        forecast.initialize(eng)
        bindings=forecast.opening_push7_candidates(eng,planned=True,skip_targets=unassigned)
        plan.update(push7=list(bindings),push7Targets=bindings)
        daily.validate_plan(state)
    snapshot_saved=False
    if live:
        if changed:
            for line in state['lines']:
                for i, post in enumerate(line['posts']):
                    occupant=people.get(post.get('occ'), {})
                    if occupant.get('state')=='onpost':
                        continue
                    key=f"{line['id']}#{i}"
                    pid=plan['seven'].get(key) or plan['crew'].get(key)
                    if pid != old_seats.get(key):
                        post['occ']=pid if pid and people[pid]['state']=='notyet' and line['active'] and post['open'] else None
        forecast.tick(eng,minute)
        S.sync_notices(db,aid,state,eng,minute)
        if changed:
            S.write_lost_property_duties(db,aid,day,plan)
        if state.get('dailyOpening'):
            snapshot=daily.capture_snapshot(db,aid,state,settings,minute)
            db.flush()
            state['weeklyPlanSnapshotId']=snapshot.id
            snapshot_saved=True
    S.save_day(db,row,state,notify=not snapshot_saved)
    if snapshot_saved:
        S.mark_changed(db)
    result = f'补位 {len(vacancies)-len(unresolved)} 岗，待补 {len(unresolved)} 岗' if changed else '已同步早班标记'
    if skipped:
        result = (result+'；' if changed else '') + f'现场状态或资格已变，{len(skipped)} 人未同步标记'
    return result
