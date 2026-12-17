"""A screenshot is read as a screen, not only as its words.

Measured 12-16 and recorded in test_screenshot_read.py: the ask became
transcription-first because the pixels do not survive the turn, so a follow-up
("what was the reference?") had nothing to read. That answers what the words on
the screen say. It does not answer what he is actually asking when he sends a
screenshot, which is what is wrong with the screen: which app or screen it is,
what controls and state are visible, and what the selected item, dialog or
error means.

So the note now carries a second instruction, gated on the canvas saying the
picture is a screen (vision.is_screen). The gate is the part that can go wrong
in a way he would feel: a photograph of a paper bill asked about its greyed-out
buttons is a worse answer than no instruction at all.

The fixtures here are rendered with Pillow at realistic sizes rather than
photographed, so the test reasons about a canvas it chose: a 1080x2400 phone
screen with a sync dialog over a settings list, and a 900x1200 photograph of
paper that must not be read as a screen.
"""
import io
import os

from PIL import Image, ImageDraw

from test_core import FakeTG, MockLLMServer, make_cfg, run, wait_for_text

from solus import vision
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
    # the dialog
    d.rectangle((90, 900, 990, 1500), fill=(32, 32, 36), outline=(80, 80, 86),
                width=3)
    d.text((140, 950), "Sync failed", fill=(240, 240, 240), font_size=44)
    d.text((140, 1040), "Could not reach the server.", fill=(200, 200, 200),
           font_size=32)
    d.text((140, 1090), "Error 4021 - retrying in 30s", fill=(235, 140, 140),
           font_size=32)
    # Retry is greyed out, Cancel is live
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


# The canvas test decides which photos get the screen instruction, so it is
# pinned on its own, at the sizes it has to get right.
def test_the_canvas_says_screen_for_a_phone_and_a_desktop_window():
    assert vision.is_screen(1080, 2400), "a modern phone screen"
    assert vision.is_screen(2400, 1080), "the same screen sideways"
    assert vision.is_screen(1080, 1920), "9:16 by ratio, not a listed canvas"
    assert vision.is_screen(1920, 1080), "a desktop window"
    assert vision.is_screen(1280, 720), "a 16:9 capture"


def test_the_canvas_says_not_a_screen_for_a_photograph_of_paper():
    assert not vision.is_screen(900, 1200), "3:4 portrait, a camera photo"
    assert not vision.is_screen(1200, 900), "3:4 landscape"
    assert not vision.is_screen(3000, 2000), "3:2"
    assert not vision.is_screen(4000, 3000), "4:3"
    assert not vision.is_screen(1080, 720), "the 3:2-ish shape of a photo crop"


def test_the_fixture_is_a_phone_screen_and_the_receipt_is_not():
    """Guards the two fixtures below: if either stops being the shape the test
    assumes, the tests that use it would pass for the wrong reason."""
    assert vision.sniff(_phone_screen())["width"] == 1080
    assert vision.is_screen(1080, 2400)
    assert vision.sniff(_paper_photo())["height"] == 1200
    assert not vision.is_screen(900, 1200)


def test_a_bare_screenshot_is_asked_what_screen_it_is(tmp_path):
    app, srv = _app(tmp_path, [{"content": "Settings, sync failed"}],
                    _phone_screen())
    try:
        assert _deliver(app, [_photo_update()]), "no reply"
        asks = " ".join(_asked(srv))
        assert "screenshot of a screen" in asks, asks[:600]
        assert "which app or screen" in asks, asks[:600]
        assert "what controls and what state are visible" in asks, asks[:600]
        assert "dialog or error means" in asks, asks[:600]
        # the transcription is kept: a screen with a stack trace still needs
        # its trace
        assert "Transcribe the text" in asks, asks[:600]
    finally:
        srv.stop()


def test_a_question_about_the_screen_still_gets_the_screen_read(tmp_path):
    """His words are never replaced, and the second half is still added:
    "what is wrong with this screen?" is the question the screen reading
    answers."""
    app, srv = _app(tmp_path, [{"content": "It is retrying."}],
                    _phone_screen())
    try:
        assert _deliver(app, [_photo_update("what is wrong with this screen?")]), \
            "no reply"
        asks = " ".join(_asked(srv))
        assert "what is wrong with this screen?" in asks, asks[:600]
        assert "which app or screen" in asks, asks[:600]
        assert "Transcribe the text" not in asks, asks[:600]
    finally:
        srv.stop()


def test_a_photograph_of_paper_is_not_asked_about_controls(tmp_path):
    app, srv = _app(tmp_path, [{"content": "Total 830.00"}], _paper_photo())
    try:
        assert _deliver(app, [_photo_update(w=900, h=1200)]), "no reply"
        asks = " ".join(_asked(srv))
        assert "screenshot of a screen" not in asks, asks[:600]
        assert "what controls and what state" not in asks, asks[:600]
        # and the receipt still gets the transcription-first ask
        assert "Transcribe the text" in asks, asks[:600]
    finally:
        srv.stop()
