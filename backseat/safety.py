"""Filters for untrusted chat going in and generated speech going out."""
from __future__ import annotations

import difflib
import re
import unicodedata

_URL = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+\.(?:com|net|org|ru|io|gg|tv|me|xyz)\b\S*", re.I)


def clean_chat(text: str, limit: int = 200) -> str:
    """Strip invisible characters and links from a viewer-supplied string."""
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))
    text = _URL.sub("[link]", text)
    return " ".join(text.split())[:limit]


def clean_reply(text, limit: int) -> str:
    """A ChatGPT reply for the brain: no links or invisible characters, but its lines and lists kept."""
    if not isinstance(text, str):
        return ""
    text = "".join(c for c in text if c == "\n" or unicodedata.category(c) not in ("Cc", "Cf"))
    text = _URL.sub("[link]", text)
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)[:limit]


_STAGE = re.compile(r"\*[^*]{0,40}\*|\[[^\]]{0,40}\]")


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


_JUNK = re.compile(r"<(?!/?de>)[^<>]{0,20}>|[{}]")  # leaked markup: <br>, stray JSON braces; <de> tags stay


def spoken(text: str, max_sentences: int = 2) -> str:
    """Make model text fit for a speech engine: no stage directions like *giggles*, no emoji, short."""
    text = _JUNK.sub(" ", _STAGE.sub(" ", text))
    text = "".join(c for c in text if unicodedata.category(c) not in ("So", "Cs", "Co"))
    text = " ".join(text.split())
    return " ".join(_SENTENCE_END.split(text)[:max_sentences])


def first_phrase(tagged: str) -> str:
    """A lesson is one German phrase and the first sentence of its translation, nothing more:
    no second phrase, and no "Why: ..." explanation a small model tacks on from the strategy style."""
    m = re.search(r"<de>.*?</de>", tagged, re.I | re.S)
    if m is None:
        return tagged
    after = tagged[m.end():].split("<de>")[0]
    end = re.search(r"[.!?…](?=\s|$)", after)
    return (tagged[:m.end()] + (after[:end.end()] if end else after)).strip()


def repeats(text: str, recent: list[str], limit: float = 0.6) -> bool:
    """True when a line is mostly something she said recently. Small models repeat themselves."""
    words = text.casefold().split()
    for old in recent:
        if difflib.SequenceMatcher(None, words, old.casefold().split()).ratio() >= limit:
            return True
        if len(words) >= 5 and old.casefold().split()[:5] == words[:5]:
            return True
    return False


def speech_allowed(text: str, blocked_words: list[str]) -> bool:
    """Final gate before anything is said on a public stream."""
    if not text.strip() or _URL.search(text):
        return False
    lowered = text.casefold()
    return not any(word.casefold() in lowered for word in blocked_words)
