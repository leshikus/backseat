"""Text on screen, read with the OCR engine built into Windows.

The engine is reached through Windows PowerShell (ocr.ps1), because App Control policies
such as Smart App Control can block the Python bindings for it. One PowerShell process stays
running; each request costs a fraction of a second.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import tempfile
import unicodedata
from pathlib import Path

from PIL import Image, ImageChops

log = logging.getLogger(__name__)
_SCRIPT = Path(__file__).with_name("ocr.ps1")


def _gray(image: Image.Image) -> Image.Image:
    return image.convert("L").resize((320, 180))


def changed_share(a: Image.Image, b: Image.Image, level: int = 24) -> float:
    """Share of pixels (0..1) whose brightness differs by more than `level` out of 255."""
    diff = ImageChops.difference(a, b).point(lambda v: 255 if v > level else 0)
    return diff.histogram()[255] / (a.width * a.height)


class ScreenReader:
    def __init__(self, timeout: float = 3.0):
        self.timeout = timeout
        self.proc: asyncio.subprocess.Process | None = None
        # Per process, so two Backseats (or a test run beside a live one) never read each other's frames.
        self.folder = Path(tempfile.gettempdir()) / f"backseat-ocr-{os.getpid()}"
        self.count = 0
        self.failures = 0
        self.broken = sys.platform != "win32"
        self._lock = asyncio.Lock()
        self.latest: list[str] = []  # text from the most recent read, used by the Director

    async def start(self) -> bool:
        if self.broken:
            return False
        try:
            self.proc = await asyncio.create_subprocess_exec(
                "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(_SCRIPT),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            hello = json.loads(await asyncio.wait_for(self.proc.stdout.readline(), 15))
            if not hello.get("ready"):
                raise RuntimeError(hello.get("error", "OCR did not start"))
        except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
            log.warning("screen text reading (OCR) is off: %s", exc)
            self.broken = True
            await self.close()
            return False
        log.info("screen text reading (Windows OCR) is on")
        return True

    async def read(self, image: Image.Image | None) -> list[str]:
        if self.broken or self.proc is None or image is None:
            return []
        async with self._lock:
            # A fresh file per read: Windows can keep the previous one open for a moment.
            self.count += 1
            path = self.folder / f"frame-{self.count % 4}.jpg"
            try:
                self.folder.mkdir(exist_ok=True)
                await asyncio.to_thread(image.convert("RGB").save, path, "JPEG", quality=90)
                self.proc.stdin.write((str(path) + "\n").encode("utf-8"))
                await self.proc.stdin.drain()
                reply = json.loads(await asyncio.wait_for(self.proc.stdout.readline(), self.timeout))
                self.failures = 0
            except (OSError, ValueError, TimeoutError, ConnectionError) as exc:
                self.failures += 1
                if self.failures >= 3:
                    log.warning("OCR failed 3 times in a row, turning it off: %r", exc)
                    self.broken = True
                    await self.close()
                else:
                    log.warning("OCR failed on this frame: %r", exc)
                return []
        if "error" in reply:
            log.warning("OCR could not read this frame: %s", reply["error"])
            return []
        lines = ("".join(c for c in str(line) if unicodedata.category(c)[0] != "C").strip()
                 for line in reply.get("lines", []))
        return [line for line in lines if line]

    async def watch(self, sampler, change: float = 0.01, interval: float = 1.0) -> None:
        """Read the screen whenever it has changed enough since the last read, and keep the result.

        Text changes are small, so this compares a 320x180 grayscale copy pixel by pixel and counts
        the share of pixels that changed noticeably, instead of the average used for scene changes."""
        last_gray = None
        while not self.broken:
            await asyncio.sleep(interval)
            image = getattr(sampler, "latest_full", None)
            if image is None:
                continue
            gray = await asyncio.to_thread(_gray, image)
            if last_gray is not None and changed_share(gray, last_gray) < change:
                continue
            last_gray = gray
            lines = await self.read(image)
            new = [line for line in lines if line not in set(self.latest)]
            self.latest = lines
            if new:  # log only what appeared since the last read, so scrolling text doesn't flood the log
                log.info("[ocr] new text: %s", " | ".join(new)[:400])

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
            await self.proc.wait()
        self.proc = None
        shutil.rmtree(self.folder, ignore_errors=True)
