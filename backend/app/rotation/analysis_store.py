"""Build compact daily facts from committed evidence, outside the live scheduler."""
import base64
import json
import logging
import math
import threading
import zlib

from sqlalchemy import func
from sqlalchemy.dialects.sqlite import insert

from app.rotation.namespace import tables_for
from app.rotation.review import positions, seconds

SCHEMA = 2
logger = logging.getLogger(__name__)


def number(value):
    return isinstance(value, (float, int)) and math.isfinite(value) and value >= 0


def shift_of(pair):
    if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(map(number, pair)):
        return ''
    def fmt(t):
        return f'{int(t)//60%24:02}:{int(t)%60:02}'
    return fmt(pair[0]) + '–' + ('次日' if pair[1] >= 1440 else '') + fmt(pair[1])


def metadata(db, aid, start, end):
    """Sign each workday with the day revision and append-only source identities."""
    T = tables_for(db)
    days = {}
    Day = T.RotationDay
    for d, status, version in db.query(Day.work_date, Day.status, Day.version).filter(
            Day.attraction_id == aid, Day.work_date.between(start, end)):
        if status != 'draft':
            days[d] = [status, version]
    for model, kind in ((T.RotationSnapshot, 's'), (T.RotationEvent, 'e')):
        for d, last, count in db.query(model.work_date, func.max(model.id), func.count()).filter(
                model.attraction_id == aid, model.work_date.between(start, end)).group_by(model.work_date):
            days.setdefault(d, ['archive', 0]).extend([kind, last, count])
    return {d: (v[0], '/'.join(map(str, [SCHEMA, *v]))) for d, v in days.items()}


def _frames(db, aid, date, data):
    T = tables_for(db)
    snap = T.RotationSnapshot
    query = db.query(snap.id, snap.minute, snap.payload).filter_by(
        attraction_id=aid, work_date=date).order_by(snap.minute, snap.id).yield_per(24)
    last_id = 0
    for sid, minute, raw in query:
        try:
            if sid < last_id:
                data['rewind'] = True
            last_id = sid
            state = json.loads(zlib.decompress(base64.b64decode(raw)))['state']
            if state['date'] != date or state['status'] not in ('live','ended'):
                raise ValueError('invalid state')
            lanes = positions(state, minute)
            at = seconds(minute)
            if not all(isinstance(p, dict) and 'state' in p for p in state['persons'].values()):
                raise ValueError('invalid employee')
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, zlib.error):
            data['damaged'] = True
            yield None
            continue
        data['hasSnapshots'] = True
        yield at, state, lanes


