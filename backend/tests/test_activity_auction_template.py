"""Auction template visibility, per-item eligibility, and point settlement."""
from datetime import timedelta

from test_activities import client, create, employee_id, expire, find, key, login, money, post, SessionLocal
from test_activity_photos import picture, upload
from app.activities_models import Activity
from app.services.activities import now
from app.services.activity_export import export_snapshot
from app.v2_models import Attraction, Employee


def auction_lot(name, *, titles, circles=(), price=50, step=5, opening_offset=-30, photo_id=None):
    return {'name': name, 'price': price, 'step': step, 'extend_seconds': 0,
            'auction_rules': {'starts_at': (now()+timedelta(minutes=opening_offset)).isoformat(),
                              'circle_ids': list(circles), 'titles': titles},
            'prizes': [{'name': name, 'quantity': 1, 'photo_id': photo_id}]}


def test_lot_scopes_use_current_circle_title_and_protect_direct_photo_access(client):
    with SessionLocal() as db:
        circle_id = db.get(Employee, employee_id('CMTEST01')).attraction_id
        other_circle = db.query(Attraction.id).filter_by(name='矮人迷宫').scalar()
        intern = db.get(Employee, employee_id('CMTEST02'))
        previous_type = intern.employee_type
        intern.employee_type = 'Intern'
        db.commit()
    try:
        login(client, 'GSMTEST01')
        restricted_photo = upload(client, picture((120, 120)))
        event = create(client, 'auction', template_key='auction', lots=[
            auction_lot('CM 专场拍品', titles=['CM'], circles=[circle_id]),
            auction_lot('TR 专场拍品', titles=['TR'], photo_id=restricted_photo['id']),
            auction_lot('LEAD 专场拍品', titles=['LEAD'], circles=[circle_id]),
            auction_lot('实习生专场拍品', titles=['INTERN']),
            auction_lot('跨圈 LEAD 与指定圈 TR 混合拍品', titles=['TR','LEAD'], circles=[other_circle]),
        ])
        event_id = event['id']
        for employee, visible_indices in [('CMTEST01', [0]), ('TRTEST01', [1]), ('TATEST01', [1]),
                ('SUPTEST01', [2, 4]), ('TAGSMTEST01', [2, 4]), ('CMTEST02', [3]),
                ('AMTEST01', [2, 4]), ('OMTEST01', [2, 4])]:
            login(client, employee)
            visible_ids = [event['lots'][index]['id'] for index in visible_indices]
            assert [row['id'] for row in find(client, event_id)['lots']] == visible_ids
            live = client.get('/api/activities/auction-live', params={'event_id': event_id})
            assert live.status_code == 200 and live.headers['Cache-Control'] == 'private, no-store'
            assert [row['id'] for row in live.json()['events'][0]['lots']] == visible_ids
            assert client.get(restricted_photo['url']).status_code == (200 if 1 in visible_indices else 404)
            denied = next(lot['id'] for index, lot in enumerate(event['lots']) if index not in visible_indices)
            assert post(client, f'lots/{denied}/bid', amount=50, accepted_default_terms=True).status_code == 404
            assert post(client, f'lots/{denied}/join', count=1).status_code == 404
            assert post(client, f'lots/{denied}/cancel', reason='测试越权').status_code == 404
        client.post('/api/logout')
        assert client.post('/api/login', json={'employee_no':'HR01', 'password':'HR123'}).status_code == 200
        assert client.get(f'/api/activities/{event_id}').status_code == 404
        assert client.get('/api/activities', params={'event_id': event_id}).json()['items'] == []
        login(client, 'CMTEST01')
        with SessionLocal() as db:
            employee = db.get(Employee, employee_id('CMTEST01'))
            employee.attraction_id = None
            db.commit()
        try:
            assert client.get(f'/api/activities/{event_id}').status_code == 404
        finally:
            with SessionLocal() as db:
                db.get(Employee, employee_id('CMTEST01')).attraction_id = circle_id
                db.commit()
    finally:
        with SessionLocal() as db:
            db.get(Employee, employee_id('CMTEST02')).employee_type = previous_type
            db.commit()


