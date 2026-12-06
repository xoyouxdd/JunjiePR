"""Weekly lease, retention, rollback and publication boundaries on isolated SQLite data."""
from types import SimpleNamespace
import pytest
from app.rotation import daily, weekly, service as S
from app.rotation.access import RotationActor
from test_rotation_transaction_boundaries import formal_rotation, rotation, DAY

NEXT = '2026-10-05'


@pytest.mark.parametrize(('day','clock','allowed'), [
    (NEXT, (DAY, 1455), True), (DAY,(DAY,1455),False),
    (NEXT,(NEXT,390-1/60),True), (NEXT,(NEXT,390),False)])
def test_publication_uses_calendar_time(day,clock,allowed):
    assert weekly.sync_window(day,clock) is allowed


def test_same_day_weekly_sync_before_and_at_cutoff(formal_rotation):
    aid=formal_rotation.attraction_id
    user=SimpleNamespace(id=8,name='主管',employee=SimpleNamespace(employee_no='001'))
    actor=RotationActor('supervisor',user.name,formal=True,member_employee_no='001')
    tomorrow='2026-10-06'
    shifts={str(i):'07:15-16:15' for i in range(1,12)}
    shifts['early']='05:00-13:00'
    with formal_rotation.factory() as db:
        cfg=S.load_config(db,aid)
        parsed={'people':{pid:{'name':pid} for pid in shifts},'days':{d:shifts for d in (NEXT,tomorrow)}}
        uid=S.save_roster(db,aid,parsed,scope='week',file_name='原周表',uploader_id=None,uploader_name='主管').id
        def clock(at):
            S.set_sim_clock(cfg,NEXT,at,paused=True)
            db.commit()
        def save(revision,**body):
            args={'upload':uid,'revision':revision}
            token=weekly.action(db,aid,NEXT,{**args,'action':'lock'},user,actor)['token']
            return weekly.action(db,aid,NEXT,{**args,'action':'save','token':token,**body},user,actor)
        def mark(day,pid,mark,note):
            return dict(day=day,pid=pid,cell={**weekly.EMPTY,'shift':shifts[pid],'mark':mark,'note':note})
        clock(60)
        S.do_draft_action(db,aid,actor,{'action':'draft_generate','date':NEXT})
        S.do_draft_action(db,aid,actor,{'action':'publish','date':NEXT})
        state=S.day_state(S.day_row(db,aid,NEXT))
        key,pid=next(iter(state['plan']['crew'].items()))
        clock(390-1/60)
        save(1,changes=[mark(NEXT,pid,'病假','早班备注'),mark(NEXT,'early','放休','')])
        live=S.day_state(S.day_row(db,aid,NEXT))
        replacement=live['plan']['crew'][key]
        assert replacement!=pid and live['persons']['early']['state']=='away'
        assert live['dailyOpening']['state']['plan']['crew'][key]==pid
        for k,v in state['plan']['crew'].items():
            if k!=key: assert live['plan']['crew'][k]==v
        assert daily.day_payload(db,aid,NEXT)['opening_source']=='weekly_sync'
        line,index=key.split('#')
        def assigned(view):
            posts=next(item['posts'] for item in view['day']['lines'] if item['id']==line)
            return posts[int(index)]['occ']
        assert assigned(S.screen_payload(db,aid,committed_only=True))==replacement
        assert assigned(daily.day_payload(db,aid,NEXT,'05:00'))==pid
        assert weekly.day_notes(db,aid,NEXT)['items'][0]['text']=='早班备注'
        before=S.day_row(db,aid,NEXT).state_json
        clock(390)
        result=save(2,changes=[mark(NEXT,pid,'放休','晚改'),mark(tomorrow,pid,'病假','明天')])
        assert '仅更新周表' in result['days'][NEXT]
        assert S.day_row(db,aid,NEXT).state_json==before
        assert assigned(S.screen_payload(db,aid,committed_only=True))==replacement
        assert S.roster_for(db,aid,tomorrow)['weekly'][pid]['mark']=='病假'
        save(3,restore=1)
        assert S.day_row(db,aid,NEXT).state_json==before
        assert S.roster_for(db,aid,tomorrow)['weekly'][pid]['mark']==''
        notes=weekly.day_notes(db,aid,NEXT)
        assert notes['items'][0]['text']=='早班备注'
        weekly.delete_note(db,aid,NEXT,{**notes['items'][0],'upload':uid,'revision':notes['revision']},user,actor)
        assert weekly.day_notes(db,aid,NEXT)['items']==[]
        S.save_roster(db,aid,{'people':{'new':{'name':'新名单'}},'days':{NEXT:{'new':'OFF'}}},
                      scope='week',file_name='重导周表',uploader_id=None,uploader_name='主管')
        assert daily.day_payload(db,aid,NEXT)['roster']['file_name']=='原周表'
        assert S.board_payload(db,aid,committed_only=True)['roster']['file_name']=='原周表'
        assert weekly.day_notes(db,aid,NEXT)['upload']==uid


