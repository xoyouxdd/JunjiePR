"""First-open contracts exercised with the isolated announcement test application."""
from datetime import datetime
from uuid import uuid4

from sqlalchemy import event
from test_announcements import client, form, login, ok, receipt
from app import announcements as domain
from app.database.connection import engine, SessionLocal
from app.v2_models import Employee
from app.video_models import LearningVideo, VideoAudiencePolicy, VideoCircle, VideoProgress


def initial(client, resource, budget=None):
    statements = []

    def count(conn, cursor, sql, parameters, context, many):
        statements.append(sql.split()[0])

    event.listen(engine, 'before_cursor_execute', count)
    try:
        result = ok(client.get(resource + '/options?initial=true'))
    finally:
        event.remove(engine, 'before_cursor_execute', count)
    if budget:
        assert 0 < len(statements) < budget
    return result.pop('initial_page'), result


def test_video_first_page_is_scoped_and_bounded(client):
    resource = '/api/video-learning'
    login(client)
    with SessionLocal() as db:
        gsm = db.query(Employee).filter_by(employee_no='GSMTEST01').one()
        owner = db.query(Employee).filter_by(employee_no='HR01').one()
        for i in range(26):
            v = LearningVideo(owner_id=owner.id, attraction_id=gsm.attraction_id, title='演示 ' + str(i),
                              cover_title='学习', original_bytes=1, status='published', published_at=datetime.now(), duration=120)
            db.add(v)
            db.flush()
            db.add(VideoAudiencePolicy(video_id=v.id, local_attraction_id=gsm.attraction_id, codes='["all_gsm"]'))
            db.add(VideoCircle(video_id=v.id, attraction_id=gsm.attraction_id))
            db.add(VideoProgress(video_id=v.id, employee_id=gsm.id, position=i))
        db.commit()
    page, options = initial(client, resource, 60)
    assert page['total'] == 26 and len(page['items']) == page['next_offset'] == 24
    assert options == ok(client.get(resource + '/options'))
    assert page == ok(client.get(resource + '/videos'))
    last = ok(client.get(resource + '/videos?offset=24'))
    assert len(last['items']) == 2 and last['next_offset'] is None
    rows = page['items'] + last['items']
    assert [item['position'] for item in rows] == list(reversed(range(26)))
    for item in (rows[0], rows[-1]):
        assert item == ok(client.get(f"{resource}/videos/{item['id']}"))
    for account in ('CMTEST01', 'TRTEST01', 'SUPTEST01', 'HR01'):
        login(client, account)
        page, options = initial(client, resource, 60)
        assert options == ok(client.get(resource + '/options'))
        assert page == ok(client.get(resource + '/videos'))
        assert all(item['position'] == 0 for item in page['items'])
        if account == 'CMTEST01':
            assert page['total'] == 0
            assert client.get(f"{resource}/videos/{rows[0]['id']}").status_code == 404


def test_announcement_current_page_counts_history_and_search(client, monkeypatch):
    resource = '/api/announcements'
    login(client)
    template = form(client, confirmation_level=1)
    for i in range(23):
        title = ('Straße %_ ' if i in (0, 22) else '普通通知 ') + str(i)
        ok(client.post(resource, json={**template, 'title': title, 'request_key': uuid4().hex}))
    original = domain.sync_current
    calls = []

    def sync(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(domain, 'sync_current', sync)
    for account in ('GSMTEST01', 'SUPTEST01', 'TRTEST01', 'CMTEST01'):
        login(client, account)
        calls.clear()
        first, options = initial(client, resource, 150)
        assert len(calls) == 1
        assert options == ok(client.get(resource + '/options'))
        assert first == ok(client.get(resource + '?view=pending&page=1'))
    assert first['total'] == 23 and first['pages'] == 2
    assert not options['can_handover']
    second = ok(client.get(resource + '?page=2'))
    rows = first['items'] + second['items']
    assert len(first['items']) == 20 and len(second['items']) == 3
    assert [int(r['title'].split()[-1]) for r in rows] == list(reversed(range(23)))
    assert not any(r['can_manage'] or r['can_edit'] or r['owners'] or r['can_train'] for r in rows)
    for term in ('STRASSE', '%_', 'straße %_'):
        found = ok(client.get(resource, params={'q': term, 'category': template['category']}))
        assert found['items'] == [rows[0], rows[-1]] and found['total'] == 2
    assert not ok(client.get(resource + '?page=3'))['items']
    ok(receipt(client, rows[0], action='read'))
    assert initial(client, resource)[0]['total'] == 22
    history = ok(client.get(resource, params={'view': 'history', 'q': 'STRASSE'}))
    assert history['total'] == 1 and history['items'][0]['version_id'] == rows[0]['version_id']
    login(client)
    assert initial(client, resource)[0]['total'] == 23
