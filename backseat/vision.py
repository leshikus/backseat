"""Continuously samples the game picture and measures how much it changes."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from .config import Vision

log = logging.getLogger(__name__)
_THUMB = (64, 36)


@dataclass
class Frame:
    ts: float
    jpeg: bytes
    thumb: Image.Image  # 64x36 copy used to measure how much the picture changed


class ScreenSource:
    def __init__(self, monitor: int):
        self.monitor = monitor

    def describe(self) -> str:
        return f"the whole of monitor {self.monitor} (her own overlay too, if it's on that monitor)"

    def grab(self) -> Image.Image:
        import mss

        # mss handles are per-thread, and grabs run on a thread pool.
        with mss.mss() as sct:
            shot = sct.grab(sct.monitors[self.monitor])
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


# OBS input kinds that show the game. Browser sources (her overlay), cameras and text are skipped.
CAPTURE_KINDS = ("game_capture", "window_capture", "monitor_capture", "screen_capture", "xcomposite_input")


def obs_saved_password() -> str:
    """OBS keeps its WebSocket password in its own config; read it locally so nobody has to copy it."""
    path = Path(os.environ.get("APPDATA", "")) / "obs-studio" / "plugin_config" / "obs-websocket" / "config.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("server_password", "")
    except (OSError, ValueError):
        return ""


def window_title(setting: str) -> str:
    """OBS stores a window as 'Title:Class:app.exe' with ':' written as '#3A'."""
    title = (setting or "").split(":")[0]
    return title.replace("#3A", ":").replace("#22", '"') or "(no window chosen)"


class ObsSource:
    """Screenshots of one OBS source, by default the capture source in the scene that is live."""

    def __init__(self, cfg: Vision, timeout: int = 5):
        import obsws_python as obs

        self.auto = cfg.obs_source.strip().lower() in ("", "auto")
        self.width = cfg.width
        self.lock = threading.Lock()  # screenshots and the control page share one connection
        self.client = obs.ReqClient(
            host=cfg.obs_host, port=cfg.obs_port,
            password=os.environ.get("OBS_PASSWORD") or obs_saved_password(), timeout=timeout,
        )
        self.name = self.detect() if self.auto else cfg.obs_source

    def detect(self) -> str:
        scene = self.client.get_current_program_scene().current_program_scene_name
        for item in self.client.get_scene_item_list(scene).scene_items:
            if item.get("sceneItemEnabled") and item.get("inputKind") in CAPTURE_KINDS:
                if item["sourceName"] != getattr(self, "name", None):  # re-checked on every failed shot
                    log.info("watching OBS source %r in scene %r", item["sourceName"], scene)
                return item["sourceName"]
        raise LookupError(f"the live OBS scene {scene!r} has no visible game, window or display capture")

    def describe(self) -> str:
        try:
            with self.lock:
                resp = self.client.get_input_settings(self.name)
        except Exception:
            return f"OBS source {self.name!r}"
        settings, kind = resp.input_settings, resp.input_kind
        if kind == "game_capture" and settings.get("capture_mode", "any_fullscreen") == "any_fullscreen":
            what = "any fullscreen game"
        elif kind in ("game_capture", "window_capture"):
            what = f"the window {window_title(settings.get('window', ''))!r}"
        elif kind == "monitor_capture":
            what = "a whole display"
        else:
            what = kind
        return f"OBS source {self.name!r}, showing {what}"

    def _shot(self):
        with self.lock:
            return self.client.get_source_screenshot(self.name, "jpg", self.width, None, 80)

    def grab(self) -> Image.Image:
        try:
            resp = self._shot()
        except Exception:
            if not self.auto:
                raise
            with self.lock:
                self.name = self.detect()  # the scene or source changed: look again
            resp = self._shot()
        data = resp.image_data.split(",", 1)[1]
        return Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")


def encode(image: Image.Image, width: int) -> bytes:
    if image.width > width:
        image = image.resize((width, round(image.height * width / image.width)))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=72)
    return out.getvalue()


def difference(a: Image.Image, b: Image.Image) -> float:
    return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / (3 * 255)


class Sampler:
    def __init__(self, source, width: int, interval: float, keep: int = 60):
        self.source = source
        self.width = width
        self.interval = interval
        self.frames: deque[Frame] = deque(maxlen=keep)
        self.latest_full: Image.Image | None = None  # newest frame at full size, for reading text

    def _sample(self) -> Frame:
        image = self.source.grab()
        self.latest_full = image
        return Frame(time.monotonic(), encode(image, self.width), image.resize(_THUMB))

    def since(self, ts: float) -> list[Frame]:
        return [f for f in self.frames if f.ts > ts]

    def latest(self) -> Frame | None:
        return self.frames[-1] if self.frames else None

    async def run(self) -> None:
        failing = False
        while True:
            try:
                self.frames.append(await asyncio.to_thread(self._sample))
                if failing:
                    log.info("frame capture is back")
                failing = False
            except Exception as exc:  # a capture hiccup must not end the show
                if not failing:
                    hint = (" (Windows blocks capture while a UAC prompt, the lock screen or sleep is showing;"
                            " it resumes by itself)") if "BitBlt" in str(exc) else ""
                    if "code 702" in str(exc):
                        hint = f" (OBS draws nothing for it: is the window it captures open? {self.source.describe()})"
                    log.warning("frame capture failing: %s%s", exc, hint)
                failing = True
            await asyncio.sleep(self.interval)


def make_source(cfg: Vision):
    if cfg.source == "screen":
        return ScreenSource(cfg.monitor)
    if cfg.source == "obs":
        return ObsSource(cfg)
    if cfg.source == "auto":
        from .obs_launch import port_open

        if not port_open(cfg.obs_host, cfg.obs_port):  # nothing listening: skip the 2 s connect timeout
            log.info("OBS not reachable on port %d; watching monitor %d instead", cfg.obs_port, cfg.monitor)
            return ScreenSource(cfg.monitor)
        try:
            return ObsSource(cfg, timeout=2)
        except Exception as exc:
            log.info("OBS not usable (%s); watching monitor %d instead", type(exc).__name__, cfg.monitor)
            return ScreenSource(cfg.monitor)
    raise ValueError(f"unknown vision.source {cfg.source!r}")


def pick(frames: list[Frame], count: int) -> list[Frame]:
    """Evenly spaced frames across the window, always ending on the newest."""
    if len(frames) <= count:
        return frames
    if count == 1:
        return frames[-1:]
    step = (len(frames) - 1) / (count - 1)
    return [frames[round(i * step)] for i in range(count)]
