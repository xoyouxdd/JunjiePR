"""Combine concurrent reads without caching results across requests."""
from concurrent.futures import Future, wait
from threading import Lock


_lock = Lock()
_running = {}
_queued = {}


def grouped_read(key, build):
    """Run once for callers queued *before* a snapshot starts.

    Someone arriving during a read could already have seen a more recent
    commit. Queue them for the next snapshot instead of joining the old one.
    Callers must release database connections before waiting.
    """
    with _lock:
        batch = _queued.get(key)
        leader = batch is None
        if leader:
            previous = _running.get(key)
            batch = _queued[key] = Future()
    if not leader:
        return batch.result()
    if previous is not None:
        wait([previous])  # A failed previous read does not poison this batch.
    with _lock:
        del _queued[key]
        _running[key] = batch
    try:
        value = build()
        batch.set_result(value)
        return value
    except BaseException as exc:
        batch.set_exception(exc)
        raise
    finally:
        with _lock:
            if _running.get(key) is batch:
                del _running[key]
