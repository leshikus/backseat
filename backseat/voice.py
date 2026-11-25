"""Text to speech. A voice returns encoded audio, or None for captions only."""
from __future__ import annotations

import asyncio

import aiohttp

from .config import Voice
from .lang import plain, segments


class EdgeVoice:
    """Microsoft voices. German phrases go to a separate request with a native German voice,
    because the free service ignores language markup and English voices mispronounce German."""

    def __init__(self, cfg: Voice):
        self.voice = cfg.voice
        self.german_voice = cfg.german_voice
        self.rate = cfg.rate
        self.pitch = cfg.pitch

    async def _one(self, text: str, voice: str) -> bytes:
        import edge_tts

        audio = bytearray()
        async for chunk in edge_tts.Communicate(text, voice, rate=self.rate, pitch=self.pitch).stream():
            if chunk["type"] == "audio":
                audio.extend(chunk["data"])
        return bytes(audio)

    async def synthesize(self, text: str) -> bytes | None:
        parts = segments(text)
        clips = await asyncio.gather(*(
            self._one(chunk, self.german_voice if lang == "de" else self.voice) for lang, chunk in parts
        ))
        # Every Edge voice returns the same MP3 format, so the frames join into one playable clip.
        return b"".join(clips)


class SoVitsVoice:
    """Local anime-style voice through a running GPT-SoVITS api_v2 server."""

    def __init__(self, cfg: Voice):
        self.cfg = cfg

    async def synthesize(self, text: str) -> bytes | None:
        body = {
            "text": plain(text),
            "text_lang": self.cfg.sovits_text_lang,
            "ref_audio_path": self.cfg.sovits_ref_audio,
            "prompt_text": self.cfg.sovits_ref_text,
            "prompt_lang": self.cfg.sovits_ref_lang,
            "text_split_method": "cut5",
            "media_type": "wav",
            "streaming_mode": False,
        }
        timeout = aiohttp.ClientTimeout(total=60)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(f"{self.cfg.sovits_url}/tts", json=body) as resp:
                resp.raise_for_status()
                return await resp.read()


class NoVoice:
    async def synthesize(self, text: str) -> bytes | None:
        return None


def make_voice(cfg: Voice):
    if cfg.backend == "edge":
        return EdgeVoice(cfg)
    if cfg.backend == "sovits":
        return SoVitsVoice(cfg)
    if cfg.backend == "none":
        return NoVoice()
    raise ValueError(f"unknown voice.backend {cfg.backend!r}")
