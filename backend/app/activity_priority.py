"""Yield new activity work to local rotation traffic, never in a DB transaction.

A single worker hosts the HTTP event loop and the rotation/settlement threads.
No rotation request waits for activity work. A continuous stream of reads must
also leave opportunities for bidders and already-due settlements.
"""
import asyncio
import re
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Condition, Lock
from time import perf_counter
from weakref import WeakKeyDictionary

_guard = Condition()
_writer = Lock()
_listing_admitted = ContextVar("activity_listing_admitted", default=None)
_listing_arrival = ContextVar("activity_listing_arrival", default=None)
_active = 0
_actions = 0
_clock_writes = 0
_clock_retry = False
_clock_released = False
_score_waiters = 0
_next_tick = None
_shift_deadlines = {}
_last_action = 0.0
_handoff_until = 0.0
_started = 0.0
_quiet_after = 0.0
_MAX_PAUSE = 1.2
_ACTION_FOLLOWUP = .85
_REFRESH_GAP = .045


@contextmanager
def rotation_priority(*, action=False, automatic=False):
    global _active, _actions, _last_action, _started, _quiet_after, _handoff_until
    with _guard:
        now = perf_counter()
        if not _active and now >= _quiet_after:
            _started = now
        _active += 1
        if action:
            _actions += 1
    completed = False
    try:
        yield
        completed = True
    finally:
        with _guard:
            _active -= 1
            if action:
                _actions -= 1
                _last_action = perf_counter()
                # An automatic commit wakes displays before a phone can
                # confirm. Bridge that read/submit gap only after a successful
                # scheduled change, never on ordinary polls or clock samples.
                if automatic and completed:
                    _handoff_until = _last_action + _ACTION_FOLLOWUP
                _guard.notify_all()
            if not _active:
                now = perf_counter()
                # Batch commit -> notification -> clients re-read their tasks.
                # Bridge the short gap without delaying activity traffic on idle ticks.
                _quiet_after = now + _REFRESH_GAP if now - _started > .015 else now
                _guard.notify_all()


def recent_rotation_action():
    """A client may still be reading back the previous confirmation."""
    with _guard:
        return _last_action > 0 and perf_counter() - _last_action < _ACTION_FOLLOWUP


def rotation_action_pending():
    with _guard:
        return _actions > 0


@contextmanager
def clock_write_priority():
    """Track clock-only writes separately so the one-second tick cannot starve work."""
    global _clock_writes
    with _guard:
        _clock_writes += 1
    try:
        yield
    finally:
        with _guard:
            _clock_writes -= 1
            _guard.notify_all()


def clock_write_pending():
    with _guard:
        return _clock_writes > 0


def set_clock_retry(waiting: bool):
    """The single scheduler has at least one unpersisted quiet sample."""
    global _clock_retry, _clock_released
    with _guard:
        if not waiting:
            _clock_released = False
        if _clock_retry != waiting:
            _clock_retry = waiting
            _guard.notify_all()


@contextmanager
def pending_score_writer():
    """Only a checked edit about to reserve SQLite can request a short head start."""
    global _score_waiters
    with _guard:
        _score_waiters += 1
    try:
        yield
    finally:
        with _guard:
            _score_waiters -= 1
            _guard.notify_all()


def note_shift_deadline(scope, seconds):
    """Advisory only. The formal ticker always re-reads the live day."""
    with _guard:
        now = perf_counter()
        if seconds is not None and 0 < seconds <= 6.0:
            _shift_deadlines[scope] = now + seconds
        elif scope in _shift_deadlines:
            del _shift_deadlines[scope]
            _guard.notify_all()


def shift_delay(scope):
    with _guard:
        due = _shift_deadlines.get(scope)
        if due is None:
            return None
        remaining = due - perf_counter()
        if remaining <= 0:
            # At most one extra check after a slow pass crosses the boundary.
            del _shift_deadlines[scope]
            return 0.0
        return remaining


def clear_shift_deadlines(active=()):
    with _guard:
        removed = _shift_deadlines.keys() - active
        for scope in removed:
            del _shift_deadlines[scope]
        if removed:
            _guard.notify_all()


def _upcoming_shift(now, horizon):
    # Include a short grace period for dispatch. A removed scope or a
    # paused simulation can never keep other work queued indefinitely.
    return min((due for due in _shift_deadlines.values()
                if now - .16 < due <= now + horizon), default=0.0)


def due_before_delivery():
    with _guard:
        now = perf_counter()
        return bool(_upcoming_shift(now, 3.4)) or (_next_tick is not None and 0 < _next_tick - now <= .50)


def schedule_clock_hint(delay):
    """Hint for a large replay only. Never delay or advance a scheduled tick."""
    global _next_tick
    with _guard:
        _next_tick = None if delay is None else perf_counter() + max(0.0, delay)


def signal_clock_release():
    """Coalesce writer handoffs. Idle scopes must not get extra ticks."""
    global _clock_released
    with _guard:
        if _clock_retry:
            _clock_released = True


def take_clock_release():
    global _clock_released
    with _guard:
        ready = _clock_released
        _clock_released = False
        return ready


def queued_clock_retry(started):
    """A second bulk reservation may have queued behind another long writer."""
    with _guard:
        return _clock_retry and perf_counter() - started >= .60


