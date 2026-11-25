"""Continuously samples the game picture and measures how much it changes."""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import time
from collections import deque
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageStat

from .config import Vision

log = logging.getLogger(__name__)
_THUMB = (64, 36)


@dataclass
class Frame:
    ts: float
    jpeg: bytes
    change: float  # 0..1 difference from the previous sample


class ScreenSource:
    def __init__(self, monitor: int):
        self.monitor = monitor

    def grab(self) -> Image.Image:
        import mss

        # mss handles are per-thread, and grabs run on a thread pool.
        with mss.mss() as sct:
            shot = sct.grab(sct.monitors[self.monitor])
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


class ObsSource:
    def __init__(self, cfg: Vision):
        import obsws_python as obs

        self.name = cfg.obs_source
        self.width = cfg.width
        self.client = obs.ReqClient(
            host=cfg.obs_host, port=cfg.obs_port,
            password=os.environ.get("OBS_PASSWORD", ""), timeout=5,
        )

    def grab(self) -> Image.Image:
        resp = self.client.get_source_screenshot(self.name, "jpg", self.width, None, 80)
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
        self._thumb: Image.Image | None = None

    def _sample(self) -> Frame:
        image = self.source.grab()
        thumb = image.resize(_THUMB)
        change = difference(thumb, self._thumb) if self._thumb is not None else 0.0
        self._thumb = thumb
        return Frame(time.monotonic(), encode(image, self.width), change)

    def since(self, ts: float) -> list[Frame]:
        return [f for f in self.frames if f.ts > ts]

    def latest(self) -> Frame | None:
        return self.frames[-1] if self.frames else None

    async def run(self) -> None:
        failing = False
        while True:
            try:
                self.frames.append(await asyncio.to_thread(self._sample))
                failing = False
            except Exception as exc:  # a capture hiccup must not end the show
                if not failing:
                    log.warning("frame capture failing: %s", exc)
                failing = True
            await asyncio.sleep(self.interval)


def make_source(cfg: Vision):
    if cfg.source == "screen":
        return ScreenSource(cfg.monitor)
    if cfg.source == "obs":
        return ObsSource(cfg)
    raise ValueError(f"unknown vision.source {cfg.source!r}")


def pick(frames: list[Frame], count: int) -> list[Frame]:
    """Evenly spaced frames across the window, always ending on the newest."""
    if len(frames) <= count:
        return frames
    if count == 1:
        return frames[-1:]
    step = (len(frames) - 1) / (count - 1)
    return [frames[round(i * step)] for i in range(count)]
