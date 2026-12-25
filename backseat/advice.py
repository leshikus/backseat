"""Replies from ChatGPT, retold on stream when they are worth it.

The streamer asks ChatGPT about the game in a browser tab. A userscript on chatgpt.com (served here at
/chatgpt.user.js, with this install's key filled in) posts each finished reply from the chats and projects
they switched on to /api/advice. The director then lets the brain decide what, if anything, to retell."""
from __future__ import annotations

import hmac
import json
import re
import logging
import secrets
from pathlib import Path

from aiohttp import web

from .safety import clean_reply

log = logging.getLogger(__name__)

SCRIPT = Path(__file__).parent / "chatgpt.user.js"  # the installed script: key, address and a copy of CORE
CORE = Path(__file__).parent / "chatgpt.core.js"  # the helper code: no key; also fetched fresh on each page load
TOKEN_FILE = Path(".advice-token")


def load_token(path: Path = TOKEN_FILE) -> str:
    """The key the userscript must send. Made once and kept, so the installed script keeps working."""
    try:
        token = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        token = ""
    if len(token) < 32:
        token = secrets.token_urlsafe(32)
        path.write_text(token, encoding="utf-8")
    return token


class AdviceInbox:
    def __init__(self, director, base_url: str, token: str):
        self.director = director
        self.base_url = base_url
        self.token = token

    @property
    def install_url(self) -> str:
        return f"{self.base_url}chatgpt.user.js"

    def routes(self) -> list:
        return [
            web.get("/chatgpt.user.js", self._script),
            web.get("/chatgpt.core.js", self._core),
            web.post("/api/advice", self._advice),
            web.post("/api/advice/log", self._log),
        ]

    def _check(self, request: web.Request) -> None:
        given = request.headers.get("X-Backseat-Token", "")
        if not hmac.compare_digest(given.encode(), self.token.encode()):
            log.warning("refused %s: wrong or missing key (reinstall the ChatGPT loader)", request.path)
            raise web.HTTPForbidden()

    async def _log(self, request: web.Request) -> web.Response:
        """What the userscript sees on chatgpt.com, for finding out why a reply wasn't sent."""
        self._check(request)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise web.HTTPBadRequest(text="expected JSON")
        event = " ".join(clean_reply(body.get("event") if isinstance(body, dict) else None, 300).split())
        if event:
            log.info("[chatgpt] %s", event)
        return web.json_response({"ok": True})

    async def _script(self, request: web.Request) -> web.Response:
        # The script holds the key. Only the streamer typing the address (or the control page) may fetch it,
        # and as plain text, so another website can neither link it in as a <script> nor read it.
        # Tampermonkey fetches it from its own extension page, which the browser marks cross-site, so the
        # guard is the type: plain text with nosniff never runs as a script, no CORS header means no other
        # site can read it, and a page asking for it as a script or worker is refused outright.
        dest = request.headers.get("Sec-Fetch-Dest", "")
        if dest in ("script", "worker", "sharedworker", "serviceworker", "style"):
            log.warning("refused the ChatGPT loader to a %s request from %s (Sec-Fetch-Site %s)", dest,
                        request.headers.get("Origin") or request.headers.get("Referer") or "?",
                        request.headers.get("Sec-Fetch-Site", "?"))
            raise web.HTTPForbidden()
        core = CORE.read_text(encoding="utf-8")
        version = re.search(r"BACKSEAT_CORE_VERSION = (\d+)", core)
        body = (SCRIPT.read_text(encoding="utf-8")
                .replace("__CORE__", core)
                .replace("__VERSION__", version.group(1) if version else "1")
                .replace("__BASE__", self.base_url)
                .replace("__TOKEN__", self.token))
        return web.Response(text=body, content_type="text/plain",
                            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    async def _core(self, request: web.Request) -> web.Response:
        # Holds no key, so anyone may read it; served fresh so a reload picks up a new version.
        return web.Response(text=CORE.read_text(encoding="utf-8"), content_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    async def _advice(self, request: web.Request) -> web.Response:
        self._check(request)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise web.HTTPBadRequest(text="expected JSON")
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="expected a JSON object")
        question = clean_reply(body.get("question"), 1500)
        answer = clean_reply(body.get("answer"), 6000)
        if not answer:
            raise web.HTTPBadRequest(text="empty answer")
        if not self.director.add_advice(question, answer):
            return web.json_response({"ok": False, "why": "she is off"}, status=409)
        return web.json_response({"ok": True})