def handoff_reserved_writer(db, *, include_action=False):
    """Only immediately after a clean standalone reservation. Caller bounds retries."""
    with _guard:
        retry = _clock_retry
        if not retry and not (include_action and _actions) and perf_counter() >= _handoff_until:
            return False
    # No business reads, writes or external effects yet. Drop the SQLite
    # reservation before waiting and let the caller restart authorization.
    db.rollback()
    # A writer queued before the automatic commit may acquire the lock
    # during the phone's read. Its caller will repeat normal admission.
    if retry:
        signal_clock_release()
        with _guard:
            _guard.wait_for(lambda: not _clock_retry, timeout=.6)
    return True


def yield_before_background_write(*, retry=False, month_close=False, last_attempt=False, score_edit=False, bulk_delivery=False):
    """Give a confirmation burst time to finish before queuing another writer.

    Unlike a steady display poll, a pending action can itself need SQLite's
    writer. Keep the pause bounded, including when operations never stop.
    """
    with _guard:
        # A close redoes attendance and ranks on rollback. Let the current
        # series of confirmations finish before taking that writer again.
        # Only after exhausting ordinary handoffs, allow a slow phone to
        # refresh all three views and confirm the next task. Never wait with
        # the SQLite writer held, or indefinitely under continuous traffic.
        if last_attempt:
            deadline, gap = perf_counter() + 8.0, 2.0
        else:
            deadline = perf_counter() + (4.0 if month_close else _MAX_PAUSE)
            gap = 1.0 if month_close else (.35 if retry else _REFRESH_GAP)
            # Give the phone time to read back a confirmation and submit
            # the next one. Page polls alone cannot extend this window.
            if bulk_delivery or (score_edit and (_active or _quiet_after > perf_counter())):
                gap = _ACTION_FOLLOWUP
        # A score edit needs a short reservation, while a close or
        # large replay can take several seconds. Do not wait in a transaction,
        # behind stale reads or past the original rotation budget.
        score_until = perf_counter() + .40 if (month_close or bulk_delivery) and not last_attempt else 0
        if bulk_delivery and not last_attempt:
            # Only a replayable, already rolled-back bulk scan may bridge
            # a known start beyond the normal pause. Never extend it twice.
            approaching = _upcoming_shift(perf_counter(), 3.4)
            if approaching:
                deadline = max(deadline, approaching + _ACTION_FOLLOWUP)
        while (left := deadline - perf_counter()) > 0:
            # Do not chain 1.2 s pauses on continuous read-only display polls.
            # A month close that already rolled back twice for the clock
            # is about to enter its last uninterrupted calculation. Let
            # the current display refresh burst drain within the same
            # four-second budget. Idle polls and ordinary saves skip this.
            drain = month_close and retry
            # A failed clock reservation releases _clock_writes for the
            # resampling interval. Do not enqueue a new bulk writer in
            # that gap. The original deadline still bounds this wait.
            if _actions or _clock_writes or _clock_retry or (drain and _active):
                delay = left
            else:
                until = max(_last_action + gap, _handoff_until)
                now = perf_counter()
                if not last_attempt and (month_close or bulk_delivery or score_edit):
                    approaching = _upcoming_shift(now, .75 if score_edit else 3.4)
                    if approaching:
                        until = max(until, approaching + .16)
                if _score_waiters:
                    if score_until > now:
                        _guard.wait(timeout=min(left, score_until - now))
                        continue
                # A large replay can otherwise take the writer immediately
                # before a due tick. Let it start within the existing budget,
                # outside any DB transaction. A stale hint expires on its own.
                if bulk_delivery and _next_tick is not None and 0 < _next_tick - now <= .50:
                    until = max(until, _next_tick + .08)
                delay = (max(until, _quiet_after) if drain else until) - now
            if delay <= 0:
                break
            _guard.wait(timeout=min(delay, left))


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
        await asyncio.to_thread(yield_between_lots, before_scan=_listing_arrival.get() is not None)


def yield_between_lots(*, before_scan=False):
    # Only an admitted list GET may count its earlier queueing towards the
    # admission and read-only pre-scan pauses. A real opening or settlement always
    # takes the normal activity_write path with its own priority check.
    arrival = _listing_arrival.get() if before_scan else None
    with _guard:
        start = perf_counter()
        deadline = start + min(_MAX_PAUSE, _remaining())
        while (left := min(_remaining(), deadline - perf_counter())) > 0:
            if arrival is not None and not (_actions or _clock_writes or _clock_retry):
                now = perf_counter()
                if now >= max(_handoff_until, _last_action + _ACTION_FOLLOWUP):
                    # A pre-scan in the same request can credit time spent
                    # yielding at admission. A new action resets this credit.
                    admitted = _listing_admitted.get()
                    origin = admitted if admitted is not None and admitted >= _last_action else start
                    left = min(left, max(origin + _REFRESH_GAP, arrival + _MAX_PAUSE) - now)
                    if left <= 0:
                        return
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
            with rotation_priority(action=scope["method"] in ("POST", "PUT", "DELETE", "PATCH")):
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
        arrived = perf_counter() if lane == 'read' and path == '/api/activities' else None
        async with self._loops[loop][lane]:
            if arrived is None:
                await yield_to_rotation()
                return await self.app(scope, receive, send)
            token = _listing_arrival.set(arrived)
            admission = _listing_admitted.set(perf_counter())
            try:
                await yield_to_rotation()
                return await self.app(scope, receive, send)
            finally:
                _listing_admitted.reset(admission)
                _listing_arrival.reset(token)
