"""Typed configuration loaded from a TOML file."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class Persona:
    name: str = "Kibi"
    language: str = "English"
    description: str = "A quick-witted, warm gamer girl."
    style: str = "strategy"  # "strategy": every line is a hint for the best next move; "banter": reactions and jokes


@dataclass
class Vision:
    source: str = "auto"
    monitor: int = 1
    obs_source: str = "auto"
    obs_host: str = "127.0.0.1"
    obs_port: int = 4455
    width: int = 768
    interval: float = 1.0
    ocr: bool = True  # read text on screen with Windows OCR; logged and passed to the model
    ocr_change: float = 0.01  # re-read when this share of pixels changed since the last read


@dataclass
class Chat:
    source: str = "none"
    video: str = ""


@dataclass
class Brain:
    backend: str = "fake"
    model: str = "claude-opus-5-5"
    openai_model: str = "gpt-5.6-sol"
    openai_image_detail: str = "auto"  # "low" sends each frame as a small fixed-cost image
    effort: str = "low"
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3-vl:8b-instruct"
    frames_per_decision: int = 3


@dataclass
class Voice:
    backend: str = "edge"
    voice: str = "en-US-AvaMultilingualNeural"
    rate: str = "+8%"
    pitch: str = "+0Hz"
    german_voice: str = "de-DE-TanjaNeural"
    german_mode: str = "respell"  # "respell": known phrases stay in the main voice; "voice": all German by german_voice
    sovits_url: str = "http://127.0.0.1:9880"
    sovits_ref_audio: str = ""
    sovits_ref_text: str = ""
    sovits_ref_lang: str = "en"
    sovits_text_lang: str = "en"


DEFAULT_EVENT_WORDS = ["victory", "defeat", "defeated", "game over", "you died", "level up", "achievement",
                       "quest complete", "mission complete", "new record", "turn complete", "you win", "you lose"]


@dataclass
class Director:
    # How much she talks on her own:
    #   "chat": answers chat, reacts to game events in the screen text, gives hints on request
    #   "some": also big screen changes (new menu, loading, battle) and a check-in after 3 quiet minutes
    #   "lots": every visible change, and fills silences after max_silence
    talk: str = "chat"
    tick: float = 0.5
    min_gap: float = 5.0
    max_silence: float = 30.0  # used by "lots"
    min_decision_interval: float = 6.0
    change_threshold: float = 0.08  # used by "lots"; "some" waits for 0.2, a cut to a new screen
    max_calls_per_hour: int = 360
    event_words: list[str] = field(default_factory=lambda: list(DEFAULT_EVENT_WORDS))
    blocked_words: list[str] = field(default_factory=list)


@dataclass
class Server:
    host: str = "127.0.0.1"
    port: int = 8765
    mute_hotkey: str = "ctrl+alt+m"  # system-wide mute toggle; "" turns it off
    hint_hotkey: str = "ctrl+alt+h"  # system-wide "give me a strategy hint now"


@dataclass
class Config:
    persona: Persona = field(default_factory=Persona)
    vision: Vision = field(default_factory=Vision)
    chat: Chat = field(default_factory=Chat)
    brain: Brain = field(default_factory=Brain)
    voice: Voice = field(default_factory=Voice)
    director: Director = field(default_factory=Director)
    server: Server = field(default_factory=Server)


def load(path: str | Path) -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    cfg = Config()
    sections = {f.name for f in fields(Config)}
    for section, values in raw.items():
        if section not in sections:
            raise ValueError(f"unknown config section [{section}]")
        target = getattr(cfg, section)
        known = {f.name for f in fields(target)}
        for key, value in values.items():
            if key not in known:
                raise ValueError(f"unknown config key {section}.{key}")
            setattr(target, key, value)
    return cfg
