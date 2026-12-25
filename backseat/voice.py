"""Text to speech. A voice returns encoded audio, or None for captions only."""
from __future__ import annotations

import asyncio
import logging

import aiohttp

from .config import Voice
from .lang import plain, respell, segments

log = logging.getLogger(__name__)

# (requested Hz, measured change of median pitch in Hz)
_AVA_RESPONSE = [(-10, -14), (0, 0), (22, 42), (35, 53)]
_TANJA_RESPONSE = [(-10, -14), (0, 0), (26, 35), (35, 46), (41, 53)]


def _interpolate(points: list[tuple[float, float]], x: float) -> float:
    """Piecewise-linear through the points, extended along the end slopes."""
    pts = sorted(points)
    if x <= pts[0][0]:
        (x0, y0), (x1, y1) = pts[0], pts[1]
    elif x >= pts[-1][0]:
        (x0, y0), (x1, y1) = pts[-2], pts[-1]
    else:
        (x0, y0), (x1, y1) = next((a, b) for a, b in zip(pts, pts[1:]) if a[0] <= x <= b[0])
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


class EdgeVoice:
    """Microsoft voices. German phrases go to a separate request with a native German voice,
    because the free service ignores language markup and English voices mispronounce German."""

    def __init__(self, cfg: Voice):
        self.voice = cfg.voice
        self.german_voice = cfg.german_voice
        self.german_mode = cfg.german_mode
        self.rate = cfg.rate
        self.pitch = cfg.pitch

    RETRIES = 2  # the free service now and then answers with no audio; the same request then works

    async def _one(self, text: str, voice: str, pitch: str | None = None) -> bytes:
        import edge_tts

        for attempt in range(self.RETRIES + 1):
            audio = bytearray()
            try:
                async for chunk in edge_tts.Communicate(text, voice, rate=self.rate,
                                                        pitch=pitch or self.pitch).stream():
                    if chunk["type"] == "audio":
                        audio.extend(chunk["data"])
                return bytes(audio)
            except (edge_tts.exceptions.NoAudioReceived, aiohttp.ClientError, asyncio.TimeoutError) as exc:
                if attempt == self.RETRIES:
                    raise
                log.info("voice request failed (%s), retrying: %r", type(exc).__name__, text)
                await asyncio.sleep(0.5 * (attempt + 1))
        raise AssertionError("unreachable")

    def german_pitch(self) -> str:
        """Pitch to send for the German voice so it lands at the same height as the main voice.

        The service shifts pitch non-linearly and differently per voice, so this uses measured
        response curves (requested shift -> change in median pitch, measured 2026-11-25 for
        Ava and Tanja, whose unshifted pitch is the same, about 203 Hz)."""
        hz = int(self.pitch.rstrip("Hz") or 0)
        target = _interpolate(_AVA_RESPONSE, hz)
        return f"{round(_interpolate([(b, a) for a, b in _TANJA_RESPONSE], target)):+d}Hz"

    def plan(self, text: str) -> list[tuple[str, str]]:
        """Which voice says what. With german_mode = "respell", known phrases are spelled the way an
        English voice says them correctly ("Genau" -> "Geh-now") and stay inside the main voice's
        sentence, so pitch and intonation match; other German is a separate request to the same voice. A separate German
        voice gives every short phrase its own intonation: measured -2.9 to +4.2 semitones from Ava."""
        parts: list[tuple[str, str]] = []
        for lang, chunk in segments(text):
            if lang == "de" and self.german_mode == "respell":
                # Known phrases get an English-voice spelling and stay inside the main voice's sentence.
                # Other German (lesson words like "das Schwert") goes to the German voice, pitch-matched:
                # sent alone to the multilingual main voice, a short phrase is guessed to be English.
                sounds = respell(chunk)
                if sounds is not None:
                    lang, chunk = "en", sounds
            if parts and parts[-1][0] == lang:
                parts[-1] = (lang, f"{parts[-1][1]} {chunk}")
            else:
                parts.append((lang, chunk))
        return parts

    async def synthesize(self, text: str) -> bytes | None:
        parts = self.plan(text)
        clips = await asyncio.gather(*(
            self._one(chunk, self.german_voice, self.german_pitch()) if lang == "de" else self._one(chunk, self.voice)
            for lang, chunk in parts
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
