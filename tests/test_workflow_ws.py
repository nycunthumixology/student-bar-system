import asyncio
import json


def test_slow_client_does_not_hold_up_other_clients():
    from backend.ws import ConnectionManager

    async def run():
        manager = ConnectionManager()
        release = asyncio.Event()
        done = asyncio.Event()
        seen = []

        class Socket:
            async def accept(self):
                pass

            async def close(self):
                pass

            async def send_text(self, data):
                if self is slow:
                    await release.wait()
                else:
                    seen.append(json.loads(data)["n"])
                    if len(seen) == 3:
                        done.set()

        slow, fast = Socket(), Socket()
        await manager.connect(slow)
        await manager.connect(fast)
        for n in range(3):
            await asyncio.wait_for(manager.broadcast({"n": n}), timeout=1)
        await asyncio.wait_for(done.wait(), timeout=1)
        assert seen == [0, 1, 2]
        release.set()
        manager.disconnect(slow)
        manager.disconnect(fast)
        assert not manager.active and not manager.queues

    asyncio.run(run())
