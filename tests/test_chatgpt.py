import asyncio

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from backseat.plugins.chatgpt import AdviceInbox, ChatGPT, load_token
from backseat.brain import user_text, Moment
from backseat.safety import clean_reply
from test_core import frame, rig, step


def test_chatgpt_reply_is_retold_without_screenshots_or_ocr():
    director, clock, sampler, _, brain, stage = rig(talk="active")
    for i in range(5):
        sampler.frames.append(frame(clock.now - i))
    clock.now += 100
    assert director.plugin("chatgpt").add_advice("best build for a monk?", "Go Invoker: Ice Strike, Tempest Flurry.")
    assert director.trigger() == "advice"
    assert step(director)
    moment = brain.moments[0]
    assert moment.trigger == "advice" and moment.frames == []
    assert "Ice Strike" in moment.ask  # the reply itself is in the instruction a small model follows
    assert moment.extra["advice"] == {"question": "best build for a monk?", "answer": "Go Invoker: Ice Strike, Tempest Flurry."}
    assert "link" in moment.ask and stage.lines
    assert not director.plugin("chatgpt").advice  # retold once


def test_advice_works_before_the_first_frame_and_waits_for_viewers_first():
    director, clock, _, inbox, brain, _ = rig(talk="comments")
    clock.now += 100
    director.plugin("chatgpt").add_advice("q", "a tip")
    from backseat.chat import ChatMessage
    inbox.add([ChatMessage("ann", "hi")])
    assert director.trigger() == "chat"
    inbox.drain()
    assert director.trigger() == "advice"
    assert step(director) and brain.moments[0].frames == []


def test_advice_is_refused_when_off_and_forgotten_when_stale():
    director, clock, *_ = rig(talk="off")
    assert not director.plugin("chatgpt").add_advice("q", "a")
    director, clock, *_ = rig(talk="comments")
    clock.now += 100
    director.plugin("chatgpt").add_advice("q", "a")
    clock.now += ChatGPT.FRESH + 1
    assert director.trigger() is None and not director.plugin("chatgpt").advice


def test_advice_reaches_the_model_as_data():
    text = user_text(Moment([], [], [], "advice", extra={"advice": {"question": "q", "answer": "a"}}))
    assert '"advice": {"question": "q", "answer": "a"}' in text


def test_clean_reply_keeps_lines_but_drops_links_and_controls():
    raw = "Build:\n\n  - Ice   Strike​\n- see https://maxroll.gg/poe2/build\x07"
    assert clean_reply(raw, 1000) == "Build:\n- Ice Strike\n- see [link]"
    assert clean_reply(None, 10) == "" and len(clean_reply("x" * 50, 10)) == 10


def test_token_is_made_once_and_kept(tmp_path):
    path = tmp_path / "token"
    first = load_token(path)
    assert len(first) >= 32 and load_token(path) == first


class Director:
    def __init__(self, on=True):
        self.on, self.got = on, []

    def add_advice(self, question, answer):
        self.got.append((question, answer))
        return self.on


async def _client(director, token="k" * 40):
    app = web.Application()
    inbox = AdviceInbox(director, "http://127.0.0.1:8765/", token)
    app.add_routes(inbox.routes())
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


def test_endpoint_needs_the_key_and_passes_cleaned_text():
    async def go():
        director = Director()
        client = await _client(director)
        try:
            bad = await client.post("/api/advice", json={"answer": "x"}, headers={"X-Backseat-Token": "nope"})
            assert bad.status == 403
            ok = await client.post("/api/advice", json={"question": "q", "answer": "see www.x.com now"},
                                   headers={"X-Backseat-Token": "k" * 40})
            assert ok.status == 200 and director.got == [("q", "see [link] now")]
            empty = await client.post("/api/advice", json={"answer": "  "}, headers={"X-Backseat-Token": "k" * 40})
            assert empty.status == 400
            director.on = False
            off = await client.post("/api/advice", json={"answer": "x"}, headers={"X-Backseat-Token": "k" * 40})
            assert off.status == 409
        finally:
            await client.close()
    asyncio.run(go())


def test_script_is_served_as_plain_text_with_the_key_and_only_to_the_streamer():
    async def go():
        client = await _client(Director())
        try:
            r = await client.get("/chatgpt.user.js")
            body = await r.text()
            assert r.status == 200 and r.content_type == "text/plain"
            assert r.headers["X-Content-Type-Options"] == "nosniff"
            assert "k" * 40 in body and "http://127.0.0.1:8765/api/advice" in body and "__TOKEN__" not in body
            other = await client.get("/chatgpt.user.js", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "script"})
            assert other.status == 403
            extension = await client.get("/chatgpt.user.js", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "empty"})
            assert extension.status == 200  # Tampermonkey's own fetch
        finally:
            await client.close()
    asyncio.run(go())


def test_core_code_is_served_without_the_key_and_built_into_the_installed_script():
    async def go():
        client = await _client(Director())
        try:
            core = await client.get("/chatgpt.core.js")
            body = await core.text()
            assert core.status == 200 and "function backseatHelper(ENDPOINT, TOKEN" in body and "k" * 40 not in body
            loader = await (await client.get("/chatgpt.user.js")).text()
            assert "function backseatHelper(ENDPOINT, TOKEN" in loader  # a built-in copy that always runs
            assert 'const ENDPOINT = "http://127.0.0.1:8765/api/advice";' in loader
            assert 'const TOKEN = "' + "k" * 40 + '";' in loader and "new Function(" in loader
            assert "@updateURL    http://127.0.0.1:8765/chatgpt.user.js" in loader and "__" not in loader.split("==/UserScript==")[0]
        finally:
            await client.close()
    asyncio.run(go())
