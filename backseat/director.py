"""The autonomy loop: decides when to think and when to talk, with no human input."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque

from .brain import BrainFatal, BrainTransient, Moment
from .chat import Inbox
from .config import Director as DirectorConfig
from .lang import add_translations, plain
from .safety import repeats, speech_allowed, spoken
from .vision import difference, pick

log = logging.getLogger(__name__)


class Director:
    def __init__(self, cfg: DirectorConfig, sampler, inbox: Inbox, brain, voice, stage,
                 frames_per_decision: int = 3, clock=time.monotonic, reader=None):
        self.cfg = cfg
        self.reader = reader  # optional OCR of the newest full-size frame
        self.sampler = sampler
        self.inbox = inbox
        self.brain = brain
        self.voice = voice
        self.stage = stage
        self.frames_per_decision = frames_per_decision
        self.clock = clock
        now = clock()
        self.last_spoke = now
        self.last_decision = now - cfg.min_decision_interval
        self.last_quiet_check = now
        self.calls: deque[float] = deque()
        self.recent: deque[str] = deque(maxlen=8)
        self.seen = None  # thumbnail of the newest frame the model has looked at
        self.last_seen = ""  # the model's latest one-sentence description of the screen
        self.last_screen_text: list[str] = []
        self.last_reads: list[str] = []
        self.last_notices: list[str] = []

    def trigger(self) -> str | None:
        """Why the model should be consulted right now, or None."""
        now = self.clock()
        if now - self.last_spoke < self.cfg.min_gap:
            return None
        if now - self.last_decision < self.cfg.min_decision_interval:
            return None
        while self.calls and now - self.calls[0] >= 3600:
            self.calls.popleft()
        if len(self.calls) >= self.cfg.max_calls_per_hour:
            return None
        if len(self.inbox):
            return "chat"
        latest = self.sampler.latest()
        if latest is not None and (
            self.seen is None or difference(latest.thumb, self.seen) >= self.cfg.change_threshold
        ):
            return "scene"
        if now - max(self.last_spoke, self.last_quiet_check) >= self.cfg.max_silence:
            return "silence"
        return None

    async def step(self) -> bool:
        """One pass of the loop. Returns True if a line was spoken."""
        if getattr(self.stage, "muted", False):
            return False  # muted from the control page: no model calls, no speech
        trigger = self.trigger()
        if trigger is None:
            return False
        latest = self.sampler.latest()
        if latest is None:
            return False
        frames = pick(self.sampler.since(self.last_decision), self.frames_per_decision) or [latest]
        self.seen = latest.thumb
        now = self.clock()
        self.last_decision = now
        self.last_quiet_check = now
        self.calls.append(now)
        chat = self.inbox.drain()
        screen_text: list[str] = []
        if self.reader is not None:
            screen_text = await self.reader.read(getattr(self.sampler, "latest_full", None))
            self.last_screen_text = screen_text
            log.info("[%s] screen text: %s", trigger, " | ".join(screen_text)[:400] if screen_text else "(none found)")
        decision = await self.brain.decide(Moment(frames, chat, list(self.recent), trigger, screen_text))
        if decision.seen:
            self.last_seen = decision.seen
            log.info("[%s] sees: %s", trigger, decision.seen)
        self.last_reads, self.last_notices = decision.reads, decision.notices
        if decision.reads:
            log.info("[%s] model reads: %s", trigger, " | ".join(decision.reads))
        if decision.notices:
            log.info("[%s] model notices: %s", trigger, "; ".join(decision.notices))
        if not decision.speak:
            log.info("[%s] stayed quiet", trigger)
            return False
        tagged = add_translations(spoken(decision.text))  # <de>...</de> marks for the voice
        text = plain(tagged)  # what subtitles, logs and the filters see
        if repeats(text, list(self.recent)):
            log.info("[%s] dropped a repeat: %s", trigger, text)
            return False
        if not speech_allowed(text, self.cfg.blocked_words):
            log.warning("[%s] line blocked by filter: %r", trigger, text)
            return False
        log.info("[%s] (%s) %s", trigger, decision.emotion, text)
        audio = await self.voice.synthesize(tagged)
        self.recent.append(text)
        await self.stage.say(text, decision.emotion, audio, look="chat" if trigger == "chat" else None)
        self.last_spoke = self.clock()
        return True

    async def run(self) -> None:
        while True:
            try:
                await self.step()
            except BrainFatal:
                raise
            except BrainTransient as exc:
                log.warning("model unavailable, pausing: %s", exc)
                await asyncio.sleep(10)
            except Exception:  # e.g. the speech service dropped: skip the line, stay live
                log.exception("skipping this round")
                await asyncio.sleep(2)
            await asyncio.sleep(self.cfg.tick)
