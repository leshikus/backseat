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
        self.hint_requested = False
        self.previous_level = self.level if self.level != "off" else "comments"

    # mode -> (screen change that counts, seconds of quiet before a check-in); None = never.
    # Only the two active modes look at the screen text (OCR), and only right before deciding.
    LEVELS = {"off": (None, None), "comments": (None, None),
              "active": (0.2, 180.0), "lots": ("config", "config")}
    ALIASES = {"some": "active", "muted": "off", "chat": "comments", "subtitles": "comments", "very-active": "lots"}
    READS_SCREEN = ("active", "lots")

    @property
    def level(self) -> str:
        level = self.ALIASES.get(self.cfg.talk, self.cfg.talk)
        return level if level in self.LEVELS else "comments"

    async def set_level(self, level: str) -> None:
        """Change the mode. Off silences her at once, mid-line too."""
        level = self.ALIASES.get(level, level)
        if level not in self.LEVELS:
            raise ValueError(f"unknown mode {level!r}")
        if level != "off":
            self.previous_level = level
        self.cfg.talk = level
        log.info("mode: %s", level)
        set_muted = getattr(self.stage, "set_muted", None)
        if set_muted is not None:
            await set_muted(level == "off")

    async def toggle_off(self) -> None:
        """A mute button: Off, or back to the mode she had before."""
        await self.set_level(self.previous_level if self.level == "off" else "off")

    CYCLE = ("off", "comments", "active", "lots")

    async def cycle_level(self) -> None:
        """Ctrl+Alt+M: Off -> Comments -> Active -> Very active -> Off."""
        current = self.level if self.level in self.CYCLE else "active"
        await self.set_level(self.CYCLE[(self.CYCLE.index(current) + 1) % len(self.CYCLE)])

    def request_hint(self) -> None:
        """The streamer asked for a hint (Ctrl+Alt+H or the control page)."""
        self.hint_requested = True

    def trigger(self) -> str | None:
        """Why the model should be consulted right now, or None."""
        now = self.clock()
        while self.calls and now - self.calls[0] >= 3600:
            self.calls.popleft()
        if len(self.calls) >= self.cfg.max_calls_per_hour:
            return None
        if self.hint_requested:  # asked for: no waiting for the usual pauses
            return "hint"
        if now - self.last_spoke < self.cfg.min_gap:
            return None
        if now - self.last_decision < self.cfg.min_decision_interval:
            return None
        if len(self.inbox):
            return "chat"
        change, quiet = self.LEVELS[self.level]
        change = self.cfg.change_threshold if change == "config" else change
        quiet = self.cfg.max_silence if quiet == "config" else quiet
        latest = self.sampler.latest()
        if change is not None and latest is not None and (
            self.seen is None or difference(latest.thumb, self.seen) >= change
        ):
            return "scene"
        if quiet is not None and now - max(self.last_spoke, self.last_quiet_check) >= quiet:
            return "silence"
        return None

    async def step(self) -> bool:
        """One pass of the loop. Returns True if a line was spoken."""
        level = self.level
        if level == "off" or getattr(self.stage, "muted", False):
            return False  # completely muted: no model calls, no voice, no OCR
        trigger = self.trigger()
        if trigger is None:
            return False
        muted = False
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
        self.hint_requested = False
        # Read the screen text only now, right before deciding, and only in the active modes.
        screen_text: list[str] = []
        if level in self.READS_SCREEN and self.reader is not None:
            screen_text = await self.reader.read(getattr(self.sampler, "latest_full", None))
            report = getattr(self.reader, "report", None)
            if report is not None:
                await report(getattr(self.sampler, "latest_full", None), screen_text)
        self.last_screen_text = screen_text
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
        look = "chat" if trigger == "chat" else None
        self.recent.append(text)
        if muted:  # still answer viewers, as silent subtitles; no voice is made or played
            log.info("[%s] (%s, muted: subtitles only) %s", trigger, decision.emotion, text)
            await self.stage.say(text, decision.emotion, None, look=look, silent=True)
        else:
            log.info("[%s] (%s) %s", trigger, decision.emotion, text)
            audio = await self.voice.synthesize(tagged)
            await self.stage.say(text, decision.emotion, audio, look=look)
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
