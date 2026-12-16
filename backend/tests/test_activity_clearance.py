"""Clearance rules exercised through authenticated APIs on an isolated database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from test_activities import client, post, login, key, money, expire, employee_id, SessionLocal
from test_activity_photos import upload, picture
from test_activity_receipts import signature
from test_supervisor_performance import app
from app.activities_models import Activity, ActivityLot, ActivityReceipt
from app.services.activities import now
from app.v2_models import Attraction, Employee

BASE = '/api/activities/'


def spec(count=3, photo=None):
    t = now()
    ends = [(t + timedelta(hours=n)).isoformat() for n in range(1,5)]
    return dict(title='三周年狂欢', starts_at=(t-timedelta(hours=1)).isoformat(), deadlines=ends,
        ends_at=ends[-1], claim_until=(t+timedelta(days=2)).isoformat(), location='领取台',
        groups=[dict(name='保温杯', zone=1, quantity=count, price=10, photo_id=photo),
                dict(name='星星', zone=3, quantity=1, price=1)])


def read(c, eid):
    r = c.get(BASE+str(eid))
    assert r.status_code == 200, r.text
    return r.json()


def start(c, **changes):
    login(c,'GSMTEST01')
    r = post(c,'clearance',**{**spec(), **changes})
    assert r.status_code == 200,r.text
    eid = r.json()['id']
    r = post(c,f'{eid}/publish',revision=read(c,eid)['draft_revision'])
    assert r.status_code == 200,r.text
    return eid,[l['id'] for l in read(c,eid)['lots']]


def bid(c, lot, price, consent=True):
    return post(c,f'lots/{lot}/bid',amount=price,accepted_default_terms=consent)


def test_bulk_scope_photo_draft_and_live(client):
    login(client,'GSMTEST01')
    photo = upload(client,picture((120,120)))
    body = spec(139, photo['id'])
    result = post(client,'clearance',**body)
    assert result.status_code == 200,result.text
    eid = result.json()['id']
    draft = read(client,eid)
    assert len(draft['lots']) == 140
    assert draft['lots'][138]['prizes'][0]['photo_url'] == photo['url']
    revision = draft['draft_revision']
    # The first zone is empty, but changing only its cutoff must invalidate other editors.
    body['deadlines'][0]=(now()+timedelta(minutes=50)).isoformat()
    body.update(revision=revision,request_key=key())
    assert client.put(BASE+f'{eid}/clearance',json=body).status_code == 200
    assert post(client,f'{eid}/publish',revision=revision).status_code == 409
    assert post(client,f'{eid}/publish',revision=read(client,eid)['draft_revision']).status_code == 200
    assert read(client,eid)['summary']['opening_count'] >= 5
    for no in ['SUPTEST01','TATEST01','TAGSMTEST01','CMTEST02','TRTEST01']:
        login(client,no)
        assert len(read(client,eid)['lots']) == 140
    login(client,'AMTEST01')
    assert client.get(BASE+str(eid)).status_code == 404
    assert client.get(photo['url']).status_code == 404
    login(client,'TAGSMTEST01')
    assert client.get(photo['url']).status_code == 200
    with SessionLocal() as db:
        employee = db.get(Employee,employee_id('TAGSMTEST01'))
        home = employee.attraction_id
        employee.attraction_id = db.query(Attraction.id).filter_by(name='矮人迷宫').scalar()
        db.commit()
    try:
        assert client.get(BASE+str(eid)).status_code == 404
        assert client.get(BASE+'auction-live',params={'event_id':eid}).json()['events'] == []
        assert bid(client,draft['lots'][0]['id'],10).status_code == 404
    finally:
        with SessionLocal() as db:
            db.get(Employee,employee_id('TAGSMTEST01')).attraction_id = home
            db.commit()


def test_locks_reauction_and_expiry(client):
    eid,(a,b,c,d) = start(client)
    for no in ['CMTEST01','TAGSMTEST01']:
        money(no,60)
    login(client,'CMTEST01')
    assert bid(client,a,20,False).status_code == 422
    assert bid(client,a,20).status_code == 200
    assert bid(client,a,40,False).status_code == 200
    assert bid(client,b,12).status_code == 409
    assert bid(client,d,21).status_code == 409
    assert bid(client,d,1,False).status_code == 200
    assert client.get(BASE+'auction-live',params={'event_id':eid}).json()['balance']['available'] == 19
    login(client,'TAGSMTEST01')
    assert bid(client,a,40).status_code == 409
    assert bid(client,a,41).status_code == 200
    login(client,'CMTEST01')
    assert client.get(BASE+'auction-live',params={'event_id':eid}).json()['balance']['available'] == 59
    assert bid(client,b,20).status_code == 200
    for lid in (a,b,c,d):
        expire(lid)
    event = read(client,eid)
    aid = event['lots'][1]['awards'][0]['id']
    assert post(client,f'awards/{aid}/auction-default',reason='放弃',accepted=True).status_code == 409
    login(client,'GSMTEST01')
    assert post(client,f'{eid}/clearance/relist',lot_ids=[c],ends_at=(now()+timedelta(hours=1)).isoformat()).status_code == 200
    login(client,'CMTEST01')
    assert bid(client,c,2).status_code == 409
    login(client,'GSMTEST01')
    with SessionLocal() as db:
        db.get(Activity,eid).claim_until = now()-timedelta(seconds=1)
        db.commit()
    assert post(client,f'awards/{aid}/fulfill',action='issue',reason='逾期').status_code == 409
    assert post(client,f'awards/{aid}/fulfill',action='expire',reason='逾期').status_code == 200
    login(client,'CMTEST01')
    assert client.get('/api/activities').json()['balance']['balance']==39


def test_batch_signature_and_helper_transition(client):
    eid,(a,b,c,d) = start(client,helper_employee_nos=['SUPTEST01'])
    money('CMTEST01',100)
    login(client,'CMTEST01')
    for lot in (b,d):
        assert bid(client,lot,20).status_code == 200
    def add_helper():
        return post(client,f'{eid}/clearance/helpers',version=1,helper_employee_nos=['CMTEST01','SUPTEST01'])
    login(client,'GSMTEST01')
    assert add_helper().status_code == 409
    for lid in (b,d):
        expire(lid)
    assert add_helper().status_code == 409
    login(client,'SUPTEST01')
    e = read(client,eid)
    ids = [a['id'] for l in e['lots'] for a in l['awards']]
    assert len(ids)==2
    path=f'{eid}/clearance/issue'
    data=dict(award_ids=ids,employee_id=employee_id('CMTEST01'),request_key=key())
    assert post(client,path,**{**data,'employee_id':employee_id('CMTEST02')}).status_code == 409
    assert post(client,path,**data).status_code == 200
    assert post(client,path,**data).status_code == 200
    assert post(client,path,**{**data,'request_key':key()}).status_code == 409
    login(client,'GSMTEST01')
    assert add_helper().status_code == 409
    login(client,'CMTEST01')
    items=[]
    for aid in ids:
        ctx = client.get(BASE+f'awards/{aid}/signing').json()
        items.append(dict(award_id=aid,revision=ctx['revision'],snapshot_hash=ctx['snapshot_hash']))
    path=f'{eid}/clearance/sign'
    items[1]['revision']+=1
    assert post(client,path,items=items,accepted=True,signature=signature()).status_code==409
    with SessionLocal() as db:
        assert db.query(ActivityReceipt).filter(ActivityReceipt.award_id.in_(ids)).count()==0
    items[1]['revision']-=1
    assert post(client,path,items=items,accepted=True,signature=signature()).status_code==200
    login(client,'GSMTEST01')
    assert add_helper().status_code==200
    assert add_helper().status_code==409
    result=client.get(BASE+f'{eid}/export')
    sheet=load_workbook(BytesIO(result.content)).active
    assert sheet['M5'].value=='中件区' and sheet['N5'].value=='02号' and sheet['G5'].value=='已签收'
    login(client,'CMTEST01')
    assert read(client,eid)['manager']
    assert post(client,f'awards/{ids[0]}/fulfill',action='return_refund',reason='退货',verified_return=True).status_code==403
    assert client.get(BASE+f'{eid}/export').status_code == 403
    login(client,'GSMTEST01')
    assert post(client,f'{eid}/clearance/helpers',version=2,helper_employee_nos=[]).status_code==200
    login(client,'SUPTEST01')
    assert bid(client,a,10).status_code==403


def test_simultaneous_same_group_and_extension(client):
    eid,(a,b,c,d) = start(client)
    money('CMTEST02',100)
    with SessionLocal() as db:
        deadline=now()+timedelta(hours=6)
        db.get(Activity,eid).claim_until=deadline
        for lid in [a,b]:
            db.get(ActivityLot,lid).ends_at=now()+timedelta(seconds=20)
        db.commit()
    with TestClient(app) as other:
        login(client,'CMTEST02')
        login(other,'CMTEST02')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=[pool.submit(bid,who,lid,12) for who,lid in [(client,a),(other,b)]]
            assert sorted(f.result().status_code for f in results)==[200,409]
    e=read(client,eid)
    assert e['claim_until']==deadline.isoformat()
    assert sum(l['leading'] for l in e['lots'])==1
    assert sum(l['ends_at']>(now()+timedelta(seconds=40)).isoformat() for l in e['lots'][:2])==1



def test_creator_boundaries_and_scheduled_opening(client):
    from app.activity_worker import process_due
    from app.activities_models import ActivityClearance
    login(client, 'SUPTEST01')
    assert post(client, 'clearance', **spec()).status_code == 403
    assert client.get(BASE+'clearance/helpers?keyword=CMTEST01').status_code == 403
    for no in ('AMTEST01', 'OMTEST01', 'TAGSMTEST01'):
        login(client, no)
        body = spec()
        body['starts_at'] = (now()+timedelta(minutes=20)).isoformat()
        response = post(client, 'clearance', **body)
        assert response.status_code == 200
    eid = response.json()['id']
    draft = read(client, eid)
    assert post(client, f'{eid}/publish', revision=draft['draft_revision']).status_code == 200
    assert read(client, eid)['summary']['opening_points'] is None
    with SessionLocal() as db:
        db.get(Activity,eid).starts_at = now()-timedelta(seconds=10)
        db.commit()
    process_due()
    with SessionLocal() as db:
        opening = db.get(ActivityClearance,eid).opening_points
        assert opening is not None
    assert bid(client, draft['lots'][0]['id'], 10).status_code == 403
    money('TRTEST01', 999)
    assert read(client,eid)['summary']['opening_points'] == opening
    login(client,'CMTEST01')
    assert post(client,f'{eid}/clearance/helpers',version=1,helper_employee_nos=[]).status_code==403


def test_group_isolation_partial_issue_and_refund(client):
    eid,(a,b,c,d)=start(client)
    for no,lid in [('CMTEST01',a),('CMTEST02',b),('CMTEST01',d)]:
        money(no,100)
        login(client,no)
        assert bid(client,lid,11).status_code==200
        expire(lid)
    login(client,'GSMTEST01')
    items=[l['awards'][0] for l in read(client,eid)['lots'] if l['awards']]
    ids=[item['id'] for item in items]
    path=f'{eid}/clearance/issue'
    def issue(*indices):
        return post(client,path,employee_id=employee_id('CMTEST01'),award_ids=[ids[i] for i in indices])
    assert issue(0,1).status_code==422
    assert issue(0,0).status_code==422
    assert issue(2).status_code==200
    assert issue(0,2).status_code==409
    assert read(client,eid)['lots'][0]['awards'][0]['state']=='ready'
    assert post(client,f'awards/{ids[0]}/fulfill',action='refund',reason='缺货').status_code==200
    e=read(client,eid)
    assert e['summary']['net_used']==22 and e['summary']['refunded']==11
    login(client,'CMTEST02')
    assert post(client,path,employee_id=employee_id('CMTEST02'),award_ids=[ids[1]]).status_code==403
    assert client.post(BASE+f'{eid}/clearance/signing',json={'award_ids':[ids[2]]}).status_code==403
    login(client,'CMTEST01')
    assert post(client,f'awards/{ids[2]}/dispute',reason='物品有误').status_code==200
    login(client,'GSMTEST01')
    assert post(client,f'{eid}/clearance/helpers',version=1,helper_employee_nos=['CMTEST01']).status_code==409


def test_duplicate_groups_wrong_deadlines_and_photo_reuse(client):
    login(client,'GSMTEST01')
    body=spec()
    body['groups'][1]['name']='保 温 杯'
    assert post(client,'clearance',**body).status_code==422
    body=spec()
    body['deadlines'][2]=body['deadlines'][1]
    assert post(client,'clearance',**body).status_code==422
    assert post(client,'clearance',**spec(300)).status_code==422
    photo=upload(client,picture((140,140)))
    body=spec(5,photo['id'])
    body['groups'][1]['photo_id']=photo['id']
    assert post(client,'clearance',**body).status_code==422
    eid,ids=start(client,**spec(5,photo['id']))
    assert post(client,'clearance',**spec(3,photo['id'])).status_code==422
    money('CMTEST01',100)
    login(client,'CMTEST01')
    assert bid(client,ids[2],10).status_code==200
    expiry=now()+timedelta(hours=2)
    expire(ids[1])
    login(client,'GSMTEST01')
    assert post(client,f'{eid}/clearance/relist',lot_ids=[ids[1]],ends_at=expiry.isoformat()).status_code==200
    login(client,'CMTEST01')
    assert bid(client,ids[1],1).status_code==409
    assert read(client,eid)['lots'][1]['auction_rules']['relisted']



def test_expected_price_checks_current_transaction_and_releases_only_own_hold(client):
    eid,(a,b,c,d)=start(client)
    for no in ('CMTEST01','CMTEST02'):
        money(no,60)
    login(client,'CMTEST01')
    # The module also exercises other simultaneous auctions. Only this lot's hold may change.
    before=client.get(BASE+'auction-live').json()['balance']
    path=f'lots/{a}/bid'
    first=post(client,path,amount=30,expected_price=0,accepted_default_terms=True)
    assert first.json()['balance']['available']==before['available']-30
    login(client,'CMTEST02')
    assert post(client,path,amount=32,expected_price=30,accepted_default_terms=True).status_code==200
    login(client,'CMTEST01')
    changed=post(client,path,amount=55,expected_price=30)
    assert changed.status_code==409
    info=changed.json()['detail']
    assert info['code']=='price_changed' and info['highest_price']==32
    assert info['balance']==before and not info['leading']
    snapshot=client.get(BASE+'auction-live',params={'event_id':eid}).json()['events'][0]
    assert snapshot['lots'][0]['my_bid']==30 and 'participants' not in snapshot
    assert 'employee_name' not in str(snapshot)
    result=post(client,path,amount=33,expected_price=32)
    assert result.json()['balance']['frozen']==before['frozen']+33
    login(client,'GSMTEST01')
    snap=client.get(BASE+'auction-live',params={'event_id':eid}).json()['events'][0]
    assert snap['participants']==2 and snap['lots'][0]['my_bid']==0
    assert read(client,eid)['summary']['frozen']==33
