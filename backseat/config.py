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
    obs_autostart: bool = True  # source "obs"/"auto": open OBS at launch if it isn't running (never closed by us)
    width: int = 768
    interval: float = 1.0
    ocr: bool = True  # read text on screen with Windows OCR; logged and passed to the model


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
    ollama_autostart: bool = True  # start `ollama serve` at launch if it isn't running; stopped again on exit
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


@dataclass
class Director:
    # Mode: "off", "comments" (default), "active", "lots" (very active). See config.toml.
    talk: str = "comments"
    tick: float = 0.5
    min_gap: float = 5.0
    max_silence: float = 30.0  # used by "lots"
    min_decision_interval: float = 6.0
    change_threshold: float = 0.08  # used by "lots"; "some" waits for 0.2, a cut to a new screen
    max_calls_per_hour: int = 360
    engage_every: float = 90.0  # with viewers watching and chat quiet, ask them a question this often; 0 = never
    blocked_words: list[str] = field(default_factory=list)


@dataclass
class Server:
    host: str = "127.0.0.1"
    port: int = 8765
    mute_hotkey: str = "ctrl+alt+m"  # system-wide: cycle off/comments/active/very active; "" turns it off
    hint_hotkey: str = "ctrl+alt+h"  # system-wide "give me a strategy hint now"


@dataclass
class Plugins:
    enabled: list[str] = field(default_factory=lambda: ["chatgpt", "german"])
    settings: dict = field(default_factory=dict)  # plugin name -> its [plugins.<name>] table


# Old [director] keys that now belong to a plugin: (plugin, its key)
MOVED = {"lesson_every": ("german", "every"), "lesson_level": ("german", "level")}


@dataclass
class Config:
    persona: Persona = field(default_factory=Persona)
    vision: Vision = field(default_factory=Vision)
    chat: Chat = field(default_factory=Chat)
    brain: Brain = field(default_factory=Brain)
    voice: Voice = field(default_factory=Voice)
    director: Director = field(default_factory=Director)
    server: Server = field(default_factory=Server)
    plugins: Plugins = field(default_factory=Plugins)


def load(path: str | Path) -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    cfg = Config()
    sections = {f.name for f in fields(Config)}
    for section, values in raw.items():
        if section == "plugins":
            values = dict(values)
            if "enabled" in values:
                cfg.plugins.enabled = list(values.pop("enabled"))
            for name, table in values.items():
                if not isinstance(table, dict):
                    raise ValueError(f"unknown config key plugins.{name}")
                cfg.plugins.settings.setdefault(name, {}).update(table)
            continue
        if section not in sections:
            raise ValueError(f"unknown config section [{section}]")
        target = getattr(cfg, section)
        known = {f.name for f in fields(target)}
        for key, value in values.items():
            if section == "director" and key in MOVED:  # still read from configs written before plugins
                plugin, new_key = MOVED[key]
                cfg.plugins.settings.setdefault(plugin, {}).setdefault(new_key, value)
                continue
            if key not in known:
                raise ValueError(f"unknown config key {section}.{key}")
            setattr(target, key, value)
    return cfg
