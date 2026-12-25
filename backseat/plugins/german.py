"""German teacher: in "active" mode, between viewer questions, one German phrase about the screen."""
from __future__ import annotations

import logging
import random
import re
from collections import deque

from ..lang import DE_TAG
from ..safety import first_phrase
from ..vision import difference
from . import Plugin

log = logging.getLogger(__name__)

# Kinds of lesson, in a shuffled rotation.
LESSONS = {
    "noun": "name one object, character or place on screen in German with its article (der, die, das), then in English",
    "verb": "say in German what is happening or what the player is doing right now, as a short verb phrase, then in English",
    "adjective": "describe one thing on screen with a German adjective (a colour, size or mood), then in English",
    "plural": "name something on screen that appears more than once, giving the German singular and plural, then in English",
    "number": "read one number on screen aloud in German, saying what it counts, then in English",
    "sentence": "make one short German sentence about the scene, then in English",
    "ui": "translate one menu word, button or label you can read on screen into German, then in English",
}

# How hard the lesson German is (plugins.german.level), by CEFR level.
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

NEW_SCREEN = 0.2  # a cut to a new screen (menu, loading, battle)


def german_words(tagged: str) -> set[str]:
    """The content words a lesson teaches: everything inside <de></de> except the common little words."""
    words = re.findall(r"[^\W\d_]+", " ".join(DE_TAG.findall(tagged)).casefold())
    return {w for w in words if len(w) >= 3 and w not in _COMMON}


class German(Plugin):
    name = "german"
    triggers = ("lesson",)
    prompt = ('- "lesson": you are the streamer\'s German teacher for a moment; give no game advice. Always speak, '
              'and do what "ask" says: pick something actually visible on screen right now, make exactly one short, '
              'correct German phrase about it (at most 8 words), at the level "ask" gives, wrapped in <de></de>, '
              'then its English translation, and nothing more: <de>German phrase.</de> English translation. Pick '
              'something in the game world (a character, creature, object, place or action) that you can see in the '
              'newest screenshot, never a key hint or control prompt such as "L Camera" or "Tab Shortcut Wheel". Any '
              'German words are allowed here, not only the list below, but never a word that "ask" says to avoid.')

    def __init__(self, settings=None, cfg=None):
        super().__init__(settings, cfg)
        self.every = self.setting("every", 240.0)  # seconds between lessons; 0 = never
        self.level = str(self.setting("level", "A2"))
        self.last_lesson: float | None = None
        self.order: list[str] = []
        self.taught: deque[set[str]] = deque(maxlen=6)  # German words of the last few lessons

    def attach(self, director) -> None:
        super().attach(director)
        self.last_lesson = director.clock()

    def wants(self, now: float) -> str | None:
        """Active mode only. Checked after viewer questions, so a due question always comes first.
        A new screen brings the lesson forward, since it has new things to name."""
        d = self.director
        if not self.every or d.level != "active":
            return None
        waited = now - self.last_lesson
        if waited >= self.every:
            return "lesson"
        latest = d.sampler.latest()
        new_screen = latest is not None and d.seen is not None and difference(latest.thumb, d.seen) >= NEW_SCREEN
        return "lesson" if new_screen and waited >= self.every / 3 else None

    def prepare(self, trigger: str, now: float) -> str:
        self.last_lesson = now
        if not self.order:
            self.order = random.sample(list(LESSONS), len(LESSONS))
        kind = self.order.pop()
        style = LESSON_LEVELS.get(self.level.upper(), LESSON_LEVELS["A2"])
        ask = f"{LESSONS[kind]}. Pitch it at {style}"
        used = sorted(set().union(*self.taught))
        if used:  # small models ignore "don't repeat" but follow an explicit list
            ask += ". Already taught, so avoid these words: " + ", ".join(used)
        log.info("[lesson] %d watching, German: %s", self.director.inbox.audience(), kind)
        return ask

    def accept(self, trigger: str, tagged: str) -> str | None:
        if trigger != "lesson":
            return tagged
        tagged = first_phrase(tagged)  # one statement, not three in a row
        again = german_words(tagged) & set().union(*self.taught)
        if again:
            log.info("[lesson] dropped: teaches %s again: %s", ", ".join(sorted(again)), tagged)
            return None
        return tagged

    def spoke(self, trigger: str, text: str, tagged: str, now: float) -> None:
        if trigger == "lesson":
            self.taught.append(german_words(tagged))
