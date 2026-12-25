"""The autonomy loop: decides when to think and when to talk, with no human input."""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from collections import deque

from .brain import BrainFatal, BrainTransient, Moment
from .chat import Inbox
from .config import Director as DirectorConfig
from .lang import DE_TAG, add_translations, plain
from .safety import first_phrase, repeats, speech_allowed, spoken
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

# German lessons about the screen ("active" mode, between viewer questions), in a shuffled rotation.
LESSONS = {
    "noun": "name one object, character or place on screen in German with its article (der, die, das), then in English",
    "verb": "say in German what is happening or what the player is doing right now, as a short verb phrase, then in English",
    "adjective": "describe one thing on screen with a German adjective (a colour, size or mood), then in English",
    "plural": "name something on screen that appears more than once, giving the German singular and plural, then in English",
    "number": "read one number on screen aloud in German, saying what it counts, then in English",
    "sentence": "make one short German sentence about the scene, then in English",
    "ui": "translate one menu word, button or label you can read on screen into German, then in English",
}

# How hard the lesson German is (director.lesson_level), by CEFR level.
LESSON_LEVELS = {
    "A1": "beginner German (A1): single words and very simple phrases in the present tense",
    "A2": "elementary German (A2): short everyday sentences, the perfect tense, "
          "separable verbs, modal verbs and accusative or dative articles",
    "B1": "intermediate German (B1): sentences with weil, dass or wenn and the verb at the end, "
          "the simple past, reflexive verbs and common idioms",
    "B2": "upper-intermediate German (B2): the passive, Konjunktiv II (hätte, würde), relative clauses "
          "and less common words",
    "C1": "advanced German (C1): idiomatic, natural phrasing with nuanced vocabulary, as a native speaker would say it",
}


# Short words that every German sentence needs; they don't make one lesson a repeat of another.
_COMMON = {"der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einem", "einer", "ich", "du",
           "er", "sie", "es", "wir", "ihr", "hat", "habe", "haben", "ist", "sind", "kann", "muss", "will",
           "nicht", "auch", "und", "oder", "auf", "mit", "zum", "zur", "noch", "sehr", "hier", "viele", "eine"}


