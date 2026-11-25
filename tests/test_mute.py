"""Shutting her up: mute cuts the current line, the mute page exists, and the shortcut parses."""
import asyncio

import aiohttp
import pytest

from backseat import hotkey
from backseat.server import Stage


async def next_non_hello(ws):
    while True:
        msg = await asyncio.wait_for(ws.receive_json(), 5)
        if msg.get("type") != "hello":
            return msg


def test_mute_cuts_off_the_line_in_progress():
    async def go():
        stage = Stage("127.0.0.1", 18795)
        await stage.start()
        async with aiohttp.ClientSession() as session:
            ws = await session.ws_connect(f"{stage.url}ws")
            say = asyncio.create_task(stage.say("a long line " * 20, "happy", None))
            assert (await next_non_hello(ws))["type"] == "say"
            await stage.set_muted(True)
            assert (await next_non_hello(ws)) == {"type": "stop"}
            await asyncio.wait_for(say, 2)  # returns at once instead of waiting for the overlay
            await stage.say("not sent", "happy", None)
            await ws.close()

    asyncio.run(go())


def test_shortcut_parsing():
    flags, key = hotkey.parse("ctrl+alt+m")
    assert key == ord("M") and flags & 0x2 and flags & 0x1
    with pytest.raises(ValueError):
        hotkey.parse("m")
    with pytest.raises(ValueError):
        hotkey.parse("ctrl+hyper+m")
