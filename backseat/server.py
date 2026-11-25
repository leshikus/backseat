"""Serves the OBS overlay and hands it lines to perform."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from pathlib import Path

from aiohttp import WSMsgType, web

log = logging.getLogger(__name__)
_OVERLAY = Path(__file__).parent / "overlay" / "index.html"


class Stage:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.clients: set[web.WebSocketResponse] = set()
        self.audio: dict[str, bytes] = {}
        self.pending: dict[str, asyncio.Event] = {}
        self._warned = False
        self.muted = False  # set from the control page; she stays silent while true
        self.extra_routes: list = []
        self._speaking = asyncio.Lock()  # one line at a time, even with test lines

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    async def start(self) -> None:
        app = web.Application()
        app.add_routes([
            web.get("/", self._index),
            web.get("/ws", self._ws),
            web.get("/audio/{id}", self._audio),
            *self.extra_routes,
        ])
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, self.host, self.port).start()

    async def _index(self, request: web.Request) -> web.FileResponse:
        return web.FileResponse(_OVERLAY, headers={"Cache-Control": "no-store"})

    @staticmethod
    def overlay_version() -> str:
        return hashlib.sha1(_OVERLAY.read_bytes()).hexdigest()[:12]

    async def _audio(self, request: web.Request) -> web.Response:
        data = self.audio.get(request.match_info["id"])
        if data is None:
            raise web.HTTPNotFound()
        return web.Response(body=data, content_type="audio/mpeg")

    async def _ws(self, request: web.Request) -> web.WebSocketResponse:
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/") != f"http://{request.host}":
            raise web.HTTPForbidden()  # other websites must not drive the overlay
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        for old in list(self.clients):  # one talking head only: the newest overlay wins
            self.clients.discard(old)
            try:
                await old.send_json({"type": "replaced"})
                await old.close()
            except ConnectionError:
                pass
            log.info("an older overlay was told to stop; only the newest one plays")
        self.clients.add(ws)
        self._warned = False
        log.info("overlay connected")
        # A page built from an older overlay file reloads itself, so OBS never runs stale code.
        await ws.send_json({"type": "hello", "version": self.overlay_version()})
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT and msg.data.startswith("done:"):
                    event = self.pending.get(msg.data[5:])
                    if event:
                        event.set()
        finally:
            self.clients.discard(ws)
        return ws

    async def set_muted(self, muted: bool) -> None:
        """Mute or unmute. Muting also cuts off the line she is saying right now."""
        self.muted = muted
        log.info("she is %s", "muted" if muted else "unmuted")
        if muted:
            for ws in list(self.clients):
                try:
                    await ws.send_json({"type": "stop"})
                except ConnectionError:
                    pass
            for event in list(self.pending.values()):
                event.set()  # the line in progress counts as finished

    async def say(self, text: str, emotion: str, audio: bytes | None, force: bool = False,
                  look: str | None = None, silent: bool = False) -> None:
        """Perform one line and return once the overlay has finished it. look="chat" turns her eyes to chat.
        silent=True shows the line as a subtitle only, with no voice and a closed mouth (used while muted)."""
        if self.muted and not (force or silent):
            return
        if silent:
            audio = None
        async with self._speaking:
            await self._perform(text, emotion, audio, look, silent)

    async def _perform(self, text: str, emotion: str, audio: bytes | None, look: str | None = None,
                       silent: bool = False) -> None:
        # Silent subtitles stay up a little longer: viewers read them instead of hearing them.
        estimate = max(2.0, len(text) / 14) * (1.5 if silent else 1.0)
        if not self.clients:
            if not self._warned:
                log.warning("no overlay connected, nothing is audible. Open %s", self.url)
                self._warned = True
            await asyncio.sleep(estimate)
            return
        line_id = uuid.uuid4().hex
        finished = asyncio.Event()
        self.pending[line_id] = finished
        if audio:
            self.audio[line_id] = audio
        message = {"type": "say", "id": line_id, "text": text, "emotion": emotion,
                   "audio": f"/audio/{line_id}" if audio else None, "estimate": estimate, "look": look,
                   "silent": silent}
        try:
            for ws in list(self.clients):
                await ws.send_json(message)
            await asyncio.wait_for(finished.wait(), estimate * 2 + 10)
        except TimeoutError:
            log.warning("overlay never reported the end of a line")
        finally:
            self.pending.pop(line_id, None)
            self.audio.pop(line_id, None)
