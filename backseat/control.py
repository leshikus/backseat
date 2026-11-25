"""Control page at /control: live voice speed and pitch, presets, a test line, mute, save as default.

It is meant for the streamer only. Add it in a normal browser, never as an OBS source.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path

from aiohttp import web

from .lang import plain

log = logging.getLogger(__name__)
_PAGE = Path(__file__).parent / "overlay" / "control.html"
TEST_LINE = "Testing, testing. Can you hear me, chat? <de>Genau.</de> Exactly."

# name -> (speed %, pitch Hz); same values as the comments in config.toml
PRESETS = {
    "natural": (0, 0),
    "streamer": (8, 0),
    "hype": (18, 6),
    "chill": (-8, -4),
    "cute": (10, 22),
    "sassy": (4, -10),
    "anime": (14, 35),
}
RATE_RANGE = (-50, 100)
PITCH_RANGE = (-50, 80)


def _number(value: str) -> int:
    match = re.match(r"^\s*([+-]?\d+)", value or "")
    return int(match.group(1)) if match else 0


def save_voice(config_path: Path, rate: str, pitch: str) -> None:
    """Rewrite rate and pitch in the [voice] section, keeping every other line and comment."""
    text = config_path.read_text(encoding="utf-8")
    start = text.find("[voice]")
    if start < 0:
        raise ValueError("config has no [voice] section")
    end = text.find("\n[", start + 1)
    end = len(text) if end < 0 else end
    section = text[start:end]
    for key, value in (("rate", rate), ("pitch", pitch)):
        line = f'{key} = "{value}"'
        if re.search(rf"^{key}\s*=.*$", section, flags=re.M):
            section = re.sub(rf"^{key}\s*=.*$", line, section, count=1, flags=re.M)
        else:
            section = section.rstrip("\n") + f"\n{line}\n"
    config_path.write_text(text[:start] + section + text[end:], encoding="utf-8")


class Control:
    def __init__(self, stage, voice, config_path: str | Path):
        self.stage = stage
        self.voice = voice
        self.config_path = Path(config_path)
        self.adjustable = hasattr(voice, "rate") and hasattr(voice, "pitch")

    def routes(self) -> list:
        return [
            web.get("/control", self._page),
            web.get("/api/state", self._state),
            web.post("/api/voice", self._set_voice),
            web.post("/api/test", self._test),
            web.post("/api/save", self._save),
        ]

    @staticmethod
    def _guard(request: web.Request) -> None:
        # Other websites open in the same browser must not be able to drive her.
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/") != f"http://{request.host}":
            raise web.HTTPForbidden()
        if request.method == "POST" and request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()

    def _snapshot(self) -> dict:
        return {
            "adjustable": self.adjustable,
            "rate": _number(getattr(self.voice, "rate", "0")),
            "pitch": _number(getattr(self.voice, "pitch", "0")),
            "muted": self.stage.muted,
            "presets": PRESETS,
            "rate_range": RATE_RANGE,
            "pitch_range": PITCH_RANGE,
            "overlay": bool(self.stage.clients),
        }

    async def _page(self, request: web.Request) -> web.FileResponse:
        return web.FileResponse(_PAGE)

    async def _state(self, request: web.Request) -> web.Response:
        self._guard(request)
        return web.json_response(self._snapshot())

    async def _set_voice(self, request: web.Request) -> web.Response:
        self._guard(request)
        try:
            body = await request.json()
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="expected JSON")
        if "muted" in body:
            self.stage.muted = bool(body["muted"])
            log.info("she is %s", "muted" if self.stage.muted else "unmuted")
        if self.adjustable and ("rate" in body or "pitch" in body):
            rate = max(RATE_RANGE[0], min(RATE_RANGE[1], int(body.get("rate", _number(self.voice.rate)))))
            pitch = max(PITCH_RANGE[0], min(PITCH_RANGE[1], int(body.get("pitch", _number(self.voice.pitch)))))
            self.voice.rate, self.voice.pitch = f"{rate:+d}%", f"{pitch:+d}Hz"
            log.info("voice now rate %s pitch %s", self.voice.rate, self.voice.pitch)
        return web.json_response(self._snapshot())

    async def _test(self, request: web.Request) -> web.Response:
        self._guard(request)
        audio = await self.voice.synthesize(TEST_LINE)
        asyncio.create_task(self.stage.say(plain(TEST_LINE), "happy", audio, force=True))
        return web.json_response({"ok": True, "overlay": bool(self.stage.clients)})

    async def _save(self, request: web.Request) -> web.Response:
        self._guard(request)
        if not self.adjustable:
            raise web.HTTPConflict(text="this voice has no speed or pitch settings")
        save_voice(self.config_path, self.voice.rate, self.voice.pitch)
        log.info("saved voice rate %s pitch %s to %s", self.voice.rate, self.voice.pitch, self.config_path)
        return web.json_response({"ok": True, "file": str(self.config_path)})
