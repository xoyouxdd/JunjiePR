"""Deterministic interleavings for the process-local PR ranking cache."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from app import data_cache as cache


@pytest.fixture(autouse=True)
def clean_cache():
    cache.invalidate_data_caches()
    yield
    cache.invalidate_data_caches()


def lookup(key, build, page=1):
    return cache.cached_ranking((key,), ((key,), page), build, lambda b: b["rows"][0])


def test_busy_boards_share_work_and_leave_hits_available():
    started, other, release = Event(), Event(), Event()
    calls = []

    def slow(key, signal):
        calls.append(key)
        signal.set()
        assert release.wait(5)
        return {"rows": [key]}

    def warm():
        return {"rows": [b"cached"]}

    lookup(0, warm)
    with ThreadPoolExecutor(5) as pool:
        try:
            first = pool.submit(lookup, 1, lambda: slow(b"A", started))
            assert started.wait(2)
            same = pool.submit(lookup, 1, lambda: slow(b"A", started), 2)
            second = pool.submit(lookup, 2, lambda: slow(b"B", other))
            assert other.wait(2)
            waiting = pool.submit(lookup, 3, warm)
            assert pool.submit(lookup, 0, warm).result(timeout=2) == b"cached"
            assert not waiting.done()
        finally:
            release.set()
        assert first.result() == same.result() == b"A"
        assert second.result() == b"B" and waiting.result() == b"cached"
        assert calls == [b"A", b"B"]


@pytest.mark.parametrize("phase", ["build", "render"])
def test_invalidation_prevents_stale_board_and_page_republication(phase):
    started, release = Event(), Event()

    def pause():
        started.set()
        assert release.wait(5)

    def build():
        if phase == "build":
            pause()
        return {"rows": [b"old"]}

    def render(board):
        if phase == "render":
            pause()
        return board["rows"][0]

    if phase == "render":
        lookup(1, build, 2)
    with ThreadPoolExecutor(2) as pool:
        future = pool.submit(cache.cached_ranking, (1,), ((1,), 1), build, render)
        try:
            assert started.wait(2)
            pool.submit(cache.invalidate_data_caches).result(timeout=2)
        finally:
            release.set()
        assert future.result() == b"old"
    assert lookup(1, lambda: {"rows": [b"new"]}) == b"new"


def test_failed_build_releases_slot_and_pages_do_not_extend_expiry(monkeypatch):
    def fail():
        raise RuntimeError("failed build")

    with pytest.raises(RuntimeError):
        lookup(1, fail)
    assert not cache._ranking_builds
    now = 10
    monkeypatch.setattr(cache, "monotonic", lambda: now)
    assert lookup(1, lambda: {"rows": [b"first"]}) == b"first"
    now += cache.PR_RANKING_CACHE_SECONDS - 1
    assert lookup(1, fail, 2) == b"first"
    now += 1
    assert lookup(1, lambda: {"rows": [b"updated"]}, 2) == b"updated"


def test_cache_limits_and_oversized_board(monkeypatch):
    monkeypatch.setattr(cache, "monotonic", lambda: 10)
    lookup(0, lambda: {"rows": [b"x"] * 4097})
    assert not cache._pr_ranking_boards
    for key in range(1, 300):
        lookup(key, lambda: {"rows": [b"x"] * 256})
    assert len(cache._pr_ranking_boards) == 16
    assert len(cache._pr_ranking_response_cache) == 256
