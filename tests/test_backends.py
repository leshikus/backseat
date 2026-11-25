"""Checks each HTTP backend's request and response handling against a local stub server."""
import asyncio
import json

from aiohttp import web
from PIL import Image

from backseat.brain import Decision, Moment, OllamaBrain, OpenAIBrain
from backseat.chat import ChatMessage
from backseat.config import Brain, Persona, Voice
from backseat.vision import Frame
from backseat.voice import SoVitsVoice

ANSWER = json.dumps({"speak": True, "text": "Nice!", "emotion": "happy"})
MOMENT = Moment([Frame(1.0, b"jpg", Image.new("RGB", (64, 36)))], [ChatMessage("ann", "hi")], [], "chat")


async def serve(path, handler):
    app = web.Application()
    app.router.add_post(path, handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}"


def openai_reply(status="completed"):
    return {
        "id": "r", "object": "response", "created_at": 0, "model": "m", "status": status,
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        "output": [{"type": "message", "id": "m", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": ANSWER, "annotations": []}]}],
    }


def run_openai(monkeypatch, status):
    seen = {}

    async def handler(request):
        seen.update(await request.json())
        return web.json_response(openai_reply(status))

    async def go():
        runner, url = await serve("/responses", handler)
        monkeypatch.setenv("OPENAI_API_KEY", "test")
        monkeypatch.setenv("OPENAI_BASE_URL", url)
        try:
            return await OpenAIBrain(Brain(openai_model="m"), Persona()).decide(MOMENT)
        finally:
            await runner.cleanup()

    return asyncio.run(go()), seen


def test_openai_sends_image_and_schema(monkeypatch):
    decision, seen = run_openai(monkeypatch, "completed")
    assert decision == Decision(True, "Nice!", "happy")
    content = seen["input"][0]["content"]
    assert content[0]["image_url"].startswith("data:image/jpeg;base64,")
    assert json.loads(content[1]["text"])["chat"][0]["author"] == "ann"
    assert seen["text"]["format"]["strict"] is True
    assert seen["store"] is False


def test_openai_incomplete_response_stays_silent(monkeypatch):
    decision, _ = run_openai(monkeypatch, "incomplete")
    assert decision.speak is False


def test_ollama_round_trip():
    seen = {}

    async def handler(request):
        seen.update(await request.json())
        return web.json_response({"message": {"content": ANSWER}})

    async def go():
        runner, url = await serve("/api/chat", handler)
        try:
            return await OllamaBrain(Brain(ollama_url=url, ollama_model="m"), Persona()).decide(MOMENT)
        finally:
            await runner.cleanup()

    assert asyncio.run(go()).text == "Nice!"
    assert seen["messages"][1]["images"]
    assert seen["format"]["required"] == ["seen", "speak", "text", "emotion"]


def test_sovits_round_trip():
    seen = {}

    async def handler(request):
        seen.update(await request.json())
        return web.Response(body=b"RIFFwav", content_type="audio/wav")

    async def go():
        runner, url = await serve("/tts", handler)
        try:
            cfg = Voice(sovits_url=url, sovits_ref_audio="ref.wav", sovits_ref_text="hello")
            return await SoVitsVoice(cfg).synthesize("Nice!")
        finally:
            await runner.cleanup()

    assert asyncio.run(go()) == b"RIFFwav"
    assert seen["text"] == "Nice!" and seen["ref_audio_path"] == "ref.wav" and seen["media_type"] == "wav"
