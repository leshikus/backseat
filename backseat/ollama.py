"""Starts the local Ollama server when Backseat needs it and nothing is listening yet."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

log = logging.getLogger(__name__)

_started: subprocess.Popen | None = None  # the server we launched, stopped again when Backseat exits


def find_ollama() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    if sys.platform == "win32":  # the Windows installer puts it here without always fixing PATH for old shells
        candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def is_local(url: str) -> bool:
    return (urlparse(url).hostname or "") in ("127.0.0.1", "localhost", "::1")


async def reachable(url: str, timeout: float = 2.0) -> bool:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async with session.get(f"{url}/api/version") as resp:
                return resp.status == 200
    except (aiohttp.ClientError, TimeoutError, OSError):
        return False


async def ensure_running(url: str, wait: float = 30.0) -> bool:
    """True once Ollama answers at url, starting `ollama serve` in the background if needed."""
    global _started
    if await reachable(url):
        return True
    if not is_local(url):
        return False
    exe = find_ollama()
    if exe is None:
        log.warning("Ollama is not installed (https://ollama.com/download), so it can't be started")
        return False
    if _started is None or _started.poll() is not None:
        log.info("starting Ollama: %s serve", exe)
        env = dict(os.environ)
        host = urlparse(url)
        env["OLLAMA_HOST"] = f"{host.hostname}:{host.port or 11434}"
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        _started = subprocess.Popen([exe, "serve"], env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    while loop.time() < deadline:
        if await reachable(url):
            log.info("Ollama is up at %s", url)
            return True
        if _started.poll() is not None:
            log.warning("Ollama exited at once (code %s); is another copy using the port?", _started.returncode)
            return False
        await asyncio.sleep(0.5)
    log.warning("Ollama did not answer within %.0f s", wait)
    return False


async def warm_up(url: str, model: str) -> None:
    """Load the model into GPU memory now, so the first real decision isn't a minute late."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=180)) as session:
            async with session.post(f"{url}/api/generate", json={"model": model, "keep_alive": "30m"}) as resp:
                await resp.read()
        log.info("Ollama model %s is loaded", model)
    except (aiohttp.ClientError, TimeoutError, OSError) as exc:
        log.warning("couldn't preload %s: %r", model, exc)


def stop_started() -> None:
    """Stop the server only if Backseat started it; one the user runs themselves is left alone."""
    global _started
    if _started is not None and _started.poll() is None:
        log.info("stopping the Ollama server Backseat started")
        _started.terminate()
        try:
            _started.wait(5)
        except subprocess.TimeoutExpired:
            _started.kill()
    _started = None
