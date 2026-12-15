import asyncio

from fastapi import APIRouter, FastAPI, Request
import httpx

from app.rotation.request_lanes import RotationRoute, request_lane, rotation_slot


def test_review_and_analysis_share_the_history_lane():
    assert request_lane('/api/rotation-board/review', 'GET') == 'history'
    assert request_lane('/api/rotation-board/analytics', 'POST') == 'history'


def test_live_reads_signals_and_confirmations_remain_available_with_queued_admin_reads():
    async def exercise():
        app = FastAPI()
        router = APIRouter(route_class=RotationRoute)
        occupied = {name: asyncio.Event() for name in ('history', 'display', 'badge')}
        release = asyncio.Event()

        def blocker(lane):
            async def endpoint():
                occupied[lane].set()
                await release.wait()
                return lane
            return endpoint

        blockers = {
            '/rotation-board/person-insights': 'history',
            '/rotation-board/board': 'display',
            '/rotation-board/todo-count': 'badge',
        }
        for path, lane in blockers.items():
            router.get(path)(blocker(lane))

        @router.get('/rotation-board/me')
        @router.get('/rotation-screen/state')
        @router.post('/rotation-screen/act')
        @router.post('/rotation-board/me/act')
        async def live(request: Request):
            return request.scope['rotation_queue'][0]

        @router.get('/rotation-board/stream')
        async def stream(request: Request):
            async with rotation_slot('signal', request.scope):
                return request.scope['rotation_queue'][0]

        app.include_router(router, prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test/api') as client:
            holds = [asyncio.create_task(client.get(path)) for path in blockers]
            start_wait = asyncio.gather(*(event.wait() for event in occupied.values()))
            try:
                await asyncio.wait_for(start_wait, timeout=2)
                queued_display = asyncio.create_task(client.get('/rotation-board/board'))
                holds.append(queued_display)
                replies = await asyncio.wait_for(asyncio.gather(
                    client.get('/rotation-board/me'), client.post('/rotation-screen/act'),
                    client.post('/rotation-board/me/act'), client.get('/rotation-board/stream'),
                    client.get('/rotation-screen/state'),
                ), timeout=2)
                assert [reply.json() for reply in replies] == ['personal', 'confirm', 'confirm', 'signal', 'screen']
                assert not queued_display.done()
            finally:
                release.set()
                await asyncio.gather(*holds)

    asyncio.run(exercise())


def test_confirmation_keeps_one_personal_reader_and_restores_the_second_slot():
    async def exercise():
        first_started = asyncio.Event()
        second_started = asyncio.Event()
        release_first = asyncio.Event()

        async def read(started, release=None):
            async with rotation_slot('personal'):
                started.set()
                if release is not None:
                    await release.wait()

        async with rotation_slot('confirm'):
            first = asyncio.create_task(read(first_started, release_first))
            second = asyncio.create_task(read(second_started))
            try:
                await asyncio.wait_for(first_started.wait(), timeout=2)
                assert not second_started.is_set()
            except BaseException:
                release_first.set()
                await asyncio.gather(first, second, return_exceptions=True)
                raise
        try:
            await asyncio.wait_for(second_started.wait(), timeout=2)
            assert not first.done()
        finally:
            release_first.set()
            await asyncio.gather(first, second)

    asyncio.run(exercise())


def test_departure_uses_reserved_capacity_on_all_three_routes():
    async def exercise():
        app = FastAPI()
        router = APIRouter(route_class=RotationRoute)
        manager = '/rotation-board/act'
        employee = '/rotation-board/me/act'
        screen = '/rotation-screen/act'
        holds = {name: (asyncio.Event(), asyncio.Event()) for name in ('manager', 'arrival', 'one', 'two', 'three')}

        @router.post(manager)
        @router.post(employee)
        @router.post(screen)
        async def act(request: Request, payload: dict):
            if payload.get('hold') in holds:
                started, release = holds[payload['hold']]
                started.set()
                await release.wait()
            return {'lane': request.scope['rotation_queue'][0], 'payload': payload}

        app.include_router(router, prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test/api') as client:
            tasks = []

            def start(path, action, name):
                task = asyncio.create_task(client.post(path, json={'action': action, 'hold': name}))
                tasks.append(task)
                return task

            async def entered(name):
                await asyncio.wait_for(holds[name][0].wait(), timeout=2)

            try:
                first = start(manager, 'place', 'manager')
                await entered('manager')
                second = start(screen, 'arrive', 'arrival')
                for path in (manager, screen, employee):
                    payload = {'action': 'depart', 'pid': '1'}
                    reply = await asyncio.wait_for(client.post(path, json=payload), timeout=2)
                    assert reply.json() == {'lane': 'depart', 'payload': payload}
                    assert not holds['arrival'][0].is_set()
                holds['manager'][1].set()
                await entered('arrival')
                holds['arrival'][1].set()
                assert all(reply.json()['lane'] == 'confirm' for reply in await asyncio.gather(first, second))

                departure_one = start(employee, 'depart', 'one')
                departure_two = start(screen, 'depart', 'two')
                await entered('one')
                await entered('two')
                departure_three = start(manager, 'depart', 'three')
                await asyncio.sleep(0)
                assert not holds['three'][0].is_set()
                holds['one'][1].set()
                await entered('three')
                holds['two'][1].set()
                holds['three'][1].set()
                assert all(reply.json()['lane'] == 'depart' for reply in
                           await asyncio.gather(departure_one, departure_two, departure_three))

                invalid = await client.post(employee, content=b'{"action":', headers={'Content-Type': 'application/json'})
                assert invalid.status_code == 422
                assert invalid.json()['detail'][0]['type'] == 'json_invalid'
                valid = await client.post(employee, json={'action': 'depart'})
                assert valid.json()['lane'] == 'depart'
            finally:
                for _, release in holds.values():
                    release.set()
                await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(exercise())
