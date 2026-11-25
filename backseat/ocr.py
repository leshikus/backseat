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
import re
import shutil
import sys
import tempfile
import unicodedata
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

log = logging.getLogger(__name__)
_SCRIPT = Path(__file__).with_name("ocr.ps1")


def shorten(text: str, limit: int = 300) -> str:
    """Cut long OCR text for the log, and say so: the full text is in logs/ocr-latest.txt."""
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", 0, limit)
    cut = cut if cut > limit // 2 else limit
    return f"{text[:cut]} … [cut: {len(text) - cut:,} more characters, full text in logs/ocr-latest.txt]"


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
        self.latest_boxes: list[tuple[int, int, int, int]] = []  # x, y, width, height of each word read
        self.events: list[str] = []  # newly appeared lines with an event word, waiting for the Director
        self.event_pattern: re.Pattern | None = None

    def watch_for(self, words: list[str]) -> None:
        """Lines that newly show one of these words (whole words, any case) become game events."""
        words = [w.strip() for w in words if w.strip()]
        self.event_pattern = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, words)) + r")(?!\w)", re.I) if words else None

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
        log.info("screen text reading (Windows OCR, %s) is on; see logs/ocr-latest.png for what it reads",
                 hello.get("language", "?"))
        return True

    async def read(self, image: Image.Image | None) -> list[str]:
        if self.broken or self.proc is None or image is None:
            return []
        async with self._lock:
            # A new file name for every read: Windows keeps a read file locked for a while, so
            # rewriting the same name fails with "Invalid argument". Old files are removed when free.
            self.count += 1
            path = self.folder / f"frame-{self.count}.jpg"
            self._clean_old(keep=path)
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
        self.latest_boxes = [tuple(b) for b in reply.get("boxes", []) if isinstance(b, list) and len(b) == 4]
        lines = ("".join(c for c in str(line) if unicodedata.category(c)[0] != "C").strip()
                 for line in reply.get("lines", []))
        return [line for line in lines if line]

    def _clean_old(self, keep: Path) -> None:
        for old in self.folder.glob("frame-*.jpg"):
            if old != keep:
                try:
                    old.unlink()
                except OSError:
                    pass  # still locked; removed on a later read or when Backseat stops

    def save_report(self, image: Image.Image, lines: list[str], folder: Path = Path("logs")) -> None:
        """Write logs/ocr-latest.png (the screen with a green box on every word read) and the full text."""
        folder.mkdir(exist_ok=True)
        marked = image.convert("RGB").copy()
        draw = ImageDraw.Draw(marked)
        for x, y, w, h in self.latest_boxes:
            draw.rectangle((x - 1, y - 1, x + w + 1, y + h + 1), outline=(0, 230, 90), width=2)
        marked.save(folder / "ocr-latest.png")
        words = sum(len(line.split()) for line in lines)
        (folder / "ocr-latest.txt").write_text(
            f"{words} words in {len(lines)} lines\n\n" + "\n".join(lines) + "\n", encoding="utf-8")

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
            self.events.extend(line for line in new if self.event_pattern and self.event_pattern.search(line))
            await asyncio.to_thread(self.save_report, image, lines)
            if new:  # log only what appeared since the last read, so scrolling text doesn't flood the log
                log.info("[ocr] %d words in %d lines; new: %s", sum(len(l.split()) for l in lines), len(lines),
                         shorten(" | ".join(new)))

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
            await self.proc.wait()
        self.proc = None
        shutil.rmtree(self.folder, ignore_errors=True)
