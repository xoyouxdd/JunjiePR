"""Admission for the single workbench process. Playback grants remain in the database."""

from threading import Lock
from time import monotonic


class PlaybackSlots:
    def __init__(self, limit=5, *, lease_seconds=90, wait_seconds=20, clock=monotonic):
        self.limit = limit
        self.lease_seconds = lease_seconds
        self.wait_seconds = wait_seconds
        self.clock = clock
        self._lock = Lock()
        self._active = {}
        self._waiting = {}
        self._closed = {}

    def _prune(self, now):
        for entries in (self._active, self._waiting, self._closed):
            for key in [key for key, deadline in entries.items() if deadline <= now]:
                del entries[key]

    def request(self, key, *, wait):
        """Return zero for admission, a one-based wait position, or None after leaving."""
        with self._lock:
            now = self.clock()
            self._prune(now)
            if key in self._closed:
                return None
            if key in self._active:
                self._active[key] = now + self.lease_seconds
                return 0
            if wait:
                self._waiting[key] = now + self.wait_seconds
            position = next((index for index, entry in enumerate(self._waiting, 1) if entry == key),
                            len(self._waiting) + 1)
            if position <= self.limit - len(self._active):
                self._waiting.pop(key, None)
                self._active[key] = now + self.lease_seconds
                return 0
            return position

    def release(self, key, *, close=True):
        with self._lock:
            now = self.clock()
            self._prune(now)
            self._active.pop(key, None)
            self._waiting.pop(key, None)
            if close:
                self._closed[key] = now + self.lease_seconds
