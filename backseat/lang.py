"""Find the German phrases in a line so they can be spoken by a German voice.

The model is asked to wrap German in <de>...</de>. Small models forget, so common
phrases are also recognised from a list. Subtitles get the plain text without tags.
"""
from __future__ import annotations

import re

DE_TAG = re.compile(r"<de>(.*?)</de>", re.I | re.S)

# Phrases that are unambiguously German. English look-alikes (super, mist, so, toll, prima) are left out.
GERMAN_PHRASES = [
    "na ja", "wunderbar", "genau", "ach so", "alles klar", "ach du meine güte", "oh mein gott",
    "mensch", "jawohl", "doch", "schade", "los geht's", "los geht’s", "na und",
    "krass", "echt jetzt", "na klar", "ja klar", "tschüss", "danke schön", "danke", "bitte",
    "sehr gut", "gut gemacht", "nicht schlecht", "ach nee", "oh nein", "um gottes willen",
    "ausgezeichnet", "hervorragend", "gemütlich", "zack", "auf geht's", "auf geht’s",
]
_PHRASE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(p) for p in sorted(GERMAN_PHRASES, key=len, reverse=True)) + r")(?!\w)[!?.,…]*",
    re.I,
)


def plain(text: str) -> str:
    """The line as subtitles and logs should show it."""
    return " ".join(DE_TAG.sub(r"\1", text).split())


def segments(text: str) -> list[tuple[str, str]]:
    """Split a line into ("en" | "de", text) parts in speaking order."""
    parts: list[tuple[str, str]] = []

    def add(lang: str, chunk: str) -> None:
        chunk = chunk.strip()
        if not chunk:
            return
        if parts and parts[-1][0] == lang:
            parts[-1] = (lang, f"{parts[-1][1]} {chunk}")
        else:
            parts.append((lang, chunk))

    def add_untagged(chunk: str) -> None:
        pos = 0
        for m in _PHRASE.finditer(chunk):
            add("en", chunk[pos:m.start()])
            add("de", m.group(0))
            pos = m.end()
        add("en", chunk[pos:])

    pos = 0
    for m in DE_TAG.finditer(text):
        add_untagged(text[pos:m.start()])
        add("de", m.group(1))
        pos = m.end()
    add_untagged(text[pos:])
    # Punctuation the model put right after a closing tag belongs to the German part.
    fixed: list[tuple[str, str]] = []
    for lang, chunk in parts:
        if fixed and fixed[-1][0] == "de" and lang == "en" and chunk[:1] in ",.!?…":
            lead = re.match(r"[,.!?…]+", chunk).group(0)
            fixed[-1] = ("de", fixed[-1][1] + lead)
            chunk = chunk[len(lead):].strip()
            if not chunk:
                continue
        fixed.append((lang, chunk))
    return fixed