def test_weekly_early_onpost_exit_preserves_seat_until_confirmation():
    from app.rotation import forecast, weekly_plan
    from test_rotation_forecast import fixture
    eng=fixture((1,1),now=380)
    for p in eng.P.values():
        p['start']=300
    target=eng.P['A0']
    target.update(lineStart=310,continuousStart=310)
    eng.line('A')['posts'][0]['since']=310
    weekly_plan.update_live_person(eng,'A0',dict(start=300,end=780,role='rotation',absences=[],
                                   weeklyMark='放休',initialPool='away'),380,'主管')
    forecast.plan(eng,380)
    owner=next(p for p in eng.P.values() if (p.get('assign') or {}).get('target')=='A0')
    assert target['state']=='onpost' and target['lineStart']==310
    assert eng.line('A')['posts'][0]['since']==310
    assert forecast.execute(eng,owner['pid'],380,'员工','A')['executed']
    assert eng.line('A')['posts'][0]['occ']==owner['pid']
    assert target['state']=='away' and target['away']['reason']=='放休'


@pytest.mark.parametrize(('absence_start', 'expected'), [(420, False), (432, True), (435, True)])
def test_seven_post_checks_absence_at_seven(absence_start, expected):
    from app.rotation import weekly_plan
    person = dict(role='rotation', start=420, end=960, absences=[{'start': absence_start, 'end': 480}])
    assert weekly_plan.eligible(person, {}, 'seven', 435) is expected
    assert not weekly_plan.eligible(person, {}, 'crew', 435)


def test_weekly_mark_keeps_shift_and_includes_unscheduled_leave_in_outside_list():
    cells={'1':'OFF','2':'07:15-16:00','3':'07:00-16:00'}
    roster={'people':{pid:{'name':pid} for pid in cells},'days':{NEXT:cells},
            'weekly':{pid:{**weekly.EMPTY,'shift':shift,'mark':'放休'} for pid,shift in cells.items()}}
    people,off=S.E.roster_people(NEXT,roster,435)
    assert [(p['pid'],p['weeklyMark'],p['weeklyShift']) for p in off]==[('1','放休','OFF')]
    assert [(p['start'],p['end'],p['initialPool']) for p in people.values()]==[(435,960,'away'),(420,960,'away')]


def test_weekly_lock_rollback_and_retention(formal_rotation):
    aid = formal_rotation.attraction_id
    user = SimpleNamespace(id=8,name='值班主管',employee=SimpleNamespace(employee_no='001'))
    actor = RotationActor('supervisor',user.name,formal=True,member_employee_no='001')
    with formal_rotation.factory() as db:
        parsed={'people':{'101':{'name':'员工甲'}},'days':{DAY:{'101':'07:15-16:00'},NEXT:{'101':'07:15-16:00'}}}
        uid=S.save_roster(db,aid,parsed,scope='week',file_name='test.xlsx',uploader_id=None,uploader_name='导入').id

        def send(action, rev, token='', **extra):
            payload=dict(action=action,upload=uid,revision=rev,token=token,**extra)
            return weekly.action(db,aid,DAY,payload,user,actor)

        def change(day, **fields):
            return {'day':day,'pid':'101','cell':{**weekly.EMPTY,'shift':'07:15-16:00',**fields}}

        token=send('lock',1)['token']
        assert weekly.status(db,aid,DAY)['owner']==user.name
        with pytest.raises(S.ConfirmationConflict):send('lock',1)
        with pytest.raises(S.ConfirmationConflict):send('save',1,'wrong',changes=[change(NEXT,note='失效')])
        with pytest.raises(S.ActionError):send('save',1,token,changes=[change(DAY,note='不应落库'),change(NEXT,shift='bad')])
        assert weekly.read(db,aid,DAY)['revision']==1
        send('save',1,token,changes=[change(DAY,note='仅周表'),change(NEXT,note='未来备注')])
        assert S.roster_for(db,aid,DAY)['weekly']=={}
        assert S.roster_for(db,aid,NEXT)['weekly']['101']['note']=='未来备注'
        token=send('lock',2)['token']
        notes=weekly.day_notes(db,aid,NEXT)
        item=next(n for n in notes['items'] if n['kind']=='weekly')
        deletion={**item,'upload':notes['upload'],'revision':notes['revision']}
        with pytest.raises(S.ConfirmationConflict,match='维护'):
            weekly.delete_note(db,aid,NEXT,deletion,user,actor)
        with pytest.raises(S.ConfirmationConflict):send('save',1,token,restore=1)
        send('save',2,token,restore=1)
        assert S.roster_for(db,aid,NEXT)['weekly']['101']['note']==''
        for rev in range(3,101):
            token=send('lock',rev)['token']
            send('save',rev,token,changes=[change(NEXT,note=str(rev))])
        doc=weekly.read(db,aid,DAY)
        assert [h['revision'] for h in doc['history']]==list(range(101,1,-1))
        token=send('lock',101)['token']
        with pytest.raises(S.ActionError):send('save',101,token,restore=1)
        assert send('save',101,token,restore=2)['revision']==102
        assert S.roster_for(db,aid,NEXT)['weekly']['101']['note']=='未来备注'
        with pytest.raises(S.ConfirmationConflict):
            weekly.delete_note(db,aid,NEXT,deletion,user,actor)
        weekly.delete_note(db,aid,NEXT,{**deletion,'revision':102},user,actor)
        assert weekly.day_notes(db,aid,NEXT)['items']==[]
        assert S.roster_for(db,aid,NEXT)['weekly']['101']=={**weekly.EMPTY,'shift':'07:15-16:00'}
