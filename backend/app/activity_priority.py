"""Yield new activity work to local rotation traffic, never in a DB transaction.

A single worker hosts the HTTP event loop and the rotation/settlement threads.
No rotation request waits for activity work. A continuous stream of reads must
also leave opportunities for bidders and already-due settlements.
"""
import asyncio
import re
from contextlib import contextmanager
from threading import Condition, Lock
from time import perf_counter
from weakref import WeakKeyDictionary

_guard = Condition()
_writer = Lock()
_active = 0
_started = 0.0
_quiet_after = 0.0
_MAX_PAUSE = 1.2
_REFRESH_GAP = .045


@contextmanager
def rotation_priority():
    global _active, _started, _quiet_after
    with _guard:
        now = perf_counter()
        if not _active and now >= _quiet_after:
            _started = now
        _active += 1
    try:
        yield
    finally:
        with _guard:
            _active -= 1
            if not _active:
                now = perf_counter()
                # Batch commit -> notification -> clients re-read their tasks.
                # Bridge the short gap without delaying activity traffic on idle ticks.
                _quiet_after = now + _REFRESH_GAP if now - _started > .015 else now
                _guard.notify_all()


def _remaining():
    now = perf_counter()
    limit = _started + _MAX_PAUSE
    # During a sustained wave, space out new work even after the initial
    # pause. Each caller still has its own hard deadline.
    if _active:
        return max(_REFRESH_GAP, limit - now)
    return max(0., min(limit, _quiet_after) - now)


async def yield_to_rotation():
    with _guard:
        remaining = _remaining()
    if remaining:
        # No timer polling. At most the admitted requests can park here; this
        # executor is separate from the AnyIO workers used for rotation handlers.
        await asyncio.to_thread(yield_between_lots)


def yield_between_lots():
    with _guard:
        deadline = perf_counter() + min(_MAX_PAUSE, _remaining())
        while (left := min(_remaining(), deadline - perf_counter())) > 0:
            _guard.wait(timeout=left)


@contextmanager
def activity_write(db):
    """Only one local activity writer may queue at SQLite, including settlement.

    Called in worker threads, before any business changes. Rotation never takes
    this lock. Release the authentication snapshot before either wait.
    """
    from app.database.connection import write_transaction
    db.rollback()
    with _writer:
        yield_between_lots()
        with write_transaction(db):
            yield


class ActivityAdmission:
    """Park bursts before the common HTTP middleware allocates per-request work.

    Only activity requests acquire a permit. Separate the small POST bodies
    from poll traffic so a read burst cannot consume the bid queue.
    """
    def __init__(self, app):
        self.app = app
        self._loops = WeakKeyDictionary()

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        path = scope['path']
        prefix = scope.get('root_path', '')
        if prefix and path.startswith(prefix + '/'):
            path = path[len(prefix):]
        path = path.rstrip('/')
        if path.startswith(('/api/rotation-board/', '/api/rotation-screen/')) and not path.endswith('/stream'):
            # Observe the burst from arrival through cleanup, including the
            # rotation queues. Do not count long-lived event subscriptions.
            with rotation_priority():
                return await self.app(scope, receive, send)
        if path == '/api/activities/auction-live' and scope['method'] == 'GET':
            lane = 'poll'
        elif scope['method'] == 'GET' and (path == '/api/activities' or path.startswith('/api/activities/')):
            lane = 'read'
        elif scope['method'] == 'POST' and re.fullmatch(r'/api/activities/lots/[0-9]+/bid', path):
            lane = 'bid'
        elif scope['method'] in ('POST', 'PUT', 'PATCH', 'DELETE') and (
                path == '/api/activities' or path.startswith('/api/activities/')):
            lane = 'photo' if path == '/api/activities/photos' else 'write'
        else:
            return await self.app(scope, receive, send)
        loop = asyncio.get_running_loop()
        if loop not in self._loops:
            self._loops[loop] = {'poll': asyncio.Semaphore(1), 'read': asyncio.Semaphore(2),
                                 'bid': asyncio.Semaphore(2), 'write': asyncio.Semaphore(2),
                                 'photo': asyncio.Semaphore(1)}
        async with self._loops[loop][lane]:
            await yield_to_rotation()
            return await self.app(scope, receive, send)
