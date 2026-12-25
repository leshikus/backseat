"""Control page at /control, for the streamer only (open it in a normal browser, never in OBS).

Live voice speed and pitch, presets, a test line, mute, saving defaults, switching the brain
between the local model and OpenAI, entering the OpenAI key, and what she is looking at.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

from aiohttp import web

from .brain import STYLES, BrainFatal, make_brain, system_prompt
from .lang import plain

log = logging.getLogger(__name__)
_PAGE = Path(__file__).parent / "overlay" / "control.html"
TEST_LINE = "Testing, testing. Can you hear me, chat? <de>Genau.</de> Exactly."
BRAINS = ("ollama", "openai")
TALK_LEVELS = ("off", "comments", "active", "lots")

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


def save_setting(config_path: Path, section: str, key: str, value: str) -> None:
    """Set one key in one [section] of config.toml, keeping every other line and comment."""
    text = config_path.read_text(encoding="utf-8")
    start = text.find(f"[{section}]")
    if start < 0:  # add the section at the end
        text = text.rstrip("\n") + f"\n\n[{section}]\n"
        start = text.find(f"[{section}]")
    end = text.find("\n[", start + 1)
    end = len(text) if end < 0 else end
    block = text[start:end]
    line = f'{key} = "{value}"'
    pattern = rf"^{re.escape(key)}\s*=[^\n#]*"
    if re.search(pattern, block, flags=re.M):
        block = re.sub(pattern, line + "   ", block, count=1, flags=re.M).replace(line + "   \n", line + "\n")
    else:
        block = block.rstrip("\n") + f"\n{line}\n"
    config_path.write_text(text[:start] + block + text[end:], encoding="utf-8")


def save_voice(config_path: Path, rate: str, pitch: str) -> None:
    save_setting(config_path, "voice", "rate", rate)
    save_setting(config_path, "voice", "pitch", pitch)


def remember_openai_key(key: str) -> bool:
    """Store the key as a user environment variable, as `setx OPENAI_API_KEY` would. Windows only."""
    if sys.platform != "win32":
        return False
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as env:
        winreg.SetValueEx(env, "OPENAI_API_KEY", 0, winreg.REG_SZ, key)
    return True


def _masked(key: str | None) -> str | None:
    return f"{key[:3]}…{key[-4:]}" if key and len(key) > 12 else None


class Control:
    def __init__(self, stage, voice, config_path: str | Path, director=None, cfg=None):
        self.stage = stage
        self.voice = voice
        self.config_path = Path(config_path)
        self.director = director
        self.cfg = cfg
        self.adjustable = hasattr(voice, "rate") and hasattr(voice, "pitch")
        self._watching = ("", 0.0)

    def routes(self) -> list:
        return [
            web.get("/control", self._page),
            web.get("/mute", self._mute_page),
            web.get("/api/state", self._state),
            web.post("/api/voice", self._set_voice),
            web.post("/api/test", self._test),
            web.post("/api/save", self._save),
            web.post("/api/brain", self._set_brain),
            web.post("/api/style", self._set_style),
            web.post("/api/talk", self._set_talk),
            web.post("/api/hint", self._hint),
            web.post("/api/openai-key", self._set_key),
        ]

    @staticmethod
    def _guard(request: web.Request) -> None:
        # Other websites open in the same browser must not be able to drive her.
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/") != f"http://{request.host}":
            raise web.HTTPForbidden()
        if request.method == "POST" and request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()

    async def _json(self, request: web.Request) -> dict:
        self._guard(request)
        try:
            body = await request.json()
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="expected JSON")
        return body if isinstance(body, dict) else {}

    async def _watching_text(self) -> str:
        source = getattr(getattr(self.director, "sampler", None), "source", None)
        if source is None or not hasattr(source, "describe"):
            return ""
        text, when = self._watching
        if time.monotonic() - when > 15:  # asking OBS is a network call: refresh now and then
            text = await asyncio.to_thread(source.describe)
            self._watching = (text, time.monotonic())
        return text

    async def _snapshot(self) -> dict:
        return {
            "adjustable": self.adjustable,
            "rate": _number(getattr(self.voice, "rate", "0")),
            "pitch": _number(getattr(self.voice, "pitch", "0")),
            "muted": self.stage.muted,
            "presets": PRESETS,
            "rate_range": RATE_RANGE,
            "pitch_range": PITCH_RANGE,
            "overlay": bool(self.stage.clients),
            "brain": self.cfg.brain.backend if self.cfg else None,
            "style": self.cfg.persona.style if self.cfg else None,
            "talk": getattr(self.director, "level", None) or (self.cfg.director.talk if self.cfg else None),
            "openai_key": _masked(os.environ.get("OPENAI_API_KEY")),
            "watching": await self._watching_text(),
            "viewers": getattr(getattr(self.director, "inbox", None), "viewers", None),
            "seen": getattr(self.director, "last_seen", ""),
            "reads": getattr(self.director, "last_reads", []),
            "notices": getattr(self.director, "last_notices", []),
            "screen_text": getattr(self.director, "last_screen_text", []),
        }

    async def _page(self, request: web.Request) -> web.FileResponse:
        return web.FileResponse(_PAGE)

    async def _mute_page(self, request: web.Request) -> web.FileResponse:
        return web.FileResponse(_PAGE.with_name("mute.html"))

    async def _state(self, request: web.Request) -> web.Response:
        self._guard(request)
        return web.json_response(await self._snapshot())

    async def _set_voice(self, request: web.Request) -> web.Response:
        body = await self._json(request)
        if "muted" in body:  # the big mute button: Off, or back to the previous level
            if self.director is not None and hasattr(self.director, "set_level"):
                if bool(body["muted"]) != (self.director.level == "off"):
                    await self.director.toggle_off()
            else:
                await self.stage.set_muted(bool(body["muted"]))
        if self.adjustable and ("rate" in body or "pitch" in body):
            rate = max(RATE_RANGE[0], min(RATE_RANGE[1], int(body.get("rate", _number(self.voice.rate)))))
            pitch = max(PITCH_RANGE[0], min(PITCH_RANGE[1], int(body.get("pitch", _number(self.voice.pitch)))))
            self.voice.rate, self.voice.pitch = f"{rate:+d}%", f"{pitch:+d}Hz"
            log.info("voice now rate %s pitch %s", self.voice.rate, self.voice.pitch)
        return web.json_response(await self._snapshot())

    async def _test(self, request: web.Request) -> web.Response:
        await self._json(request)
        audio = await self.voice.synthesize(TEST_LINE)
        asyncio.create_task(self.stage.say(plain(TEST_LINE), "happy", audio, force=True))
        return web.json_response({"ok": True, "overlay": bool(self.stage.clients)})

    async def _save(self, request: web.Request) -> web.Response:
        await self._json(request)
        if not self.adjustable:
            raise web.HTTPConflict(text="this voice has no speed or pitch settings")
        save_voice(self.config_path, self.voice.rate, self.voice.pitch)
        log.info("saved voice rate %s pitch %s to %s", self.voice.rate, self.voice.pitch, self.config_path)
        return web.json_response({"ok": True, "file": str(self.config_path)})

    async def _switch(self, backend: str) -> None:
        """Build and check a new brain; swap it in only if it works."""
        brain_cfg = dataclasses.replace(self.cfg.brain, backend=backend)
        rules = getattr(getattr(self.director, "brain", None), "rules", ())  # the plugins' prompt lines
        brain = make_brain(brain_cfg, self.cfg.persona, rules)
        await brain.check()
        self.director.brain = brain
        self.cfg.brain.backend = backend
        save_setting(self.config_path, "brain", "backend", backend)
        log.info("brain switched to %s", backend)

    async def _set_brain(self, request: web.Request) -> web.Response:
        body = await self._json(request)
        backend = body.get("backend")
        if backend not in BRAINS or self.director is None:
            raise web.HTTPBadRequest(text=f"backend must be one of {', '.join(BRAINS)}")
        try:
            await self._switch(backend)
        except BrainFatal as exc:
            text = str(exc)
            if backend == "openai":
                text = "OpenAI isn't usable yet: enter a key below." if not os.environ.get("OPENAI_API_KEY") else \
                    _openai_problem(text, self.cfg.brain.openai_model)
            return web.json_response({"ok": False, "error": text}, status=400)
        return web.json_response({"ok": True, **await self._snapshot()})

    async def _set_style(self, request: web.Request) -> web.Response:
        body = await self._json(request)
        style = body.get("style")
        if style not in STYLES or self.cfg is None:
            raise web.HTTPBadRequest(text=f"style must be one of {', '.join(STYLES)}")
        self.cfg.persona.style = style
        brain = getattr(self.director, "brain", None)
        if brain is not None and hasattr(brain, "system"):
            brain.system = system_prompt(self.cfg.persona, getattr(brain, "rules", ()))  # takes effect on her next look
        save_setting(self.config_path, "persona", "style", style)
        log.info("commentary style is now %s", style)
        return web.json_response({"ok": True, **await self._snapshot()})

    async def _set_talk(self, request: web.Request) -> web.Response:
        body = await self._json(request)
        talk = body.get("talk")
        if talk not in TALK_LEVELS or self.cfg is None:
            raise web.HTTPBadRequest(text=f"talk must be one of {', '.join(TALK_LEVELS)}")
        if self.director is not None and hasattr(self.director, "set_level"):
            await self.director.set_level(talk)
            talk = self.director.level
        else:
            self.cfg.director.talk = talk
        save_setting(self.config_path, "director", "talk", talk)
        return web.json_response({"ok": True, **await self._snapshot()})

    async def _hint(self, request: web.Request) -> web.Response:
        await self._json(request)
        if self.director is None:
            raise web.HTTPConflict(text="no director running")
        self.director.request_hint()
        return web.json_response({"ok": True})

    async def _set_key(self, request: web.Request) -> web.Response:
        body = await self._json(request)
        key = str(body.get("key", "")).strip()
        if not re.fullmatch(r"sk-[A-Za-z0-9_\-]{20,}", key):
            return web.json_response({"ok": False, "error": "That doesn't look like an OpenAI key (it starts with sk-)."},
                                     status=400)
        previous = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = key
        try:
            await make_brain(dataclasses.replace(self.cfg.brain, backend="openai"), self.cfg.persona).check()
        except BrainFatal as exc:
            if previous is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = previous
            return web.json_response({"ok": False, "error": _openai_problem(str(exc), self.cfg.brain.openai_model)},
                                     status=400)
        if self.director is not None and self.cfg.brain.backend == "openai":
            await self._switch("openai")  # the running brain's client still holds the old key: replace it
        remembered = bool(body.get("remember")) and remember_openai_key(key)
        log.info("OpenAI key accepted%s", " and remembered for this Windows user" if remembered else "")
        return web.json_response({"ok": True, "remembered": remembered, **await self._snapshot()})


def _openai_problem(message: str, model: str) -> str:
    # Never echo the provider's message: it can contain part of the key.
    if "unknown model" in message:
        return f"The key works, but OpenAI doesn't know the model {model!r}. Change brain.openai_model in config.toml."
    return "OpenAI rejected this key."