def german_words(tagged: str) -> set[str]:
    """The content words a lesson teaches: everything inside <de></de> except the common little words."""
    words = re.findall(r"[^\W\d_]+", " ".join(DE_TAG.findall(tagged)).casefold())
    return {w for w in words if len(w) >= 3 and w not in _COMMON}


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
        self.last_engage = now
        self.asked_at: float | None = None  # when she last asked viewers a question
        self.questions: list[str] = []
        self.last_lesson = now
        self.lessons: list[str] = []
        self.taught: deque[set[str]] = deque(maxlen=6)  # German words of the last few lessons
        self.advice: deque[tuple[float, str, str]] = deque(maxlen=3)  # (when, question, ChatGPT's reply)
        self.previous_level = self.level if self.level != "off" else "comments"

    ADVICE_FRESH = 600.0  # a ChatGPT reply not retold within 10 minutes is about a moment long gone

    def add_advice(self, question: str, answer: str) -> bool:
        """A finished ChatGPT reply from the streamer's browser. False when she is off and won't say it."""
        if self.level == "off":
            log.info("[advice] ChatGPT reply ignored: she is off")
            return False
        self.advice.append((self.clock(), question, answer))
        log.info("[advice] ChatGPT reply, %d characters, to: %s", len(answer), question[:120] or "(no question)")
        log.info("[advice] it starts: %s", " ".join(answer.split())[:160])
        return True

    # mode -> (screen change that counts, seconds of quiet before a check-in); None = never.
    # Only the two active modes look at the screen text (OCR), and only right before deciding.
    # "active" gives no game advice of its own: it asks viewers for advice, and otherwise teaches German
    # (see wants_engagement and wants_lesson); a big screen change only brings the next lesson forward.
    LEVELS = {"off": (None, None), "comments": (None, None),
              "active": (None, None), "lots": ("config", "config")}
    NEW_SCREEN = 0.2  # a cut to a new screen (menu, loading, battle)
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
        while self.advice and now - self.advice[0][0] > self.ADVICE_FRESH:
            log.info("[advice] dropped a ChatGPT reply that waited too long")
            self.advice.popleft()
        if self.advice:
            return "advice"
        if self.wants_engagement(now):
            return "engage"
        change, quiet = self.LEVELS[self.level]
        change = self.cfg.change_threshold if change == "config" else change
        quiet = self.cfg.max_silence if quiet == "config" else quiet
        latest = self.sampler.latest()
        if change is not None and latest is not None and (
            self.seen is None or difference(latest.thumb, self.seen) >= change
        ):
            return "scene"
        if self.wants_lesson(now):
            return "lesson"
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

    def wants_lesson(self, now: float) -> bool:
        """Active mode, when there's no one to ask or they were just asked: German about the screen.
        Checked after wants_engagement, so a due viewer question always comes first. A new screen
        brings the lesson forward, since it has new things to name."""
        every = self.cfg.lesson_every
        if not every or self.level != "active":
            return False
        waited = now - self.last_lesson
        if waited >= every:
            return True
        latest = self.sampler.latest()
        new_screen = latest is not None and self.seen is not None and             difference(latest.thumb, self.seen) >= self.NEW_SCREEN
        return new_screen and waited >= every / 3

    def next_lesson(self) -> str:
        if not self.lessons:
            self.lessons = random.sample(list(LESSONS), len(LESSONS))
        return self.lessons.pop()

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
        if latest is None and trigger not in ("chat", "hint", "advice"):
            return False  # no picture yet: commenting on the game must wait, answering viewers need not
        if trigger == "advice":  # no screenshot: a small model shown one talks about the screen, not the reply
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
        ask = ""
        advice: dict = {}
        if trigger == "chat":  # small models follow "ask" far better than the general rules
            ask = "reply to the newest chat message: say its author's name and answer exactly what they wrote"
        elif trigger == "advice":
            _, question, answer = self.advice.popleft()
            advice = {"question": question, "answer": answer}
            # Small models follow "ask" best, so the reply itself goes in it too, not only in "advice".
            gist = " ".join(answer.split())[:700]
            ask = ("tell the viewers the main point of this answer you looked up, in your own words, "
                   "and talk about nothing else (not the screen): \"" + gist + "\". "
                   "If it judges the streamer's plan, say the plan and the verdict. Describe any build, skill "
                   "or gear setup itself; never point to a link, guide or site")
        if trigger == "engage":
            self.last_engage = now
            self.asked_at = now
            kind = self.next_question()
            ask = QUESTIONS[kind]
            log.info("[engage] %d watching, asking: %s", self.inbox.audience(), kind)
        elif trigger == "lesson":
            self.last_lesson = now
            kind = self.next_lesson()
            level_style = LESSON_LEVELS.get(self.cfg.lesson_level.upper(), LESSON_LEVELS["A2"])
            ask = f"{LESSONS[kind]}. Pitch it at {level_style}"
            used = sorted(set().union(*self.taught))
            if used:  # small models ignore "don't repeat" but follow an explicit list
                ask += ". Already taught, so avoid these words: " + ", ".join(used)
            log.info("[lesson] %d watching, German: %s", self.inbox.audience(), kind)
        # Read the screen text only now, right before deciding, and only in the active modes.
        screen_text: list[str] = []
        if level in self.READS_SCREEN and self.reader is not None and trigger != "advice":
            screen_text = await self.reader.read(getattr(self.sampler, "latest_full", None))
            report = getattr(self.reader, "report", None)
            if report is not None:
                try:  # diagnostics only: a full disk must not cost the viewers their answer
                    await report(getattr(self.sampler, "latest_full", None), screen_text)
                except Exception:
                    log.exception("couldn't write the OCR report")
        self.last_screen_text = screen_text
        decision = await self.brain.decide(Moment(frames, chat, list(self.recent), trigger, screen_text,
                                                  viewers=self.inbox.audience(), ask=ask, advice=advice))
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
        if trigger == "lesson":
            tagged = first_phrase(tagged)  # one statement, not three in a row
        text = plain(tagged)  # what subtitles, logs and the filters see
        if repeats(text, list(self.recent)):
            log.info("[%s] dropped a repeat: %s", trigger, text)
            return False
        if trigger == "lesson":
            words = german_words(tagged)
            again = words & set().union(*self.taught)
            if again:
                log.info("[lesson] dropped: teaches %s again: %s", ", ".join(sorted(again)), text)
                return False
            self.taught.append(words)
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
