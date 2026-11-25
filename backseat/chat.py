"""Reads a public YouTube live chat through the same endpoint the web player uses."""
from __future__ import annotations

import asyncio
import json
import logging
import re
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

    def __init__(self, limit: int = 40):
        self.limit = limit
        self.items: deque[ChatMessage] = deque()

    def add(self, messages: list[ChatMessage]) -> None:
        self.items.extend(messages)
        while len(self.items) > self.limit:
            victim = next((m for m in self.items if not m.paid), self.items[0])
            self.items.remove(victim)

    def __len__(self) -> int:
        return len(self.items)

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
            author = clean_chat(renderer.get("authorName", {}).get("simpleText", "viewer"), 40)
            out.append(ChatMessage(author, text, paid))
    return out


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
        handle = self.video.rstrip("/").rsplit("/", 1)[-1]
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
