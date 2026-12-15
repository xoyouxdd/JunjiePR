"""All-circle managers share Heat Pursuit; screen remains confirmation-only."""
import asyncio
from datetime import date, datetime, timedelta
import json
from html import escape
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from test_rotation_formal import app,seed,formal_daytime_runtime,seed_today,login,ok,SessionLocal
from app.rotation import service as S
from app.rotation.namespace import FORMAL_TABLES as F, runtime_for
from app.rotation.access import ACCOUNT_COOKIE, KIND_SCREEN, RotationActor
from app.rotation.models import RotationAccount, RotationAccountSession
from app.routers import rotation_screen
from app.v2_crypto import new_session_token, token_hash
from app.v2_models import Attraction, Employee, EmployeeRoleAssignment, ManagementScope, Role


@pytest.fixture
def today():
    return seed_today(rule_version=2)


@pytest.mark.parametrize('page,api,account,identity_key', [
    ('/rotation-board','/api/rotation-board/whoami','9710020','employee_no'),
    ('/rotation/screen','/api/rotation-screen/me','6666666','device_id'),
])
def test_receipt_shell_only_requires_authenticated_owner(today,monkeypatch,page,api,account,identity_key):
    with TestClient(app) as client:
        assert 'data-receipt-scope' not in client.get(page).text
        if identity_key=='device_id':
            ok(client.post('/api/login',json={'employee_no':account,'password':'1243'}))
        else:
            login(client,account)
        identity=ok(client.get(api))
        scope=escape(json.dumps([identity[identity_key],identity['attraction_id']],separators=(',',':')))
        def unavailable(*args,**kwargs):
            raise HTTPException(503,'rotation configuration unavailable')
        monkeypatch.setattr(S,'load_config',unavailable)
        assert client.get(api).status_code==503
        shell=client.get(page)
        assert shell.status_code==200 and 'no-store' in shell.headers['cache-control']
        assert f'data-receipt-scope="{scope}"' in shell.text


@pytest.mark.parametrize('index,other,operate,manage',[
    (0,False,False,False),(0,True,False,False),(1,False,True,False),(1,True,False,False),
    *[(i,other,True,True) for i in range(2,6) for other in (False,True)]])
def test_effective_role_entry_and_target_circle(today,index,other,operate,manage):
    no=f'97100{index}{int(other)}'
    with TestClient(app) as client:
        login(client,no)
        assert ok(client.get('/api/me'))['rotation_entry']
        who=ok(client.get('/api/rotation-board/whoami'))
        assert who['capabilities']['can_operate']==operate and who['capabilities']['can_manage']==manage
        assert who['capabilities']['screen_account_admin']==(index==4 and not other)
        board=ok(client.get('/api/rotation-board/board'))
        assert board['identity']['attraction_name']==('热力追踪' if operate or not other else '矮人迷宫')
        assert who['attraction_name']==board['identity']['attraction_name']
        if operate:assert board['day']['ruleVersion']==2
        else:
            assert client.post('/api/rotation-board/act',json={'action':'pool','pid':'9710000','pool':'rest'}).status_code==403
        assert client.get('/api/rotation-board/config').status_code==(200 if manage else 403)
        review = client.get('/api/rotation-board/review', params={'date': date.today().isoformat()})
        assert review.status_code == (200 if manage else 403)
        query = {'period': {'start': date.today().isoformat(), 'end': date.today().isoformat()}}
        for body in (query, dict(query, detail={'metric':'timeouts'})):
            analytics=client.post('/api/rotation-board/analytics',json=body)
            assert analytics.status_code==(200 if manage else 403), analytics.text
            if manage:
                assert 'no-store' in analytics.headers['cache-control']
        if manage:
            assert client.post('/api/rotation-board/analytics',json=dict(query,attraction_id=99)).status_code==422
        if manage:
            assert review.json()['frames']
            assert client.get('/api/rotation-board/review?date=2026-02-31').status_code == 400
        notes = '/api/rotation-board/day-notes/'+board['clock']['date']
        assert client.get(notes).status_code == 200
        rejected = client.post(notes+'/delete', json={'upload':-1})
        assert rejected.status_code == (409 if operate else 403)


