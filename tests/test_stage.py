"""The overlay server keeps exactly one talking head connected."""
import asyncio

import aiohttp

from backseat.server import Stage


def test_newest_overlay_replaces_older_one():
    async def go():
        stage = Stage("127.0.0.1", 18799)
        await stage.start()
        async with aiohttp.ClientSession() as session:
            first = await session.ws_connect(f"{stage.url}ws")
            second = await session.ws_connect(f"{stage.url}ws")
            note = await asyncio.wait_for(first.receive_json(), 5)
            await asyncio.sleep(0.2)
            assert note == {"type": "replaced"}
            assert len(stage.clients) == 1
            say = asyncio.create_task(stage.say("hi", "happy", None))
            line = await asyncio.wait_for(second.receive_json(), 5)
            await second.send_str("done:" + line["id"])
            await asyncio.wait_for(say, 5)
            assert line["text"] == "hi"
            await second.close()

    asyncio.run(go())
