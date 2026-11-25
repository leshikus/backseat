"""The control page: live voice changes, mute, saving defaults, and refusing other websites."""
import asyncio

import aiohttp

from backseat.config import Voice, load
from backseat.control import Control, save_voice
from backseat.server import Stage
from backseat.voice import EdgeVoice

CONFIG = """[voice]
# comment that must survive
backend = "edge"
rate = "+8%"
pitch = "+0Hz"

[server]
port = 8765
"""


def run(coro):
    return asyncio.run(coro)


async def with_control(tmp_path, body):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG, encoding="utf-8")
    stage = Stage("127.0.0.1", 18798)
    voice = EdgeVoice(Voice())
    stage.extra_routes = Control(stage, voice, path).routes()
    await stage.start()
    async with aiohttp.ClientSession() as session:
        return await body(session, stage, voice, path)


def test_page_and_state(tmp_path):
    async def body(session, stage, voice, path):
        async with session.get(f"{stage.url}control") as r:
            assert r.status == 200 and "Backseat controls" in await r.text()
        async with session.get(f"{stage.url}api/state") as r:
            state = await r.json()
        assert state["rate"] == 8 and state["pitch"] == 0 and state["muted"] is False
    run(with_control(tmp_path, body))


def test_voice_changes_apply_live_and_are_clamped(tmp_path):
    async def body(session, stage, voice, path):
        async with session.post(f"{stage.url}api/voice", json={"rate": 18, "pitch": 999}) as r:
            state = await r.json()
        assert voice.rate == "+18%" and voice.pitch == "+80Hz"
        assert state["pitch"] == 80
    run(with_control(tmp_path, body))


def test_mute_silences_the_stage(tmp_path):
    async def body(session, stage, voice, path):
        async with session.post(f"{stage.url}api/voice", json={"muted": True}) as r:
            await r.json()
        assert stage.muted
        await stage.say("should not play", "happy", None)  # returns at once, nothing sent
    run(with_control(tmp_path, body))


def test_save_rewrites_only_rate_and_pitch(tmp_path):
    async def body(session, stage, voice, path):
        async with session.post(f"{stage.url}api/voice", json={"rate": 10, "pitch": 22}) as r:
            await r.json()
        async with session.post(f"{stage.url}api/save", json={}) as r:
            assert (await r.json())["ok"]
        text = path.read_text(encoding="utf-8")
        assert "# comment that must survive" in text
        cfg = load(path)
        assert cfg.voice.rate == "+10%" and cfg.voice.pitch == "+22Hz" and cfg.server.port == 8765
    run(with_control(tmp_path, body))


def test_other_websites_are_refused(tmp_path):
    async def body(session, stage, voice, path):
        headers = {"Origin": "https://evil.example"}
        async with session.post(f"{stage.url}api/voice", json={"muted": True}, headers=headers) as r:
            assert r.status == 403
        async with session.post(f"{stage.url}api/voice", data="muted=1",
                                headers={"Content-Type": "application/x-www-form-urlencoded"}) as r:
            assert r.status == 415
        assert not stage.muted
    run(with_control(tmp_path, body))


def test_save_adds_missing_pitch_line(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[voice]\nrate = "+0%"\n\n[server]\nport = 1\n', encoding="utf-8")
    save_voice(path, "+4%", "-10Hz")
    cfg = load(path)
    assert cfg.voice.rate == "+4%" and cfg.voice.pitch == "-10Hz" and cfg.server.port == 1
