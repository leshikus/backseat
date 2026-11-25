"""Entry point: python -m backseat [--config config.toml] [--video URL]"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from . import config as config_module
from . import hotkey
from .brain import BrainFatal, make_brain
from .chat import Inbox, YouTubeChat
from .control import Control
from .director import Director
from .ocr import ScreenReader
from .server import Stage
from .vision import Sampler, make_source
from .voice import make_voice

log = logging.getLogger("backseat")


def load_remembered_keys() -> None:
    """A key saved with "Remember on this PC" lives in the user's Windows environment, which a terminal
    opened earlier doesn't see yet. Read it from there so restarting Backseat keeps working."""
    if sys.platform != "win32" or os.environ.get("OPENAI_API_KEY"):
        return
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
            os.environ["OPENAI_API_KEY"] = winreg.QueryValueEx(env, "OPENAI_API_KEY")[0]
    except OSError:
        pass


async def main_async(cfg, config_path: str) -> None:
    brain = make_brain(cfg.brain, cfg.persona)
    await brain.check()
    voice = make_voice(cfg.voice)
    stage = Stage(cfg.server.host, cfg.server.port)
    source = make_source(cfg.vision)
    log.info("watching %s", await asyncio.to_thread(source.describe))
    sampler = Sampler(source, cfg.vision.width, cfg.vision.interval)
    inbox = Inbox()
    reader = ScreenReader() if cfg.vision.ocr else None
    if reader and not await reader.start():
        reader = None
    director = Director(cfg.director, sampler, inbox, brain, voice, stage,
                        cfg.brain.frames_per_decision, reader=reader)
    stage.extra_routes = Control(stage, voice, config_path, director, cfg).routes()
    await stage.start()
    log.info("overlay for OBS:  %s  (add ?face=0 to hide the face)", stage.url)
    log.info("controls for you: %scontrol   mute button for an OBS dock: %smute", stage.url, stage.url)
    loop = asyncio.get_running_loop()
    hotkey.start(cfg.server.mute_hotkey, lambda: loop.create_task(director.cycle_level()), loop,
                 "cycle how much she talks: off, subtitles, chat, active")
    hotkey.start(cfg.server.hint_hotkey, director.request_hint, loop, "ask her for a strategy hint")
    await director.set_level(director.level)  # Off and Subtitles start with the voice silenced
    tasks = [sampler.run(), director.run()]
    if reader:
        reader.watch_for(cfg.director.event_words)
        tasks.append(reader.watch(sampler, cfg.vision.ocr_change))
    if cfg.chat.source == "youtube":
        tasks.append(YouTubeChat(cfg.chat.video, inbox).run())
    try:
        await asyncio.gather(*tasks)
    finally:
        if reader:
            await reader.close()


def main() -> int:
    parser = argparse.ArgumentParser(prog="backseat")
    parser.add_argument("--config", default="config.toml")
    parser.add_argument("--video", help="YouTube URL, video id or @handle; turns chat on")
    parser.add_argument("--brain", choices=["openai", "claude", "ollama", "fake"],
                        help="override brain.backend, e.g. --brain ollama to run locally without a key")
    args = parser.parse_args()
    # Log to stdout (the console window) and to logs/backseat.log, so it can be watched live and read later.
    Path("logs").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S",
                        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler("logs/backseat.log", encoding="utf-8")])
    load_remembered_keys()
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    # obsws_python logs the OBS password in plain text when it connects: keep it out of every log.
    logging.getLogger("obsws_python").setLevel(logging.CRITICAL)

    cfg = config_module.load(args.config)
    if args.video:
        cfg.chat.source, cfg.chat.video = "youtube", args.video
    if args.brain:
        cfg.brain.backend = args.brain
    try:
        asyncio.run(main_async(cfg, args.config))
    except BrainFatal as exc:
        log.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
