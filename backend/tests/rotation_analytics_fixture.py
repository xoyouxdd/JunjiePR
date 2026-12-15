"""Disposable local manager preview. Real scheduling, no production credentials or data."""
from datetime import date, timedelta
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
from test_rotation_formal import app, seed, seed_today, SessionLocal, S
from rotation_test_clock import install_rotation_test_clock
from rotation_review_scenario import make_layout
from app.rotation import forecast as F, daily, observations, analysis_store
from app.rotation.namespace import tables_for
import uvicorn


def reconcile(db,aid):
    """Use raw records and occupied slots, independently of the daily reduction."""
    import base64, json, zlib
    from math import isclose
    from app.rotation.analytics import AnalysisRequest, analyze
    T=tables_for(db)
    today=date.today()
    def interval(n):
        return dict(start=today-timedelta(days=n+6),end=today-timedelta(days=n))
    result=analyze(db,aid,AnalysisRequest(period=interval(1),comparison=interval(8)))
    for offset,report in ((1,result),(8,result['compare'])):
        period=interval(offset)
        dates=(period['start'].isoformat(),period['end'].isoformat())
        raw=db.query(T.RotationEvent).filter(T.RotationEvent.attraction_id==aid,T.RotationEvent.work_date.between(*dates))
        departures=raw.filter_by(event_type='depart').count()
        timeouts=raw.filter_by(event_type='forecast_timeout').count()
        manual=raw.filter_by(event_type='manual_forecast_complete').all()
        swaps=raw.filter_by(event_type='manual_swap').count()
        # This fixture uses no automatic batches. For every swap the two
        # people were already on post. All other manual placements add one.
        entries=departures+len(manual)-swaps
        snapshots=db.query(T.RotationSnapshot).filter(T.RotationSnapshot.attraction_id==aid,
            T.RotationSnapshot.work_date.between(*dates)).order_by(T.RotationSnapshot.work_date,T.RotationSnapshot.id)
        prev=None
        mins=gap=0
        for row in snapshots:
            if prev and prev[0]==row.work_date:
                width=row.minute-prev[1]
                mins+=width*prev[2]
                gap+=width*prev[3]
            state=json.loads(zlib.decompress(base64.b64decode(row.payload)))['state']
            posts=[p for l in state['lines'] if l['active'] for p in l['posts'] if p['open']]
            prev=row.work_date,row.minute,len(posts),sum(not p['occ'] for p in posts)
        t=report['total']
        assert departures+timeouts==t['opportunities'] and timeouts==t['timeout']
        assert isclose(100*timeouts/(departures+timeouts),t['rate'])
        assert t['entry']==entries and t['cross']==2*swaps
        assert isclose(mins/60,t['hours']) and isclose(gap*60,t['gap'])
        assert isclose(entries*6000/mins,t['intensity'])
        assert sum(line['entry'] for line in report['lines'])==entries
        assert sum(p['timeout'] for p in report['people'])==timeouts
        assert t['self']+t['handled']+t['pending']==timeouts
        print('Raw records match',dates,departures,timeouts,entries,mins/60,gap)


def record(db, aid, day, n):
    eng, ids=make_layout(db,aid,day)
    start=720
    end=900+(n%4)*12
    for i,p in enumerate(eng.P.values()):
        p.update(start=start-30*(i%2),end=end)
        if p['state']=='onpost':
            p.update(continuousStart=start,lineStart=start)
        else:
            ready=start+3+(i-39)*4
            p.update(readyAt=ready,breakStart=start-15+(i-39)*4,arriveAnchor=start-15+(i-39)*4)
    for i,line in enumerate(eng.d['lines']):
        line['sortAt']=start-10+(i+n)%8
        line['walk']=2+(i%4)
        for post in line['posts']:
            post['since']=start
    def snap(t):
        eng.d['lastTick']=t
        daily.capture_snapshot(db,aid,eng.d,eng.S,t)
        observations.sample_capacity(db,aid,eng,t)
    gap=None
    opportunities=0
    missing={3,9,16,22,26,34,38}
    count=[1,2,4,2,5,3,2,3,4,2,1,2,4,3][n-1]
    late_at=sorted(missing)[:count]
    for t in range(start,end):
        eng.h.now=t
        changed=False
        if t==start+46+n%4 or (n%3==0 and t==start+101):
            line=eng.d['lines'][n%8]
            pid=line['posts'][2]['occ']
            if pid:
                F.pool(eng,pid,'pending',t,'值班主管')
                gap=(pid,line['id'],t+2+(n%4))
                changed=True
        if gap and t>=gap[2]:
            if not eng.line(gap[1])['posts'][2]['occ']:
                F.manual_place(eng,gap[0],gap[1],2,'swap',t,'值班主管')
            gap=None
            changed=True
        if t==start+74:
            F.manual_place(eng,eng.line('A1')['posts'][2]['occ'],'C1',1,'swap',t,'值班主管')
            changed=True
        due=[p for p in eng.P.values() if p['state'] in ('rest','ready') and p.get('readyAt')==t]
        if any(p.get('skipped')==t-1 for p in eng.P.values()):
            F.tick(eng,t)
            changed=True
        for p in list(eng.P.values()):
            pid=p['pid']
            if p['state']=='exception' and t>=p['exception']['at']+2+n%3:
                if n%3 and not (n==3 and pid==ids['new2']):
                    report=next(r for r in reversed(eng.d['exceptionReports']) if r['pid']==pid)
                    report.update(status='self_resolved',resolvedAt=t,reportedAt=t,reason='交接完成后补报（模拟）')
                    eng.h.log('exception_report',p['name'],pid,report['line'],None,report)
                    F.pool(eng,pid,'rest',t,'模拟员工',remaining=0)
                    due.append(p)
                else:
                    F.manual_place(eng,pid,'B1',0,'push',t,'值班主管')
                changed=True
            if p['state']=='pending' and (not gap or gap[0]!=pid):
                p.setdefault('waiting',t)
                if t>=p['waiting']+2+n%3:
                    p.pop('waiting')
                    F.pool(eng,pid,'rest',t,p['name'],remaining=12+n%5,confirmed=True)
                    changed=True
        for p in due:
            if p['state'] not in ('rest','ready'):continue
            assignment,_=F.confirmation_plan(eng,p['pid'],t)
            if not assignment:continue
            opportunities+=1
            if opportunities in late_at:
                p['skipped']=t
                F.plan(eng,t)
            else:
                F.execute(eng,p['pid'],t,p['name'],assignment['line'])
            changed=True
        if changed or t==start:snap(t)
    eng.h.now=end
    eng.end_day(end)
    snap(end)
    T=tables_for(db)
    db.add(T.RotationDay(attraction_id=aid,work_date=day,status='ended',version=1,state_json=S._dumps(eng.d)))


if __name__=='__main__':
    patch=pytest.MonkeyPatch()
    install_rotation_test_clock(patch)
    setup=seed.__wrapped__(formal_daytime_runtime=patch)
    next(setup)
    try:
        aid=seed_today()
        for n in range(1,15):
            day=(date.today()-timedelta(days=n)).isoformat()
            with SessionLocal() as db:
                db.info['rotation_formal']=True
                with S.transaction(db):record(db,aid,day,n)
                analysis_store.build_one(db,aid)
        if sys.argv[1]=='--check':
            with SessionLocal() as db:
                db.info['rotation_formal']=True
                reconcile(db,aid)
        else:
            uvicorn.run(app,host='127.0.0.1',port=int(sys.argv[1]),log_level='warning')
    finally:
        setup.close()
        patch.undo()
