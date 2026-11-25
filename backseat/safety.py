"""Filters for untrusted chat going in and generated speech going out."""
from __future__ import annotations

import re
import unicodedata

_URL = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+\.(?:com|net|org|ru|io|gg|tv|me|xyz)\b\S*", re.I)


def clean_chat(text: str, limit: int = 200) -> str:
    """Strip invisible characters and links from a viewer-supplied string."""
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))
    text = _URL.sub("[link]", text)
    return " ".join(text.split())[:limit]


def speech_allowed(text: str, blocked_words: list[str]) -> bool:
    """Final gate before anything is said on a public stream."""
    if not text.strip() or _URL.search(text):
        return False
    lowered = text.casefold()
    return not any(word.casefold() in lowered for word in blocked_words)
