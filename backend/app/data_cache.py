"""Shared in-process response caches and invalidation."""
from __future__ import annotations

from collections.abc import Callable
from threading import Condition, Lock
from time import monotonic


STATISTICS_CACHE_SECONDS = 2.0


_statistics_cache_lock = Lock()


_statistics_response_cache: dict[tuple, tuple[float, bytes]] = {}


PR_RANKING_CACHE_SECONDS = 5.0
_MAX_RANKING_BUILDS = 2
_pr_ranking_cache_lock = Lock()
_ranking_ready = Condition(_pr_ranking_cache_lock)
_ranking_builds: set[tuple] = set()
_ranking_generation = 0
_pr_ranking_response_cache: dict[tuple, tuple[float, bytes]] = {}
_pr_ranking_boards: dict[tuple, tuple[float, dict]] = {}


def cached_ranking(board_key: tuple, page_key: tuple, build: Callable[[], dict],
                   render: Callable[[dict], bytes]) -> bytes:
    """Share one build per authorized board. Hits never queue behind database work."""
    with _ranking_ready:
        while True:
            now = monotonic()
            page = _pr_ranking_response_cache.get(page_key)
            if page and page[0] > now:
                return page[1]
            entry = _pr_ranking_boards.get(board_key)
            if entry and entry[0] > now:
                expiry, board = entry
                building = False
                break
            if board_key not in _ranking_builds and len(_ranking_builds) < _MAX_RANKING_BUILDS:
                _ranking_builds.add(board_key)
                expiry = now + PR_RANKING_CACHE_SECONDS
                building = True
                break
            _ranking_ready.wait()
        generation = _ranking_generation

    try:
        if building:
            board = build()
        content = render(board)
        with _ranking_ready:
            now = monotonic()
            # A write may have invalidated both caches during either callback.
            if generation == _ranking_generation and expiry > now:
                if building:
                    for key, (deadline, _) in list(_pr_ranking_boards.items()):
                        if deadline <= now:
                            del _pr_ranking_boards[key]
                    if (len(_pr_ranking_boards) < 16 and
                            sum(len(b["rows"]) for _, b in _pr_ranking_boards.values()) + len(board["rows"]) <= 4096):
                        _pr_ranking_boards[board_key] = (expiry, board)
                if len(_pr_ranking_response_cache) >= 256 and page_key not in _pr_ranking_response_cache:
                    _pr_ranking_response_cache.pop(next(iter(_pr_ranking_response_cache)))
                _pr_ranking_response_cache[page_key] = (expiry, content)
        return content
    finally:
        if building:
            with _ranking_ready:
                _ranking_builds.remove(board_key)
                _ranking_ready.notify_all()


def invalidate_data_caches() -> None:
    global _ranking_generation
    with _statistics_cache_lock:
        _statistics_response_cache.clear()
    with _pr_ranking_cache_lock:
        _ranking_generation += 1
        _pr_ranking_response_cache.clear()
        _pr_ranking_boards.clear()
