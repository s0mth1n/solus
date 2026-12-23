"""A real provider failure, through the real chain, in every vision lane.

The path tests in test_vision_surface.py raise the exception directly, so they
prove the routing inside receipt.py and nothing about the chain. This drives a
real Provider entry over real HTTP against a local server that fails the way
providers fail, and checks what reaches him:

  image_refused  400 on the request that carries the image
  timeout        the provider never answers (every attempt)
  prose          a 200 whose content is prose, not the JSON the lane asked for

Every attempt fails the same way. A one-step script lets the retry fall through
to the mock's default answer, which measures the mock and not the product -
that mistake produced a wrong reading once, on 12-16, and is why the scripts
here are four steps long.
"""
import asyncio
import io
import json
import os

import pytest
from PIL import Image, ImageDraw

from test_core import FakeTG, MockLLMServer, make_cfg, wait_for_text

from stick import receipt
from stick.agent import Stick
from stick.config import Provider
from stick.llm import LLM
from stick.store import Store

MODES = {
    "image_refused": [{"status": 400, "content": "image not supported"}] * 4,
    "timeout": [{"delay": 8.0, "content": "too late"}] * 4,
    "prose": [{"content": "This looks like a bill from a supplier, total "
                          "1180 rupees."}] * 4,
}


def _png() -> bytes:
    im = Image.new("RGB", (520, 700), "white")
    d = ImageDraw.Draw(im)
    d.text((30, 40), "CORNER CAFE - SUPPLIER BILL", fill="black", font_size=22)
    d.text((30, 100), "Total 1,180", fill="black", font_size=20)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _app(tmp_path, mode):
    srv = MockLLMServer(list(MODES[mode]))
    os.environ["K1"] = "test"
    prov = Provider(name="p1", base_url=srv.url, api_key_env="K1", model="m1",
                    vision=True, timeout=3, first_byte_timeout=3)
    cfg = make_cfg(tmp_path, [prov])
    cfg.require_search = False
    app = Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    for p in app.cfg.providers:
        p.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    app._extra_tools = []
    app._wire_modules()
    data = _png()

    async def file_bytes(fid):
        return data

    app.tg.file_bytes = file_bytes
    return app, srv


def _turn(app, text):
    async def go():
        await app._route({"photo_file_id": "p1", "text": text,
                          "message_id": 1})
        return await wait_for_text(app, wait=25.0)
    return asyncio.run(go())


def _texts(app):
    return [t for k, t in app.tg.sent if k == "text"]


@pytest.mark.parametrize("mode", ["image_refused", "timeout"])
def test_the_front_photo_turn_answers_a_chain_failure_with_the_shared_line(
        tmp_path, mode):
    """A timeout is the reader failing on a photo that was fine: the shared
    line. A 400 that says the request will never work is the model refusing
    the file, which is a different fact and now a different sentence (12-17):
    "I could not read that image" told him nothing he could act on."""
    app, srv = _app(tmp_path, mode)
    try:
        assert _turn(app, "what is this?"), "no reply"
        reply = _texts(app)[-1]
        if mode == "image_refused":
            assert reply == app._vision_refused_line(), reply
            assert "would not take the file" in reply, reply
        else:
            assert reply == app._vision_failed_line(), reply
    finally:
        srv.stop()


@pytest.mark.parametrize("mode", ["image_refused", "timeout"])
def test_the_doc_lane_answers_a_chain_failure_with_the_shared_line(
        tmp_path, mode):
    app, srv = _app(tmp_path, mode)
    try:
        assert _turn(app, "put this in a doc"), "no reply"
        reply = _texts(app)[-1]
        assert reply == app._vision_failed_line(), reply
        assert not [k for k, _b in app.tg.sent if k == "doc"], "made a file"
    finally:
        srv.stop()


@pytest.mark.parametrize("mode", ["image_refused", "timeout"])
def test_the_receipt_lane_answers_a_chain_failure_with_the_shared_line(
        tmp_path, mode):
    app, srv = _app(tmp_path, mode)
    try:
        rec = asyncio.run(receipt.read_bytes(app, _png()))
        said = receipt.report(rec)
        assert said == app._vision_failed_line(), said
    finally:
        srv.stop()


def test_a_prose_answer_to_a_question_is_his_answer(tmp_path):
    """DECIDED, not missed (12-16): the front lane keeps the model's prose.

    The doc and receipt lanes ask for JSON and treat prose as a failure to
    parse, because they must produce a file or a verdict. The front lane asks
    a question about a photo, and prose IS the answer to a question - turning
    it into "I couldn't read that image" would refuse a reply that was fine.
    This test pins that difference so the next reader knows the asymmetry was
    chosen: prose is an answer here, and a parse failure there.
    """
    app, srv = _app(tmp_path, "prose")
    try:
        assert _turn(app, "what is this?"), "no reply"
        reply = _texts(app)[-1]
        assert "bill from a supplier" in reply, reply
        assert reply != app._vision_failed_line(), reply
    finally:
        srv.stop()


def test_a_prose_answer_is_not_typed_up_as_a_document(tmp_path):
    """A real model that answers in prose instead of JSON must not become a
    file, and the line says what it could not do."""
    app, srv = _app(tmp_path, "prose")
    try:
        assert _turn(app, "put this in a doc"), "no reply"
        reply = _texts(app)[-1]
        assert "couldn't read that page well enough" in reply, reply
        assert not [k for k, _b in app.tg.sent if k == "doc"], "made a file"
    finally:
        srv.stop()


def test_a_prose_answer_is_not_a_receipt(tmp_path):
    app, srv = _app(tmp_path, "prose")
    try:
        rec = asyncio.run(receipt.read_bytes(app, _png()))
        said = receipt.report(rec)
        assert said.startswith("I could not read this as a receipt:"), said
        assert "not come back as JSON" in said, said
    finally:
        srv.stop()
