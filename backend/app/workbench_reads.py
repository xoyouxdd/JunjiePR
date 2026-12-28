"""Bound the parallel database work produced by opening or reloading the workbench."""
import asyncio
from weakref import WeakKeyDictionary


class WorkbenchReadGate:
    paths = {'/api/me', '/api/options', '/api/action-center',
             '/api/deduction-upgrades/pending', '/api/deduction-upgrades/recovery'}

    def __init__(self, app):
        self.app = app
        self.gates = WeakKeyDictionary()

    async def __call__(self, scope, receive, send):
        path = scope.get('path', '')
        prefix = scope.get('root_path', '')
        if prefix and path.startswith(prefix + '/'):
            path = path[len(prefix):]
        # Inbox reads already have a bounded lane and a reserved connection.
        # Do not put them behind five workbench bootstraps waiting on the
        # ordinary pool. Keep the fallback for standalone use of this gate.
        if scope.get('rotation_reserved'):
            return await self.app(scope, receive, send)
        if scope['type'] != 'http' or scope.get('method') != 'GET' or path not in self.paths:
            return await self.app(scope, receive, send)
        loop = asyncio.get_running_loop()
        if loop not in self.gates:
            self.gates[loop] = asyncio.Semaphore(5)
        # Queue before authentication checks out a connection, through dependency cleanup.
        async with self.gates[loop]:
            await self.app(scope, receive, send)
