"""Manager-only, read-only period comparisons. Durations in seconds unless labelled."""
from collections import Counter, defaultdict
from datetime import date, timedelta
import json
from statistics import fmean
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.rotation.analysis_store import read_days
from app.rotation.engine import ActionError
from app.rotation.namespace import tables_for


class Period(BaseModel):
    model_config=ConfigDict(extra='forbid')
    start: date
    end: date

    def dates(self, weekdays):
        length=(self.end-self.start).days+1
        if not 1 <= length <= 366:
            raise ActionError('每个查询周期须为 1 至 366 天')
        days=(self.start+timedelta(days=i) for i in range(length))
        return [d.isoformat() for d in days if not weekdays or d.isoweekday() in weekdays]


class Detail(BaseModel):
    model_config=ConfigDict(extra='forbid')
    metric: Literal['opportunities','timeouts','work','rest','gap','interval','manual','late','entry','push',
                    'move','cross','return','special','fill','walk','pending','self','resolved','handled',
                    'manualFill','repeat','open','push7','sick','off','out']
    pid: str=''
    line: str=''
    day: str=''
    weekday: int=Field(0,ge=0,le=7)
    bucket: int=Field(-1,ge=-1,le=47)
    offset: int=Field(0,ge=0)


class AnalysisRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    period: Period
    comparison: Period | None=None
    weekdays: list[int]=Field(default_factory=list,max_length=7)
    lines: list[str]=Field(default_factory=list,max_length=150)
    employees: list[str]=Field(default_factory=list,max_length=300)
    shifts: list[str]=Field(default_factory=list,max_length=150)
    startMinute: int=Field(0,ge=0,lt=1440)
    endMinute: int=Field(1440,ge=0,le=1440)
    resolution: Literal[30,60]=60
    detail: Detail | None=None


def in_window(at, query):
    m=at%86400
    a,b=60*query.startMinute,60*query.endMinute
    return a<=m<b if a<b else m>=a or m<b


