"""The overlay server keeps exactly one talking head connected and tells pages their version."""
import asyncio

import aiohttp

from backseat.server import Stage


async def next_non_hello(ws):
    while True:
        msg = await asyncio.wait_for(ws.receive_json(), 5)
        if msg.get("type") != "hello":
            return msg


def test_newest_overlay_replaces_older_one():
    async def go():
        stage = Stage("127.0.0.1", 18799)
        await stage.start()
        async with aiohttp.ClientSession() as session:
            first = await session.ws_connect(f"{stage.url}ws")
            hello = await asyncio.wait_for(first.receive_json(), 5)
            assert hello["type"] == "hello" and hello["version"] == stage.overlay_version()
            second = await session.ws_connect(f"{stage.url}ws")
            assert await next_non_hello(first) == {"type": "replaced"}
            await asyncio.sleep(0.2)
            assert len(stage.clients) == 1
            say = asyncio.create_task(stage.say("hi", "happy", None))
            line = await next_non_hello(second)
            await second.send_str("done:" + line["id"])
            await asyncio.wait_for(say, 5)
            assert line["text"] == "hi"
            await second.close()

    asyncio.run(go())


def test_overlay_is_never_cached():
    async def go():
        stage = Stage("127.0.0.1", 18796)
        await stage.start()
        async with aiohttp.ClientSession() as session:
            async with session.get(stage.url) as r:
                assert r.headers["Cache-Control"] == "no-store"

    asyncio.run(go())