def test_base_gsm_from_another_circle_can_manage_screen_when_assigned_heat_pursuit():
    with TestClient(app) as client:
        login(client, '9710041')
        with SessionLocal() as db:
            circle = db.query(Attraction).filter_by(name='热力追踪').one()
            manager = db.query(Employee).filter_by(employee_no='9710041').one()
            scope = ManagementScope(employee_id=manager.id, attraction_id=circle.id, starts_on=date.today().isoformat())
            db.add(scope)
            db.flush()
            scope_id = scope.id
            db.commit()
        try:
            who = ok(client.get('/api/rotation-board/whoami'))
            assert who['capabilities']['screen_account_admin']
            assert ok(client.get('/api/rotation-screen/accounts'))['items']
            assert ok(client.get('/api/rotation-board/contacts'))['can_edit']
        finally:
            with SessionLocal() as db:
                db.query(ManagementScope).filter_by(id=scope_id).delete()
                db.commit()


def test_rotation_contacts_follow_tr_roles_and_require_scoped_gsm():
    endpoint = '/api/rotation-board/contacts'
    work_date = date.today().isoformat()
    with SessionLocal() as db:
        heat = db.query(Attraction).filter_by(name='热力追踪').one()
        cm = db.query(Role).filter_by(code='CM').one()
        tr = db.query(Role).filter_by(code='TR').one()
        new_trainer = Employee(employee_no='9710900', name='联络测试培训师', attraction_id=heat.id,
                               is_active=True, hired_on=work_date)
        db.add(new_trainer)
        db.flush()
        aid, trainer_id, cm_id = heat.id, new_trainer.id, cm.id
        assignment = EmployeeRoleAssignment(employee_id=trainer_id, role_id=tr.id, starts_on=work_date)
        db.add(assignment)
        db.flush()
        assignment_id = assignment.id
        db.info['rotation_formal'] = True
        cfg = S.load_config(db, aid)
        prior = cfg.settings_json
        work_day, _ = S.clock_now(cfg)
        prior_contact_records = db.query(F.RotationEvent).filter_by(attraction_id=aid, event_type='contacts_save').count()
        db.commit()
    try:
        with TestClient(app) as client:
            assert client.get(endpoint).status_code == 401
            login(client, '9710040')
            before = ok(client.get(endpoint))
            assert before['can_edit']
            assert trainer_id in {item['id'] for item in before['items']}
            assert '正式模拟TR1' not in {item['name'] for item in before['items']}
            order = [item['id'] for item in reversed(before['items'])]
            payload = {'order': order, 'pinned': [trainer_id], 'revision': before['revision']}
            for no in ('9710000', '9710010', '9710020', '9710041', '9710050'):
                with TestClient(app) as reader:
                    login(reader, no)
                    assert not ok(reader.get(endpoint))['can_edit']
                    assert reader.put(endpoint, json=payload).status_code == 403
            assert client.put(endpoint, json={**payload, 'order': order + [trainer_id]}).status_code == 400
            saved = ok(client.put(endpoint, json=payload))
            assert saved['items'][0] == {'id': trainer_id, 'name': '联络测试培训师', 'pinned': True}
            assert saved == ok(client.get(endpoint))
            assert client.put(endpoint, json=payload).status_code == 409
            ok(client.put('/api/rotation-board/config', json={'settings': {'breakMin': 18}}))
            assert saved == ok(client.get(endpoint))
            with SessionLocal() as db:
                db.get(EmployeeRoleAssignment, assignment_id).role_id = cm_id
                db.commit()
            refreshed = ok(client.get(endpoint))
            assert trainer_id not in {item['id'] for item in refreshed['items']}
            assert client.put(endpoint, json={**payload, 'revision': saved['revision']}).status_code == 409
            with SessionLocal() as db:
                events = db.query(F.RotationEvent).filter_by(attraction_id=aid, event_type='contacts_save')
                assert events.count() == prior_contact_records + 1
                event = events.order_by(F.RotationEvent.id.desc()).first()
                assert event.work_date == work_day and event.actor_type == 'employee'
                assert json.loads(event.detail_json) == {
                    'rotation_actor_no': '9710040', 'contact_count': len(order), 'pinned_count': 1,
                }
    finally:
        with SessionLocal() as db:
            db.info['rotation_formal'] = True
            S.load_config(db, aid).settings_json = prior
            db.delete(db.get(EmployeeRoleAssignment, assignment_id))
            db.delete(db.get(Employee, trainer_id))
            db.commit()


