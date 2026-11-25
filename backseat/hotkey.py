"""A system-wide shortcut (default Ctrl+Alt+M) that mutes or unmutes her, even inside a fullscreen game.

Uses the Windows RegisterHotKey API through ctypes, so no extra packages or keyboard hooks.
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import sys
import threading
from ctypes import wintypes

log = logging.getLogger(__name__)

_MODS = {"ctrl": 0x2, "alt": 0x1, "shift": 0x4, "win": 0x8}
_NOREPEAT = 0x4000
_WM_HOTKEY = 0x0312


def parse(combo: str) -> tuple[int, int]:
    """'ctrl+alt+m' -> (modifier flags, virtual key code)."""
    *mods, key = [part.strip().lower() for part in combo.split("+")]
    if not mods or any(m not in _MODS for m in mods) or len(key) != 1 or not key.isalnum():
        raise ValueError(f"shortcut must look like ctrl+alt+m, got {combo!r}")
    flags = 0
    for m in mods:
        flags |= _MODS[m]
    return flags | _NOREPEAT, ord(key.upper())


def start(combo: str, toggle, loop: asyncio.AbstractEventLoop, what: str = "mute or unmute her") -> bool:
    """Listen for the shortcut on a background thread; call toggle() on the event loop when pressed."""
    if sys.platform != "win32" or not combo:
        return False
    flags, key = parse(combo)
    ready = threading.Event()
    ok = [False]

    def listen() -> None:
        user32 = ctypes.windll.user32
        # Each shortcut has its own thread: RegisterHotKey delivers to the thread that registered it.
        ok[0] = bool(user32.RegisterHotKey(None, 1, flags, key))
        ready.set()
        if not ok[0]:
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == _WM_HOTKEY:
                loop.call_soon_threadsafe(toggle)

    threading.Thread(target=listen, name=f"hotkey-{combo}", daemon=True).start()
    ready.wait(2)
    if ok[0]:
        log.info("press %s anywhere to %s", combo.upper(), what)
    else:
        log.warning("couldn't register the %s shortcut (another app may use it)", combo.upper())
    return ok[0]
