"""One disposable batch projection per committed roster, shared by all displays."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
import logging
from threading import Condition, Thread
from time import monotonic

from app.rotation import policies as P

logger = logging.getLogger(__name__)


def upcoming_batches(state, now, *, awaiting_commit=False):
    """Ordinary batches open for sign-in, or due since the last committed tick."""
    starts = set()
    if state.get('status') != 'live' or state.get('closed') or state.get('ruleVersion') != 2:
        return ()
    last = state.get('lastTick', now)
    if awaiting_commit and last >= now:
        return ()
    for p in state['persons'].values():
        if P.morning_rest(p) and P.checked_in(p):
            start = P.MORNING_REST_END
        elif P.batch_member(p):
            # A scheduled cohort also dispatches people finishing a break,
            # even when none of the new arrivals has checked in yet.
            start = p['start']
        else:
            continue
        dispatch = P.batch_dispatch_at(start)
        in_window = (last < dispatch <= now if awaiting_commit
                     else start - P.BATCH_CHECK_IN_MINUTES <= now < dispatch)
        if in_window and str(round(start * 60)) not in state.get('completedShiftBatches', {}):
            starts.add(start)
    return tuple(sorted(starts))


def project(serialized, settings, starts, read_history=None):
    """Run real batch rules on a private day. Never keep a session or emit an event."""
    from app.rotation import forecast as F
    from app.rotation.engine import Engine
    from app.rotation.forecast_service import advance_clock
    from app.rotation.manual import Hooks

    hooks = Hooks({})
    if read_history is not None:
        # F.push7_history uses the frozen day first. Only a missing snapshot
        # and a real seven o'clock handoff require a historical read.
        hooks.push7_history = read_history
    eng = Engine(json.loads(serialized), settings, hooks)
    results = {}
    for start in starts:
        if eng.d['status'] != 'live':
            break
        advance_clock(eng, P.batch_dispatch_at(start), execute_batch=F.run_batch)
        for pid, person in eng.P.items():
            receipt = person.get('batchResult')
            if not receipt or receipt.get('start') != start or receipt.get('superseded'):
                continue
            # The first entry can move again within this batch. Only the final
            # receipt is a destination. Do not expose other workers' snapshots.
            results.setdefault(pid, {
                'start': start, 'line': receipt.get('line'), 'entryPost': receipt.get('post'),
                'postKey': receipt.get('postKey'), 'restUntil': receipt.get('restUntil'),
                'departAt': P.batch_dispatch_at(start), 'allowedAt': start,
            })
    return results


@dataclass
class _Job:
    stamp: tuple
    settings: dict
    starts: tuple
    due: float
    previous: frozenset
    read_history: Callable[[], dict]
    results: dict | None = None
    retried: bool = False
    retire_on_commit: bool = False


class BatchPreviews:
    """One short-lived worker per runtime. No calculation holds either lock."""
    delay = 0.25

    def __init__(self, runtime):
        self.runtime = runtime
        self.condition = Condition()
        self.jobs = {}
        self.pending = {}
        self.running = False

    def _start(self):
        """Called under condition. A failed start leaves the job queued for the next read/tick."""
        if self.running or not self.pending:
            return
        try:
            Thread(target=self._run, name='rotation-batch-preview', daemon=True).start()
        except (RuntimeError, OSError):
            logger.exception('Cannot start batch forecast worker')
        else:
            self.running = True

    def retry_start(self):
        # A cached board may not enter lookup again while the clock is paused.
        if not self.running and self.pending:
            with self.condition:
                self._start()

    def _replace(self, key, stamp, settings, starts, read_history, *, from_read=False):
        self.pending.pop(key, None)
        replaced = self.jobs.pop(key, None)
        previous = frozenset()
        retire = False
        if replaced:
            previous = replaced.previous if replaced.results is None else frozenset(replaced.results)
            retire = replaced.results is not None or replaced.retire_on_commit
        if starts:
            job = _Job(stamp, settings, starts, monotonic() + self.delay, previous, read_history)
            # A SQLite reader can see the new row between commit and the
            # writer's cache publication. Only the writer sends that wakeup.
            job.retire_on_commit = from_read and retire
            self.pending[key] = self.jobs[key] = job
            self._start()
        self.condition.notify_all()
        # Retire a published destination at commit, even if its replacement
        # never finishes. Further check-ins during the same wait need no wakeup.
        return previous if not starts or retire else ()

    def committed(self, key, saved, starts, settings, clock_from, read_history):
        """Called only after commit. A quiet clock tick may reuse the same forecast."""
        with self.condition:
            current = self.jobs.get(key)
            if current and clock_from is not None and current.stamp in (clock_from, saved):
                current.stamp = saved
                self._start()
                return ()
            return self._replace(key, saved, settings, starts if saved else (), read_history)

    def lookup(self, key, stamp, settings, state, now, read_history):
        """Private read of an exact snapshot. A cold start can queue, never wait."""
        with self.condition:
            job = self.jobs.get(key)
            if job and job.stamp == stamp and job.settings == settings:
                self._start()
                return job.results or {}, job.starts if job.results is None else ()
            # A reader may have started before the writer published a newer row.
            latest = self.runtime.cache.get(key[1:])
            if (latest and latest[0] > stamp[0]) or (job and job.stamp[0] >= stamp[0] and job.stamp != stamp):
                return {}, upcoming_batches(state, now)
            starts = upcoming_batches(state, now)
            if starts:
                self._replace(key, stamp, settings, starts, read_history, from_read=True)
            return {}, starts

    def _run(self):
        while True:
            with self.condition:
                if not self.pending:
                    self.running = False
                    self.condition.notify_all()
                    return
                key = min(self.pending, key=lambda k: self.pending[k].due)
                job = self.pending[key]
                remaining = job.due - monotonic()
                if remaining > 0:
                    self.condition.wait(remaining)
                    continue
                del self.pending[key]
                serialized = job.stamp[1]
            try:
                results = project(serialized, job.settings, job.starts, job.read_history)
                with self.runtime.lock:
                    with self.condition:
                        if self.jobs.get(key) is not job:
                            continue
                        job.results = results
                    # The personal and board streams are version-only. Invalidate
                    # their display caches, not roster revisions or the draft.
                    affected = results.keys() | job.previous
                    if affected:
                        self.runtime.bump(affects_drafts=False)
                        for pid in affected:
                            self.runtime.personal_versions[pid] = self.runtime.version
                        self.runtime.updates.publish(affected)
            except Exception:
                logger.exception('Batch forecast failed for circle %s, day %s', key[1], key[2])
                with self.condition:
                    if self.jobs.get(key) is not job:
                        continue
                    if not job.retried:
                        job.retried = True
                        job.due = monotonic() + self.delay
                        self.pending[key] = job
                        continue
                    self.jobs.pop(key)
                # Allow a subsequent read to recover even with a frozen clock.
                with self.runtime.projection_lock:
                    self.runtime.projections.pop(key, None)
