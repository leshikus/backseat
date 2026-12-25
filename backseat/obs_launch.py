"""Starts OBS Studio at launch when Backseat watches the game through it and it isn't open yet."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger(__name__)

_started = False  # Backseat launched OBS this run, so it closes it again (gracefully) on exit


def find_obs() -> Path | None:
    found = shutil.which("obs64") or shutil.which("obs")
    if found:
        return Path(found)
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
        candidate = Path(base) / "obs-studio" / "bin" / "64bit" / "obs64.exe"
        if base and candidate.is_file():
            return candidate
    return None


def obs_running() -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq obs64.exe", "/NH"], capture_output=True, text=True,
                             creationflags=subprocess.CREATE_NO_WINDOW).stdout
        return "obs64.exe" in out.lower()
    return subprocess.run(["pgrep", "-x", "obs"], capture_output=True).returncode == 0


def port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


async def ensure_running(host: str, port: int, wait: float = 25.0) -> bool:
    """Launch OBS if it isn't running, then wait for its WebSocket server. True if OBS is reachable."""
    if port_open(host, port):
        return True
    if await asyncio.to_thread(obs_running):
        # Already open, so it isn't still starting: a closed port means the WebSocket server is off.
        log.info("OBS is open but its WebSocket server isn't answering on port %d "
                 "(Tools > WebSocket Server Settings > Enable)", port)
        return False
    exe = find_obs()
    if exe is None:
        log.info("OBS Studio is not installed, so it can't be started")
        return False
    log.info("starting OBS: %s", exe)
    global _started
    # OBS finds its data files relative to the working directory, so it must start in its own folder.
    # --disable-shutdown-check skips the "OBS didn't shut down properly" safe-mode prompt.
    args = [str(exe), "--disable-shutdown-check"]
    if sys.platform == "win32":
        # Through `start`, whose cmd exits at once: OBS then has no living parent, so killing Backseat's
        # process tree (taskkill /T, a crash) can never take OBS, and a live stream, down with it.
        args = ["cmd", "/c", "start", "", *args]
    subprocess.Popen(args, cwd=exe.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    _started = True
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    while loop.time() < deadline:
        if port_open(host, port):
            await asyncio.sleep(1.0)  # the port opens a moment before OBS answers requests
            return True
        await asyncio.sleep(0.5)
    log.info("OBS started but its WebSocket server isn't answering on port %d "
             "(Tools > WebSocket Server Settings > Enable)", port)
    return False


def close_started(wait: float = 20.0) -> None:
    """On exit, close OBS the way its window's X button does, but only if Backseat started it.
    A graceful close lets OBS save its scenes; if it is streaming or recording, OBS asks first."""
    global _started
    if not _started or not obs_running():
        _started = False
        return
    _started = False
    log.info("closing the OBS that Backseat started")
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/IM", "obs64.exe"], capture_output=True,  # no /F: a normal close request
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        subprocess.run(["pkill", "-TERM", "-x", "obs"], capture_output=True)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not obs_running():
            log.info("OBS closed")
            return
        time.sleep(0.5)
    log.warning("OBS is still open (waiting on a confirmation in its window?); it was left running")
