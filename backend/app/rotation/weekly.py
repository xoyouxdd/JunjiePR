"""Editable weekly rosters. Only the formal manager endpoints acquire a lease or write versions."""
import json
import re
import secrets
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy.orm import defer
from app.database.connection import reserve_writer
from app.rotation import opening_op, service as S
from app.rotation.models import WeeklyEdition, WeeklyLease, WeeklyDayProjection
from app.rotation.namespace import tables_for
from app.rotation.roster import SICK_LEAVE_RE, WEEKLY_NON_SHIFT_MARKERS, classify, weekly_shift_match

LEASE_SECONDS = 120
EMPTY = dict(shift='', mark='', reason='', note='', **{'from': '', 'until': ''})
SYNC_CUTOFF = 6 * 60 + 30


def sync_window(day, clock):
    workday, minute = clock
    offset, local_minute = divmod(minute, 1440)
    today = (date.fromisoformat(workday) + timedelta(days=int(offset))).isoformat()
    return day > today or (day == today and local_minute < SYNC_CUTOFF)


def anchor_for(upload, day):
    first = date.fromisoformat(upload.start_date)
    offset = (date.fromisoformat(day) - first).days
    return (first + timedelta(days=7 * (offset // 7))).isoformat()


def editions(db, uid, anchor):
    return db.query(WeeklyEdition).filter_by(upload_id=uid, anchor=anchor)


def overrides_for_day(db, upload, day):
    row = db.query(WeeklyDayProjection.cells).filter_by(upload_id=upload.id,work_date=day).first()
    return json.loads(row.cells) if row else {}


def imported_cell(raw):
    value = (raw or '').strip()
    shift = weekly_shift_match(value)
    label = classify(value).get('label')
    mark = label if label in ('病假', '放休') else ''
    if mark:
        value = (SICK_LEAVE_RE.sub('', value).replace('放休', '').strip() if shift else '')
    return {**EMPTY, 'shift': value, 'mark': mark}


def allocate(db, day, cells, requests=None):
    """Use the engine's eligibility and numbering rules without creating a draft."""
    roster = {'days': {day: {pid: c['shift'] for pid,c in cells.items()}}, 'people': {}, 'weekly': cells}
    people, _ = S.E.roster_people(day, roster, 0)
    state = {'date': day, 'persons': people}
    opening_op.seed(state, cells)
    opening_op.prepare(db, state)
    for pid, duty in (requests or {}).items():
        if duty == '' and pid not in state['openingOp']:
            # Leaving the early shift has already cleared the label.
            continue
        opening_op.adjust(db, state, pid, duty)
    for pid, cell in cells.items():
        cell.pop('opDuty', None)
        cell.pop('opCleared', None)
        if pid in state['openingOp']:
            cell['opDuty'] = state['openingOp'][pid]
            if pid in state.get('openingCleared', []):
                cell['opCleared'] = '1'


def initialize_duties(db, upload, parsed, dates):
    weeks = defaultdict(dict)
    for day in dates:
        cells = {pid: imported_cell((raw or '')[:255]) for pid, raw in parsed['days'][day].items()}
        allocate(db, day, cells)
        early = {pid:c for pid,c in cells.items() if 'opDuty' in c}
        if early:
            weeks[anchor_for(upload, day)][day] = early
            db.add(WeeklyDayProjection(upload_id=upload.id, work_date=day, cells=S._dumps(early)))
    for anchor, overlay in weeks.items():
        db.add(WeeklyEdition(upload_id=upload.id, anchor=anchor, revision=1, author=upload.uploaded_by_name,
                             cells=S._dumps(overlay), changes='[]'))


def hydrate(db, baseline, overlay):
    # Also support imports and saved versions predating the OP fields.
    days = defaultdict(dict)
    for (day,pid), cell in baseline.items():
        days[day][pid] = dict(overlay.get(day, {}).get(pid, cell))
    for day, cells in days.items():
        if not any('opDuty' in c for c in cells.values()):
            allocate(db, day, cells)
            for pid,c in cells.items():
                if 'opDuty' in c:
                    overlay.setdefault(day, {})[pid] = c


def catalog(db, aid):
    Upload = tables_for(db).RotationRosterUpload
    items = {}
    for row in db.query(Upload).filter_by(attraction_id=aid, scope='week').order_by(Upload.id.desc()):
        start, end = map(date.fromisoformat, (row.start_date, row.end_date))
        while start <= end:
            anchor = start.isoformat()
            items.setdefault(anchor, dict(anchor=anchor, end=min(start+timedelta(days=6), end).isoformat(),
                                          upload=row.id, file=row.file_name))
            start += timedelta(days=7)
    return sorted(items.values(), key=lambda x: x['anchor'], reverse=True)


def source(db, aid, anchor, uid=None):
    item = next((v for v in catalog(db, aid) if v['anchor']==anchor), None)
    if not item or uid is not None and uid != item['upload']:
        raise S.ConfirmationConflict('周表已重新导入，请重新打开')
    return item


def check_import_lock(db, aid, dates):
    upload = tables_for(db).RotationRosterUpload
    leases = db.query(WeeklyLease).join(upload, upload.id==WeeklyLease.upload_id).filter(
        upload.attraction_id==aid, WeeklyLease.expires>datetime.now()).all()
    for lease in leases:
        end = (date.fromisoformat(lease.anchor)+timedelta(days=6)).isoformat()
        if any(lease.anchor<=day<=end for day in dates):
            raise S.ConfirmationConflict(f'{lease.owner} 正在维护 {lease.anchor} 的周表，请稍后导入')


def status(db, aid, anchor):
    item = source(db,aid,anchor)
    uid = item['upload']
    rev = editions(db,uid,anchor).with_entities(WeeklyEdition.revision).order_by(WeeklyEdition.revision.desc()).first()
    lock = db.query(WeeklyLease).filter_by(upload_id=uid,anchor=anchor).first()
    return {'upload':uid,'revision':rev[0] if rev else 1,
            'owner':lock.owner if lock and lock.expires>datetime.now() else ''}


def entries(db, item):
    Entry = tables_for(db).RotationRosterEntry
    return db.query(Entry).filter(Entry.upload_id==item['upload'], Entry.work_date>=item['anchor'],
                                  Entry.work_date<=item['end']).order_by(Entry.employee_no, Entry.work_date).all()


def read(db, aid, anchor):
    item = source(db, aid, anchor)
    uid = item['upload']
    versions = editions(db, uid, anchor).options(defer(WeeklyEdition.cells)).order_by(WeeklyEdition.revision.desc()).all()
    overlay = json.loads(versions[0].cells) if versions else {}
    people = {}
    rows = entries(db, item)
    hydrate(db, {(r.work_date,r.employee_no):imported_cell(r.cell_raw) for r in rows}, overlay)
    for row in rows:
        p = people.setdefault(row.employee_no, {'name': row.name, 'type': row.person_type or '', 'cells': {}})
        p['cells'][row.work_date] = overlay.get(row.work_date, {}).get(row.employee_no, imported_cell(row.cell_raw))
    lease = db.query(WeeklyLease).filter_by(upload_id=uid, anchor=anchor).first()
    upload = db.get(tables_for(db).RotationRosterUpload, uid)
    history = [dict(revision=v.revision, author=v.author, time=v.created_at.isoformat(timespec='seconds'),
                    changes=json.loads(v.changes)) for v in versions]
    if len(history)<100 and (not history or history[-1]['revision']==2):
        history.append(dict(revision=1, author=upload.uploaded_by_name, time=upload.created_at.isoformat(timespec='seconds'), changes=[]))
    return {**item, 'people': people, 'revision': versions[0].revision if versions else 1, 'history': history,
            'owner': lease.owner if lease and lease.expires>datetime.now() else ''}


def validate(value):
    if not isinstance(value, dict) or set(value)!=set(EMPTY) or any(not isinstance(v,str) for v in value.values()):
        raise S.ActionError('周班表单元格无效')
    c = {k:v.strip() for k,v in value.items()}
    if max(map(len,c.values()))>255 or c['mark'] not in ('','病假','放休','出圈'):
        raise S.ActionError('标记或内容长度无效')
    if c['shift'] and not weekly_shift_match(c['shift']) and c['shift'].casefold() not in WEEKLY_NON_SHIFT_MARKERS:
        raise S.ActionError('无法识别班次 '+c['shift'])
    if c['mark']=='出圈':
        if not c['reason'] or c['until'] and not c['from']:
            raise S.ActionError('请填写出圈事由和开始时间')
        for t in (c['from'], c['until']):
            if t and not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', t):
                raise S.ActionError('出圈时间格式无效')
        if c['from'] and c['from']==c['until']:
            raise S.ActionError('出圈起止时间不能相同')
    else:
        c.update(reason='', **{'from':'','until':''})
    return c


def day_notes(db, aid, day):
    upload = S.display_roster_upload(db, aid, day)
    if not upload:
        return {'items': [], 'upload': None, 'revision': 1}
    latest = (editions(db, upload.id, anchor_for(upload, day)).order_by(WeeklyEdition.revision.desc()).first()
              if upload.scope == 'week' else None)
    cells = overrides_for_day(db, upload, day) if upload.scope == 'week' else {}
    entry = tables_for(db).RotationRosterEntry
    rows = db.query(entry.employee_no, entry.name, entry.name_remark).filter_by(upload_id=upload.id, work_date=day)
    items = [dict(pid=no, name=name, kind=kind, text=value) for no,name,remark in rows.order_by(entry.employee_no)
             for kind,value in [('import',remark), ('weekly',cells.get(no,{}).get('note'))] if value]
    return {'items': items, 'upload': upload.id, 'revision': latest.revision if latest else 1}


def delete_note(db, aid, day, body, user, actor):
    upload = S.display_roster_upload(db, aid, day)
    if not upload or upload.id != body.get('upload'):
        raise S.ConfirmationConflict('当日班表已更新，请刷新备注')
    pid, value = body.get('pid'), body.get('text')
    if not isinstance(pid,str) or not isinstance(value,str) or not value.strip():
        raise S.ActionError('请选择一条当日备注')
    kind = body.get('kind')
    if kind not in ('weekly', 'import'):
        raise S.ActionError('未知备注来源')
    with S.runtime_for(db).lock:
        reserve_writer(db)
        with S.transaction(db):
            effective = S.display_roster_upload(db,aid,day)
            if not effective or effective.id != body['upload']:
                raise S.ConfirmationConflict('当日班表已更新')
            if effective.scope == 'week':
                check_import_lock(db,aid,[day])
            if kind == 'weekly':
                if day_notes(db, aid, day)['revision'] != body.get('revision'):
                    raise S.ConfirmationConflict('备注已变化，请刷新')
                projection = db.query(WeeklyDayProjection).filter_by(upload_id=effective.id,work_date=day).one_or_none()
                cells = json.loads(projection.cells) if projection else {}
                if cells.get(pid, {}).get('note') != value:
                    raise S.ConfirmationConflict('备注已变化，请刷新')
                if sync_window(day, S.clock_now(S.load_config(db,aid))) and effective == S.roster_upload_for(db,aid,day):
                    action(db, aid, anchor_for(upload,day), {'action':'save','upload':upload.id,'revision':body['revision']},
                           user, actor, single_note={'day':day,'pid':pid,'text':value})
                cells[pid]['note'] = ''
                projection.cells = S._dumps(cells)
            else:
                entry = tables_for(db).RotationRosterEntry
                row = db.query(entry).filter_by(upload_id=effective.id, work_date=day, employee_no=pid).one_or_none()
                if not row or row.name_remark != value:
                    raise S.ConfirmationConflict('备注已变化，请刷新')
                row.name_remark = ''
            hooks = S.DbHooks(db,aid,day)
            _,hooks.now=S.clock_now(S.load_config(db,aid))
            hooks.log('delete_day_note',actor,pid,None,None,{'source':kind,'note':value})
            S.mark_changed(db)
            return {'ok':True}


def action(db, aid, anchor, body, user, actor, *, authorize=None, single_note=None):
    with S.runtime_for(db).lock:
        if single_note is None:  # delete_note already holds the transaction and writer reservation.
            reserve_writer(db)
        with S.transaction(db):
            if authorize:
                authorize()
            item = source(db, aid, anchor, body.get('upload'))
            uid = item['upload']
            latest = editions(db, uid, anchor).order_by(WeeklyEdition.revision.desc()).first()
            revision = latest.revision if latest else 1
            lease = db.query(WeeklyLease).filter_by(upload_id=uid, anchor=anchor).first()
            now = datetime.now()
            cmd = body.get('action')
            if cmd=='lock':
                if lease and lease.expires>now:
                    raise S.ConfirmationConflict(lease.owner+' 正在维护')
                if body.get('revision')!=revision:
                    raise S.ConfirmationConflict('周表已更新，请刷新')
                if not lease:
                    lease = WeeklyLease(upload_id=uid, anchor=anchor)
                    db.add(lease)
                lease.owner_id, lease.owner, lease.token = user.id, user.name, secrets.token_urlsafe(32)
                lease.expires = now+timedelta(seconds=LEASE_SECONDS)
                return {'token':lease.token}
            if single_note is not None:
                if lease and lease.expires > now:
                    raise S.ConfirmationConflict(lease.owner+' 正在维护本周，请稍后删除备注')
                effective = S.roster_upload_for(db, aid, single_note['day'])
                if not effective or effective.id != uid:
                    raise S.ConfirmationConflict('当日班表已更新，请重新打开备注')
            elif not lease or lease.expires<=now or lease.owner_id!=user.id or not secrets.compare_digest(lease.token,str(body.get('token',''))):
                raise S.ConfirmationConflict('维护锁已失效，请重新打开周班表')
            if cmd=='renew':
                lease.expires = now+timedelta(seconds=LEASE_SECONDS)
                return {'ok':True}
            if cmd=='release':
                db.delete(lease)
                return {'ok':True}
            if cmd!='save' or revision!=body.get('revision'):
                raise S.ConfirmationConflict('周班表版本已变化')
            overlay = json.loads(latest.cells) if latest else {}
            baseline = {(r.work_date,r.employee_no):imported_cell(r.cell_raw) for r in entries(db,item)}
            hydrate(db, baseline, overlay)
            changes = body.get('changes')
            if single_note is not None:
                day, pid = single_note['day'], single_note['pid']
                cell = overlay.get(day, {}).get(pid, {})
                if not cell.get('note') or cell['note'] != single_note['text']:
                    raise S.ConfirmationConflict('备注已变化，请刷新')
                changes = [dict(day=day, pid=pid, cell={**cell, 'note':''})]
            restore = body.get('restore')
            if restore is not None:
                previous = editions(db,uid,anchor).filter_by(revision=restore).first()
                if not previous and not (restore==1 and revision<=100):
                    raise S.ActionError('该版本已过期')
                old = json.loads(previous.cells) if previous else {}
                hydrate(db, baseline, old)
                changes = [dict(day=d,pid=p,cell=old.get(d,{}).get(p,c)) for (d,p),c in baseline.items()]
            if not isinstance(changes,list) or len(changes)>len(baseline):
                raise S.ActionError('修改范围无效')
            seen, log, affected = set(), [], defaultdict(dict)
            requests = defaultdict(dict)
            duty_changes = defaultdict(dict)
            pending = defaultdict(dict)
            for change in changes:
                if not isinstance(change,dict):
                    raise S.ActionError('修改格式无效')
                key = day, pid = change.get('day'), change.get('pid')
                if not isinstance(day,str) or not isinstance(pid,str) or key not in baseline or key in seen:
                    raise S.ActionError('日期或工号不在周表中，或重复提交')
                seen.add(key)
                before = overlay.get(day,{}).get(pid,baseline[key])
                raw = change.get('cell')
                if raw == before:
                    continue
                if not isinstance(raw, dict):
                    raise S.ActionError('周班表单元格无效')
                base = {k:v for k,v in raw.items() if k not in ('opDuty','opCleared')}
                try:
                    after = validate(base) if base != {k:before[k] for k in EMPTY} else dict(base)
                except S.ActionError as exc:
                    raise S.ActionError(f'{day} · {pid} · {exc}') from exc
                source_cell = raw if restore is not None else before
                for field in ('opDuty','opCleared'):
                    if field in source_cell:
                        after[field] = source_cell[field]
                if restore is None and 'opDuty' in raw and (
                        raw['opDuty'] != before.get('opDuty') or
                        (not raw['opDuty'] and raw.get('opCleared') == '1' and not before.get('opCleared'))):
                    requests[day][pid] = raw['opDuty']
                pending[day][pid] = after
            for day, edits in pending.items():
                cells = {p:dict(overlay.get(d,{}).get(p,c)) for (d,p),c in baseline.items() if d == day}
                cells.update(edits)
                if restore is None:
                    allocate(db, day, cells, requests[day])
                for pid, after in cells.items():
                    before = overlay.get(day,{}).get(pid,baseline[day,pid])
                    if before == after:
                        continue
                    log.append(dict(day=day,pid=pid,before=before,after=after))
                    overlay.setdefault(day,{})[pid]=after
                    if any(before[k]!=after[k] for k in EMPTY if k!='note'):
                        # 每日班表可能另有人工调整，保存及恢复都按本次周表的前后差异合并。
                        affected[day][pid] = before
                    # Ordinary swaps are replayed once against the day's actual occupants.
                    # A restored empty slot can mean either unassigned or manually cancelled.
                    if 'opDuty' in after and (restore is not None or pid in requests[day]) and any(
                            before.get(k) != after.get(k) for k in ('opDuty', 'opCleared')):
                        duty_changes[day][pid] = (after['opDuty'], bool(after.get('opCleared')))
            if not log:
                raise S.ActionError('没有需要保存的修改')
            db.add(WeeklyEdition(upload_id=uid,anchor=anchor,revision=revision+1,author=f'{user.name}（{user.employee.employee_no}）',
                                 cells=S._dumps(overlay),changes=S._dumps(log)))
            editions(db,uid,anchor).filter(WeeklyEdition.revision<=revision-99).delete(synchronize_session=False)
            db.flush()
            from app.rotation.weekly_plan import refresh
            cfg=S.load_config(db,aid)
            today,minute=S.clock_now(cfg)
            results={}
            for day in sorted({x['day'] for x in log}):
                if not sync_window(day, (today,minute)):
                    results[day]='已过 06:30 同步截止，仅更新周表'
                    continue
                upload=S.roster_upload_for(db,aid,day)
                if not upload or upload.id!=uid:
                    results[day]='独立日表或更新的导入优先'
                    continue
                projection=db.query(WeeklyDayProjection).filter_by(upload_id=uid,work_date=day).first()
                cells=overlay[day]
                row=S.day_row(db,aid,day)
                if row and row.status=='ended':
                    results[day]='已收班，仅更新周表'
                    continue
                if row and row.status=='live' and json.loads(row.state_json).get('rosterUploadId')!=uid:
                    results[day]='当天已启用另一份班表，仅更新周表'
                    continue
                if not projection:
                    projection=WeeklyDayProjection(upload_id=uid,work_date=day)
                    db.add(projection)
                projection.cells=S._dumps(cells)
                db.flush()
                results[day]=(refresh(db,aid,day,affected[day],cfg,uid,actor,minute=minute % 1440,
                                      duties=duty_changes[day], restoring=restore is not None)
                              if affected.get(day) or duty_changes[day] else '已同步备注')
            hooks=S.DbHooks(db,aid,today)
            hooks.now=minute
            hooks.log('weekly_save',actor,None,None,None,{'week':anchor,'revision':revision+1,'changes':len(log),'restored':restore,'days':results})
            if lease:
                db.delete(lease)
            S.mark_changed(db)
            return {'revision':revision+1,'days':results}
