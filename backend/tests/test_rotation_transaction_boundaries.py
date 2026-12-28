"""Rotation transactions against an isolated SQLite database; no app startup."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import asyncio
import json
from pathlib import Path
from threading import Barrier, Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import v2_models  # Register referenced tables without importing app.main.
from app.rotation import forecast as F, namespace, service as S
from app.rotation.models import RotationAccount, RotationConfig, RotationDuty, RotationEvent, RotationNotice, RotationSegment
from app.database.connection import Base


DAY = "2026-10-04"
LINES = [{"id": "A", "posts": [{"name": "入口"}, {"name": "出口"}]},
         {"id": "B", "posts": [{"name": "入口"}, {"name": "出口"}]}]


def test_production_ignores_saved_sandbox_simulation_without_rewriting_it(monkeypatch):
    cfg = RotationConfig(clock_json='{"mode": "sim", "paused": true}')
    original = cfg.clock_json
    monkeypatch.setenv("RECOGNITION_ENVIRONMENT", "production")
    assert S.clock_state(cfg) == {"mode": "real"}
    assert cfg.clock_json == original
    monkeypatch.setenv("RECOGNITION_ENVIRONMENT", "test")
    assert S.clock_state(cfg) == {"mode": "sim", "paused": True}


@pytest.fixture
def rotation(monkeypatch):
    monkeypatch.setenv("RECOGNITION_ENVIRONMENT", "test")
    # Use inherited project-directory permissions; pytest's private mode-0700
    # basetemp directories are inaccessible to some Windows sandbox identities.
    test_dir = Path(__file__).resolve().parents[2] / ".handover_review" / "rotation-transaction-tests" / uuid4().hex
    test_dir.mkdir(parents=True)
    engine = create_engine(f"sqlite:///{(test_dir / 'rotation.db').as_posix()}",
                           connect_args={"check_same_thread": False, "timeout": 3})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(S, "RUNTIME", S.Runtime())
    monkeypatch.setattr(S, "SessionLocal", factory)
    # The formal ticker uses the dedicated pool. Both paths must see this
    # fixture's own SQLite file, including overnight switch and retry tests.
    monkeypatch.setattr(S, "RotationSession", factory)
    with factory() as db:
        attraction = v2_models.Attraction(name="热力追踪")
        db.add(attraction)
        db.commit()
        attraction_id = attraction.id
        configure(db, attraction_id)
    yield SimpleNamespace(factory=factory, attraction_id=attraction_id)
    engine.dispose()
    (test_dir / "rotation.db").unlink()
    test_dir.rmdir()


def configure(db, attraction_id):
    cfg = S.load_config(db, attraction_id)
    cfg.lines_json = S._dumps(LINES)
    S.set_sim_clock(cfg, DAY, 240, paused=True)
    db.commit()
    parsed = {"people": {str(i): {"name": f"员工{i}", "type": "", "mark": ""} for i in range(1, 6)},
              "days": {DAY: {str(i): "07:15-16:15" for i in range(1, 6)}}, "hours": {}}
    S.save_roster(db, attraction_id, parsed, scope="day", file_name="隔离名单.xlsx",
                  uploader_id=None, uploader_name="测试")


@pytest.fixture
def formal_rotation(rotation, monkeypatch):
    from app.rotation.participation import RosterIdentity
    from app.rotation.temporary import TemporaryMember

    runtime = S.Runtime()
    monkeypatch.setattr(namespace, '_runtime', runtime)

    def factory():
        db = rotation.factory()
        db.info['rotation_formal'] = True
        return db

    with factory() as db:
        Base.metadata.create_all(db.get_bind(), tables=[RosterIdentity.__table__, TemporaryMember.__table__])
        configure(db, rotation.attraction_id)
    return SimpleNamespace(factory=factory, attraction_id=rotation.attraction_id, runtime=runtime)


def draft(rotation):
    with rotation.factory() as db:
        S.do_draft_action(db, rotation.attraction_id, "test", {"action": "draft_generate", "date": DAY})


def live(rotation):
    draft(rotation)
    with rotation.factory() as db:
        S.do_draft_action(db, rotation.attraction_id, "test", {"action": "publish", "date": DAY})


def test_committed_displays_read_while_writer_lock_is_held(formal_rotation):
    rotation = formal_rotation
    live(rotation)
    finished = Event()
    views = []

    def displays():
        try:
            with rotation.factory() as db:
                views.extend(S.committed_display_payload(db, rotation.attraction_id, screen=screen)
                             for screen in (False, True))
        finally:
            finished.set()

    thread = Thread(target=displays)
    with rotation.runtime.lock:
        thread.start()
        completed_during_write = finished.wait(3)
    thread.join(timeout=5)
    assert completed_during_write
    board, screen = views
    assert board['version'] == screen['version'] == rotation.runtime.version
    assert board['day']['forecastSnapshot'] == screen['day']['forecastSnapshot']


def test_displays_share_the_same_projection_during_concurrent_reads(formal_rotation, monkeypatch):
    rotation = formal_rotation
    live(rotation)
    together = Barrier(2, timeout=5)
    previews_started = Event()
    release_previews = Event()
    cache = S._read_projection_cache
    project = S._project_live_view
    previews = F.closure_previews
    calculations = []

    def simultaneous_cache(*args, **kwargs):
        result = cache(*args, **kwargs)
        together.wait()
        return result

    def count_project(*args, **kwargs):
        calculations.append(1)
        return project(*args, **kwargs)

    def paused_previews(*args, **kwargs):
        previews_started.set()
        assert release_previews.wait(5)
        return previews(*args, **kwargs)

    def display(screen):
        with rotation.factory() as db:
            return S.committed_display_payload(db, rotation.attraction_id, screen=screen)

    monkeypatch.setattr(S, '_read_projection_cache', simultaneous_cache)
    monkeypatch.setattr(S, '_project_live_view', count_project)
    monkeypatch.setattr(F, 'closure_previews', paused_previews)
    with ThreadPoolExecutor(max_workers=2) as reads:
        board_read = reads.submit(display, False)
        screen_read = reads.submit(display, True)
        try:
            assert previews_started.wait(5)
            screen = screen_read.result(timeout=5)
        finally:
            release_previews.set()
        board = board_read.result(timeout=5)
    assert len(calculations) == 1
    assert board['day']['forecastSnapshot'] == screen['day']['forecastSnapshot']
    assert 'exceptionReports' in board['day']
    assert 'exceptionReports' not in screen['day']
    assert board['day']['closurePreviews']
    assert screen['day']['closurePreviews'] == {}


def test_context_uses_effective_upload_and_own_identity(formal_rotation):
    from app.rotation.participation import RosterIdentity, contexts

    rotation = formal_rotation
    person = '9700001'
    with rotation.factory() as db:
        circle = db.get(v2_models.Attraction, rotation.attraction_id)
        circle.active = circle.employee_circle = True
        db.commit()
        roster = {'people': {person: {'name': '测试员工', 'type': '', 'mark': ''}},
                  'days': {DAY: {person: '07:15-16:15'}}, 'hours': {}}
        S.save_roster(db, circle.id, roster, scope='week', file_name='周班表.xlsx',
                      uploader_id=None, uploader_name='测试')
        assert contexts(db, person, DAY) == []  # An older day upload still takes precedence.
        upload = S.save_roster(db, circle.id, roster, scope='day', file_name='新日班表.xlsx',
                              uploader_id=None, uploader_name='测试')
        db.add(RosterIdentity(upload_id=upload.id, employee_no=person, name='测试员工',
                              metadata_json='{"cross_circle":true}'))
        db.commit()
        assert contexts(db, person, DAY) == [
            {'id': circle.id, 'name': circle.name, 'metadata': {'cross_circle': True}},
        ]


def snapshot(rotation):
    with rotation.factory() as db:
        row = S.day_row(db, rotation.attraction_id, DAY)
        return (row.state_json if row else None,
                db.query(RotationEvent).count(), db.query(RotationSegment).count(),
                db.query(RotationDuty).count(), db.query(RotationNotice).count())


def confirmation_setup(rotation, *, target=None):
    live(rotation)
    with rotation.factory() as db, S.transaction(db):
        cfg = S.load_config(db, rotation.attraction_id)
        S.set_sim_clock(cfg, DAY, 470, paused=True)
        row = S.day_row(db, rotation.attraction_id, DAY)
        state = S.day_state(row)
        state['lastTick'] = 470
        for line, people in zip(state['lines'], [('3', '2'), ('4', '5')]):
            line.update(active=True, sortAt=435)
            for post, pid in zip(line['posts'], people):
                state['persons'][pid].update(state='onpost', line=line['id'], lineStart=435, assign=None, end=1000)
                post.update(open=True, opened=True, occ=pid, since=435)
        if target == 'off':
            state['persons']['2']['end'] = 490
        elif target == 'outgoing':
            state['persons']['2']['absences'] = [{'start': 490, 'end': 550, 'label': 'SSEI', 'done': False}]
        state['persons']['1'].update(state='rest', line=None, readyAt=470, breakKind='rest',
                                    breakStart=455, end=1000, assign=None)
        eng, _ = S.engine_for(db, cfg, row, state)
        F.plan(eng, 470)
        S.save_day(db, row, state)
    with rotation.factory() as db:
        p = S.member_payload(db, rotation.attraction_id, '1')['person']
    return {'action': 'depart', 'pid': '1', 'expected_line': p['task']['line'],
            'confirmation_token': p['confirmationTokens']['depart']}


@pytest.mark.parametrize('target', ['off', 'outgoing'])
def test_confirmation_preserves_target_original_post_and_is_idempotent(rotation, target):
    body = confirmation_setup(rotation, target=target)
    with rotation.factory() as db:
        state = S.day_state(S.day_row(db, rotation.attraction_id, DAY))
        target_post = state['lines'][0]['posts'][1]
        assert target_post['occ'] == '2' and target_post['name'] == '出口'
        result = S.do_live_action(db, rotation.attraction_id, 'test', body)
    assert result['result']['post'] == '入口'
    after = snapshot(rotation)
    with rotation.factory() as db:
        repeat = S.do_live_action(db, rotation.attraction_id, 'screen', body)
    assert repeat['duplicate'] is True and repeat['result'] == result['result']
    assert snapshot(rotation) == after
    with rotation.factory() as db:
        event = db.query(RotationEvent).filter_by(event_type='depart', employee_no='1').one()
        moves = json.loads(event.detail_json)['moves']
        assert moves[-1]['pid'] == '2' and moves[-1]['from'] == target_post['key']
        S.do_live_action(db, rotation.attraction_id, 'test', {'action':'pool', 'pid':'1', 'pool':'pending'})
        view = S.member_payload(db, rotation.attraction_id, '1')
        status = S.confirmation_status(db, rotation.attraction_id, DAY, body['confirmation_token'], '1')
    assert view['confirmations'][0] == result['result']
    assert status['confirmed'] is True


def test_simultaneous_confirmation_executes_exactly_once(rotation):
    body = confirmation_setup(rotation)
    start, outputs, failures = Event(), [], []
    def run():
        try:
            with rotation.factory() as db:
                start.wait(3)
                outputs.append(S.do_live_action(db, rotation.attraction_id, 'test', body))
        except Exception as exc:
            failures.append(exc)
    threads = [Thread(target=run) for _ in range(8)]
    for thread in threads:
        thread.start()
    start.set()
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()
    assert not failures
    assert len(outputs) == 8 and sum(bool(out.get('duplicate')) for out in outputs) == 7
    assert sum(bool(out.get('executed')) for out in outputs) == 1
    with rotation.factory() as db:
        assert db.query(RotationEvent).filter_by(event_type='depart', employee_no='1').count() == 1
        state = S.day_state(S.day_row(db, rotation.attraction_id, DAY))
    assert state['lines'][0]['posts'][0]['occ'] == '1'
    assert state['lines'][0]['posts'][1]['occ'] == '3'


def test_committed_confirmation_notifies_all_live_subscribers(formal_rotation, monkeypatch):
    from starlette.requests import Request
    from starlette.responses import Response
    from app.rotation.access import start_session
    from app.routers import rotation_screen

    rotation = formal_rotation
    monkeypatch.setattr(rotation_screen, "SessionLocal", rotation.factory)
    body = confirmation_setup(rotation)
    response = Response()
    with rotation.factory() as db:
        device = RotationAccount(login_account='6666666', kind='screen', name='测试大屏',
                                 attraction_id=rotation.attraction_id, password_hash='unused')
        db.add(device)
        db.flush()
        start_session(db, Request({"type": "http", "scheme": "https", "path": "/", "headers": []}),
                      response, account=device)
        db.commit()
    cookie = response.headers["set-cookie"].split(";", 1)[0]
    async def connected():
        return False
    async def check():
        cookies = Request({"type": "http", "headers": [(b"cookie", cookie.encode())]}).cookies
        request = SimpleNamespace(cookies=cookies, is_disconnected=connected)
        streams = [await rotation_screen.stream(request) for _ in range(20)]
        iterators = [response.body_iterator for response in streams]
        try:
            initial = await asyncio.gather(*(iterator.__anext__() for iterator in iterators))
            assert all(value == initial[0] for value in initial)
            def confirm():
                with rotation.factory() as db:
                    return S.do_live_action(db, rotation.attraction_id, 'test', body)
            await asyncio.to_thread(confirm)
            updates = await asyncio.wait_for(asyncio.gather(*(iterator.__anext__() for iterator in iterators)), timeout=3)
            assert all(value == f'data: {rotation.runtime.version}\n\n' for value in updates)
            assert updates[0] != initial[0]
        finally:
            await asyncio.gather(*(iterator.aclose() for iterator in iterators))
    asyncio.run(check())


def test_changed_route_requires_new_confirmation(rotation):
    body = confirmation_setup(rotation)
    with rotation.factory() as db:
        S.do_live_action(db, rotation.attraction_id, 'test', {'action': 'sort_time', 'line': 'B', 'time': '00:00:01'})
        result = S.do_live_action(db, rotation.attraction_id, 'test', body)
        assert result['line_changed'] and result['line'] == 'B'
        assert not S.confirmation_status(db, rotation.attraction_id, DAY, body['confirmation_token'], '1')['confirmed']
        assert S.do_live_action(db, rotation.attraction_id, 'test', {**body, 'expected_line': 'B'})['executed']


def test_confirmation_failure_does_not_leave_success_record(rotation, monkeypatch):
    body = confirmation_setup(rotation)
    before = snapshot(rotation)
    with rotation.factory() as db:
        fail_commit(db, monkeypatch)
        with pytest.raises(RuntimeError, match='injected commit failure'):
            S.do_live_action(db, rotation.attraction_id, 'test', body)
    assert snapshot(rotation) == before
    with rotation.factory() as db:
        assert not S.confirmation_status(db, rotation.attraction_id, DAY, body['confirmation_token'], '1')['confirmed']


def test_departure_token_survives_unrelated_line_changes_and_time_ticks(rotation):
    body = confirmation_setup(rotation)
    with rotation.factory() as db:
        S.do_live_action(db, rotation.attraction_id, 'test', {'action':'shift','pid':'4','start':'07:15','end':'19:15'})
        cfg = S.load_config(db, rotation.attraction_id)
        S.set_sim_clock(cfg, DAY, 470.5, paused=True)
        db.commit()
        view = S.member_payload(db, rotation.attraction_id, '1')
    assert view['person']['confirmationTokens']['depart'] == body['confirmation_token']


def test_room_confirmation_retry_does_not_restart_break(rotation):
    confirmation_setup(rotation)
    with rotation.factory() as db:
        S.do_live_action(db, rotation.attraction_id, 'test', {'action':'pool','pid':'4','pool':'pending'})
        p = S.member_payload(db, rotation.attraction_id, '4')['person']
        body = {'action':'arrive','pid':'4','confirmation_token':p['confirmationTokens']['arrive']}
        first = S.do_live_action(db, rotation.attraction_id, 'test', body)
        S.set_sim_clock(S.load_config(db, rotation.attraction_id), DAY, 471, paused=True)
        db.commit()
        repeat = S.do_live_action(db, rotation.attraction_id, 'screen', body)
        assert repeat['duplicate'] and repeat['result']['readyAt'] == first['result']['readyAt']
        assert S.member_payload(db, rotation.attraction_id, '4')['person']['readyAt'] == first['result']['readyAt']


def fail_commit(db, monkeypatch):
    def fail():
        raise RuntimeError("injected commit failure")
    monkeypatch.setattr(db, "commit", fail)


def test_cache_copies_are_private_and_publish_only_after_commit(rotation, monkeypatch):
    live(rotation)
    before = snapshot(rotation)
    cache_before = deepcopy(S.RUNTIME.cache)
    version_before = S.RUNTIME.version
    with rotation.factory() as db:
        row = S.day_row(db, rotation.attraction_id, DAY)
        state = S.day_state(row)
        state["lines"][0]["posts"][0]["open"] = False
        assert S.RUNTIME.cache == cache_before
        original_commit = db.commit

        def commit():
            assert S.RUNTIME.cache == cache_before
            assert S.RUNTIME.version == version_before
            original_commit()

        monkeypatch.setattr(db, "commit", commit)
        S.do_live_action(db, rotation.attraction_id, "test", {"action": "post", "line": "A", "i": 0, "open": False})
    assert snapshot(rotation) != before
    assert S.RUNTIME.version == version_before + 1
    assert not S.RUNTIME.cache[(rotation.attraction_id, DAY)][1]["lines"][0]["posts"][0]["open"]


def test_draft_invalidation_is_committed_independently_of_live_updates(formal_rotation, monkeypatch):
    r = formal_rotation
    aid, runtime = r.attraction_id, r.runtime
    draft(r)
    before = runtime.version
    assert runtime.draft_version == before
    with r.factory() as db:
        S.do_draft_action(db, aid, 'test', {'action': 'publish', 'date': DAY})
        S.do_live_action(db, aid, 'test', {'action': 'post', 'line': 'A', 'i': 0, 'open': False})
        current = S.committed_display_payload(db, aid)
        assert current['version'] > before and current['draftVersion'] == before
    with r.factory() as db:
        fail_commit(db, monkeypatch)
        with pytest.raises(RuntimeError, match='injected commit failure'), S.transaction(db):
            S.mark_changed(db)
    assert runtime.draft_version == before and runtime.version == current['version']
    with r.factory() as db, S.transaction(db):
        S.mark_changed(db)
        row = S.day_row(db, aid, DAY)
        S.save_day(db, row, S.day_state(row))
        assert runtime.draft_version == before
    assert runtime.draft_version == runtime.version == current['version'] + 1


def test_failed_live_commit_rolls_back_state_and_side_effects(rotation, monkeypatch):
    live(rotation)
    before, cache_before, version_before = snapshot(rotation), deepcopy(S.RUNTIME.cache), S.RUNTIME.version
    with rotation.factory() as db:
        fail_commit(db, monkeypatch)
        with pytest.raises(RuntimeError, match="injected commit failure"):
            S.do_live_action(db, rotation.attraction_id, "test", {"action": "post", "line": "A", "i": 0, "open": False})
    assert snapshot(rotation) == before
    assert S.RUNTIME.cache == cache_before and S.RUNTIME.version == version_before


def test_failed_action_after_time_advance_discards_all_mutations(rotation):
    live(rotation)
    with rotation.factory() as db:
        cfg = S.load_config(db, rotation.attraction_id)
        S.set_sim_clock(cfg, DAY, 500, paused=True)
        db.commit()
    before, cache_before, version_before = snapshot(rotation), deepcopy(S.RUNTIME.cache), S.RUNTIME.version
    with rotation.factory() as db, pytest.raises(S.ActionError, match="岗位索引"):
        S.do_live_action(db, rotation.attraction_id, "test", {"action": "post", "line": "A", "i": -1, "open": False})
    assert snapshot(rotation) == before
    assert S.RUNTIME.cache == cache_before and S.RUNTIME.version == version_before


def test_serialization_includes_commit_and_preloaded_stale_rows(rotation):
    live(rotation)
    committing, release_commit, second_attempt, second_done = Event(), Event(), Event(), Event()
    failures = []
    # The second session deliberately loads the old row before the first commit.
    second_db = rotation.factory()
    # SQLAlchemy's identity map holds weak references: keep both rows alive so
    # this case actually exercises refresh of previously loaded ORM instances.
    second_row = S.day_row(second_db, rotation.attraction_id, DAY)
    second_cfg = S.load_config(second_db, rotation.attraction_id)
    initial_version = second_row.version
    assert initial_version == S.RUNTIME.cache[(rotation.attraction_id, DAY)][0]
    assert json.loads(second_row.state_json)["lines"][0]["posts"][0]["open"]
    initial_clock = second_cfg.clock_json
    refreshed = {}

    def first():
        try:
            with rotation.factory() as db:
                original_commit = db.commit

                def commit():
                    committing.set()
                    assert release_commit.wait(5)
                    original_commit()

                db.commit = commit
                S.do_live_action(db, rotation.attraction_id, "test", {"action": "post", "line": "A", "i": 0, "open": False})
        except BaseException as exc:
            failures.append(exc)

    def second():
        try:
            second_attempt.set()
            assert second_row.version == initial_version
            assert second_cfg.clock_json == initial_clock
            S.do_live_action(second_db, rotation.attraction_id, "test", {"action": "post", "line": "B", "i": 0, "open": False})
            refreshed["version"] = second_row.version
            refreshed["state"] = json.loads(second_row.state_json)
            refreshed["clock"] = second_cfg.clock_json
        except BaseException as exc:
            failures.append(exc)
        finally:
            second_db.close()
            second_done.set()

    a, b = Thread(target=first), Thread(target=second)
    a.start()
    try:
        assert committing.wait(5)
        b.start()
        assert second_attempt.wait(5)
        assert not second_done.wait(0.1), "second request escaped the lock before the first commit"
    finally:
        release_commit.set()
        a.join(5)
        if b.ident is not None:
            b.join(5)
        else:
            second_db.close()
    assert not a.is_alive() and not b.is_alive()
    assert not failures
    assert refreshed["version"] == initial_version + 2
    assert refreshed["clock"] == initial_clock
    assert not refreshed["state"]["lines"][0]["posts"][0]["open"]
    assert not refreshed["state"]["lines"][1]["posts"][0]["open"]
    state = json.loads(snapshot(rotation)[0])
    assert state == refreshed["state"]
    assert not state["lines"][0]["posts"][0]["open"]
    assert not state["lines"][1]["posts"][0]["open"]


@pytest.mark.parametrize("reader", [S.board_payload, S.screen_payload])
def test_get_prearrangement_failure_is_atomic(rotation, monkeypatch, reader):
    before, version_before = snapshot(rotation), S.RUNTIME.version
    with rotation.factory() as db:
        fail_commit(db, monkeypatch)
        with pytest.raises(RuntimeError, match="injected commit failure"):
            reader(db, rotation.attraction_id)
    assert snapshot(rotation) == before
    assert (rotation.attraction_id, DAY) not in S.RUNTIME.cache
    assert S.RUNTIME.version == version_before


def test_get_prearrangement_has_one_commit(rotation, monkeypatch):
    with rotation.factory() as db:
        commits = []
        original_commit = db.commit

        def commit():
            commits.append(True)
            original_commit()

        monkeypatch.setattr(db, "commit", commit)
        first = S.board_payload(db, rotation.attraction_id)
        assert len(commits) == 1 and first["day"]["status"] == "live"
        assert json.loads(snapshot(rotation)[0])["ruleVersion"] == 2
        assert snapshot(rotation)[1] == 1


@pytest.mark.parametrize("action", ["draft_discard", "draft_role", "publish"])
def test_failed_draft_commit_keeps_committed_cache_and_state(rotation, monkeypatch, action):
    draft(rotation)
    before, cache_before, version_before = snapshot(rotation), deepcopy(S.RUNTIME.cache), S.RUNTIME.version
    with rotation.factory() as db:
        fail_commit(db, monkeypatch)
        with pytest.raises(RuntimeError, match="injected commit failure"):
            S.do_draft_action(db, rotation.attraction_id, "test", {"action": action, "pid": "1", "role": "excluded"})
    assert snapshot(rotation) == before
    assert S.RUNTIME.cache == cache_before and S.RUNTIME.version == version_before


def test_ticker_commit_failure_cannot_publish_uncommitted_prearrangement(rotation, monkeypatch):
    def failed_session():
        db = rotation.factory()
        fail_commit(db, monkeypatch)
        return db
    monkeypatch.setattr(S, "SessionLocal", failed_session)
    before, version_before = snapshot(rotation), S.RUNTIME.version
    with pytest.raises(RuntimeError, match="injected commit failure"):
        S.tick_attraction(rotation.attraction_id)
    assert snapshot(rotation) == before
    assert (rotation.attraction_id, DAY) not in S.RUNTIME.cache
    assert S.RUNTIME.version == version_before


def test_quiet_ticker_retains_cursor_without_notifying_every_second(rotation):
    live(rotation)
    version_before = S.RUNTIME.version
    with rotation.factory() as db:
        cfg = S.load_config(db, rotation.attraction_id)
        S.set_sim_clock(cfg, DAY, 241, paused=True)
        db.commit()
    S.tick_attraction(rotation.attraction_id)
    assert json.loads(snapshot(rotation)[0])["lastTick"] == 241
    assert S.RUNTIME.version == version_before


def test_stalled_formal_tick_reloads_time_before_first_write(formal_rotation, monkeypatch):
    """Simulate a bulk writer. Only a private, unflushed clock sample may retry."""
    from app.activity_priority import clock_write_pending, rotation_action_pending
    rotation = formal_rotation
    live(rotation)
    with rotation.factory() as db:
        day = S.day_row(db, rotation.attraction_id, DAY)
        old_version = day.version
        S.set_sim_clock(S.load_config(db, rotation.attraction_id), DAY, 241, paused=True)
        db.commit()
    old_signal = rotation.runtime.version
    retries = []
    reserve = S._reserve_clock_write

    with rotation.factory() as writer:
        writer.connection().exec_driver_sql("BEGIN IMMEDIATE")

        def stalled(db, deadline):
            conn = db.connection()
            initial = conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
            assert clock_write_pending() and not rotation_action_pending()
            try:
                reserve(db, deadline)
            except S._RefreshClock:
                assert not retries
                retries.append(True)
                assert not conn.connection.driver_connection.in_transaction
                assert S.day_row(writer, rotation.attraction_id, DAY).version == old_version
                S.set_sim_clock(S.load_config(writer, rotation.attraction_id), DAY, 242, paused=True)
                writer.commit()
                raise
            finally:
                assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == initial

        monkeypatch.setattr(S, "_reserve_clock_write", stalled)
        S.tick_attraction(rotation.attraction_id, formal=True)

    assert retries == [True]
    assert rotation.runtime.version == old_signal
    assert not clock_write_pending() and not rotation_action_pending()
    with rotation.factory() as db:
        row = S.day_row(db, rotation.attraction_id, DAY)
        assert row.version == old_version + 1
        assert json.loads(row.state_json)["lastTick"] == 242


@pytest.mark.parametrize("rollback", [False, True])
def test_formal_batch_core_insert_claims_priority_before_sql_and_releases(formal_rotation, monkeypatch, rollback):
    from sqlalchemy import event
    from app.activity_priority import rotation_action_pending
    from app.rotation import forecast_service

    def run_batch(eng, *args):
        eng.h.log("batch_test", "system", None, None, None, {})
        return 1

    monkeypatch.setattr(F, "run_batch", run_batch)
    rotation = formal_rotation
    observed = []
    with rotation.factory() as db:
        table = namespace.FORMAL_TABLES.RotationEvent
        hooks = S.DbHooks(db, rotation.attraction_id, DAY)
        eng = S.E.Engine({"ruleVersion": 2, "persons": {}}, {}, hooks)

        def inspect_insert(conn, cursor, statement, *args):
            if statement.startswith("INSERT INTO " + table.__table__.name):
                observed.append(rotation_action_pending())

        try:
            with S._prioritize_tick_writes(db), S.transaction(db):
                assert not rotation_action_pending() and not db.new and not db.dirty
                event.listen(db.connection(), "before_cursor_execute", inspect_insert)
                assert forecast_service.apply_batch(eng, 420, 420, []) == 1
                assert observed == [True] and rotation_action_pending()
                if rollback:
                    raise InterruptedError
        except InterruptedError:
            assert rollback
        assert "rotation_batch_priority" not in db.info and not rotation_action_pending()
        assert db.query(table).filter_by(event_type="batch_test").count() == int(not rollback)


def test_clock_reservation_never_restarts_an_existing_transaction(formal_rotation):
    with formal_rotation.factory() as db:
        conn = db.connection()
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        db.info[S._TRANSACTION_KEY] = {"days": {1: True}}
        S._reserve_clock_write(db, None)
        assert conn.connection.driver_connection.in_transaction
        db.rollback()


def test_scheduled_probe_releases_writer_and_catches_up_from_committed_time(formal_rotation):
    from app.activity_priority import clock_write_pending, rotation_action_pending

    rotation = formal_rotation
    live(rotation)
    aid = rotation.attraction_id
    with rotation.factory() as db:
        S.set_sim_clock(S.load_config(db, aid), DAY, 241, paused=True)
        db.commit()
        row = S.day_row(db, aid, DAY)
        version, text = row.version, row.state_json
        pool = db.get_bind().pool
    signal = rotation.runtime.version
    with rotation.factory() as writer:
        writer.connection().exec_driver_sql("BEGIN IMMEDIATE")
        for _ in range(2):
            with pytest.raises(S._RefreshClock):
                S.tick_attraction(aid, formal=True, scheduled=True)
            assert not clock_write_pending() and not rotation_action_pending()
            assert rotation.runtime.version == signal and pool.checkedout() == 1
            with rotation.factory() as reader:
                row = S.day_row(reader, aid, DAY)
                assert (row.version, row.state_json) == (version, text)
                assert reader.connection().exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 3000
        S.set_sim_clock(S.load_config(writer, aid), DAY, 435, paused=True)
        writer.commit()
    S.tick_attraction(aid, formal=True, scheduled=True)
    with rotation.factory() as db:
        row = S.day_row(db, aid, DAY)
        assert json.loads(row.state_json)['lastTick'] == 435
        assert row.version > version and rotation.runtime.version > signal
    events = namespace.FORMAL_TABLES.RotationEvent
    with rotation.factory() as db:
        count = db.query(events).count()
    S.tick_attraction(aid, formal=True, scheduled=True)
    with rotation.factory() as db:
        assert db.query(events).count() == count


@pytest.mark.parametrize("handoff,second", [(False, 1.30), (True, 1.05)])
def test_ticker_schedules_each_scope_from_start_without_spinning(monkeypatch, handoff, second):
    from app.activity_priority import signal_clock_release, take_clock_release

    current = [0.0]
    checks = {1: [], 2: []}

    class Stop:
        def wait(self, delay):
            assert delay > 0
            if handoff and current[0] == 1:
                signal_clock_release()
                signal_clock_release()
            current[0] += delay
            return current[0] > 3.01

    class ScopeList:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def query(self, *args):
            return SimpleNamespace(all=lambda: [(1,), (2,)])

    def check(aid, *, formal, scheduled, deadline):
        assert formal and scheduled
        checks[aid].append(current[0])
        if aid == 1 and len(checks[aid]) == 1:
            raise S._RefreshClock(31.0)
        if aid == 1 and len(checks[aid]) == 2:
            assert deadline == 31.0
            current[0] += .5
        else:
            assert deadline is None

    monkeypatch.setattr(S, 'monotonic', lambda: current[0])
    monkeypatch.setattr(S, 'RotationSession', ScopeList)
    monkeypatch.setattr(S, 'tick_attraction', check)
    S._run_ticker(Stop())
    assert not take_clock_release()
    assert checks[1] == pytest.approx([1, second, second + 1])
    assert checks[2] == pytest.approx([1, 2, 3])


def test_personal_action_cannot_use_an_older_decoded_state(formal_rotation):
    body = confirmation_setup(formal_rotation, target='off')
    aid = formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        raw = S.day_row(db, aid, DAY).state_json
        decoded = {raw: json.loads(raw)}
        first = S.do_live_action(db, aid, 'test', body)
        assert first['executed']
        assert S.do_live_action(db, aid, 'test', body, decoded=decoded)['duplicate']
        assert raw in decoded
        assert db.query(namespace.FORMAL_TABLES.RotationEvent).filter_by(event_type='depart').count() == 1


@pytest.mark.parametrize("index", [-1, 2, "no", 1.5, True, None, [], {}])
@pytest.mark.parametrize("action", ["post", "plan_place"])
def test_post_actions_reject_invalid_indices_without_changes(rotation, action, index):
    live(rotation)
    before = snapshot(rotation)
    with rotation.factory() as db, pytest.raises(S.ActionError):
        S.do_live_action(db, rotation.attraction_id, "test", {"action": action, "line": "A", "i": index,
                                                            "pid": "1", "reason": "测试", "open": False})
    assert snapshot(rotation) == before


@pytest.mark.parametrize("key", ["A#-1", "A#2", "A#x", "A", "X#0", "A#0#1", "A#00", "A# 0", 1])
def test_draft_rejects_invalid_post_keys_before_publish(rotation, key):
    draft(rotation)
    before = snapshot(rotation)
    with rotation.factory() as db, pytest.raises(S.ActionError):
        S.do_draft_action(db, rotation.attraction_id, "test", {"action": "draft_set", "kind": "crew", "key": key, "pid": "1"})
    assert snapshot(rotation) == before


@pytest.mark.parametrize("lines,settings", [
    ([{"id": 1, "posts": [{"name": "岗"}]}], None),
    ([{"id": [], "posts": [{"name": "岗"}]}], None),
    ([{"id": "A#1", "posts": [{"name": "岗"}]}], None),
    ([{"id": "A", "posts": [{"name": "岗", "seven": "1"}]}], None),
    ([{"id": "A", "posts": [{"name": "岗", "openAt": "99:99"}]}], None),
    (None, {"offLead": -1}), (None, {"offLead": "NaN"}),
    (None, {"lostCount": 1.5}), (None, {"lineOpenAt": "99:99"}),
])
def test_configuration_rejects_values_that_cannot_build_or_publish(rotation, lines, settings):
    with rotation.factory() as db:
        before = S.load_config(db, rotation.attraction_id).lines_json
        with pytest.raises(S.ActionError), S.transaction(db):
            S.update_config(S.load_config(db, rotation.attraction_id), lines, settings, None)
        assert S.load_config(db, rotation.attraction_id).lines_json == before


def test_configuration_route_publishes_version_only_after_commit(formal_rotation, monkeypatch):
    from app.routers.rotation_board import save_config
    from app.v2_auth import V2User

    rotation = formal_rotation
    before = rotation.runtime.version
    employee = SimpleNamespace(id=None, name='测试主管', employee_no='9730001', attraction=None)
    user = V2User(employee=employee, account=None, role=SimpleNamespace(code='GSM'), permissions=set())
    with rotation.factory() as db:
        original_commit = db.commit

        def commit():
            assert rotation.runtime.version == before
            original_commit()

        monkeypatch.setattr(db, "commit", commit)
        assert save_config({"settings": {"offLead": 21}}, db, user) == {"ok": True}
    assert rotation.runtime.version == before + 1
    with rotation.factory() as db:
        fail_commit(db, monkeypatch)
        with pytest.raises(RuntimeError, match="injected commit failure"):
            save_config({"settings": {"offLead": 22}}, db, user)
    assert rotation.runtime.version == before + 1
    with rotation.factory() as db:
        assert S.settings_of(S.load_config(db, rotation.attraction_id))["offLead"] == 21
        saved = db.query(namespace.tables_for(db).RotationEvent).filter_by(event_type='config_save').one()
        assert saved.actor_name == employee.name and json.loads(saved.detail_json)['rotation_actor_no'] == employee.employee_no


def test_configuration_route_maps_invalid_line_id_to_400(formal_rotation):
    from fastapi import HTTPException
    from app.routers.rotation_board import save_config

    user = SimpleNamespace(id=None, role_codes={'GSM'}, base_role=SimpleNamespace(code='GSM'),
                           rotation_temporary=None, employee=SimpleNamespace(attraction=None))
    with formal_rotation.factory() as db, pytest.raises(HTTPException) as error:
        save_config({"lines": [{"id": 1, "posts": [{"name": "岗"}]}]}, db, user)
    assert error.value.status_code == 400


def test_valid_string_post_index_and_configuration_survive_generation_and_publish(rotation):
    with rotation.factory() as db, S.transaction(db):
        S.update_config(S.load_config(db, rotation.attraction_id), LINES, {"offLead": "20"}, None)
        S.mark_changed(db)
    live(rotation)
    with rotation.factory() as db:
        S.do_live_action(db, rotation.attraction_id, "test", {"action": "post", "line": "A", "i": "1", "open": False})
    assert not json.loads(snapshot(rotation)[0])["lines"][0]["posts"][1]["open"]


@pytest.mark.parametrize("action", [[], {}, None, 1, True])
def test_screen_route_maps_invalid_action_types_to_400(rotation, action):
    from fastapi import HTTPException
    from app.routers.rotation_screen import act

    with rotation.factory() as db, pytest.raises(HTTPException) as error:
        act({"action": action}, db, SimpleNamespace())
    assert error.value.status_code == 400


def test_pending_decoding_handles_same_version_reset_and_rollback(rotation):
    from app.rotation.participation import _pending_day

    row = SimpleNamespace(attraction_id=rotation.attraction_id, work_date=DAY, version=1,
                          state_json='{"persons":{"1":{}}}')
    with rotation.factory() as db:
        initial = _pending_day(db, row)
        assert _pending_day(db, row) is initial
        db.connection().exec_driver_sql("BEGIN")
        private = _pending_day(db, row)
        assert private == initial and private is not initial
        private["persons"].clear()
        db.rollback()
        assert _pending_day(db, row) is initial and "1" in initial["persons"]
        row.state_json = '{"persons":{"2":{}}}'
        assert _pending_day(db, row)["persons"] == {"2": {}}
        with S.transaction(db):
            assert _pending_day(db, row) is not _pending_day(db, row)
        for i in range(8):
            row.attraction_id = i
            _pending_day(db, row)
        assert 0 < len(S.RUNTIME.pending_days) <= 4
        S.RUNTIME.bump()
        assert S.RUNTIME.pending_days == {}


def test_shift_hint_tracks_simulation_speed_previous_day_pause_and_real_clock(monkeypatch):
    cfg = SimpleNamespace()
    sim = dict(mode='sim', date='2026-10-05', minute=14.9, real_ts=100., speed=2)
    monkeypatch.setattr(S, 'clock_state', lambda _: sim)
    monkeypatch.setattr(S.time, 'time', lambda: 100.)
    state = {'persons': {'1': {'state': 'notyet', 'start': 1455},
                         '2': {'state': 'onpost', 'start': 1454.91},
                         '3': {'state': 'notyet', 'start': None}}}
    assert S._shift_delay(cfg, DAY, 1454.9, state) == pytest.approx(3.)
    assert S._shift_delay(cfg, DAY, 1455, state) is None
    sim['paused'] = True
    assert S._shift_delay(cfg, DAY, 1454.9, state) is None

    class Time(S.datetime):
        @classmethod
        def now(cls):
            return cls(2026, 10, 5, 0, 14, 59, 750000)

    monkeypatch.setattr(S, 'datetime', Time)
    sim.clear()
    assert S._shift_delay(cfg, DAY, 1454.9, state) == pytest.approx(.25)


def test_due_shift_resamples_only_its_scope_and_an_error_restores_cadence(monkeypatch):
    from app import activity_priority as priority
    current, checks = [0.], {1: [], 2: []}
    monkeypatch.setattr(priority, '_shift_deadlines', {})
    monkeypatch.setattr(priority, 'perf_counter', lambda: current[0])
    monkeypatch.setattr(S, 'monotonic', lambda: current[0])

    class Stop:
        def wait(self, delay):
            assert delay > 0
            current[0] += delay
            return current[0] > 3.31

    class Catalog:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def query(self, *args):
            return SimpleNamespace(all=lambda: [(1,), (2,)])

    def check(aid, **kwargs):
        checks[aid].append(current[0])
        if aid == 1 and len(checks[1]) <= 2:
            priority.note_shift_deadline(1, .3)
            if len(checks[1]) == 2:
                raise RuntimeError('interrupted after scheduling')

    monkeypatch.setattr(S, 'RotationSession', Catalog)
    monkeypatch.setattr(S, 'tick_attraction', check)
    S._run_ticker(Stop())
    assert checks[1] == pytest.approx([1., 1.3, 2.3, 3.3])
    assert checks[2] == pytest.approx([1., 2., 3.])
    assert not priority._shift_deadlines


def test_live_read_does_not_retain_an_earlier_commit_or_leak_after_error(formal_rotation):
    from app.rotation.participation import _contexts
    aid = formal_rotation.attraction_id
    live(formal_rotation)
    with formal_rotation.factory() as reader:
        reader.connection().exec_driver_sql('PRAGMA journal_mode=WAL').all()
        reader.rollback()
        with pytest.raises(RuntimeError, match='abort view'), S.committed_read(reader):
            _contexts(reader, '1', DAY)
            key = (namespace.FORMAL_TABLES.RotationConfig, aid)
            cfg = S.load_config(reader, aid, read_only=True)
            assert reader.info['rotation_read_snapshot'][key] is cfg
            before = cfg.clock_json
            with formal_rotation.factory() as writer:
                changed = S.load_config(writer, aid)
                S.set_sim_clock(changed, DAY, 399, paused=True)
                writer.commit()
            assert S.load_config(reader, aid, read_only=True).clock_json == before
            raise RuntimeError('abort view')
        assert 'rotation_read_snapshot' not in reader.info and not reader.in_transaction()
        with S.committed_read(reader):
            assert S.clock_now(S.load_config(reader, aid, read_only=True)) == (DAY, 399)
        assert 'rotation_read_snapshot' not in reader.info


def test_phone_uses_only_matching_completed_board_preview(formal_rotation, monkeypatch):
    aid = formal_rotation.attraction_id
    live(formal_rotation)
    with formal_rotation.factory() as db:
        S.set_sim_clock(S.load_config(db, aid), DAY, 424, paused=True)
        db.commit()
    S.tick_attraction(aid, formal=True)
    with formal_rotation.factory() as db:
        def personal():
            with S.committed_read(db):
                return S.committed_member_payload(db, aid, '1')['person']

        original = F.shift_previews
        calls = []

        def trace(eng, now, **kwargs):
            calls.append(kwargs.get('only_pid'))
            return original(eng, now, **kwargs)

        monkeypatch.setattr(F, 'shift_previews', trace)
        formal_rotation.runtime.projections.clear()
        first = personal()
        assert calls == ['1']
        board = S.committed_display_payload(db, aid)
        expected = next(p for p in board['day']['persons'] if p['pid'] == '1')['previewAssign']
        assert calls == ['1', None]
        second = personal()
        assert second == first and second['previewAssign'] == expected
        assert calls == ['1', None]
        if second['previewAssign'] is not None:
            second['previewAssign']['why'] = 'private'
        assert personal() == first
        S.set_sim_clock(S.load_config(db, aid), DAY, 424.1, paused=True)
        db.commit()
        personal()
        assert calls == ['1', None, '1']
