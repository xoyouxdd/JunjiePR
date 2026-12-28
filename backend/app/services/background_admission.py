"""Protect the live rotation lanes from other database and worker bursts."""
import asyncio
from weakref import WeakKeyDictionary

from starlette.concurrency import run_in_threadpool

from app.activity_priority import rotation_action_pending, yield_before_background_write


_LIMITS = {"delivery": 4, "receipt": 1, "policy": 3, "save": 1,
           "workbench": 4, "page": 1, "close": 1, "ordinary": 9}
_DELIVERY = "announcement_delivery_gate"
_POLICY = "scoring_snapshot_gate"


async def _defer_during_action():
    if rotation_action_pending():
        await asyncio.to_thread(yield_before_background_write)


class _DeliveryGate:
    """Share a scan, never a user's database session, permissions or page."""
    def __init__(self):
        self.slots = asyncio.Semaphore(_LIMITS["delivery"])
        self.serial = asyncio.Lock()
        self.queued = {}

    async def _run(self, engine, scan):
        async with self.serial:
            # Later arrivals must run another scan, even before this one ends.
            del self.queued[engine]
            await run_in_threadpool(scan, engine)

    async def wait(self, engine, scan):
        if engine not in self.queued:
            self.queued[engine] = asyncio.create_task(self._run(engine, scan))
        await asyncio.shield(self.queued[engine])


async def wait_for_delivery(request, db, scan):
    # Authentication has finished. Park asynchronously without a connection,
    # an AnyIO thread or a slot. Reacquire capacity before per-person queries.
    await run_in_threadpool(db.rollback)
    engine = db.get_bind()
    gate = request.scope.pop(_DELIVERY, None)
    if gate is None:
        return await run_in_threadpool(scan, engine)
    gate.slots.release()
    await gate.wait(engine, scan)
    await gate.slots.acquire()
    request.scope[_DELIVERY] = gate
    await _defer_during_action()


class _PolicyGate:
    """Batch authenticated readers only until their snapshot actually starts."""
    def __init__(self):
        self.slots = asyncio.Semaphore(_LIMITS["policy"])
        self.queued = {}

    async def _run(self, key, load):
        async with self.slots:
            # Remove before dispatch. A later reader may have observed a
            # more recent commit, even if this query is still running.
            del self.queued[key]
            return await run_in_threadpool(load, *key)

    async def snapshot(self, key, load):
        if key not in self.queued:
            task = asyncio.create_task(self._run(key, load))
            self.queued[key] = task
            # A disconnected last waiter must not leak a failed task.
            task.add_done_callback(self._finished)
        return await asyncio.shield(self.queued[key])

    def _finished(self, task):
        if task.cancelled():
            for key, current in list(self.queued.items()):
                if current is task:
                    del self.queued[key]
        else:
            task.exception()


async def read_policy_snapshot(request, db, day, load):
    # No identities or sessions pass to the background reader. Waiting
    # requests occupy neither a connection nor a thread nor a policy slot.
    await run_in_threadpool(db.rollback)
    key = (db.get_bind(), day)
    gate = request.scope.pop(_POLICY, None)
    if gate is None:
        return await run_in_threadpool(load, *key)
    gate.slots.release()
    return await gate.snapshot(key, load)


def _lane(path, method):
    # Park concurrent closes before authentication. They compete for the same
    # SQLite writer, even for different circles. Re-check every request in order.
    if method == "POST" and path.startswith("/api/month-closes/") and path.endswith("/close"):
        return "close"
    if path in ("/api/hr/score-rules", "/api/hr/scoring-config", "/api/hr/scoring-config/batch"):
        return "policy" if method == "GET" else "save"
    if method == "GET" and path in ("/api/announcements", "/api/announcements/options",
                                    "/api/announcements/summary"):
        return "delivery"
    if method == "POST" and path.startswith("/api/announcements/") and path.endswith("/receipt"):
        return "receipt"
    if method == "GET":
        if path in ("/rotation-board", "/rotation/screen"):
            return "page"
        if path in ("/api/action-center", "/api/deduction-upgrades/pending", "/api/deduction-upgrades/recovery"):
            return "workbench"
    # Other API bursts must queue asynchronously, not occupy all AnyIO
    # threads waiting for ordinary SQLAlchemy checkouts. Activity and
    # rotation have their own admission. Static files do not need a slot.
    if path.startswith("/api/") and not path.startswith(
            ("/api/rotation-board/", "/api/rotation-screen/", "/api/activities/")) and path != "/api/activities":
        return "ordinary"
    return None


class BackgroundAdmission:
    """Admit requests before authentication. Leave rotation and activity lanes intact."""
    def __init__(self, app):
        self.app = app
        self.loops = WeakKeyDictionary()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        prefix = scope.get("root_path", "")
        if prefix and path.startswith(prefix + "/"):
            path = path[len(prefix):]
        lane = _lane(path.rstrip("/"), scope["method"])
        if not lane:
            return await self.app(scope, receive, send)
        loop = asyncio.get_running_loop()
        if loop not in self.loops:
            self.loops[loop] = {key: _DeliveryGate() if key == "delivery" else asyncio.Semaphore(n)
                                for key, n in _LIMITS.items()}
            self.loops[loop]["policy"] = _PolicyGate()
        if lane in ("delivery", "policy"):
            gate = self.loops[loop][lane]
            marker = _DELIVERY if lane == "delivery" else _POLICY
            await gate.slots.acquire()
            scope[marker] = gate
            try:
                await _defer_during_action()
                return await self.app(scope, receive, send)
            finally:
                if scope.pop(marker, None) is not None:
                    gate.slots.release()
        slot = self.loops[loop][lane]
        if lane == "save" and slot.locked():
            # Advisory only. A queued edit may be stale by the time it runs.
            # Never read this hint from query parameters or HTTP headers.
            scope["score_edit_queued"] = True
        async with slot:
            if lane in ("page", "workbench"):
                scope["rotation_reserved"] = True
            elif lane != "ordinary":
                await _defer_during_action()
            return await self.app(scope, receive, send)
