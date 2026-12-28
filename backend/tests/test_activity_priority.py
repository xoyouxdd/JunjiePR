"""Activity admission must never consume rotation capacity or stall a stream."""
import asyncio
from threading import Event

from app import activity_priority as priority


def test_rotation_overtakes_poll_and_bid_and_cancellation_releases_both():
    async def exercise():
        start = asyncio.Event()
        arrived = []

        async def endpoint(scope, receive, send):
            path = scope['path']
            arrived.append(path)
            if path.endswith('/me/act'):
                start.set()
                await asyncio.Event().wait()

        gate = priority.ActivityAdmission(endpoint)

        async def send(path, method='GET'):
            await gate({'type': 'http', 'path': '/recognition/api/' + path,
                        'root_path': '/recognition', 'method': method}, None, None)

        confirmation = asyncio.create_task(send('rotation-board/me/act', 'POST'))
        await start.wait()
        bids = [asyncio.create_task(send('activities/lots/1/bid', 'POST')) for _ in range(5)]
        polls = [asyncio.create_task(send('activities/auction-live')) for _ in range(4)]
        operations = [asyncio.create_task(send('activities/' + path, method)) for method, path in [
            ('POST', 'photos'), ('POST', '1/clearance/issue'), ('POST', '1/clearance/sign'),
            ('PUT', '1/clearance'), ('POST', 'awards/1/fulfill'), ('GET', '1/export')]]
        await asyncio.sleep(.025)
        await asyncio.wait_for(send('rotation-screen/state'), timeout=.5)
        assert len(arrived) == 2 and arrived[-1].endswith('/state')
        confirmation.cancel()
        await asyncio.gather(confirmation, return_exceptions=True)
        await asyncio.wait_for(asyncio.gather(*bids, *polls, *operations), timeout=2)
        assert len(arrived) == 17 and priority._active == 0

    asyncio.run(exercise())


def test_open_stream_does_not_block_activity_or_leak_permits():
    async def exercise():
        opened = asyncio.Event()
        release = asyncio.Event()

        async def endpoint(scope, receive, send):
            if scope['path'].endswith('/stream'):
                opened.set()
                await release.wait()
            else:
                assert priority._active == 0

        gate = priority.ActivityAdmission(endpoint)
        task = asyncio.create_task(gate({'type':'http', 'method':'GET',
            'path':'/api/rotation-board/stream'}, None, None))
        await opened.wait()
        try:
            await asyncio.wait_for(gate({'type':'http', 'method':'POST',
                'path':'/api/activities/lots/42/bid'}, None, None), .5)
        finally:
            release.set()
            await task

    asyncio.run(exercise())


def test_settlement_yields_between_lots_and_nested_priority_is_balanced():
    async def exercise():
        started = Event()

        def settle():
            started.set()
            priority.yield_between_lots()

        with priority.rotation_priority():
            with priority.rotation_priority():
                wait = asyncio.create_task(asyncio.to_thread(settle))
                await asyncio.to_thread(started.wait, .5)
            assert priority._active > 0
            assert started.is_set() and not wait.done()
        await asyncio.wait_for(wait, .5)
        assert priority._active == 0

    asyncio.run(exercise())


