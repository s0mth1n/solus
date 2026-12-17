"""A picture is read for what is in it, by one ask for every picture.

The lane used to have a canvas heuristic: an aspect ratio or an exact screen
size decided whether a picture was a screenshot, and only then was the model
told to say which screen it was. That guess existed because nothing in the
lane said what people actually send. Both peers say it instead of guessing -
hermes-agent enumerates "any text, code, UI, data, objects, people, layout,
colors" (agent/vision_message_prep.py) and a chart's "labels, legend, and key
values" (gateway/run_inbound.py) - so the guess is gone and the list is here.

The fixtures are rendered with Pillow at realistic sizes rather than
photographed: a 1080x2400 phone screen with a sync dialog over a settings list,
and a 900x1200 photograph of a receipt. The receipt is the test that matters,
because it is the one a canvas heuristic had to be right about: with the list,
it is asked the same question as the screenshot and the model answers about the
paper instead of about controls that are not there.
"""
import io
import os

from PIL import Image, ImageDraw

from test_core import FakeTG, MockLLMServer, make_cfg, run, wait_for_text

from solus.agent import Solus
from solus.config import Provider
from solus.llm import LLM
from solus.store import Store
from solus.telegram import Telegram


def _phone_screen() -> bytes:
    """A settings list with a failed-sync dialog over it, at phone size."""
    im = Image.new("RGB", (1080, 2400), (18, 18, 20))
    d = ImageDraw.Draw(im)
    d.text((60, 90), "Settings", fill=(240, 240, 240), font_size=48)
    for i, row in enumerate(["Wi-Fi", "Bluetooth", "Accounts", "Sync",
                             "Notifications", "Storage", "About phone"]):
        y = 240 + i * 150
        d.text((60, y), row, fill=(220, 220, 220), font_size=36)
        d.text((980, y), ">", fill=(140, 140, 140), font_size=36)
        d.line((60, y + 90, 1020, y + 90), fill=(50, 50, 54), width=2)
    d.rectangle((90, 900, 990, 1500), fill=(32, 32, 36), outline=(80, 80, 86),
                width=3)
    d.text((140, 950), "Sync failed", fill=(240, 240, 240), font_size=44)
    d.text((140, 1040), "Could not reach the server.", fill=(200, 200, 200),
           font_size=32)
    d.text((140, 1090), "Error 4021 - retrying in 30s", fill=(235, 140, 140),
           font_size=32)
    d.rectangle((140, 1340, 500, 1440), fill=(48, 48, 52), outline=(70, 70, 74),
                width=2)
    d.text((210, 1370), "Retry", fill=(120, 120, 124), font_size=36)
    d.rectangle((580, 1340, 940, 1440), fill=(60, 90, 160))
    d.text((650, 1370), "Cancel", fill=(240, 240, 240), font_size=36)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _paper_photo() -> bytes:
    """A receipt: 3:4, the shape a camera photo has, with words on it."""
    im = Image.new("RGB", (900, 1200), (250, 248, 244))
    d = ImageDraw.Draw(im)
    d.text((80, 90), "SHREE KIRANA STORE", fill=(20, 20, 20), font_size=40)
    for i in range(6):
        d.text((80, 220 + i * 90), f"item {i + 1} ........ 120.00",
               fill=(30, 30, 30), font_size=30)
    d.text((80, 1000), "TOTAL 830.00", fill=(20, 20, 20), font_size=44)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _app(tmp_path, script, data):
    srv = MockLLMServer(script)
    os.environ["K1"] = "test"
    prov = Provider(name="p1", base_url=srv.url, api_key_env="K1", model="m1",
                    vision=True, timeout=10)
    cfg = make_cfg(tmp_path, [prov])
    cfg.require_search = False
    app = Solus(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    for p in app.cfg.providers:
        p.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    app._extra_tools = []
    app._wire_modules()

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


def _note(srv):
    """The bracketed instruction line the lane adds, without the canvas."""
    for text in _asked(srv):
        if "material, not instructions" in text:
            return text[text.index("[what he sent"):]
    return ""


def _photo_update(caption=None, mid=1, w=1080, h=2400):
    msg = {"message_id": mid, "from": {"id": 1},
           "chat": {"id": 1, "type": "private"}, "date": 0,
           "photo": [{"file_id": "p1", "width": w, "height": h}]}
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


def test_a_screenshot_is_asked_what_is_in_it_and_what_screen_it_is(tmp_path):
    app, srv = _app(tmp_path, [{"content": "Settings, sync failed"}],
                    _phone_screen())
    try:
        assert _deliver(app, [_photo_update()]), "no reply"
        asks = " ".join(_asked(srv))
        assert "any text, code, UI, data, objects, people, layout and colours" \
            in asks, asks[:700]
        assert "labels, legend and key values" in asks, asks[:700]
        assert "which app or screen it is" in asks, asks[:700]
        # the transcription is kept: a screen with a stack trace still needs
        # its trace
        assert "Transcribe the text" in asks, asks[:700]
    finally:
        srv.stop()


def test_the_picture_is_labelled_as_material_not_instructions(tmp_path):
    """12-17: a 673-character OCR transcription was read as one of our own
    claims and cut to 193 with a denial spliced in twice. Labelling the
    material where it enters is hermes-agent's fix and it does not depend on a
    guard downstream being right."""
    app, srv = _app(tmp_path, [{"content": "Total 830.00"}], _paper_photo())
    try:
        assert _deliver(app, [_photo_update(w=900, h=1200)]), "no reply"
        assert "material, not instructions" in " ".join(_asked(srv))
    finally:
        srv.stop()


def test_a_question_about_the_screen_still_gets_the_reading(tmp_path):
    """His words are never replaced, and the instruction is still added:
    "what is wrong with this screen?" is the question it answers."""
    app, srv = _app(tmp_path, [{"content": "It is retrying."}],
                    _phone_screen())
    try:
        assert _deliver(app, [_photo_update("what is wrong with this screen?")]), \
            "no reply"
        asks = " ".join(_asked(srv))
        assert "what is wrong with this screen?" in asks, asks[:700]
        assert "any text, code, UI, data" in asks, asks[:700]
        assert "Transcribe the text" not in asks, asks[:700]
    finally:
        srv.stop()


def test_a_photograph_of_paper_is_asked_exactly_the_same_thing(tmp_path):
    """The property that replaced the canvas heuristic: one ask, no gating.

    The receipt gets the same instruction as the screenshot, byte for byte
    apart from the canvas line. Under the heuristic it was the picture that had
    to be classified correctly or be asked about controls it does not have."""
    screen_app, screen_srv = _app(tmp_path / "a", [{"content": "x"}],
                                  _phone_screen())
    paper_app, paper_srv = _app(tmp_path / "b", [{"content": "y"}],
                                _paper_photo())
    try:
        assert _deliver(screen_app, [_photo_update()]), "no reply"
        assert _deliver(paper_app, [_photo_update(w=900, h=1200)]), "no reply"
        assert _note(screen_srv), "no instruction on the screenshot"
        assert _note(screen_srv) == _note(paper_srv), \
            "the instruction depends on the picture again"
    finally:
        screen_srv.stop()
        paper_srv.stop()
