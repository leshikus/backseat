"""Reads a public YouTube live chat through the same endpoint the web player uses."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass

import aiohttp

from .safety import clean_chat

log = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
    "Cookie": "SOCS=CAI; CONSENT=YES+1",
}
_ID = re.compile(r"^[\w-]{11}$")


@dataclass
class ChatMessage:
    author: str
    text: str
    paid: str = ""


class Inbox:
    """Bounded queue of unread messages. Paid messages survive overflow."""

    def __init__(self, limit: int = 40, clock=time.monotonic):
        self.limit = limit
        self.clock = clock
        self.items: deque[ChatMessage] = deque()
        self.viewers: int | None = None  # live "watching now" count; None while unknown or off air
        self.last_message = float("-inf")

    def add(self, messages: list[ChatMessage]) -> None:
        if messages:
            self.last_message = self.clock()
        self.items.extend(messages)
        while len(self.items) > self.limit:
            victim = next((m for m in self.items if not m.paid), self.items[0])
            self.items.remove(victim)

    def __len__(self) -> int:
        return len(self.items)

    def audience(self, recent: float = 600.0) -> int:
        """How many people are watching. Without a count, someone who chatted lately is at least one."""
        if self.viewers is not None:
            return self.viewers
        return 1 if self.clock() - self.last_message < recent else 0

    def drain(self) -> list[ChatMessage]:
        items = list(self.items)
        self.items.clear()
        return items


def _text(message: dict) -> str:
    parts = []
    for run in message.get("runs", []):
        if "text" in run:
            parts.append(run["text"])
        elif run.get("emoji", {}).get("isCustomEmoji") is not True:
            parts.append(run.get("emoji", {}).get("emojiId", ""))
    return "".join(parts)


def parse_actions(actions: list[dict]) -> list[ChatMessage]:
    out = []
    for action in actions:
        item = action.get("addChatItemAction", {}).get("item", {})
        renderer = item.get("liveChatTextMessageRenderer") or item.get("liveChatPaidMessageRenderer")
        if not renderer:
            continue
        text = clean_chat(_text(renderer.get("message", {})))
        paid = renderer.get("purchaseAmountText", {}).get("simpleText", "")
        if text or paid:
            # YouTube names are handles ("@name"); without the @ the voice says the name, not "at name".
            author = clean_chat(renderer.get("authorName", {}).get("simpleText", "viewer"), 40).lstrip("@") or "viewer"
            out.append(ChatMessage(author, text, paid))
    return out


def _find(node, key: str):
    """First value stored under key anywhere in a nested JSON structure."""
    if isinstance(node, dict):
        if key in node:
            return node[key]
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            found = _find(child, key)
            if found is not None:
                return found
    return None


def parse_viewers(payload: dict) -> int | None:
    """The live "watching now" count from an updated_metadata response, or None.

    A replay or an ended stream has the same fields holding total views, so only a renderer marked
    live, or whose text says "watching", counts."""
    renderer = _find(payload, "videoViewCountRenderer")
    if not isinstance(renderer, dict):
        return None
    view = renderer.get("viewCount", {})
    text = view.get("simpleText") or "".join(r.get("text", "") for r in view.get("runs", []))
    if not renderer.get("isLive") and "watching" not in text.lower():
        return None
    exact = renderer.get("originalViewCount")
    if isinstance(exact, str) and exact.isdigit():
        return int(exact)
    digits = re.sub(r"[^\d]", "", text.split(" ")[0] if text else "")
    return int(digits) if digits else None


def _continuation(chat: dict) -> tuple[str | None, float]:
    for entry in chat.get("continuations", []):
        for data in entry.values():
            if isinstance(data, dict) and "continuation" in data:
                return data["continuation"], data.get("timeoutMs", 5000) / 1000
    return None, 5.0


def _extract_json(html: str, marker: str) -> dict:
    start = html.index(marker) + len(marker)
    start = html.index("{", start)
    return json.JSONDecoder().raw_decode(html[start:])[0]


class YouTubeChat:
    def __init__(self, video: str, inbox: Inbox):
        self.video = video.strip()
        self.inbox = inbox

    async def _video_id(self, session: aiohttp.ClientSession) -> str:
        match = re.search(r"(?:v=|youtu\.be/|/live/)([\w-]{11})", self.video)
        if match:
            return match.group(1)
        if _ID.match(self.video):
            return self.video
        channel = re.search(r"(UC[\w-]{22})", self.video)  # a channel id, alone or in a /channel/ link
        handle = f"channel/{channel.group(1)}" if channel else self.video.rstrip("/").rsplit("/", 1)[-1]
        async with session.get(f"https://www.youtube.com/{handle}/live") as resp:
            html = await resp.text()
        match = re.search(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([\w-]{11})"', html)
        if not match:
            raise LookupError(f"{handle} is not live right now")
        return match.group(1)

    async def _follow(self, session: aiohttp.ClientSession, video_id: str) -> None:
        url = f"https://www.youtube.com/live_chat?is_popout=1&v={video_id}"
        async with session.get(url) as resp:
            html = await resp.text()
        data = _extract_json(html, "ytInitialData")
        version = re.search(r'"INNERTUBE_CONTEXT_CLIENT_VERSION":"([^"]+)"', html).group(1)
        token, delay = _continuation(data["contents"]["liveChatRenderer"])
        log.info("connected to live chat of %s", video_id)
        viewers = asyncio.create_task(self._count_viewers(session, video_id, version))
        try:
            await self._read(session, token, delay, version)
        finally:
            viewers.cancel()
            self.inbox.viewers = None

    async def _count_viewers(self, session: aiohttp.ClientSession, video_id: str, version: str) -> None:
        """Poll the "watching now" number the player shows under the video."""
        body = {"context": {"client": {"clientName": "WEB", "clientVersion": version}}, "videoId": video_id}
        while True:
            try:
                async with session.post(
                    "https://www.youtube.com/youtubei/v1/updated_metadata?prettyPrint=false", json=body
                ) as resp:
                    resp.raise_for_status()
                    count = parse_viewers(await resp.json())
                if count != self.inbox.viewers:
                    log.info("viewers watching: %s", "unknown" if count is None else count)
                self.inbox.viewers = count
            except (aiohttp.ClientError, ValueError) as exc:
                log.debug("viewer count unavailable: %r", exc)
            await asyncio.sleep(30)

    async def _read(self, session: aiohttp.ClientSession, token: str | None, delay: float, version: str) -> None:
        # The backlog in the first page is deliberately skipped: she reacts to new messages only.
        while token:
            await asyncio.sleep(min(delay, 10))
            body = {"context": {"client": {"clientName": "WEB", "clientVersion": version}}, "continuation": token}
            async with session.post(
                "https://www.youtube.com/youtubei/v1/live_chat/get_live_chat?prettyPrint=false", json=body
            ) as resp:
                resp.raise_for_status()
                payload = await resp.json()
            chat = payload.get("continuationContents", {}).get("liveChatContinuation", {})
            self.inbox.add(parse_actions(chat.get("actions", [])))
            token, delay = _continuation(chat)

    async def run(self) -> None:
        async with aiohttp.ClientSession(headers=_HEADERS) as session:
            while True:
                try:
                    await self._follow(session, await self._video_id(session))
                    log.info("live chat ended, retrying shortly")
                except (aiohttp.ClientError, LookupError, KeyError, ValueError, AttributeError) as exc:
                    log.warning("live chat unavailable: %r", exc)
                await asyncio.sleep(30)
