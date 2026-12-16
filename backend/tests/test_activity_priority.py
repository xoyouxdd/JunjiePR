"""Activity admission must never consume rotation capacity or stall a stream."""
import asyncio
from threading import Event

from app import activity_priority as priority


def test_rotation_overtakes_poll_and_bid_and_cancellation_releases_both():
    async def exercise():
        start = asyncio.Event()
        arrived = []

        async def endpoint(scope, receive, send):
            path = scope['path']
            arrived.append(path)
            if path.endswith('/me/act'):
                start.set()
                await asyncio.Event().wait()

        gate = priority.ActivityAdmission(endpoint)

        async def send(path, method='GET'):
            await gate({'type': 'http', 'path': '/recognition/api/' + path,
                        'root_path': '/recognition', 'method': method}, None, None)

        confirmation = asyncio.create_task(send('rotation-board/me/act', 'POST'))
        await start.wait()
        bids = [asyncio.create_task(send('activities/lots/1/bid', 'POST')) for _ in range(5)]
        polls = [asyncio.create_task(send('activities/auction-live')) for _ in range(4)]
        operations = [asyncio.create_task(send('activities/' + path, method)) for method, path in [
            ('POST', 'photos'), ('POST', '1/clearance/issue'), ('POST', '1/clearance/sign'),
            ('PUT', '1/clearance'), ('POST', 'awards/1/fulfill'), ('GET', '1/export')]]
        await asyncio.sleep(.025)
        await asyncio.wait_for(send('rotation-screen/state'), timeout=.5)
        assert len(arrived) == 2 and arrived[-1].endswith('/state')
        confirmation.cancel()
        await asyncio.gather(confirmation, return_exceptions=True)
        await asyncio.wait_for(asyncio.gather(*bids, *polls, *operations), timeout=2)
        assert len(arrived) == 17 and priority._active == 0

    asyncio.run(exercise())


def test_open_stream_does_not_block_activity_or_leak_permits():
    async def exercise():
        opened = asyncio.Event()
        release = asyncio.Event()

        async def endpoint(scope, receive, send):
            if scope['path'].endswith('/stream'):
                opened.set()
                await release.wait()
            else:
                assert priority._active == 0

        gate = priority.ActivityAdmission(endpoint)
        task = asyncio.create_task(gate({'type':'http', 'method':'GET',
            'path':'/api/rotation-board/stream'}, None, None))
        await opened.wait()
        try:
            await asyncio.wait_for(gate({'type':'http', 'method':'POST',
                'path':'/api/activities/lots/42/bid'}, None, None), .5)
        finally:
            release.set()
            await task

    asyncio.run(exercise())


def test_settlement_yields_between_lots_and_nested_priority_is_balanced():
    async def exercise():
        started = Event()

        def settle():
            started.set()
            priority.yield_between_lots()

        with priority.rotation_priority():
            with priority.rotation_priority():
                wait = asyncio.create_task(asyncio.to_thread(settle))
                await asyncio.to_thread(started.wait, .5)
            assert priority._active > 0
            assert started.is_set() and not wait.done()
        await asyncio.wait_for(wait, .5)
        assert priority._active == 0

    asyncio.run(exercise())


def test_continuous_rotation_traffic_does_not_starve_bids(monkeypatch):
    monkeypatch.setattr(priority, '_MAX_PAUSE', .03)

    async def exercise():
        with priority.rotation_priority():
            await asyncio.wait_for(priority.yield_to_rotation(), timeout=.5)
            assert priority._active > 0

    asyncio.run(exercise())