def test_each_lot_requires_first_bid_consent_and_default_rounds_half_up_once(client):
    event = create(client, 'auction', template_key='auction', lots=[
        auction_lot('折叠椅', titles=['CM'], price=42, step=8),
        auction_lot('保温箱', titles=['CM'], price=31),
        auction_lot('未来开放的拍品', titles=['CM'], opening_offset=30),
    ])
    first, second, future = [lot['id'] for lot in event['lots']]
    money('CMTEST01', 70)
    login(client, 'CMTEST01')
    assert post(client, f'lots/{future}/bid', amount=50, accepted_default_terms=True).status_code == 409
    assert post(client, f'lots/{first}/bid', amount=42).status_code == 422
    assert post(client, f'lots/{first}/bid', amount=42, accepted_default_terms=True).status_code == 200
    assert post(client, f'lots/{first}/bid', amount=50).status_code == 200
    assert post(client, f'lots/{second}/bid', amount=31).status_code == 422
    assert post(client, f'lots/{second}/bid', amount=31, accepted_default_terms=True).status_code == 409
    assert client.get('/api/activities').json()['balance']['available'] == 20
    expire(first)
    award = find(client, event['id'])['lots'][0]['awards'][0]
    path = f"awards/{award['id']}/auction-default"
    assert post(client, path, reason='放弃拍品', accepted=False).status_code == 422
    body = {'request_key': key(), 'reason': '放弃拍品', 'accepted': True}
    response = client.post('/api/activities/'+path, json=body)
    assert response.json() == {'id': award['id'], 'state': 'defaulted', 'penalty': 13, 'refund': 37}
    assert client.post('/api/activities/'+path, json=body).json() == response.json()
    assert post(client, path, reason='再次提交', accepted=True).status_code == 409
    assert client.get('/api/activities').json()['balance']['available'] == 57
    login(client, 'GSMTEST01')
    assert find(client, event['id'])['summary']['net_used'] == 13
    with SessionLocal() as db:
        export = export_snapshot(db, db.get(Activity, event['id']))
        assert (export['defaulted'], export['spent'], export['refund'], export['attention']) == (1, 50, 37, 0)


def test_overdue_default_and_organizer_shortage_settle_differently(client):
    event = create(client, 'auction', template_key='auction', lots=[
        auction_lot('逾期拍品', titles=['CM'], price=10),
        auction_lot('缺货拍品', titles=['CM'], price=20),
    ])
    money('CMTEST01', 50)
    login(client, 'CMTEST01')
    for lot in event['lots']:
        assert post(client, f"lots/{lot['id']}/bid", amount=lot['price'], accepted_default_terms=True).status_code == 200
        expire(lot['id'])
    login(client, 'GSMTEST01')
    overdue, shortage = [lot['awards'][0]['id'] for lot in find(client, event['id'])['lots']]
    assert post(client, f'awards/{overdue}/fulfill', action='expire', reason='超期未领取').status_code == 409
    with SessionLocal() as db:
        db.get(Activity, event['id']).claim_until = now()-timedelta(seconds=1)
        db.commit()
    expired = post(client, f'awards/{overdue}/fulfill', action='expire', reason='超期未领取')
    assert expired.json() == {'id': overdue, 'state': 'defaulted', 'penalty': 3, 'refund': 7}
    assert post(client, f'awards/{shortage}/fulfill', action='refund', reason='主办方缺货').status_code == 200
    login(client, 'CMTEST01')
    assert client.get('/api/activities').json()['balance']['available'] == 47


def test_live_snapshot_returns_released_balance_and_the_same_latest_price(client):
    event = create(client, 'auction', template_key='auction', lots=[auction_lot('竞价同步测试', titles=['CM', 'TR'])])
    lot_id = event['lots'][0]['id']
    live_url = '/api/activities/auction-live'
    money('CMTEST01', 100)
    money('TRTEST01', 100)
    login(client, 'CMTEST01')
    assert post(client, f'lots/{lot_id}/bid', amount=50, accepted_default_terms=True).status_code == 200
    assert client.get(live_url).json()['balance']['frozen'] == 50
    login(client, 'TRTEST01')
    assert post(client, f'lots/{lot_id}/bid', amount=55, accepted_default_terms=True).status_code == 200
    login(client, 'CMTEST01')
    response = client.get(live_url, params=[('event_id', event['id']), ('event_id', 999999)])
    assert response.status_code == 200
    snapshot = response.json()
    assert snapshot['balance']['available'] == 100 and snapshot['balance']['frozen'] == 0
    assert [row['id'] for row in snapshot['events']] == [event['id']]
    lot = snapshot['events'][0]['lots'][0]
    assert lot['highest_price'] == 55 and lot['has_bid'] is True and lot['leading'] is False