def _reduce_frames(db, aid, date, data):
    # Track transitions in one pass; never retain all full snapshots of a day.
    work, rest, prior_lines, previous, reports = {}, {}, {}, {}, {}
    rows, spans = data['rows'], data['spans']
    previous_at = None
    last_span = {}
    def advance(end):
        for line, posts in previous.items():
            if end <= previous_at:
                continue
            empty = [[p['key'],p['name']] for p in posts if p['status']=='empty']
            opened = sum(p['status'] in ('empty','occupied') for p in posts)
            # A confirmed batch can take effect between the two saved states.
            future = [p['effectiveAt'] for p in posts if 'effectiveAt' in p]
            if not opened and not future:
                continue
            boundaries = sorted({previous_at,end,*(v for v in future if previous_at < v < end)})
            for a,b in zip(boundaries,boundaries[1:]):
                size = opened + sum(t <= a for t in future)
                if size == 0:
                    continue
                last = last_span.get(line)
                if last and last[1] == a and last[3:] == [size,empty]:
                    last[1] = b
                else:
                    last_span[line] = [a,b,line,size,empty]
                    spans.append(last_span[line])

    for frame in _frames(db,aid,date,data):
        if frame is None:
            work.clear()
            rest.clear()
            previous.clear()
            prior_lines.clear()
            previous_at = None
            continue
        at, state, lanes = frame
        if previous_at is not None:
            advance(at)
        data['lines'].update(lanes)
        assigned = {p['pid']:(lid,p) for lid,posts in lanes.items() for p in posts
                    if p['status']=='occupied' or 'effectiveAt' in p}
        for report in state.get('exceptionReports') or []:
            if isinstance(report,dict) and number(report.get('at')):
                reports[report.get('pid'),seconds(report['at'])] = report
        known = data['people']
        for pid,p in state['persons'].items():
            shift = shift_of([p.get('start'),p.get('end')])
            known[pid] = [p.get('name') or pid,shift]
            if shift:
                data['shifts'].add(shift)
            status = p['state']
            if pid in assigned:
                lid,post = assigned[pid]
                prior_lines[pid] = lid
                if pid not in work:
                    hint = p.get('continuousStart')
                    start = seconds(hint) if number(hint) else (at if previous_at is not None else None)
                    if start is not None:
                        start = max(start, post.get('effectiveAt',0))
                    work[pid] = [start,lid,post['key']]
                work[pid][1:] = [lid,post['key']]
            elif pid in work:
                start,lid,key = work.pop(pid)
                if status!='onpost' and start is not None and start < at:
                    rows.append(dict(kind='work',pid=pid,shift=shift,at=at,line=lid,key=key,seconds=at-start))
                    if number(p.get('end')) and at>seconds(p['end']):
                        rows.append(dict(kind='late',pid=pid,shift=shift,at=at,line=lid,key=key,
                                         seconds=at-seconds(p['end'])))
            # Keep meals separate. Confirmed rest includes time waiting to return.
            on_break = status in ('rest','ready') and p.get('breakKind') not in ('meal','meal_rest')
            if pid in rest and not on_break and status!='exception':
                start, lid = rest.pop(pid)
                if at>start and status!='meal':
                    rows.append(dict(kind='rest',pid=pid,shift=shift,at=at,line=lid,seconds=at-start))
            if on_break and pid not in rest and number(p.get('breakStart')):
                rest[pid] = (seconds(p['breakStart']),prior_lines.get(pid) or p.get('lastLine'))
        for pid in work.keys()-state['persons'].keys():
            work.pop(pid)
        for pid in rest.keys()-state['persons'].keys():
            rest.pop(pid)
        # Only new snapshots mark the end of assessment. Keep actual closing
        # work above, but do not accumulate further empty-post time.
        previous = {} if state.get('boardingAssessmentClosed') else lanes
        previous_at = at
        data['through']=at
    if data['status']=='live' and previous_at is not None:
        day = db.query(tables_for(db).RotationDay).filter_by(attraction_id=aid, work_date=date).first()
        try:
            through = seconds(json.loads(day.state_json).get('lastTick'))
            if through>previous_at:
                advance(through)
                data['through']=through
        except (ValueError,TypeError,AttributeError):
            data['damaged']=True
    if data.get('rewind'):
        rows.clear()
        spans.clear()
        data['damaged']=True
    return reports


