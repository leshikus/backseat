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
        self.previous_level = self.level if self.level != "off" else "chat"

    # talk level -> (screen change that counts, seconds of quiet before a check-in); None = never
    LEVELS = {"off": (None, None), "subtitles": (None, None), "chat": (None, None),
              "active": (0.2, 180.0), "lots": ("config", "config")}
    ALIASES = {"some": "active", "muted": "off"}

    @property
    def level(self) -> str:
        level = self.ALIASES.get(self.cfg.talk, self.cfg.talk)
        return level if level in self.LEVELS else "chat"

    async def set_level(self, level: str) -> None:
        """Change how much she talks. Off and Subtitles silence her voice at once, mid-line too."""
        level = self.ALIASES.get(level, level)
        if level not in self.LEVELS:
            raise ValueError(f"unknown level {level!r}")
        if level != "off":
            self.previous_level = level
        self.cfg.talk = level
        log.info("she talks: %s", level)
        set_muted = getattr(self.stage, "set_muted", None)
        if set_muted is not None:
            await set_muted(level in ("off", "subtitles"))

    async def toggle_off(self) -> None:
        """The mute dock's big button: Off, or back to the level she had before."""
        await self.set_level(self.previous_level if self.level == "off" else "off")

    CYCLE = ("off", "subtitles", "chat", "active")

    async def cycle_level(self) -> None:
        """Ctrl+Alt+M: Off -> Subtitles -> Chat -> Active -> Off."""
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
        if self.reader is not None and getattr(self.reader, "events", None):
            return "event"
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
        if level == "off":
            return False  # no model calls, no voice, no subtitles
        trigger = self.trigger()
        if trigger is None:
            return False
        muted = level == "subtitles" or getattr(self.stage, "muted", False)
        if muted and trigger not in ("chat", "hint"):
            return False  # silent levels answer viewers and hint requests only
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
        # The OCR watcher reads the screen on its own whenever the text area changes; use its latest result.
        screen_text: list[str] = list(self.reader.latest) if self.reader is not None else []
        self.last_screen_text = screen_text
        event = ""
        if trigger == "event":
            event = " | ".join(self.reader.events)
            self.reader.events.clear()
            log.info("[event] new on screen: %s", event)
        decision = await self.brain.decide(Moment(frames, chat, list(self.recent), trigger, screen_text, event))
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
