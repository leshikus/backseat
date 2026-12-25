"""Reminds the streamer, out loud, when OBS is not streaming: so a session isn't played to nobody by mistake.

Asks OBS over its WebSocket whether the stream output is active. When OBS can't be reached, nothing is
said: the state is unknown, not "off air"."""
from __future__ import annotations

import asyncio
import logging
import os

from . import Plugin

log = logging.getLogger(__name__)


class LiveReminder(Plugin):
    name = "live_reminder"
    triggers = ("reminder",)
    needs_frame = False  # no screenshot: the line is about the stream, not the game
    prompt = ('- "reminder": the stream is NOT live: OBS is not streaming, so no viewers can see or hear this. '
              'Always speak, to the streamer, not to viewers: one short, playful line reminding them that they are '
              'not live yet and should start streaming in OBS if they meant to. Mention nothing on screen.')

    def __init__(self, settings=None, cfg=None):
        super().__init__(settings, cfg)
        self.first_after = self.setting("first_after", 60.0)  # seconds off air before the first reminder
        self.every = self.setting("every", 300.0)  # then this often while still off air; 0 = only once
        self.poll = self.setting("poll", 10.0)
        self.live: bool | None = None  # None: OBS not reachable, so unknown
        self.off_since: float | None = None
        self.last_reminder: float | None = None
        self.client = None

    def _status(self) -> bool:
        if self.client is None:
            import obsws_python as obs
            from ..vision import obs_saved_password

            v = self.cfg.vision
            self.client = obs.ReqClient(host=v.obs_host, port=v.obs_port, timeout=5,
                                        password=os.environ.get("OBS_PASSWORD") or obs_saved_password())
        return bool(self.client.get_stream_status().output_active)

    def update(self, live: bool | None, now: float) -> None:
        if live != self.live:
            log.info("[live] OBS is %s", {True: "streaming", False: "NOT streaming", None: "not reachable"}[live])
        self.live = live
        if live is False:
            if self.off_since is None:
                self.off_since = now
        else:
            self.off_since = None
            self.last_reminder = None

    async def run(self) -> None:
        clock = self.director.clock
        while True:
            try:
                live = await asyncio.to_thread(self._status)
            except Exception as exc:  # OBS closed, WebSocket off, wrong password
                log.debug("stream status unavailable: %r", exc)
                self.client = None
                live = None
            self.update(live, clock())
            await asyncio.sleep(self.poll)

    def wants(self, now: float) -> str | None:
        if self.live is not False or self.off_since is None:
            return None
        if self.last_reminder is None:
            return "reminder" if now - self.off_since >= self.first_after else None
        if self.every and now - self.last_reminder >= self.every:
            return "reminder"
        return None

    def prepare(self, trigger: str, now: float) -> str:
        self.last_reminder = now
        minutes = int((now - self.off_since) / 60) if self.off_since is not None else 0
        log.info("[live] reminding: not streaming for %d min", minutes)
        return (f"remind the streamer that OBS is not streaming (off air for about {minutes} minutes); "
                "say it to them, not to viewers")