def _reduce_events(db, aid, date, data, reports):
    T = tables_for(db)
    events = db.query(T.RotationEvent).filter_by(attraction_id=aid,work_date=date).order_by(
        T.RotationEvent.minute,T.RotationEvent.id)
    pending, reasons, seen, revoked = {}, {}, set(), set()
    manual_returns = {}
    rows=data['rows']
    for event in events.yield_per(100):
        pid,lid,typ = event.employee_no,event.line,event.event_type
        try:
            d = json.loads(event.detail_json or '{}')
            at = seconds(event.minute)
            if not isinstance(d,dict):
                raise ValueError('invalid detail')
        except (TypeError,ValueError,OverflowError):
            data['damaged']=True
            continue
        if typ=='workflow_restore':
            revoked.update(d.get('reverted_push7',[]))
            data['damaged']=True
            continue
        obs = d.get('observation') or {}
        if not isinstance(obs,dict):
            data['damaged']=True
            continue
        if obs.get('partial'):
            data['damaged']=True
        if lid:
            data['lines'].add(lid)
        if pid:
            identity = d.get('rotation_identity') or {}
            name = identity.get('name') if isinstance(identity,dict) else None
            data['people'].setdefault(pid,[name or pid,''])
        shift = shift_of(obs.get('shift')) or data['people'].get(pid,[None,''])[1]
        if shift:
            data['shifts'].add(shift)
        row = dict(at=at,pid=pid,line=lid,shift=shift,id=event.id)
        if typ=='exception_report' and number(d.get('at')):
            key = (pid,seconds(d['at']))
            reasons[key] = event.id
            if key not in reports or d.get('resolvedAt') is not None:
                reports[key] = d
            continue
        if typ=='forecast_timeout':
            if obs.get('outcome')!='timeout':
                data['legacy']=True
            if (pid,at) in pending:
                continue
            item=dict(row,kind='timeout',status='pending')
            pending[pid,at]=item
            rows.append(item)
            continue
        if typ=='pool_move':
            prior = manual_returns.pop(pid,None)
            if obs.get('from')=='onpost' and d.get('pool')=='pending':
                manual_returns[pid]=(at,obs.get('fromLine'))
            if obs.get('origin')=='confirmation':
                # An earlier walkback timestamp may still be present after a
                # manager sends the worker directly from a post to pending.
                if prior is not None:
                    down,source = prior
                else:
                    down=seconds(obs['downAt']) if number(obs.get('downAt')) else None
                    source=obs.get('fromLine')
                if down is not None and down<=at:
                    rows.append(dict(row,kind='return',line=source,seconds=at-down))
        if typ in ('manual_forecast_complete','pool_move'):
            ev = d.get('timeout') or d.get('endedException') or {}
            if isinstance(ev,dict) and number(ev.get('at')):
                key = (pid, seconds(ev['at']))
                if key in pending:
                    pending[key].update(status='self' if obs.get('origin')=='self_recovery' else 'manual',
                                        resolved=at,destination=lid or d.get('pool'))
        manual = typ in ('manual_forecast_complete','post_transfer','post_order','shift_edit','post_hold',
                         'post_resume','mode101_start','mode101_end','mode101_swap','mode101_target',
                         'sort_time','post_create','post_schedule','line_change','add_person')
        if typ=='pool_move' and obs.get('origin')=='adjustment':
            manual=True
            row['line']=obs.get('fromLine')
        if manual and d.get('source')!='manual_drag' and (event.actor_name!='系统' or typ=='manual_forecast_complete'):
            rows.append(dict(row,kind='manual',action=typ))
        if typ=='post_transfer' and pid and d.get('fromLine') and d['fromLine']!=lid:
            rows.append(dict(row,kind='cross'))
        if typ in ('depart','manual_forecast_complete'):
            manual_returns.pop(pid,None)
        if typ not in ('depart','manual_forecast_complete','post_close'):
            continue
        moves = d.get('moves') or []
        if not isinstance(moves,list) or not all(isinstance(m,dict) for m in moves):
            data['damaged']=True
            continue
        outcome=obs.get('outcome')
        if typ=='depart' and outcome=='confirmed':
            key=(pid,obs.get('sequence'),obs.get('readyAt'),at)
            if key in seen:
                continue
            seen.add(key)
            rows.append(dict(row,kind='confirmed'))
        if typ=='depart' and outcome not in ('batch','confirmed','closing'):
            data['legacy']=True
        if not moves or not lid:
            continue
        entry = moves[0]
        if number(d.get('effectiveAt')):
            row['at']=seconds(d['effectiveAt'])
        row['key']=entry.get('to') or entry.get('from')
        cause=d.get('purpose')
        if typ=='manual_forecast_complete' and obs.get('mode')=='swap':
            cause='exchange' if d.get('fromLine') else ('fill' if len(moves)==1 else 'replace')
        incoming=not entry.get('from') and bool(entry.get('to'))
        if incoming:
            item = dict(row,kind='entry',purpose=cause,origin=outcome,execution=d.get('push7_execution'))
            if number(obs.get('walkMinutesSetting')):
                item['walk']=obs['walkMinutesSetting']
            rows.append(item)
        if typ=='depart' and cause=='push':
            rows.append(dict(row,kind='push',size=len({m.get('pid') for m in moves if m.get('pid')})))
        for m in moves:
            if not (m.get('from') and m.get('to') and m['from']!=m['to']):
                continue
            worker=m.get('pid')
            to_line = d.get('fromLine') if cause=='exchange' and worker!=pid else lid
            record=dict(row,pid=worker,line=to_line,shift=data['people'].get(worker,['',shift])[1],key=m['to'])
            rows.append(dict(record,kind='move'))
            if d.get('fromLine') and d['fromLine']!=lid and (worker==pid or cause=='exchange'):
                rows.append(dict(record,kind='cross'))
    if revoked:
        rows[:]=[r for r in rows if not r.get('execution') or r['execution'] not in revoked]
    for key,item in pending.items():
        r=reports.get(key,{})
        if number(r.get('resolvedAt')) and r['resolvedAt']*60>=item['at']:
            item.update(status='self' if r.get('status')=='self_resolved' else 'manual',
                        resolved=seconds(r['resolvedAt']))
        item['reasonId']=reasons.get(key)
    # Each recovery may result in a different route. Do not credit the predicted line.
    following={}
    for r in sorted(rows,key=lambda x:x['at'],reverse=True):
        if r['kind']=='entry':
            following[r['pid']]=r['line']
        elif r['kind']=='timeout':
            if r['status']=='self' and r['pid'] in following:
                r['destination']=following[r['pid']]
            following.pop(r['pid'],None)


