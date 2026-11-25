"""German phrases: find them, add a casual English translation, and route them to a German voice.

The model is asked to wrap German in <de>...</de> and to translate it right away for the
English-speaking viewers ("Genau. Exactly."). Small models forget both, so common phrases
are also recognised from the list below, and a missing translation is added in code.
Subtitles get the plain text without tags.
"""
from __future__ import annotations

import re

# phrase -> casual English translation, or None for pure exclamations that need none.
# English look-alikes (super, mist, so, toll, prima) are deliberately left out.
GERMAN: dict[str, str | None] = {
    "na ja": None,
    "mensch": None,
    "oh mein gott": None,
    "oh nein": None,
    "zack": None,
    "doch": None,
    "wunderbar": "wonderful",
    "genau": "exactly",
    "ach so": "oh, I see",
    "alles klar": "all right",
    "ach du meine güte": "oh my goodness",
    "jawohl": "yes indeed",
    "schade": "too bad",
    "los geht's": "let's go",
    "los geht’s": "let's go",
    "auf geht's": "here we go",
    "auf geht’s": "here we go",
    "na und": "so what",
    "krass": "that's wild",
    "echt jetzt": "seriously",
    "na klar": "of course",
    "ja klar": "sure",
    "tschüss": "bye",
    "danke schön": "thank you so much",
    "danke": "thanks",
    "bitte": "please",
    "sehr gut": "very good",
    "gut gemacht": "well done",
    "nicht schlecht": "not bad",
    "ach nee": "oh no way",
    "um gottes willen": "for heaven's sake",
    "ausgezeichnet": "excellent",
    "hervorragend": "outstanding",
    "gemütlich": "nice and cozy",
}

# How an English voice spells each phrase so it comes out sounding German. Used for the voice only;
# subtitles always show the real German.
RESPELL: dict[str, str] = {
    "na ja": "Nah yah",
    "mensch": "Mensh",
    "oh mein gott": "Oh mine gott",
    "oh nein": "Oh nine",
    "zack": "Tsahk",
    "doch": "Dokh",
    "wunderbar": "Voonderbar",
    "genau": "Geh-now",
    "ach so": "Akh zo",
    "alles klar": "Ah-less klahr",
    "ach du meine güte": "Akh doo mine-eh gew-teh",
    "jawohl": "Yah-vohl",
    "schade": "Shah-deh",
    "los geht's": "Lohs gayts",
    "los geht’s": "Lohs gayts",
    "auf geht's": "Owf gayts",
    "auf geht’s": "Owf gayts",
    "na und": "Nah oont",
    "krass": "Krahss",
    "echt jetzt": "Ekht yetst",
    "na klar": "Nah klahr",
    "ja klar": "Yah klahr",
    "tschüss": "Chewss",
    "danke schön": "Dahn-keh shern",
    "danke": "Dahn-keh",
    "bitte": "Bit-teh",
    "sehr gut": "Zair goot",
    "gut gemacht": "Goot geh-makht",
    "nicht schlecht": "Nisht shlekht",
    "ach nee": "Akh nay",
    "um gottes willen": "Oom gottes villen",
    "ausgezeichnet": "Ows-geh-tsykh-net",
    "hervorragend": "Hair-for-rah-gent",
    "gemütlich": "Geh-mewt-likh",
}

DE_TAG = re.compile(r"<de>(.*?)</de>", re.I | re.S)
_PUNCT = ",.!?…"


def respell(phrase: str) -> str | None:
    """The English-voice spelling of a known German phrase, keeping its punctuation; None if unknown."""
    core = phrase.strip().rstrip(_PUNCT + " ")
    sounds = RESPELL.get(core.casefold())
    if sounds is None:
        return None
    return sounds + phrase.strip()[len(core):]
_PHRASE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(p) for p in sorted(GERMAN, key=len, reverse=True)) + r")(?!\w)[!?.,…]*",
    re.I,
)


def plain(text: str) -> str:
    """The line as subtitles and logs should show it."""
    return " ".join(DE_TAG.sub(r"\1", text).split())


def _tag_known(text: str) -> str:
    """Wrap known phrases the model forgot to tag, and pull trailing punctuation into the tags."""
    out, pos = [], 0
    for m in DE_TAG.finditer(text):
        out.append(_PHRASE.sub(lambda p: f"<de>{p.group(0)}</de>", text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_PHRASE.sub(lambda p: f"<de>{p.group(0)}</de>", text[pos:]))
    return re.sub(r"</de>([,.!?…]+)", r"\1</de>", "".join(out))


def add_translations(text: str) -> str:
    """After each known German phrase, add its English meaning unless the line already has it."""
    text = _tag_known(text)
    out, pos = [], 0
    for m in DE_TAG.finditer(text):
        out.append(text[pos:m.start()])
        pos = m.end()
        inner = m.group(1).strip()
        meaning = GERMAN.get(inner.rstrip(_PUNCT + " ").casefold())
        following = text[pos:].lstrip(" " + _PUNCT).casefold()
        if not meaning or following.startswith(meaning.casefold()):
            out.append(m.group(0))  # an exclamation, or the model already translated it
            continue
        punct = inner[len(inner.rstrip(_PUNCT)):]
        if not punct:  # "Alles klar chat" -> "Alles klar, all right, chat"
            punct, inner = ",", inner + ","
        word = meaning[0].upper() + meaning[1:] if punct[-1] in ".!?…" else meaning
        out.append(f"<de>{inner}</de> {word}{punct}")
    out.append(text[pos:])
    return " ".join("".join(out).split())


def segments(text: str) -> list[tuple[str, str]]:
    """Split a line into ("en" | "de", text) parts in speaking order."""
    text = _tag_known(text)
    parts: list[tuple[str, str]] = []

    def add(lang: str, chunk: str) -> None:
        chunk = chunk.strip()
        if not chunk:
            return
        if parts and parts[-1][0] == lang:
            parts[-1] = (lang, f"{parts[-1][1]} {chunk}")
        else:
            parts.append((lang, chunk))

    pos = 0
    for m in DE_TAG.finditer(text):
        add("en", text[pos:m.start()])
        add("de", m.group(1))
        pos = m.end()
    add("en", text[pos:])
    return parts
