"""Independent arithmetic on real committed records and compact daily facts."""
import json
import pytest
from app.rotation import analytics as A, analysis_store as store, service as S
from app.rotation.namespace import tables_for
from test_rotation_transaction_boundaries import rotation, formal_rotation, DAY
from rotation_review_scenario import record_shift


def query(**kw):
    return A.AnalysisRequest(period={'start':DAY,'end':DAY},**kw)


def test_shift_totals_filter_and_private_drilldown(formal_rotation, rotation):
    r=formal_rotation
    with r.factory() as db,S.transaction(db):
        record_shift(db,r.attraction_id,DAY)
        hooks=S.DbHooks(db,r.attraction_id,DAY)
        hooks.now=923
        hooks.log('exception_report','主管','9840041','A2',None,
                  {'at':921,'reason':'测试原因，仅查看明细','status':'reported'})
    with r.factory() as db:
        result=A.analyze(db,r.attraction_id,query())
        t=result['total']
        assert t['opportunities']==6 and t['rate']==pytest.approx(100/6)
        assert (t['confirmed'],t['timeout'],t['handled'],t['pending'])==(5,1,1,0)
        assert (t['manual'],t['entry'],t['cross'],t['push'],t['fill'])==(3,6,2,5,1)
        assert t['gap']==120 and t['hours']==pytest.approx(39*35/60)
        assert t['returnAvg']==180 and t['avgResolve']==240
        assert t['move']==22 and t['pushSize']==6
        assert '测试原因' not in json.dumps(result,ensure_ascii=False)
        assert sum(c['opportunities'] for c in result['heat'])==6
        assert sum(l['cross'] for l in result['lines'])==2
        assert not (db.new or db.dirty or db.deleted)
        details=A.analyze(db,r.attraction_id,query(detail={'metric':'timeouts'}))
        item,=details['items']
        assert item['reason'].startswith('测试原因') and item['destination']=='D1'
        assert item['line']=='A2' and item['resolved']==925*60
        limited=A.analyze(db,r.attraction_id,query(lines=['D1'],startMinute=924,endMinute=926))
        assert limited['total']['hours']==pytest.approx(10/60,abs=.0001)
        assert limited['total']['gap']==60 and limited['total']['entry']==1
        person=A.analyze(db,r.attraction_id,query(employees=[item['pid']]))
        assert person['total']['timeout']==1 and person['total']['hours'] is None
        assert A.analyze(db,r.attraction_id+1,query())['coverage']==[]
        assert A.analyze(db,r.attraction_id,query(weekdays=[1]))['coverage']==[]
        assert A.analyze(db,r.attraction_id,query(shifts=['未排班']))['total']['rate'] is None
    with rotation.factory() as db:
        assert A.analyze(db,r.attraction_id,query())['coverage']==[]


def test_ended_summary_isolated_and_invalidated(formal_rotation,monkeypatch):
    r=formal_rotation
    with r.factory() as db,S.transaction(db):
        T=tables_for(db)
        record_shift(db,r.attraction_id,DAY)
        db.add(T.RotationDay(attraction_id=r.attraction_id,work_date=DAY,status='ended',state_json='{}',version=1))
    with r.factory() as db:
        before=A.analyze(db,r.attraction_id,query())
        assert not db.query(T.RotationAnalysisDay).count()
        assert store.build_one(db,r.attraction_id)
        assert not store.build_one(db,r.attraction_id)
        with monkeypatch.context() as m:
            m.setattr(store,'reduce_day',lambda *a:pytest.fail('valid cache should be reused'))
            assert A.analyze(db,r.attraction_id,query())==before
        day=db.query(T.RotationDay).filter_by(work_date=DAY).one()
        day.version+=1
        db.commit()
        assert store.build_one(db,r.attraction_id)
        assert db.query(T.RotationAnalysisDay).count()==1
        row=db.query(T.RotationAnalysisDay).one()
        row.payload='bad'
        db.commit()
        assert A.analyze(db,r.attraction_id,query())==before
        assert row.payload=='bad'


def test_missing_legacy_cross_midnight_and_time_boundaries(formal_rotation):
    r=formal_rotation
    with r.factory() as db,S.transaction(db):
        hooks=S.DbHooks(db,r.attraction_id,DAY)
        hooks.now=1445
        hooks.log('depart','system','10','A',None,{'purpose':'push'})
        hooks.now=1450
        hooks.log('forecast_timeout','system','10','A',None,{})
    with r.factory() as db:
        result=A.analyze(db,r.attraction_id,query(startMinute=1380,endMinute=20,resolution=30))
        assert result['total']['rate'] is None and result['total']['timeout']==1
        assert result['total']['gap'] is None and result['legacy']==[DAY]
        assert result['heat'][0]['bucket']==0
        assert not A.analyze(db,r.attraction_id,query(startMinute=600,endMinute=800))['total']['timeout']
        assert list(A.clip(1439*60,1450*60,query(startMinute=1430,endMinute=5)))==[(1439*60,1445*60)]
        with pytest.raises(S.ActionError):
            A.analyze(db,r.attraction_id,query(weekdays=[8]))
        with pytest.raises(S.ActionError):
            A.analyze(db,r.attraction_id,A.AnalysisRequest(period={'start':'2024-01-01','end':DAY}))


def test_rates_are_weighted_and_gaps_are_not_estimated_from_samples():
    r=A.summarize([{'kind':'confirmed'}]*29+[{'kind':'timeout','status':'self','at':0,'pid':'4','resolved':120}],known=True)
    assert r['rate']==pytest.approx(100/30) and r['self']==1
    assert r['gap'] is None and r['avgResolve']==120
    assert A.summarize([])['rate'] is None


def test_manual_return_overrides_old_down_time_and_repeat_is_per_person(formal_rotation):
    r=formal_rotation
    with r.factory() as db,S.transaction(db):
        h=S.DbHooks(db,r.attraction_id,DAY)
        h.now=800
        h.log('pool_move','主管','10',None,None,{'pool':'pending','observation':
              {'origin':'adjustment','from':'onpost','fromLine':'D1'}})
        h.now=803
        h.log('pool_move','员工','10',None,None,{'pool':'rest','observation':
              {'origin':'confirmation','downAt':703,'fromLine':'A1'}})
        for i,pid in enumerate(['10','11','10']):
            h.now=805+i
            h.log('forecast_timeout','system',pid,'D1',None,{'observation':{'outcome':'timeout'}})
    with r.factory() as db:
        result=A.analyze(db,r.attraction_id,query())
        assert result['total']['returnAvg']==180 and result['total']['repeat']==1
        repeated=A.analyze(db,r.attraction_id,query(detail={'metric':'repeat'}))
        assert repeated['count']==2 and {r['pid'] for r in repeated['items']}=={'10'}
        assert result['lines'][0]['line']=='D1'
