"""Process-local wakeups for version-only streams, after a committed change."""
import asyncio
from threading import Lock


class UpdateSignal:
    def __init__(self):
        self._lock = Lock()
        self._waiting = {}

    async def wait(self, person, changed, timeout):
        event = asyncio.Event()
        loop = asyncio.get_running_loop()
        with self._lock:
            # A commit can occur while the previous frame is being sent.
            if changed():
                return
            self._waiting.setdefault(person, {})[event] = loop
        try:
            await asyncio.wait_for(event.wait(), timeout)
        except asyncio.TimeoutError:
            pass  # Periodic identity checks and polling remain a fallback.
        finally:
            with self._lock:
                listeners = self._waiting.get(person)
                if listeners is not None:
                    listeners.pop(event, None)
                    if not listeners:
                        self._waiting.pop(person)

    def publish(self, people):
        # Called by the writer thread. Wake each listener once, even if
        # several commits arrive before the event loop can process them.
        with self._lock:
            ready = self._waiting.pop(None, {})
            for person in people:
                ready.update(self._waiting.pop(person, {}))
        for event, loop in ready.items():
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                # A disconnected client's event loop may already be closed.
                continue