@pytest.mark.parametrize('index',range(2,6))
def test_cross_circle_manager_reads_writes_and_receipts_target_only_heat_pursuit(today,index):
    with SessionLocal() as db:
        db.info['rotation_formal']=True
        other_id=db.query(Attraction.id).filter_by(name='矮人迷宫').scalar()
        with S.transaction(db):
            cfg=S.load_config(db,other_id);cfg.settings_json=json.dumps({'breakMin':31})
        other_before=(cfg.lines_json,cfg.settings_json,cfg.clock_json)
        sandbox_before=db.query(S.RotationEvent).count()
        actor_id=db.query(Employee.id).filter_by(employee_no=f'97100{index}1').scalar()
    with TestClient(app) as client:
        login(client,f'97100{index}1')
        ok(client.put('/api/rotation-board/config',json={'settings':{'breakMin':17}}))
        assert ok(client.get('/api/rotation-board/config'))['settings']['breakMin']==17
        day=ok(client.get('/api/rotation-board/board'))['day']
        p=next(p for p in day['persons'] if p['pid']=='9710000')
        token=p['confirmationTokens']['depart']
        result=ok(client.post('/api/rotation-board/act',json={'action':'depart','pid':p['pid'],
                  'confirmation_token':token,'expected_line':p['assign']['line'],'attraction_id':other_id}))
        assert result['executed']
        status=ok(client.get('/api/rotation-board/confirmation',params={'date':day['date'],'token':token}))
        assert status['confirmed']
        logs=ok(client.get('/api/rotation-board/log',params={'date':day['date']}))['items']
        assert any(r['type']=='depart' and r['employee_no']==p['pid'] for r in logs)
        ok(client.get('/api/rotation-board/daily',params={'month':day['date'][:7]}))
        ok(client.get('/api/rotation-board/daily/'+day['date']))
        ok(client.get('/api/rotation-board/roster',params={'date':day['date']}))
        assert client.post('/api/rotation-board/me/act',json={'action':'depart','pid':'9710000','confirmation_token':token}).status_code==403
    with SessionLocal() as db:
        db.info['rotation_formal']=True
        cfg=S.load_config(db,other_id)
        assert (cfg.lines_json,cfg.settings_json,cfg.clock_json)==other_before
        assert not S.day_row(db,other_id,date.today().isoformat())
        assert db.query(F.RotationEvent).filter_by(attraction_id=today,event_type='depart',actor_id=actor_id).count()
        assert db.query(S.RotationEvent).count()==sandbox_before


def test_screen_rejects_every_non_confirmation_action_without_writes(today):
    with TestClient(app) as screen:
        ok(screen.post('/api/login',json={'employee_no':'6666666','password':'1243'}))
        state=ok(screen.get('/api/rotation-screen/state'))
        assert state['formal'] and state['day']['date']==date.today().isoformat()
        before=state['day']
        assert screen.get('/api/rotation-board/review', params={'date':before['date']}).status_code in (401,403)
        assert screen.post('/api/rotation-board/analytics',json={'period':{'start':before['date'],
                                                                        'end':before['date']}}).status_code in (401,403)
        with SessionLocal() as db:count=db.query(F.RotationEvent).count()
        for action in S.LIVE_ACTIONS-S.SCREEN_ACTIONS:
            response=screen.post('/api/rotation-screen/act',json={'action':action,'pid':'9710000',
                               'line':'A1','i':0,'pool':'rest','confirmation_token':'x'*64})
            assert response.status_code==403,(action,response.text)
        after=ok(screen.get('/api/rotation-screen/state'))['day']
        assert after['lines']==before['lines']
        with SessionLocal() as db:assert db.query(F.RotationEvent).count()==count


