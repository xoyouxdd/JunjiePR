"""Concurrent snapshots, conditional writes and failure recovery in isolated SQLite."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from test_scoring_config import DAY, P, app, client, config, login, reset_policy
from app.services import concurrent_reads


URL = '/api/hr/scoring-config'
LEGACY = '/api/hr/score-rules'


@pytest.fixture
def restore_legacy_rates(client):
    # reset_policy covers ScoringPolicy only. These two API tests also write
    # dated GSM rates, which must not leak into a later default-rate check.
    from app.database.connection import SessionLocal
    from app.v2_models import RecognitionScoreRule as Rate, Role

    def rates(db):
        return db.query(Rate).join(Role, Role.id == Rate.role_id).filter(
            Role.code == "GSM", Rate.effective_date.in_([DAY, "2035-05-06", "2035-05-07"]))

    with SessionLocal() as db:
        saved = {r.id: (r.score, r.active) for r in rates(db)}
    yield
    with SessionLocal() as db:
        for row in rates(db):
            if row.id in saved:
                row.score, row.active = saved[row.id]
            else:
                db.delete(row)
        db.commit()


def test_legacy_original_body_with_etag_and_idempotent_retry(client, restore_legacy_rates):
    from app.database.connection import SessionLocal
    from app.v2_models import AuditLog

    def audits():
        with SessionLocal() as db:
            return db.query(AuditLog).filter_by(entity_type='recognition_score_rule').count()

    login(client, 'HR01')
    before = client.get(LEGACY)
    tag = before.headers['etag']
    assert tag == '"' + before.json()[0]['revision'] + '"'
    original = dict(role_code='GSM', score=8.12, effective_date='2035-05-06')
    count = audits()
    for invalid in ('*', 'W/' + tag, tag + ', ' + tag):
        assert client.post(LEGACY, json=original, headers={'If-Match':invalid}).status_code == 409
    first = client.post(LEGACY, json=original, headers={'If-Match':tag})
    assert first.status_code == 200 and first.headers['etag'] != tag
    current = first.headers['etag']
    assert client.post(LEGACY, json=original, headers={'If-Match':tag}).status_code == 409
    bad = dict(original, revision=tag[1:-1])
    assert client.post(LEGACY, json=bad, headers={'If-Match':current}).status_code == 409
    for _ in range(2):
        retry = client.post(LEGACY, json=original, headers={'If-Match':current})
        assert retry.status_code == 200 and retry.headers['etag'] == current
    assert audits() == count + 1
    # A new effective date with the same score still creates a real rule.
    another = dict(original, effective_date='2035-05-07')
    assert client.post(LEGACY, json=another, headers={'If-Match':current}).status_code == 200
    assert audits() == count + 2


@pytest.mark.parametrize('batch', [False, True])
def test_mismatched_workbench_versions_cannot_write(client, batch):
    login(client, 'HR01')
    original = config(client)
    assert original['editor_protocol'] == 1
    row = role(original['revision'], 15)
    payload = dict(revision=row['revision'], changes=[row]) if batch else row
    target = URL + ('/batch' if batch else '')
    headers = {'Sec-Fetch-Site':'same-origin'}
    for marker in (None, '0/' + DAY, '1/2035-01-01'):
        if marker:
            headers['X-Score-Editor'] = marker
        assert client.post(target, json=payload, headers=headers).status_code == 409
    assert config(client) == original
    headers['X-Score-Editor'] = '1/' + DAY
    assert client.post(target, json=payload, headers=headers).status_code == 200


def role(revision, value):
    return dict(revision=revision, kind='role', scope='frontline', code='GSM',
                effective_date=DAY, policy={'score': value})


def test_effective_lookup_is_scoped_to_day_rule_and_read_snapshot(client):
    from app.database.connection import SessionLocal
    from app.v2_models import ScoringPolicy

    versions = [
        ('role', 'frontline', 'GSM', '2026-10-20', 7),
        ('role', 'frontline', 'GSM', '2026-10-01', 2),
        ('role', 'supervisor', 'GSM', '2026-10-01', 3),
        ('level', 'frontline', 'GSM', '2026-10-01', 4),
        ('role', 'frontline', 'AM', '2028-01-01', 8),
    ]
    with SessionLocal() as db:
        for kind, scope, code, day, amount in versions:
            db.add(ScoringPolicy(kind=kind, scope=scope, code=code, effective_date=day,
                                 policy_json=P.dump({'score': amount})))
        db.flush()
        for day in ('2026-09-30', '2026-10-01', '2026-10-19', '2026-10-20', '2028-01-01'):
            lookup = P.effective_lookup(db, day)
            for kind, scope, code, *_ in versions:
                assert lookup(kind, scope, code) == P.resolve(db, kind, scope, code, day)
            assert lookup('role', 'frontline', 'missing') is None
        assert lookup('role', 'frontline', 'GSM') == {'score': 7}
        lookup('role', 'frontline', 'GSM')['score'] = 999
        assert lookup('role', 'frontline', 'GSM') == {'score': 7}
        db.rollback()
        assert P.effective_lookup(db, '2028-01-01')('role', 'frontline', 'GSM') is None
        assert lookup('role', 'frontline', 'GSM') == {'score': 7}


def test_revision_and_content_share_the_same_read_transaction(client, monkeypatch):
    before = config(client)
    other = TestClient(app)
    login(other, 'HR01')
    lookup = P.effective_lookup
    started, resume = Event(), Event()

    def pause(db, day):
        started.set()
        assert resume.wait(15)
        return lookup(db, day)

    monkeypatch.setattr(P, 'effective_lookup', pause)
    with ThreadPoolExecutor(1) as pool:
        try:
            future = pool.submit(client.get, URL)
            assert started.wait(15)
            saved = other.post(URL, json=role(before['revision'], 78))
            assert saved.status_code == 200
        finally:
            resume.set()
            other.close()
        assert future.result().json() == before
    assert client.get(URL).json()['revision'] == saved.json()['revision'] != before['revision']


@pytest.mark.parametrize('batch', [False, True])
def test_save_ack_cannot_belong_to_later_writer(client, batch):
    original = config(client)
    other = TestClient(app)
    login(other, 'HR01')
    committed, resume = Event(), Event()
    body = role(original['revision'], 11)
    if batch:
        body = dict(revision=original['revision'], changes=[body])

    def pause(session):
        if not committed.is_set():
            committed.set()
            assert resume.wait(15)

    event.listen(Session, 'after_commit', pause)
    try:
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(client.post, URL + ('/batch' if batch else ''), json=body)
            try:
                assert committed.wait(15)
                own = other.get(URL).json()['revision']
                assert own != original['revision']
                assert other.post(URL, json=role(own, 22)).status_code == 200
            finally:
                resume.set()
            reply = first.result().json()
    finally:
        other.close()
        event.remove(Session, 'after_commit', pause)
    assert reply['revision'] == own
    assert client.post(URL, json=role(reply['revision'], 33)).status_code == 409


def test_legacy_and_workbench_reject_missing_or_stale_versions(client, restore_legacy_rates):
    original = config(client)
    rules = client.get(LEGACY).json()
    assert {item['revision'] for item in rules} == {original['revision']}
    change = dict(role_code='GSM', score=9, effective_date=DAY)
    assert client.post(LEGACY, json=change).status_code == 409
    change['revision'] = original['revision']
    start = Barrier(2)

    def write(value):
        other = TestClient(app)
        try:
            login(other, 'HR01')
            start.wait(15)
            return other.post(LEGACY, json={**change, 'score':value})
        finally:
            other.close()

    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(write, [17, 18]))
    assert sorted(r.status_code for r in replies) == [200, 409]
    winner = next(r for r in replies if r.status_code == 200)
    latest = client.get(URL).json()['revision']
    assert latest == winner.json()['revision'] != original['revision']
    assert client.post(URL, json=role(original['revision'], 16)).status_code == 409
    assert client.post(URL + '/batch', json=dict(
        revision=latest, changes=[role(original['revision'], 13)])).status_code == 409
    assert client.post(URL, json=role(latest, 21)).status_code == 200
    assert client.post(LEGACY, json={**change, 'revision':latest}).status_code == 409


@pytest.mark.parametrize('error', ['revoked', 'changed', 'stale', 'valid'])
def test_queued_save_can_only_reject_early_and_rechecks_under_writer(client, monkeypatch, error):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.database.connection import SessionLocal
    from app.services import score_config_transactions as tx

    request = SimpleNamespace(scope={'score_edit_queued': True})
    user = SimpleNamespace(permissions={'HR_MANAGE'}, role=SimpleNamespace(code='SYSTEM_ADMIN'))
    calls = []

    def auth(db, req):
        assert req is request and db.connection().connection.driver_connection.in_transaction
        calls.append('auth')
        if error == 'revoked' and 'writer' in calls:
            return SimpleNamespace(permissions=set())
        return user

    def revision(db):
        calls.append('revision')
        return 'new' if error == 'stale' or error == 'changed' and 'writer' in calls else 'old'

    reserve = tx.reserve_writer

    def capture(db):
        assert not db.in_transaction()
        reserve(db)
        calls.append('writer')

    monkeypatch.setattr(tx, 'reserve_writer', capture)
    monkeypatch.setattr(tx, 'revalidate_user', auth)
    monkeypatch.setattr(tx.scoring_policies, 'revision', revision)
    monkeypatch.setattr(tx, 'handoff_reserved_writer', lambda *a, **kw: False)
    with SessionLocal() as db:
        if error == 'valid':
            assert tx.begin_edit(db, request, 'old') is user
            assert db.connection().connection.driver_connection.in_transaction
            db.rollback()
        else:
            with pytest.raises(HTTPException) as exc:
                tx.begin_edit(db, request, 'old')
            assert exc.value.status_code == (403 if error == 'revoked' else 409)
            assert not db.in_transaction()
    expected = ['auth', 'revision']
    if error != 'stale':
        expected.extend(['writer', 'auth'])
        if error != 'revoked':
            expected.append('revision')
    assert calls == expected


def test_next_group_does_not_reuse_a_failed_or_stale_snapshot(monkeypatch):
    first, queued, joined, resume = Event(), Event(), Event(), Event()
    key = object()
    original_wait = concurrent_reads.wait

    def wait(previous):
        queued.set()
        return original_wait(previous)

    class ObservedFuture(concurrent_reads.Future):
        def result(self, *args, **kwargs):
            joined.set()
            return super().result(*args, **kwargs)

    monkeypatch.setattr(concurrent_reads, 'wait', wait)
    monkeypatch.setattr(concurrent_reads, 'Future', ObservedFuture)

    def fail():
        first.set()
        assert resume.wait(15)
        raise RuntimeError('aborted sync')

    run = concurrent_reads.grouped_read
    with ThreadPoolExecutor(3) as pool:
        try:
            old = pool.submit(run, key, fail)
            assert first.wait(15)
            next_group = pool.submit(run, key, lambda: 2)
            assert queued.wait(15)
            follower = pool.submit(run, key, lambda: 3)
            assert joined.wait(15)
        finally:
            resume.set()
        with pytest.raises(RuntimeError, match='aborted sync'):
            old.result()
        assert next_group.result() == follower.result() == 2
    assert run(key, lambda: 4) == 4


def test_shared_policy_snapshot_keeps_each_viewers_edit_permission(client, monkeypatch):
    import asyncio
    import httpx
    from app.services.background_admission import _PolicyGate

    async def exercise():
        both = asyncio.Event()
        joined, started = [], []
        snapshot, run = _PolicyGate.snapshot, _PolicyGate._run

        async def join(self, key, load):
            joined.append(key)
            if len(joined) == 2:
                both.set()
            return await snapshot(self, key, load)

        async def start(self, key, load):
            started.append(key)
            await asyncio.wait_for(both.wait(), 5)
            return await run(self, key, load)

        monkeypatch.setattr(_PolicyGate, "snapshot", join)
        monkeypatch.setattr(_PolicyGate, "_run", start)

        async def viewer(account, password, ready, go):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
                data = {"employee_no": account, "password": password}
                assert (await c.post("/api/login", json=data)).status_code == 200
                ready.set()
                await asyncio.wait_for(go.wait(), 5)
                return await c.get(URL)

        admin, hr = asyncio.Event(), asyncio.Event()
        editable, readonly = await asyncio.gather(
            viewer("HR01", "HR123", admin, hr), viewer("HR-HEAT", "1234", hr, admin))
        assert editable.status_code == readonly.status_code == 200
        assert len(started) == 1 and joined == started * 2
        first, second = editable.json(), readonly.json()
        assert first.pop("can_edit") is True and second.pop("can_edit") is False
        assert first == second

    asyncio.run(exercise())


def test_score_save_rechecks_account_after_waiting_for_real_writer(client, monkeypatch):
    from app.database.connection import SessionLocal, reserve_writer
    from app.services import score_config_transactions as edits
    from app.v2_models import AuditLog, ScoringPolicy, UserAccount

    snapshot = config(client)
    body = dict(revision=snapshot['revision'], kind='role', scope='frontline',
                code='GSM', effective_date='2035-06-19', policy={'score': 11})
    waiting = Event()

    def reserve(session):
        assert not session.in_transaction()
        waiting.set()
        reserve_writer(session)

    monkeypatch.setattr(edits, 'reserve_writer', reserve)
    with SessionLocal() as owner:
        account = owner.query(UserAccount).filter_by(login_account='HR01').one()
        account_id = account.id
        assert account.enabled
        prior = owner.query(AuditLog).filter_by(entity_type='scoring_policy').count()
        owner.rollback()
        reserve_writer(owner)
        owner.get(UserAccount, account_id).enabled = False
        owner.flush()
        try:
            with ThreadPoolExecutor(1) as pool:
                result = pool.submit(client.post, URL, json=body)
                try:
                    assert waiting.wait(8)
                    assert not result.done()
                finally:
                    owner.commit()
                assert result.result(10).status_code in (401, 403)
            assert not owner.query(ScoringPolicy).filter_by(effective_date=body['effective_date']).count()
            assert prior == owner.query(AuditLog).filter_by(entity_type='scoring_policy').count()
        finally:
            owner.rollback()
            owner.get(UserAccount, account_id).enabled = True
            owner.commit()
    assert config(client)['revision'] == snapshot['revision']
