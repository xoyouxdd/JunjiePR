import pytest
from datetime import date, timedelta
from uuid import uuid4
from test_announcements import (client, login, form, ok, publish, SessionLocal, EmployeeLOAPeriod, employee,
                                config, Employee, domain, receipt, AnnouncementTrainingCode, AnnouncementNotification)
from app import announcement_training


def test_publisher_favorite_without_delivery(client):
    login(client)
    a = publish(client, tiers=['frontline'])
    assert a['receipt'] is None and a['can_edit']
    path = f"/api/announcements/{a['id']}"
    ok(client.post(path+'/favorite'))
    assert ok(client.get(path))['favorite']
    assert [item['id'] for item in ok(client.get('/api/announcements?view=favorites'))['items']] == [a['id']]
    ok(client.post(path+'/favorite?enabled=false'))
    assert not ok(client.get('/api/announcements?view=favorites'))['items']


@pytest.mark.parametrize("training", [False, True])
def test_scheduled_version_activates_once(client, monkeypatch, training):
    login(client)
    config = {}
    if training:
        trainer = next(e for e in ok(client.get('/api/announcements/training-options'))['items']
                       if e['employee_no'] == 'TRTEST01')
        config = dict(confirmation_level=3, training_required=True, trainer_ids=[trainer['id']])
    a = publish(client, tiers=['frontline'], **config)
    path = f"/api/announcements/{a['id']}"
    if training:
        login(client, 'TRTEST01')
        ok(client.post(path+'/training/codes', json={'version': 1, 'hours': 2, 'request_key': uuid4().hex}))
    login(client, 'CMTEST01')
    ok(receipt(client, a, action='read'))
    login(client)
    due = date.today() + timedelta(days=2)
    data = form(client, tiers=['frontline'], effective_on=due.isoformat(), expected_version=1,
                title='新版公告', change_summary='后天调整要求', **config)
    new = ok(client.post(path+'/versions', json=data))
    assert not new['effective'] and new['current_version'] == 1 and new['version'] == 2
    assert ok(client.post(path+'/versions', json=data))['version_id'] == new['version_id']
    assert client.post(path+'/versions', json=dict(data, request_key=uuid4().hex)).status_code == 409
    assert ok(client.get(path))['scheduled']['number'] == 2
    login(client, 'CMTEST01')
    assert ok(client.get('/api/announcements?view=pending'))['items'][0]['version'] == 1
    assert client.get(path+'?version=2').status_code == 404
    if training:
        with SessionLocal() as db:
            assert db.query(AnnouncementTrainingCode).filter_by(version_id=a['version_id']).one().ended_at is None
            assert not db.query(AnnouncementNotification).filter_by(announcement_id=a['id'],kind='training').filter(
                AnnouncementNotification.message.contains('V2')).count()
    else:
        ok(receipt(client, a, action='confirm', acknowledged=True))

    class ActivationDate(date):
        @classmethod
        def today(cls):
            return due

    for module in (domain, announcement_training):
        monkeypatch.setattr(module, 'date', ActivationDate)
    for _ in range(2):
        items = ok(client.get('/api/announcements?view=pending'))['items']
        assert len(items) == 1 and items[0]['version'] == 2 and items[0]['effective']
    assert receipt(client, a, action='read').status_code == 409
    if training:
        with SessionLocal() as db:
            assert db.query(AnnouncementTrainingCode).filter_by(version_id=a['version_id']).one().ended_at
            assert db.query(AnnouncementNotification).filter_by(announcement_id=a['id'],kind='training').filter(
                AnnouncementNotification.message.contains('V2')).count() == 1
    else:
        assert ok(client.get(path+'?version=1'))['receipt']['confirmed_at']


@pytest.mark.parametrize('finish',['revise','withdraw'])
@pytest.mark.parametrize('loa', [False, True])
def test_old_count(client,finish,loa):
    cm=employee(config(client),'CMTEST01')
    login(client)
    a=publish(client,tiers=['frontline'])
    path=f"/api/announcements/{a['id']}"
    login(client,'CMTEST02')
    ok(receipt(client,a,action='read'))
    ok(receipt(client,a,action='confirm',acknowledged=True))
    login(client)
    with SessionLocal() as db:
        if loa:
            db.add(EmployeeLOAPeriod(employee_id=cm['id'], starts_on=date.today().isoformat(),
                                     ends_on=None, created_by=cm['id'], created_by_name='模拟', note='announcement-test'))
        else:
            db.get(Employee,cm['id']).attraction_id=next(i for i in domain.live_circles(db) if i!=cm['attraction_id'])
        db.commit()
    record=lambda:ok(client.get(path+'/records?version=1'))
    from io import BytesIO
    from openpyxl import load_workbook
    def sheet():
        r=client.get(path+'/export?version=1&format=xlsx')
        assert r.status_code==200
        ws=load_workbook(BytesIO(r.content),read_only=True).active
        return [v[0] for v in ws.iter_rows(values_only=True) if v[0] and '应签' in str(v[0])]
    old=record()
    before = sheet()
    if finish=='revise':
        ok(client.post(path+'/versions',json=form(client,tiers=['frontline'],expected_version=1,change_summary='示例调整')))
    else:
        ok(client.post(path+'/withdraw',json={'reason':'合成撤回','expected_version':1}))
    end=record()
    for labels in (before, sheet()):
        assert '应签 3 · 已签 1' in labels[0] and '签收率 33%' in labels[1]
    for label,r in [('before',old),('after',end)]:
        item=next(x for x in r['items'] if x['employee_id']==cm['id'])
        assert item['status'] == ('suspended' if loa else 'exited')
        assert sum(g['required'] for g in r['groups']) == 3
    assert old['counts']==end['counts']
