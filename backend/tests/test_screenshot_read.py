"""A screenshot with no words from him is read, and remembered.

Measured 12-16 on three hard screenshots through the real provider and the real
front door: a dark-mode error dialog ("Error 4021 ... Reference: TXN-8842-KQ",
2.9s), an 11px log downscaled to phone size (the ERROR line, 2.4s), and a
Devanagari payment screen (read and translated, 6.2s). Reading is what the model
is good at.

What the lane had to change is the ask. A bare photo used to become "What is in
this photo?", whose answer is a description - and the description is all that
survives the turn, because the pixels do not. So a follow-up ("what was the
reference?") had nothing to read. The ask now asks for the text first, which
gives him an answer now and the words in history afterwards.
"""
import io
import json

from PIL import Image, ImageDraw

from test_core import FakeTG, MockLLMServer, make_cfg, run, wait_for_text

from stick import vision
from stick.agent import Stick
from stick.config import Provider
from stick.llm import LLM
from stick.store import Store
from stick.telegram import Telegram


def _screen() -> bytes:
    im = Image.new("RGB", (1080, 720), (24, 26, 32))
    d = ImageDraw.Draw(im)
    d.text((80, 120), "Error 4021: the card was declined.", fill=(235, 120, 120),
           font_size=30)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _app(tmp_path, script):
    srv = MockLLMServer(script)
    import os
    os.environ["K1"] = "test"
    prov = Provider(name="p1", base_url=srv.url, api_key_env="K1", model="m1",
                    vision=True, timeout=10)
    cfg = make_cfg(tmp_path, [prov])
    cfg.require_search = False
    app = Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    for p in app.cfg.providers:
        p.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    app._extra_tools = []
    app._wire_modules()
    data = _screen()

    async def file_bytes(fid):
        return data

    app.tg.file_bytes = file_bytes
    return app, srv


def _asked(srv):
    """Every user message the provider was sent, as text."""
    out = []
    for body in srv.requests:
        for m in body.get("messages") or []:
            c = m.get("content")
            if isinstance(c, list):
                for part in c:
                    if part.get("type") == "text":
                        out.append(part.get("text") or "")
            elif isinstance(c, str):
                out.append(c)
    return out


def _photo_update(caption=None, mid=1):
    msg = {"message_id": mid, "from": {"id": 1},
           "chat": {"id": 1, "type": "private"}, "date": 0,
           "photo": [{"file_id": "p1", "width": 1080, "height": 720}]}
    if caption:
        msg["caption"] = caption
    return {"update_id": mid, "message": msg}


def _deliver(app, updates):
    tg = Telegram("x", allowed_users=[1])

    async def fake_post(method, **kw):
        return updates if method == "getUpdates" else True

    tg._post = fake_post

    async def go():
        for item in await tg.poll():
            await app._route(item)
        return await wait_for_text(app, wait=25.0)
    return run(go())


def test_a_bare_screenshot_is_asked_for_its_text(tmp_path):
    app, srv = _app(tmp_path, [{"content": "Error 4021: the card was declined."}])
    try:
        assert _deliver(app, [_photo_update()]), "no reply"
        asks = " ".join(_asked(srv))
        assert "Transcribe the text" in asks, asks[:400]
    finally:
        srv.stop()


def test_his_own_words_are_never_replaced(tmp_path):
    app, srv = _app(tmp_path, [{"content": "It says the card was declined."}])
    try:
        assert _deliver(app, [_photo_update("what does this error mean?")]), \
            "no reply"
        asks = " ".join(_asked(srv))
        assert "what does this error mean?" in asks, asks[:400]
        assert "Transcribe the text" not in asks, asks[:400]
    finally:
        srv.stop()


def test_the_transcript_survives_into_the_next_question(tmp_path):
    """The capability this adds: the words from a bare screenshot are in the
    conversation, so a follow-up can be answered from them."""
    app, srv = _app(tmp_path, [
        {"content": "Error 4021: the card was declined. Reference: TXN-8842-KQ"},
        {"content": "TXN-8842-KQ"},
    ])
    try:
        assert _deliver(app, [_photo_update()]), "no reply"
        app.tg.sent.clear()
        assert _deliver(app, [{"update_id": 2, "message": {
            "message_id": 2, "from": {"id": 1},
            "chat": {"id": 1, "type": "private"}, "date": 0,
            "text": "what was the reference?"}}]), "no reply"
        sent = " ".join(_asked(srv))
        assert "TXN-8842-KQ" in sent, sent[-600:]
    finally:
        srv.stop()


def test_the_ask_is_one_constant_for_every_door(tmp_path):
    """Telegram, the image-document path, the agent fallback and WhatsApp all
    use vision.BARE_PHOTO_ASK, so the wording cannot drift between them."""
    import inspect
    from stick import agent, telegram, whatsapp
    for mod in (agent, telegram, whatsapp):
        src = inspect.getsource(mod)
        assert "vision.BARE_PHOTO_ASK" in src, mod.__name__
    assert "Transcribe the text" in vision.BARE_PHOTO_ASK