def reduce_day(db,aid,date,status):
    data=dict(date=date,status=status,people={},lines=set(),shifts=set(),rows=[],spans=[],
              hasSnapshots=False,through=0,legacy=False,damaged=False)
    reports=_reduce_frames(db,aid,date,data)
    _reduce_events(db,aid,date,data,reports)
    data.update(lines=sorted(data['lines']),shifts=sorted(data['shifts']))
    data['rows'].sort(key=lambda r:r['at'])
    return data


def read_days(db, aid, dates):
    """Read-only fallback for live days, old archives and stale or damaged caches."""
    T=tables_for(db)
    meta=metadata(db,aid,min(dates),max(dates))
    cached={row.work_date:row for row in db.query(T.RotationAnalysisDay).filter(
        T.RotationAnalysisDay.attraction_id==aid,T.RotationAnalysisDay.work_date.in_(dates))}
    for date in sorted(dates):
        if date not in meta:
            continue
        status,sig=meta[date]
        cached_day=cached.get(date)
        if status=='ended' and cached_day and cached_day.signature==sig:
            try:
                data=json.loads(zlib.decompress(base64.b64decode(cached_day.payload)))
                if data['date']==date and isinstance(data['rows'],list):
                    yield data
                    continue
            except (ValueError,TypeError,KeyError,zlib.error):
                pass
        data=reduce_day(db,aid,date,status)
        if data['hasSnapshots'] or data['rows']:
            yield data


def build_one(db, aid):
    """One closed day per pass. Never hold the live scheduler's lock."""
    T=tables_for(db)
    D,C=T.RotationDay,T.RotationAnalysisDay
    # The scheduler bumps version on every workday change. Old signatures
    # are also checked against the event/snapshot high water marks on read.
    candidates=(db.query(D.work_date,D.version,C.signature).outerjoin(C,
        (D.attraction_id==C.attraction_id)&(D.work_date==C.work_date))
        .filter(D.attraction_id==aid,D.status=='ended').order_by(D.work_date.desc()))
    date=next((d for d,v,sig in candidates if not sig or not sig.startswith(f'{SCHEMA}/ended/{v}/')),None)
    if not date:
        return False
    status,sig=metadata(db,aid,date,date)[date]
    if status!='ended':
        return False
    data=reduce_day(db,aid,date,status)
    encoded=base64.b64encode(zlib.compress(json.dumps(data,ensure_ascii=False,separators=(',',':')).encode())).decode()
    db.rollback()
    if metadata(db,aid,date,date).get(date)!=(status,sig):
        return False
    stmt=insert(C).values(attraction_id=aid,work_date=date,signature=sig,payload=encoded)
    db.execute(stmt.on_conflict_do_update(index_elements=['attraction_id','work_date'],
                                         set_={'signature':sig,'payload':encoded}))
    db.commit()
    return True


def start_summary_worker(factory, stop):
    def run():
        delay=10
        while not stop.wait(delay):
            delay=60
            try:
                with factory() as db:
                    db.info['rotation_formal']=True
                    D=tables_for(db).RotationDay
                    scopes=[a for a, in db.query(D.attraction_id).filter(D.status=='ended').distinct()]
                    for aid in scopes:
                        if build_one(db,aid):
                            delay=3
            except Exception:
                logger.exception('Rotation daily analytics refresh failed')
    threading.Thread(target=run,name='rotation-summaries',daemon=True).start()
