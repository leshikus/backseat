"""Starts OBS Studio at launch when Backseat watches the game through it and it isn't open yet."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

log = logging.getLogger(__name__)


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
    if not await asyncio.to_thread(obs_running):
        exe = find_obs()
        if exe is None:
            log.info("OBS Studio is not installed, so it can't be started")
            return False
        log.info("starting OBS: %s", exe)
        # OBS finds its data files relative to the working directory, so it must start in its own folder.
        # --disable-shutdown-check skips the "OBS didn't shut down properly" safe-mode prompt.
        subprocess.Popen([str(exe), "--disable-shutdown-check"], cwd=exe.parent, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=subprocess.DETACHED_PROCESS if sys.platform == "win32" else 0)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    while loop.time() < deadline:
        if port_open(host, port):
            await asyncio.sleep(1.0)  # the port opens a moment before OBS answers requests
            return True
        await asyncio.sleep(0.5)
    log.info("OBS is open but its WebSocket server isn't answering on port %d "
             "(Tools > WebSocket Server Settings > Enable)", port)
    return False
