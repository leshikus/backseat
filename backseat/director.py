"""The autonomy loop: decides when to think and when to talk, with no human input."""
from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque

from .brain import BrainFatal, BrainTransient, Moment
from .chat import Inbox
from .config import Director as DirectorConfig
from .lang import add_translations, plain
from .safety import repeats, speech_allowed, spoken
from .vision import difference, pick

log = logging.getLogger(__name__)

# Kinds of question she asks the viewers, taken in a shuffled rotation so two in a row are never alike.
QUESTIONS = {
    "what_next": "ask them what the player should do next, naming two or three concrete options you can see",
    "this_or_that": "put one concrete choice on screen to them as this-or-that (build, unit, path, item, target)",
    "judge_the_move": "ask whether the player's last move or choice was smart, or what they would have done instead",
    "watch_out": "ask what the player should watch out for or prepare for in this situation",
    "best_tip": "ask chat for their best tip for the situation on screen right now",
    "build": "ask how they would set up, build or upgrade what is on screen (army, city, character, loadout)",
    "predict": "ask them to predict what happens next if the player keeps going like this",
    "experience": "ask if they have played this game, and their one piece of advice for a newcomer",
}

class Director:
    def __init__(self, cfg: DirectorConfig, sampler, inbox: Inbox, brain, voice, stage,
                 frames_per_decision: int = 3, clock=time.monotonic, reader=None, plugins=()):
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
        self.last_engage = now
        self.asked_at: float | None = None  # when she last asked viewers a question
        self.questions: list[str] = []
        self.previous_level = self.level if self.level != "off" else "comments"
        self.plugins = list(plugins)
        self.owners = {t: p for p in self.plugins for t in p.triggers}  # trigger -> the plugin that owns it
        for p in self.plugins:
            p.attach(self)

    def plugin(self, name: str):
        """An enabled plugin by name, or None."""
        return next((p for p in self.plugins if p.name == name), None)

    def _plugin_trigger(self, now: float, early: bool) -> str | None:
        for p in self.plugins:
            if p.early == early:
                wanted = p.wants(now)
                if wanted:
                    return wanted
        return None

    # mode -> (screen change that counts, seconds of quiet before a check-in); None = never.
    # Only the two active modes look at the screen text (OCR), and only right before deciding.
    # "active" gives no game advice of its own: it asks viewers for advice (see wants_engagement); plugins
    # such as "german" fill the gaps.
    LEVELS = {"off": (None, None), "comments": (None, None),
              "active": (None, None), "lots": ("config", "config")}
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
        early = self._plugin_trigger(now, early=True)
        if early:
            return early
        if self.wants_engagement(now):
            return "engage"
        late = self._plugin_trigger(now, early=False)
        if late:
            return late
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

    def wants_engagement(self, now: float) -> bool:
        """People are watching and chat has been quiet: time to ask them something.
        A lone viewer may just be the streamer checking the stream: once a question goes
        unanswered, she stops asking until someone chats or more people tune in."""
        every = self.cfg.engage_every
        audience = self.inbox.audience()
        if not every or audience <= 0:
            return False
        last_chat = getattr(self.inbox, "last_message", float("-inf"))
        if audience == 1 and self.asked_at is not None and last_chat < self.asked_at:
            return False
        return now - self.last_engage >= every and now - last_chat >= every / 2

    def next_question(self) -> str:
        if not self.questions:
            self.questions = random.sample(list(QUESTIONS), len(QUESTIONS))
        return self.questions.pop()

    async def step(self) -> bool:
        """One pass of the loop. Returns True if a line was spoken."""
        level = self.level
        if level == "off" or getattr(self.stage, "muted", False):
            return False  # completely muted: no model calls, no voice, no OCR
        trigger = self.trigger()
        if trigger is None:
            return False
        muted = False
        owner = self.owners.get(trigger)
        blind = owner is not None and not owner.needs_frame  # e.g. a ChatGPT reply: no screenshot, no OCR
        latest = self.sampler.latest()
        if latest is None and trigger not in ("chat", "hint") and not blind:
            return False  # no picture yet: commenting on the game must wait, answering viewers need not
        if blind:
            frames = []
        else:
            frames = pick(self.sampler.since(self.last_decision), self.frames_per_decision) or ([latest] if latest else [])
        if latest is not None:
            self.seen = latest.thumb
        now = self.clock()
        self.last_decision = now
        self.last_quiet_check = now
        self.calls.append(now)
        chat = self.inbox.drain()
        for m in chat:
            log.info("[chat] %s: %s", m.author, m.text)
        self.hint_requested = False
        for p in self.plugins:
            p.on_chat(chat, now)
        ask = ""
        if trigger == "chat":  # small models follow "ask" far better than the general rules
            ask = "reply to the newest chat message: say its author's name and answer exactly what they wrote"
        if trigger == "engage":
            self.last_engage = now
            self.asked_at = now
            kind = self.next_question()
            ask = QUESTIONS[kind]
            log.info("[engage] %d watching, asking: %s", self.inbox.audience(), kind)
        elif owner is not None:
            ask = owner.prepare(trigger, now)
        extra: dict = {}
        for p in self.plugins:
            extra.update(p.context(trigger, chat, now))
        # Read the screen text only now, right before deciding, and only in the active modes.
        screen_text: list[str] = []
        if level in self.READS_SCREEN and self.reader is not None and not blind:
            screen_text = await self.reader.read(getattr(self.sampler, "latest_full", None))
            report = getattr(self.reader, "report", None)
            if report is not None:
                try:  # diagnostics only: a full disk must not cost the viewers their answer
                    await report(getattr(self.sampler, "latest_full", None), screen_text)
                except Exception:
                    log.exception("couldn't write the OCR report")
        self.last_screen_text = screen_text
        decision = await self.brain.decide(Moment(frames, chat, list(self.recent), trigger, screen_text,
                                                  viewers=self.inbox.audience(), ask=ask, extra=extra))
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
        for p in self.plugins:
            tagged = p.accept(trigger, tagged)
            if tagged is None:
                return False  # the plugin logged why
        text = plain(tagged)  # what subtitles, logs and the filters see
        if repeats(text, list(self.recent)):
            log.info("[%s] dropped a repeat: %s", trigger, text)
            return False
        if not speech_allowed(text, self.cfg.blocked_words):
            log.warning("[%s] line blocked by filter: %r", trigger, text)
            return False
        look = "chat" if trigger in ("chat", "engage") else None
        self.recent.append(text)
        if muted:  # still answer viewers, as silent subtitles; no voice is made or played
            log.info("[%s] (%s, muted: subtitles only) %s", trigger, decision.emotion, text)
            await self.stage.say(text, decision.emotion, None, look=look, silent=True)
        else:
            log.info("[%s] (%s) %s", trigger, decision.emotion, text)
            try:
                audio = await self.voice.synthesize(tagged)
            except Exception:  # a voice outage should not cost the line: show it as subtitles
                log.exception("[%s] voice failed, showing subtitles only", trigger)
                audio = None
            await self.stage.say(text, decision.emotion, audio, look=look)
        self.last_spoke = self.clock()
        for p in self.plugins:
            p.spoke(trigger, text, tagged, self.last_spoke)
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
