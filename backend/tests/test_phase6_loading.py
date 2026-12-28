"""Isolated contracts for initial-page reads, visibility and JSON compression."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse, StreamingResponse

from test_announcements import client, form, login, ok
from app.static_compression import StaticTextGZipMiddleware


def test_default_library_matches_existing_reads(client):
    login(client)
    for i in range(23):
        ok(client.post('/api/learning', json={
            'title': '第六期流程指引 ' + str(i), 'body': '仅授权用户可阅读的内容' * 10,
        }))
    for employee in ('GSMTEST01', 'SUPTEST01', 'TRTEST01', 'CMTEST01'):
        login(client, employee)
        prior = ok(client.get('/api/learning/options'))
        assert 'initial_page' not in prior
        own = next((c for c in prior['circles'] if c['own']), prior['circles'][0])
        url = '/api/learning/options?initial=true'
        current = ok(client.get(url))
        circle = current.pop('initial_circle_id')
        page = current.pop('initial_page')
        assert current == prior and circle == own['id']
        assert page == ok(client.get('/api/learning', params={'circle_id': circle}))
        assert len(page['items']) <= 20
        assert all('body' not in r and 'assets' not in r for r in page['items'])
        if employee == 'GSMTEST01':
            assert len(page['items']) == 20 and page['pages'] >= 2
            check_encoding(client, url)
        restricted = next((c for c in prior['circles'] if not c['readable']), None)
        if restricted:
            listed = ok(client.get('/api/learning', params={'circle_id': restricted['id']}))
            assert all(r['locked'] for r in listed['items'])


def check_encoding(c, url):
    raw = c.get(url, headers={'Accept-Encoding': 'identity'})
    assert raw.status_code == 200 and len(raw.content) >= 1024
    assert 'content-encoding' not in raw.headers
    for encoding, expected in [('gzip', True), ('GZip', True), ('gzip;q=0, *;q=1', False)]:
        response = c.get(url, headers={'Accept-Encoding': encoding})
        assert response.status_code == 200
        assert response.json() == raw.json()
        assert ('gzip' == response.headers.get('content-encoding')) is expected
        assert 'accept-encoding' in response.headers['vary'].lower()
        assert 'no-store' in response.headers['cache-control']
        if expected:
            assert int(response.headers['content-length']) < len(raw.content)
        if '/learning/' in url:
            assert 'cookie' in response.headers['vary'].lower()


def test_scoring_and_announcement_scope(client):
    login(client, 'HR01')
    check_encoding(client, '/api/hr/scoring-config')
    login(client)
    template = form(client, confirmation_level=1)
    for i in range(3):
        ok(client.post('/api/announcements', json={
            **template, 'title': f'首屏检查 {i}', 'request_key': uuid4().hex,
        }))
    check_encoding(client, '/api/announcements/options?initial=true')
    login(client, 'CMTEST01')
    denied = client.get('/api/hr/scoring-config')
    assert denied.status_code == 403
    assert 'content-encoding' not in denied.headers


@pytest.mark.parametrize('path', ['/api/learning/options?initial=true', '/api/hr/scoring-config',
                                 '/api/announcements/options?initial=true'])
def test_never_transform_other_representations(path):
    async def endpoint(scope, receive, send):
        mode = dict(scope['headers']).get(b'x-mode', b'').decode()
        body = 'text' * 800
        if mode == 'stream':
            response = StreamingResponse(iter([body, body]), media_type='application/json')
        else:
            response = JSONResponse({'name': body}, status_code=403 if mode == 'forbidden' else 200)
            if mode == 'identity':
                response.headers['content-encoding'] = 'identity'
            if mode == 'no-transform':
                response.headers['cache-control'] = mode
        await response(scope, receive, send)

    c = TestClient(StaticTextGZipMiddleware(endpoint))
    for mode in ('identity', 'no-transform', 'forbidden', 'stream'):
        assert c.get(path, headers={'x-mode': mode}).headers.get('content-encoding') != 'gzip'
    assert 'content-encoding' not in c.get(path, headers={'Range': 'bytes=1-4'}).headers
    assert 'content-encoding' not in c.post(path).headers
    assert 'content-encoding' not in c.get(path + ('&' if '?' in path else '?') + 'q=example').headers
