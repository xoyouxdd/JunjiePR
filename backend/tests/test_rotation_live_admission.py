"""Capacity, read isolation and committed version wakeups."""
import asyncio
from types import SimpleNamespace

from app.database.connection import ROTATION_POOL_CAPACITY, engine, get_db, rotation_engine
from app.rotation.request_lanes import _limits
from app.workbench_reads import WorkbenchReadGate
from app.rotation.service import _copy_view
from app.rotation.update_signal import UpdateSignal
from app.services.background_admission import BackgroundAdmission, _LIMITS


def test_rotation_and_workbench_keep_capacity_under_ordinary_load():
    # Inspect session bindings without opening either database.
    def bind(scope):
        dependency = get_db(SimpleNamespace(scope=scope))
        try:
            return next(dependency).get_bind()
        finally:
            dependency.close()

    assert engine.pool is not rotation_engine.pool and engine.url == rotation_engine.url
    assert sum(_limits.values()) + 2 + _LIMITS["page"] + _LIMITS["workbench"] + 1 <= ROTATION_POOL_CAPACITY
    assert bind({"rotation_queue": ("confirm", 0)}) is rotation_engine

    async def check():
        entered, release = asyncio.Queue(), asyncio.Event()

        async def process(scope, receive, send):
            await entered.put((scope["path"], bind(scope)))
            await release.wait()

        app = BackgroundAdmission(WorkbenchReadGate(process))

        def visit(path):
            scope = {"type": "http", "method": "GET", "path": "/root" + path, "root_path": "/root"}
            return asyncio.create_task(app(scope, None, None))

        work = [visit("/api/me") for _ in range(5)] + [visit("/api/other") for _ in range(25)]
        try:
            for _ in range(_LIMITS["ordinary"]):
                assert (await asyncio.wait_for(entered.get(), 1))[1] is engine
            for path in ("/api/action-center", "/api/deduction-upgrades/recovery", "/rotation/screen"):
                work.append(visit(path))
                assert await asyncio.wait_for(entered.get(), 1) == ("/root" + path, rotation_engine)
            work[-1].cancel()
            await asyncio.gather(work[-1], return_exceptions=True)
            work.append(visit("/rotation-board"))
            assert (await asyncio.wait_for(entered.get(), 1))[1] is rotation_engine
        finally:
            release.set()
            await asyncio.gather(*work, return_exceptions=True)

    asyncio.run(check())


def test_notifications_are_targeted_and_do_not_lose_a_commit_during_send():
    async def exercise():
        signal = UpdateSignal()
        tasks = [asyncio.create_task(signal.wait(key, lambda: False, 30)) for key in (None, "A", "A", "B")]
        await asyncio.sleep(0)
        await asyncio.to_thread(signal.publish, {"A"})
        await asyncio.wait_for(asyncio.gather(*tasks[:3]), 1)
        assert not tasks[-1].done()
        tasks[-1].cancel()
        await asyncio.gather(tasks[-1], return_exceptions=True)
        assert not signal._waiting
        await asyncio.wait_for(signal.wait("A", lambda: True, 30), 1)
        await signal.wait("B", lambda: False, .001)
        assert not signal._waiting

    asyncio.run(exercise())


def test_private_display_copy_does_not_mutate_other_roles():
    view = {"persons": [{"confirmationTokens": {"depart": "one"}}], "exceptionReports": [{"id": 1}]}
    member = _copy_view(view)
    member["persons"][0]["confirmationTokens"].clear()
    member.pop("exceptionReports")
    assert view["persons"][0]["confirmationTokens"] == {"depart": "one"}
    assert view["exceptionReports"] == [{"id": 1}]


def test_policy_batch_releases_slots_and_ignores_cancelled_waiters():
    from threading import Event
    from app.services.background_admission import read_policy_snapshot

    async def exercise():
        records = []
        ready, resume = Event(), Event()
        engine = object()
        released = []
        seen = []
        held = []
        db = SimpleNamespace(get_bind=lambda: engine, rollback=lambda: released.append(True))

        def load(bind, day):
            assert bind is engine
            records.append(day)
            if len(records) == 1:
                ready.set()
                assert resume.wait(5)
                raise RuntimeError('first snapshot stopped')
            return day

        async def endpoint(scope, receive, send):
            seen.append(scope['day'])
            return await read_policy_snapshot(SimpleNamespace(scope=scope), db, scope['day'], load)

        admission = BackgroundAdmission(endpoint)

        def visit(day):
            scope = {'type': 'http', 'method': 'GET', 'path': '/api/hr/scoring-config', 'day': day}
            return asyncio.create_task(admission(scope, None, None))

        try:
            first = visit('old')
            assert await asyncio.to_thread(ready.wait, 3)
            gate = admission.loops[asyncio.get_running_loop()]['policy']
            # Hold the other permits so the next two waiters have a
            # deterministic opportunity to join one not-yet-started read.
            for _ in range(_LIMITS['policy'] - 1):
                await gate.slots.acquire()
                held.append(gate)
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            a = asyncio.create_task(gate.snapshot((engine, 'new'), load))
            b = asyncio.create_task(gate.snapshot((engine, 'new'), load))
            other = asyncio.create_task(gate.snapshot((engine, 'other'), load))
            await asyncio.sleep(0)
            assert len(gate.queued) == 2 and records == ['old']
            a.cancel()
            await asyncio.gather(a, return_exceptions=True)
            assert records == ['old']
        finally:
            resume.set()
            for item in held:
                item.slots.release()
        assert await asyncio.wait_for(asyncio.gather(b, other), 4) == ['new', 'other']
        assert sorted(records) == ['new', 'old', 'other']
        assert await visit('new') == 'new' and records.count('new') == 2
        assert await visit('old') == 'old' and records.count('old') == 2
        assert len(released) == len(seen) == 3
        assert not gate.queued
        for _ in range(_LIMITS['policy']):
            await asyncio.wait_for(gate.slots.acquire(), 3)
        assert gate.slots.locked()

    asyncio.run(exercise())
