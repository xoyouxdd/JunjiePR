"""Limit unrelated rotation traffic before it acquires a database connection."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from email.message import Message
from time import perf_counter
from weakref import WeakKeyDictionary

from fastapi.routing import APIRoute
from starlette.requests import ClientDisconnect


_limits = {'confirm': 2, 'display': 1, 'screen': 1, 'signal': 2,
           'badge': 1, 'administration': 1, 'history': 1}
_gates = WeakKeyDictionary()
_CONFIRMATION_STACK = 'rotation_confirmation_stack'


class RotationSlots:
    def __init__(self):
        self.limits = {lane: asyncio.Semaphore(limit) for lane, limit in _limits.items()}
        self.shared_confirmation = asyncio.Semaphore(1)
        self.personal_ready = asyncio.Condition()
        self.personal_active = 0
        self.confirming = 0

    @asynccontextmanager
    async def personal(self):
        async with self.personal_ready:
            # Keep one reader available even if a write is stalled. Reserve
            # the second reader's capacity for confirmation until writes finish.
            await self.personal_ready.wait_for(lambda: self.personal_active < (1 if self.confirming else 2))
            self.personal_active += 1
        try:
            yield
        finally:
            async with self.personal_ready:
                self.personal_active -= 1
                self.personal_ready.notify_all()

    @asynccontextmanager
    async def slot(self, lane):
        if lane == 'personal':
            async with self.personal():
                yield
            return
        if lane not in ('confirm', 'depart'):
            async with self.limits[lane]:
                yield
            return
        # Queue shared-only writes before the total gate. A waiting supervisor
        # must not occupy the place reserved for departure.
        async with self.shared_confirmation if lane == 'confirm' else nullcontext():
            async with self.limits['confirm']:
                self.confirming += 1
                try:
                    yield
                finally:
                    self.confirming -= 1
                    if not self.confirming:
                        async with self.personal_ready:
                            self.personal_ready.notify_all()


def request_lane(path, method):
    surface, _, action = path.partition('/rotation-')[2].partition('/')
    if action == 'stream':
        return None  # Only the short authentication checks need a slot.
    if action == 'analytics' and method == 'POST':
        return 'history'
    if method not in ('GET', 'HEAD'):
        return 'confirm' if action in ('act', 'me/act') else 'administration'
    if action == 'confirmation' or (surface == 'board' and action == 'me'):
        return 'personal'
    if surface == 'screen' and action in ('state', 'me'):
        return 'screen'
    if action in ('board', 'state', 'whoami', 'me'):
        return 'display'
    if action == 'todo-count':
        return 'badge'
    if action.startswith('records/') or action in ('log', 'person', 'person-insights', 'record-people', 'review'):
        return 'history'
    return 'administration'


@asynccontextmanager
async def rotation_slot(lane, scope=None):
    loop = asyncio.get_running_loop()
    if loop not in _gates:
        _gates[loop] = RotationSlots()
    queued = perf_counter()
    async with _gates[loop].slot(lane):
        if scope is not None:
            scope['rotation_queue'] = (lane, (perf_counter() - queued) * 1000)
        yield


class RotationRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()
        if not any(request_lane(self.path, method) == 'confirm' for method in self.methods):
            return handle

        async def handle_with_confirmation_slot(request):
            stack = request.scope.get(_CONFIRMATION_STACK)
            if stack is not None:
                lane = 'depart' if await _is_departure(request) else 'confirm'
                await stack.enter_async_context(rotation_slot(lane, request.scope))
            return await handle(request)

        return handle_with_confirmation_slot

    async def handle(self, scope, receive, send):
        lane = request_lane(self.path, scope['method'])
        if lane is None:
            return await super().handle(scope, receive, send)
        if lane == 'confirm':
            # Use FastAPI's Request to cache the JSON, and keep admission until
            # the ASGI response and dependency cleanup have both finished.
            async with AsyncExitStack() as stack:
                scope[_CONFIRMATION_STACK] = stack
                try:
                    return await super().handle(scope, receive, send)
                finally:
                    scope.pop(_CONFIRMATION_STACK, None)
        async with rotation_slot(lane, scope):
            return await super().handle(scope, receive, send)


async def _is_departure(request):
    content_type = request.headers.get('content-type')
    if content_type:
        message = Message()
        message['content-type'] = content_type
        subtype = message.get_content_subtype()
        if message.get_content_maintype() != 'application' or not (subtype == 'json' or subtype.endswith('+json')):
            return False
    try:
        payload = await request.json()
    except (ValueError, ClientDisconnect):
        return False  # Let FastAPI retain its normal request validation response.
    return isinstance(payload, dict) and payload.get('action') == 'depart'
