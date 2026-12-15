"""Apply roster changes to the effective opening plan inside the weekly save transaction."""
from app.rotation import daily, engine as E, forecast, service as S


def eligible(person, post, kind, opening, *, planning=True):
    if not person or person['role']!='rotation' or person.get('manualPaused') or person.get('initialPool'):
        return False
    if planning and post.get('closeAt') and person['start'] >= E._m(post['closeAt']):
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
    old_shift = old['start'], old['end']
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
        if old.get('weeklyMark'):
            old.pop('initialPool', None)
            old.pop('initialAway', None)
        old.pop('weeklyMark', None)
        old.update(incoming)
        daily.check_planned_meal(eng, old)
    else:
        old.update(weeklyMark='休息', initialPool='away')
    old['confirmationSequence'] = old.get('confirmationSequence', 0) + 1
    if old_shift != (old['start'],old['end']):
        for field in ('batchCheckedInFor','batchCheckInCorrectionFor','openingReliefTarget'):
            old.pop(field, None)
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
    if unavailable and minute >= old['start']:
        if old['state'] != 'away':
            forecast.pool(eng, pid, 'away', minute, actor, automatic=True)
        old.update(away={'reason': old['weeklyMark'], 'until': None})
    elif weekly_away or old['state'] in ('notyet','excluded','op','done') or outside_shift:
        old['state'] = 'excluded' if old['role']=='excluded' else 'notyet'
        old.update(assign=None, readyAt=None, away=None)


def refresh(db, aid, day, changed, cfg, uid, actor, *, minute, duties=None, restoring=False):
    row=S.day_row(db,aid,day)
    if not row:
        S.do_draft_action(db,aid,actor,{'action':'draft_generate','date':day})
        planned=S.day_row(db,aid,day)
        state=S.day_state(planned)
        state['dailyAutoStart']=True
        S.save_day(db,planned,state)
        workday,now=S.clock_now(cfg)
        if workday==day:
            S.ensure_prearranged_day(db,cfg,aid,day,now)
        return '已生成预排'
    state=S.day_state(row)
    if state.get('rosterUploadId')!=uid or state.get('ruleVersion')!=2:
        raise S.ConfirmationConflict(day+' 原预排使用另一份班表，请先核对并重新生成该日预排')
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
        updated, off=E.roster_people(day,roster,opening,only=changed)
        plan=state['plan']
        old_seats={**plan['seven'], **plan['crew']} if live else {}
        people=state['persons']
        for pid in changed:
            if live:
                update_live_person(eng,pid,updated.get(pid),minute,actor)
                continue
            old=people.get(pid,{})
            person=updated.get(pid)
            if person:
                if old.get('forecastOrder'):
                    person['forecastOrder']=old['forecastOrder']
                if old.get('initialPool') and not old.get('weeklyMark') and not person.get('initialPool'):
                    for field in ('plannedOther','initialPool','initialPoolRemaining','initialAway','manualPaused'):
                        if field in old:
                            person[field]=old[field]
                daily.check_planned_meal(eng, person)
                people[pid]=person
            else:
                people.pop(pid,None)
        state['off']=[p for p in state['off'] if p['pid'] not in changed]+[p for p in off if p['pid'] not in people]
        vacancies={}
        # Unfilled weekly vacancies refer to stable post keys, so a later manual reorder is safe.
        unresolved=set(state.get('weeklyVacancies',[]))
        for line in state['lines']:
            for i,post in enumerate(line['posts']):
                key=f"{line['id']}#{i}"
                if post.get('key') in unresolved and not post.get('draftClosed') and not line.get('standby') and key not in plan['seven'] and key not in plan['crew']:
                    vacancies[key]='seven' if post.get('seven') else 'crew'
        for kind in ('seven','crew'):
            for key,pid in list(plan[kind].items()):
                if pid not in changed:
                    continue
                line,i,_=daily.slot(state,key)
                post=line['posts'][i]
                if pid not in updated or not eligible(people.get(pid),post,kind,opening,planning=planning):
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
            choices=[p for p in people.values() if p['pid'] not in used and eligible(p,post,kind,opening,planning=planning)]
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
    prepare(db, state)
    skipped = sync_duties(db, state, duties or {}, restoring=restoring)
    if changed:
        plan['lost']=[pid for pid in plan.get('lost',[]) if pid not in changed or (
            pid in updated and updated[pid]['role']=='rotation' and not updated[pid].get('initialPool')
            and updated[pid]['start']>=720 and updated[pid]['end']-updated[pid]['start']>settings['mealThreshold'])]
        forecast.initialize(eng)
        bindings=forecast.opening_push7_candidates(eng,planned=True)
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
