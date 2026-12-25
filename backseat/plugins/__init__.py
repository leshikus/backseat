"""Plugins: optional features that hook into the director without it knowing what they do.

A plugin can own triggers of its own (a reason to call the model, like "lesson"), add rules to the
system prompt, add context to any call, watch chat, shape or veto a line before it is spoken, and
hear what she said. Enable them in config.toml:

    [plugins]
    enabled = ["chatgpt", "german", "followup", "regulars", "live_reminder"]

    [plugins.german]
    every = 240.0

Each hook is optional; the base class does nothing.
"""
from __future__ import annotations

import importlib
import logging

log = logging.getLogger(__name__)

# plugin name -> "module:Class", imported only when enabled
REGISTRY = {
    "chatgpt": "backseat.plugins.chatgpt:ChatGPT",
    "german": "backseat.plugins.german:German",
    "followup": "backseat.plugins.followup:Followup",
    "regulars": "backseat.plugins.regulars:Regulars",
    "live_reminder": "backseat.plugins.live_reminder:LiveReminder",
}


class Plugin:
    name = ""
    triggers: tuple[str, ...] = ()  # triggers this plugin owns; it is asked for their "ask"
    prompt = ""  # rule lines added to the system prompt, after the core "woken_by" list
    needs_frame = True  # its triggers get screenshots and screen text; False sends neither
    early = False  # True: checked right after chat, before viewer questions; else after them

    def __init__(self, settings: dict | None = None, cfg=None):
        self.settings = dict(settings or {})
        self.cfg = cfg  # the whole Config, for plugins that need e.g. the OBS address
        self.director = None

    def setting(self, key: str, default):
        value = self.settings.get(key, default)
        return type(default)(value) if isinstance(default, (int, float)) and not isinstance(default, bool) else value

    def attach(self, director) -> None:
        self.director = director

    def wants(self, now: float) -> str | None:
        """One of self.triggers if the model should be called for it now, else None."""
        return None

    def on_chat(self, messages: list, now: float) -> None:
        """Every batch of chat, as the director drains it."""

    def prepare(self, trigger: str, now: float) -> str:
        """For an owned trigger that is about to fire: the "ask" for the model."""
        return ""

    def context(self, trigger: str, chat: list, now: float) -> dict:
        """Extra JSON keys for the model on any call."""
        return {}

    def accept(self, trigger: str, tagged: str) -> str | None:
        """Shape a line before it is spoken; None drops it."""
        return tagged

    def spoke(self, trigger: str, text: str, tagged: str, now: float) -> None:
        """A line was said."""

    def routes(self, base_url: str) -> list:
        """aiohttp routes to add to the local web server."""
        return []

    async def run(self) -> None:
        """Background work for as long as Backseat runs (default: none)."""

    async def close(self) -> None:
        pass


def load(names: list[str], settings: dict, cfg=None) -> list[Plugin]:
    plugins = []
    for name in names:
        if name not in REGISTRY:
            raise ValueError(f"unknown plugin {name!r} (known: {', '.join(REGISTRY)})")
        module, cls = REGISTRY[name].split(":")
        plugin = getattr(importlib.import_module(module), cls)(settings.get(name, {}), cfg)
        plugins.append(plugin)
        log.info("plugin on: %s", name)
    return plugins


def prompt_rules(plugins: list[Plugin]) -> list[str]:
    return [p.prompt for p in plugins if p.prompt]