def test_only_listing_scan_counts_previous_wait_and_preserves_writer_priority(monkeypatch):
    clock = [100.]
    monkeypatch.setattr(priority, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(priority, "_active", 1)
    for name in ("_last_action", "_handoff_until", "_clock_retry", "_clock_writes", "_actions"):
        monkeypatch.setattr(priority, name, 0)
    monkeypatch.setattr(priority._guard, "wait", lambda timeout: clock.__setitem__(0, clock[0] + timeout))

    def waited(**kwargs):
        start = clock[0]
        monkeypatch.setattr(priority, "_started", start)
        priority.yield_between_lots(**kwargs)
        return round(clock[0] - start, 3)

    assert waited(before_scan=True) == 1.2
    token = priority._listing_arrival.set(clock[0] - 2)
    try:
        assert waited(before_scan=True) == .045
        assert waited() == 1.2
        for key in ("_actions", "_clock_retry", "_clock_writes"):
            monkeypatch.setattr(priority, key, 1)
            assert waited(before_scan=True) == 1.2
            monkeypatch.setattr(priority, key, 0)
        monkeypatch.setattr(priority, "_handoff_until", clock[0] + .85)
        assert waited(before_scan=True) == 1.2
    finally:
        priority._listing_arrival.reset(token)


def test_listing_marker_is_isolated_and_reset_on_error():
    async def exercise():
        seen = []

        async def endpoint(scope, receive, send):
            seen.append(await asyncio.to_thread(priority._listing_arrival.get))
            if len(seen) == 1:
                raise RuntimeError("listing interrupted")

        gate = priority.ActivityAdmission(endpoint)
        for path, method in [("/activities/", "GET"), ("/activities", "POST"),
                             ("/activities/auction-live", "GET"), ("/activities/1/export", "GET")]:
            try:
                await gate({"type": "http", "method": method, "path": "/api" + path}, None, None)
            except RuntimeError as exc:
                assert str(exc) == "listing interrupted"
            assert priority._listing_arrival.get() is None
        assert seen[0] is not None and seen[1:] == [None, None, None]

    asyncio.run(exercise())


def test_continuous_rotation_traffic_does_not_starve_bids(monkeypatch):
    monkeypatch.setattr(priority, '_MAX_PAUSE', .03)

    async def exercise():
        with priority.rotation_priority():
            await asyncio.wait_for(priority.yield_to_rotation(), timeout=.5)
            assert priority._active > 0

    asyncio.run(exercise())


def test_final_writer_pause_is_bounded_and_does_not_extend_normal_admission(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(priority, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(priority, "_last_action", clock[0])
    monkeypatch.setattr(priority._guard, "wait", lambda timeout: clock.__setitem__(0, clock[0] + timeout))
    priority.yield_before_background_write(month_close=True)
    assert clock[0] == 101.0
    priority.yield_before_background_write(last_attempt=True)
    assert clock[0] == 102.0
    monkeypatch.setattr(priority, "_actions", 1)
    priority.yield_before_background_write(last_attempt=True)
    assert clock[0] == 110.0


def test_only_successful_automatic_change_bridges_display_read_and_submit(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(priority, "perf_counter", lambda: clock[0])
    for key in ("_active", "_actions", "_clock_writes", "_started", "_last_action", "_quiet_after", "_handoff_until"):
        monkeypatch.setattr(priority, key, 0)
    monkeypatch.setattr(priority._guard, "wait", lambda timeout: clock.__setitem__(0, clock[0] + timeout))
    with priority.rotation_priority():
        with priority.clock_write_priority():
            pass
    priority.yield_before_background_write()
    assert clock[0] == 10.0
    try:
        with priority.rotation_priority(action=True, automatic=True):
            raise InterruptedError
    except InterruptedError:
        pass
    assert priority._handoff_until == 0 and not priority.rotation_action_pending()
    clock[0] = 11.0
    with priority.rotation_priority(action=True, automatic=True):
        assert priority.rotation_action_pending()
    assert not priority.rotation_action_pending()
    clock[0] += .1
    with priority.rotation_priority():
        pass
    priority.yield_before_background_write()
    assert clock[0] == 11.85
    with priority.rotation_priority(action=True):
        pass
    priority.yield_before_background_write()
    assert clock[0] == 11.85 + priority._REFRESH_GAP


def test_clock_handoff_releases_writer_before_waiting_and_resumes_on_success(monkeypatch):
    events = []

    class Writer:
        def rollback(self):
            events.append("released")

    def wait(predicate, timeout):
        assert events == ["released"] and not predicate()
        priority.set_clock_retry(False)
        assert predicate()
        events.append("finished")
        return True

    monkeypatch.setattr(priority, "_handoff_until", 0.0)
    monkeypatch.setattr(priority, "_clock_retry", False)
    monkeypatch.setattr(priority._guard, "wait_for", wait)
    db = Writer()
    assert not priority.handoff_reserved_writer(db)
    priority.set_clock_retry(True)
    assert priority.handoff_reserved_writer(db)
    assert not priority.handoff_reserved_writer(db)
    assert events == ["released", "finished"]


def test_automatic_change_during_score_reservation_rechecks_under_final_lock(monkeypatch):
    from types import SimpleNamespace
    from app.services import score_config_transactions as edit

    calls = []

    class Session:
        held = False

        def rollback(self):
            self.held = False

    def reserve(db):
        assert not db.held
        calls.append("lock")
        db.held = True
        if len(calls) == 1:
            with priority.rotation_priority(action=True, automatic=True):
                pass

    def authenticate(db, request):
        assert db.held
        calls.append("auth")
        return SimpleNamespace(permissions={"HR_MANAGE"}, role=SimpleNamespace(code="SYSTEM_ADMIN"))

    def version(db):
        assert db.held
        calls.append("version")
        return "v2"

    clock = [100.]
    for name in ("_active", "_actions", "_clock_writes", "_clock_retry", "_last_action",
                 "_handoff_until", "_quiet_after", "_started"):
        monkeypatch.setattr(priority, name, 0)
    monkeypatch.setattr(priority, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(priority._guard, "wait", lambda timeout: clock.__setitem__(0, clock[0] + timeout))
    monkeypatch.setattr(edit, "reserve_writer", reserve)
    monkeypatch.setattr(edit, "revalidate_user", authenticate)
    monkeypatch.setattr(edit.scoring_policies, "revision", version)
    db = Session()
    try:
        edit.begin_edit(db, object(), "v1")
    except edit.HTTPException as exc:
        assert exc.status_code == 409
    else:
        raise AssertionError("stale revision accepted")
    assert calls == ["lock", "lock", "auth", "version"]
    assert not db.held
    assert clock[0] == 100.85


def test_check_in_arriving_while_score_edit_queues_releases_clean_writer_once(monkeypatch):
    from types import SimpleNamespace
    from app.services import score_config_transactions as edit

    events = []
    db = SimpleNamespace(rollback=lambda: events.append("release"))
    monkeypatch.setattr(priority, "_clock_retry", False)
    monkeypatch.setattr(priority, "_handoff_until", 0.)
    monkeypatch.setattr(priority, "_actions", 0)

    def reserve(db):
        events.append("reserved")
        monkeypatch.setattr(priority, "_actions", 1)

    def auth(db, request):
        events.append("auth")
        return SimpleNamespace(permissions={"HR_MANAGE"}, role=SimpleNamespace(code="SYSTEM_ADMIN"))

    monkeypatch.setattr(edit, "reserve_writer", reserve)
    monkeypatch.setattr(edit, "yield_before_background_write", lambda **kw: events.append(kw))
    monkeypatch.setattr(edit, "revalidate_user", auth)
    monkeypatch.setattr(edit.scoring_policies, "revision", lambda db: events.append("verified") or "v1")
    edit.begin_edit(db, object(), "v1")
    assert events == ["release", {"score_edit": True}, "reserved"] * 2 + ["auth", "verified"]


def test_score_edit_bridges_only_recent_actions_during_a_live_burst(monkeypatch):
    clock = [100.]
    for name in ("_actions", "_clock_writes", "_last_action", "_quiet_after", "_handoff_until"):
        monkeypatch.setattr(priority, name, 0.)
    monkeypatch.setattr(priority, "_active", 2)
    monkeypatch.setattr(priority, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(priority._guard, "wait", lambda timeout: clock.__setitem__(0, clock[0] + timeout))
    priority.yield_before_background_write(score_edit=True)
    assert clock[0] == 100.
    monkeypatch.setattr(priority, "_last_action", 99.75)
    priority.yield_before_background_write()
    assert clock[0] == 100.
    priority.yield_before_background_write(score_edit=True)
    assert clock[0] == 100.6
    monkeypatch.setattr(priority, "_actions", 1)
    priority.yield_before_background_write(score_edit=True)
    assert abs(clock[0] - 101.8) < 1e-8


def test_bulk_replay_bridges_next_action_but_does_not_wait_on_reads_alone(monkeypatch):
    clock = [100.]
    for name in ("_actions", "_clock_writes", "_clock_retry", "_handoff_until"):
        monkeypatch.setattr(priority, name, 0)
    monkeypatch.setattr(priority, "_active", 3)
    monkeypatch.setattr(priority, "_last_action", 99.5)
    monkeypatch.setattr(priority, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(priority._guard, "wait", lambda timeout: clock.__setitem__(0, clock[0] + timeout))
    assert priority.recent_rotation_action()
    priority.yield_before_background_write(retry=True, bulk_delivery=True)
    assert clock[0] == 100.35
    clock[0] += .01
    assert not priority.recent_rotation_action()
    now = clock[0]
    priority.yield_before_background_write(retry=True, bulk_delivery=True)
    assert clock[0] == now


def test_only_bulk_replay_bridges_an_imminent_scheduled_check(monkeypatch):
    clock = [100.]
    for name in ("_actions", "_clock_writes", "_clock_retry", "_last_action", "_handoff_until"):
        monkeypatch.setattr(priority, name, 0)
    monkeypatch.setattr(priority, "_next_tick", None)
    monkeypatch.setattr(priority, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(priority._guard, "wait", lambda timeout: clock.__setitem__(0, clock[0] + timeout))
    priority.schedule_clock_hint(.8)
    priority.yield_before_background_write(retry=True, bulk_delivery=True)
    assert clock[0] == 100.
    priority.schedule_clock_hint(.15)
    priority.yield_before_background_write(retry=True)
    assert clock[0] == 100.
    priority.yield_before_background_write(retry=True, bulk_delivery=True)
    assert 100.22 < clock[0] < 100.24
    now = clock[0]
    priority.yield_before_background_write(retry=True, bulk_delivery=True)
    priority.schedule_clock_hint(.1)
    priority.schedule_clock_hint(None)
    priority.yield_before_background_write(retry=True, bulk_delivery=True)
    assert clock[0] == now


def test_only_last_clock_replay_waits_for_refresh_with_original_month_limit(monkeypatch):
    clock = [100.]
    for name in ("_actions", "_clock_writes", "_last_action", "_quiet_after", "_handoff_until"):
        monkeypatch.setattr(priority, name, 0.)
    monkeypatch.setattr(priority, "_active", 2)
    monkeypatch.setattr(priority, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(priority._guard, "wait", lambda timeout: clock.__setitem__(0, clock[0] + timeout))
    priority.yield_before_background_write(month_close=True)
    priority.yield_before_background_write(retry=True)
    assert clock[0] == 100.
    priority.yield_before_background_write(month_close=True, retry=True)
    assert clock[0] == 104.
    monkeypatch.setattr(priority, "_active", 0)
    monkeypatch.setattr(priority, "_quiet_after", 104.025)
    priority.yield_before_background_write(month_close=True, retry=True)
    assert clock[0] == 104.025


def test_second_handoff_requires_both_a_queued_writer_and_a_dropped_tick(monkeypatch):
    monkeypatch.setattr(priority, "perf_counter", lambda: 12.)
    monkeypatch.setattr(priority, "_clock_retry", False)
    assert not priority.queued_clock_retry(1.)
    priority.set_clock_retry(True)
    assert not priority.queued_clock_retry(11.5)
    assert priority.queued_clock_retry(11.)
    priority.set_clock_retry(False)
    assert not priority.queued_clock_retry(10.)


def test_busy_clock_keeps_its_turn_between_probes_within_existing_budget(monkeypatch):
    clock = [100.]
    for name in ("_active", "_actions", "_clock_writes", "_last_action", "_quiet_after", "_handoff_until"):
        monkeypatch.setattr(priority, name, 0.)
    monkeypatch.setattr(priority, "_clock_retry", True)
    monkeypatch.setattr(priority, "perf_counter", lambda: clock[0])

    def finish_probe(timeout):
        assert priority._clock_retry and not priority._clock_writes
        clock[0] += .30
        priority.set_clock_retry(False)

    monkeypatch.setattr(priority._guard, "wait", finish_probe)
    priority.yield_before_background_write(month_close=True)
    assert clock[0] == 100.30
    priority.yield_before_background_write(score_edit=True)
    assert clock[0] == 100.30

    # Sustained contention must not block another writer indefinitely.
    priority.set_clock_retry(True)
    monkeypatch.setattr(priority._guard, "wait", lambda timeout: clock.__setitem__(0, clock[0] + timeout))
    priority.yield_before_background_write()
    assert abs(clock[0] - 101.50) < 1e-8
    priority.set_clock_retry(False)


def test_score_writer_window_is_bounded_and_never_pauses_rotation(monkeypatch):
    clock = [100.]
    monkeypatch.setattr(priority, 'perf_counter', lambda: clock[0])
    for key in ('_score_waiters', '_actions', '_active', '_clock_writes', '_clock_retry',
                '_handoff_until', '_last_action', '_quiet_after', '_next_tick'):
        monkeypatch.setattr(priority, key, 0)
    monkeypatch.setattr(priority._guard, 'wait', lambda timeout: clock.__setitem__(0, clock[0] + timeout))

    def delay(**kwargs):
        start = clock[0]
        priority.yield_before_background_write(**kwargs)
        return round(clock[0] - start, 3)

    try:
        with priority.pending_score_writer():
            assert delay(score_edit=True) == delay() == 0
            assert delay(month_close=True) == delay(bulk_delivery=True) == .4
            assert delay(month_close=True, last_attempt=True) == 0
            with priority.rotation_priority(action=True):
                assert priority.rotation_action_pending()
                assert delay(bulk_delivery=True) == 1.2
            raise RuntimeError('aborted reservation')
    except RuntimeError as exc:
        assert str(exc) == 'aborted reservation'
    assert not priority._score_waiters
    clock[0] += 2
    assert delay(month_close=True) == 0


def test_listing_admission_counts_queue_but_write_keeps_its_own_pause(monkeypatch):
    async def exercise():
        pauses = []

        def capture(*, before_scan=False):
            pauses.append((before_scan, priority._listing_arrival.get() is not None))

        monkeypatch.setattr(priority, 'yield_between_lots', capture)
        monkeypatch.setattr(priority, '_remaining', lambda: 1.2)

        async def endpoint(scope, receive, send):
            priority.yield_between_lots()

        gate = priority.ActivityAdmission(endpoint)
        for method in ('GET', 'POST'):
            await gate({'type': 'http', 'method': method, 'path': '/api/activities'}, None, None)
        assert pauses == [(True, True), (False, True), (False, False), (False, False)]
        assert priority._listing_arrival.get() is None

    asyncio.run(exercise())


def test_upcoming_shift_is_scoped_expires_and_never_blocks_a_normal_write(monkeypatch):
    clock = [100.]
    monkeypatch.setattr(priority, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(priority, "_shift_deadlines", {})
    monkeypatch.setattr(priority, "_next_tick", None)
    for key in ("_actions", "_clock_writes", "_clock_retry", "_last_action",
                "_handoff_until", "_score_waiters", "_active", "_quiet_after"):
        monkeypatch.setattr(priority, key, 0)
    monkeypatch.setattr(priority._guard, "wait", lambda timeout: clock.__setitem__(0, clock[0] + timeout))
    priority.note_shift_deadline(1, 8)
    assert priority.shift_delay(1) is None
    priority.note_shift_deadline(1, 2)
    priority.note_shift_deadline(2, .3)
    assert priority.due_before_delivery()
    priority.clear_shift_deadlines({1: 2})
    assert priority.shift_delay(2) is None
    priority.yield_before_background_write()
    priority.yield_before_background_write(score_edit=True)
    assert clock[0] == 100.
    priority.yield_before_background_write(bulk_delivery=True, retry=True)
    assert round(clock[0], 2) == 102.16
    assert not priority.due_before_delivery()
    assert priority.shift_delay(1) == 0.
    assert priority.shift_delay(1) is None
    priority.note_shift_deadline(1, .5)
    priority.note_shift_deadline(1, None)
    assert not priority.due_before_delivery()


def test_list_credits_admission_once_and_a_new_action_restores_priority(monkeypatch):
    clock = [200.]
    monkeypatch.setattr(priority, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(priority, "_active", 1)
    monkeypatch.setattr(priority, "_started", 200.)
    for key in ("_actions", "_clock_writes", "_clock_retry", "_last_action", "_handoff_until"):
        monkeypatch.setattr(priority, key, 0)
    monkeypatch.setattr(priority._guard, "wait", lambda timeout: clock.__setitem__(0, clock[0] + timeout))
    arrival = priority._listing_arrival.set(198.)
    admitted = priority._listing_admitted.set(200.)
    try:
        priority.yield_between_lots(before_scan=True)
        priority.yield_between_lots(before_scan=True)
        assert round(clock[0], 3) == 200.045
        monkeypatch.setattr(priority, "_last_action", clock[0])
        priority.yield_between_lots(before_scan=True)
        assert clock[0] >= 200.895
    finally:
        priority._listing_arrival.reset(arrival)
        priority._listing_admitted.reset(admitted)