def test_screen_can_confirm_depart_and_rest(today):
    with TestClient(app) as manager,TestClient(app) as screen:
        login(manager,'9710021')
        ok(manager.put('/api/rotation-board/config',json={'settings':{'mealForceAfterStart':2000}}))
        ok(screen.post('/api/login',json={'employee_no':'6666666','password':'1243'}))
        day=ok(screen.get('/api/rotation-screen/state'))['day']
        p=next(p for p in day['persons'] if p['pid']=='9710000')
        token=p['confirmationTokens']['depart']
        assert ok(screen.post('/api/rotation-screen/act',json={'action':'depart','pid':p['pid'],
                  'confirmation_token':token,'expected_line':p['assign']['line']}))['executed']
        status=ok(screen.get('/api/rotation-screen/confirmation',params={'date':day['date'],'token':token}))
        assert status['confirmed']
        ok(manager.post('/api/rotation-board/act',json={'action':'pool','pid':p['pid'],'pool':'pending'}))
        p=next(q for q in ok(screen.get('/api/rotation-screen/state'))['day']['persons'] if q['pid']==p['pid'])
        assert ok(screen.post('/api/rotation-screen/act',json={'action':'arrive','pid':p['pid'],
                  'confirmation_token':p['confirmationTokens']['arrive'],'meal_choice':'rest'}))['executed']
        q=next(q for q in ok(screen.get('/api/rotation-screen/state'))['day']['persons'] if q['pid']==p['pid'])
        assert q['state']=='rest'


def test_screen_rejects_employee_and_retired_passwordless_screen_session():
    with TestClient(app) as client:
        login(client,'9710040')
        for endpoint in ('me','state','stream'):
            assert client.get(f'/api/rotation-screen/{endpoint}').status_code==401

        token=new_session_token()
        with SessionLocal() as db:
            account=db.query(RotationAccount).filter_by(kind=KIND_SCREEN).one()
            employee=db.query(Employee).filter_by(employee_no='9710040').one()
            # Persist the session shape produced by the former sandbox entry.
            db.add(RotationAccountSession(account_id=account.id,entered_by_id=employee.id,
                                          token_hash=token_hash(token),expires_at=datetime.now()+timedelta(hours=1)))
            db.commit()
        client.cookies.set(ACCOUNT_COOKIE,token)
        for endpoint in ('me','state','stream'):
            assert client.get(f'/api/rotation-screen/{endpoint}').status_code==403


def test_screen_stream_uses_formal_clock_and_closes_after_device_logout(today,monkeypatch):
    with TestClient(app) as screen:
        login_result=ok(screen.post('/api/login',json={'employee_no':'6666666','password':'1243'}))
        assert login_result['redirect']=='/rotation/screen'
        assert ok(screen.get('/api/rotation-screen/me'))['attraction_name']=='热力追踪'

        now=0
        monkeypatch.setattr(rotation_screen,'monotonic',lambda: now)

        async def connected():
            return False

        async def consume():
            nonlocal now
            request=SimpleNamespace(cookies=dict(screen.cookies),is_disconnected=connected)
            response=await rotation_screen.stream(request)
            events=response.body_iterator
            assert await anext(events)==f'data: {runtime_for(formal=True).version}\n\n'
            ok(screen.post('/api/rotation-screen/logout'))
            now=16
            with pytest.raises(StopAsyncIteration):
                await anext(events)

        asyncio.run(consume())
        assert screen.get('/api/rotation-screen/me').status_code==401


def test_service_layer_also_rejects_screen_placement(today):
    with SessionLocal() as db:
        db.info['rotation_formal']=True
        with pytest.raises(S.ActionError,match='大屏只可'):
            S.do_live_action(db,today,RotationActor('screen','合成大屏'),{'action':'pool','pid':'9710000','pool':'rest'})