def clip(start,end,query):
    """Clip exposure rather than assigning the entire interval to its start."""
    a,b=60*query.startMinute,60*query.endMinute
    for i in range(start//86400-1,end//86400+1):
        left=max(start,i*86400+a)
        right=min(end,i*86400+b+(86400 if b<a else 0))
        if left<right:
            yield left,right


def select_rows(day,q):
    lines=set(q.lines)
    selected=set(q.employees)
    shifts=set(q.shifts)
    structural=not selected and not shifts
    opens=defaultdict(list)
    gaps={}
    for start,end,lid,size,empty in day['spans']:
        if lines and lid not in lines:
            continue
        if opens[lid] and opens[lid][-1][1]==start:
            opens[lid][-1][1]=end
        else:
            opens[lid].append([start,end])
        if not structural:
            continue
        for a,b in clip(start,end,q):
            yield dict(kind='open',line=lid,at=a,seconds=(b-a)*size,elapsed=b-a)
            for key,name in empty:
                k=(lid,key)
                if k in gaps and gaps[k]['at']+gaps[k]['seconds']==a:
                    gaps[k]['seconds']+=b-a
                else:
                    if k in gaps:
                        yield gaps[k]
                    gaps[k]=dict(kind='gap',line=lid,at=a,seconds=b-a,key=key,post=name)
    yield from gaps.values()
    last={}
    for item in day['rows']:
        lid,at=item.get('line'),item['at']
        if lines and lid not in lines:
            continue
        if not in_window(at,q):
            continue
        if item['kind']=='entry' and structural:
            before=last.get(lid)
            if before is not None and before<at and any(a<=before<at<=b for a,b in opens[lid]):
                if sum(b-a for a,b in clip(before,at,q))==at-before:
                    yield dict(kind='interval',line=lid,at=at,seconds=at-before,key=item.get('key'))
            last[lid]=at
        if selected and item.get('pid') not in selected:
            continue
        if shifts and item.get('shift') not in shifts:
            continue
        yield item


def avg(values):
    return round(fmean(values),3) if values else None


def summarize(rows,legacy=False,known=False,structural=True):
    kinds=Counter()
    values=defaultdict(list)
    people=Counter()
    for r in rows:
        kind=r['kind']
        kinds[kind]+=1
        if 'seconds' in r:
            values[kind].append(r['seconds'])
        if kind=='timeout':
            people[r['pid']]+=1
            kinds['handled' if r['status']=='manual' else r['status']]+=1
            if 'resolved' in r:
                values['resolve'].append(r['resolved']-r['at'])
        if kind=='push':
            values['size'].append(r['size'])
        if kind=='entry':
            if r.get('purpose') in ('off','push7','sick','out'):
                kinds['special']+=1
                kinds[r['purpose']]+=1
            if r.get('purpose') in ('vacancy','opening','fill'):
                kinds['fill']+=1
                if r.get('origin')=='manual':
                    kinds['manualFill']+=1
            if 'walk' in r:
                values['walk'].append(r['walk'])
        if kind=='open':
            values['elapsed'].append(r['elapsed'])
    attempts=kinds['confirmed']+kinds['timeout']
    opensec=sum(values['open'])
    opened=opensec/3600
    elapsed=sum(values['elapsed'])
    out={k:(kinds[k] if known else None) for k in
         ('confirmed','timeout','self','handled','pending','manual','late','entry','push','special','move','cross',
          'fill','manualFill','push7','sick','off','out')}
    out.update(opportunities=attempts if known and not legacy else None,
               rate=100*kinds['timeout']/attempts if attempts and not legacy else None,
               affected=len(people) if known else None,repeat=sum(n>1 for n in people.values()) if known else None,
               avgResolve=avg(values['resolve']), resolved=len(values['resolve']),
               hours=round(opened,4) if opened else None,
               intensity=100*kinds['entry']/opened if opened and structural else None,
               avgPosts=opensec/elapsed if elapsed else None,
               gap=sum(values['gap']) if opened and structural else None,
               pushSize=avg(values['size']), walk=sum(values['walk']) if values['walk'] else None,
               walkN=len(values['walk']), legacy=legacy)
    for key in ('work','rest','interval','return','late'):
        out[key+'N']=len(values[key])
        out[key+'Avg']=avg(values[key])
        out[key+'Max']=max(values[key],default=None)
    return out


def summarize_period(days,q):
    daily=[]
    combined=[]
    byline=defaultdict(list)
    affected=defaultdict(list)
    heat=defaultdict(list)
    names={}
    covered=[]
    legacy=[]
    incomplete=[]
    live=[]
    structural=not q.employees and not q.shifts
    for day in days:
        d=day['date']
        names.update({pid:p[0] for pid,p in day['people'].items()})
        if day['damaged'] or day['status']=='archive':
            incomplete.append(d)
        if day['status']=='live':
            live.append(d)
        ambiguous=day['legacy'] or day['damaged']
        if ambiguous:
            legacy.append(d)
        selected=list(select_rows(day,q))
        known=bool(selected) or (structural and not q.lines and day['hasSnapshots'])
        if known:
            covered.append(d)
        daily.append({'date':d,'total':summarize(selected,ambiguous,known,structural),
                      'lines':{}})
        weekday=date.fromisoformat(d).isoweekday()
        local_lines=defaultdict(list)
        for r in selected:
            r={**r,'date':d}
            combined.append(r)
            if r.get('line'):
                byline[r['line']].append(r)
                local_lines[r['line']].append(r)
            if r['kind'] in ('confirmed','timeout'):
                affected[r['pid']].append(r)
                heat[(weekday,r['at']%86400//(q.resolution*60))].append(r)
        for lid,items in local_lines.items():
            daily[-1]['lines'][lid]=summarize(items,ambiguous,True,structural)
    totals=summarize(combined,bool(legacy),bool(covered),structural)
    line_data=[dict(line=lid,**summarize(items,bool(legacy),True,structural))
               for lid,items in sorted(byline.items())]
    staff=[dict(pid=pid,name=names.get(pid,pid),**summarize(items,bool(legacy),True))
           for pid,items in affected.items()]
    staff.sort(key=lambda r:(-r['timeout'],r['name'],str(r['pid'])))
    cells=[]
    for (weekday,bucket),items in sorted(heat.items()):
        timeout=sum(v['kind']=='timeout' for v in items)
        cells.append(dict(weekday=weekday,bucket=bucket,timeout=timeout,
                          opportunities=None if legacy else len(items),
                          rate=None if legacy else timeout*100/len(items)))
    return dict(total=totals,lines=line_data,daily=daily,people=staff,heat=cells,
                coverage=covered,legacy=legacy,incomplete=incomplete,live=live),combined


def detail_matches(row, detail, resolution):
    if detail.line and row.get('line')!=detail.line or detail.pid and row.get('pid')!=detail.pid:
        return False
    if detail.day and row['date']!=detail.day:
        return False
    if detail.weekday and date.fromisoformat(row['date']).isoweekday()!=detail.weekday:
        return False
    if detail.bucket>=0 and row['at']%86400//(60*resolution)!=detail.bucket:
        return False
    metric=detail.metric
    kind=row['kind']
    if metric=='opportunities':
        return kind in ('confirmed','timeout')
    if metric in ('timeouts','repeat'):
        return kind=='timeout'
    if metric in ('self','handled','pending','resolved'):
        return kind=='timeout' and ('resolved' in row if metric=='resolved' else
                                     row['status']==('manual' if metric=='handled' else metric))
    if metric=='special':
        return kind=='entry' and row.get('purpose') in ('push7','off','out','sick')
    if metric in ('push7','off','out','sick'):
        return kind=='entry' and row.get('purpose')==metric
    if metric=='manualFill':
        return kind=='entry' and row.get('purpose') in ('opening','vacancy','fill') and row.get('origin')=='manual'
    if metric=='fill':
        return kind=='entry' and row.get('purpose') in ('opening','vacancy','fill')
    if metric=='walk':
        return kind=='entry' and 'walk' in row
    return metric==kind


def details(db,aid,days,query):
    detail=query.detail
    selected=[]
    for day in days:
        for entry in select_rows(day,query):
            row={**entry,'date':day['date']}
            if detail_matches(row,detail,query.resolution):
                row.update(name=day['people'].get(row.get('pid'),[''])[0],replay=day['hasSnapshots'] and row['at']<=day['through'])
                selected.append(row)
    if detail.metric=='repeat':
        repeated=Counter(r['pid'] for r in selected)
        selected=[r for r in selected if repeated[r['pid']]>=2]
    selected.sort(key=lambda r:(r['date'],r['at'],r.get('id',0)),reverse=True)
    page=selected[detail.offset:detail.offset+50]
    reason_ids={r['reasonId'] for r in page if r.get('reasonId')}
    reasons={}
    if reason_ids:
        E=tables_for(db).RotationEvent
        for eid,day,pid,raw in db.query(E.id,E.work_date,E.employee_no,E.detail_json).filter(
                E.id.in_(reason_ids),E.attraction_id==aid,E.event_type=='exception_report'):
            try:
                reasons[eid,day,pid]=json.loads(raw).get('reason')
            except (ValueError,AttributeError,TypeError):
                continue
    for row in page:
        if row['kind']=='timeout':
            row['reason']=reasons.get((row.pop('reasonId',None),row['date'],row['pid']))
    return {'items':page,'count':len(selected),'offset':detail.offset}


def analyze(db,aid,query):
    if query.startMinute==query.endMinute or any(not 1<=n<=7 for n in query.weekdays):
        raise ActionError('请选择有效的星期和时间范围')
    primary=query.period.dates(query.weekdays)
    compare=query.comparison.dates(query.weekdays) if query.comparison and not query.detail else []
    requested=set(primary+compare)
    days={d['date']:d for d in read_days(db,aid,requested)} if requested else {}
    current=[days[d] for d in primary if d in days]
    if query.detail:
        return details(db,aid,current,query)
    result,_=summarize_period(current,query)
    result['requested']=len(primary)
    if query.comparison:
        reference,_=summarize_period([days[d] for d in compare if d in days],query)
        result['compare']={k:reference[k] for k in ('total','lines','people','coverage','incomplete','live','legacy')}
        result['compare']['requested']=len(compare)
    names={}
    lines=set()
    shifts=set()
    for d in days.values():
        names.update({pid:p[0] for pid,p in d['people'].items()})
        lines.update(d['lines'])
        shifts.update(d['shifts'])
    result['options']={'lines':sorted(lines),'shifts':sorted(shifts),'people':names}
    return result
