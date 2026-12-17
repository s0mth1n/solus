"""The input boundary: a photo that cannot be read says why, in every lane.

Measured 12-16 through the real front door, front lane and photo-document lane:

  a 6000x4000 PNG (564 KB)      accepted, document made
  a 3.8 MB JPEG                 accepted
  a 16.3 MB JPEG                "it's 16.3 MB and the most I can send is 12 MB.
                                Send a smaller copy and I'll look at that."
  a HEIC header                 "it's an iPhone HEIC photo and I can only send
                                JPEG or PNG to the model. Send it as a JPEG..."
  a zero-byte file              "the file arrived empty. Send it again..."
  a text file                   "it isn't a picture (it looks like a text file).
                                If it has words in it, send the file itself..."

Every one of those is a refusal that names the reason. None crashed, none was
silent, and none fell through to a generic failure - which is what this file
pins, so a change to the caps or the sniffing cannot quietly turn one into a
generic line.

It also pins the false alarm that measurement found: on a photograph of nothing
in particular, the cut-off check saw scattered bright pixels as paper and told
him the page ran past all four edges. A page has to cover at least 15% of the
photo (pagescan's own floor) before the cut-off line is allowed to speak.
"""
import io
import json
import os
import random

import pytest
from PIL import Image, ImageDraw

from test_core import FakeTG, MockLLMServer, make_cfg, wait_for_text

from solus import photo_doc
from solus.agent import Solus
from solus.config import Provider
from solus.llm import LLM
from solus.store import Store

DOC = {"title": "Bill", "blocks": [{"type": "paragraph", "text": "Total 1"}],
       "unclear": []}


def _big_png() -> bytes:
    im = Image.new("RGB", (6000, 4000), "white")
    d = ImageDraw.Draw(im)
    for i in range(40):
        d.text((40, 40 + i * 60), "CORNER CAFE - SUPPLIER BILL", fill="black",
               font_size=40)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _per_pixel_noise(w, h, quality=95) -> bytes:
    """Pure noise: compresses badly, and is the fixture the fill floor failed
    on (0.67 fill, above any floor a page also passes)."""
    im = Image.frombytes("RGB", (w, h), os.urandom(w * h * 3))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def _noisy_jpeg(w=2400, h=1800, quality=95) -> bytes:
    im = Image.new("RGB", (w, h))
    px = im.load()
    random.seed(7)
    for y in range(0, h, 8):
        for x in range(0, w, 8):
            c = (random.randint(0, 255), random.randint(0, 255),
                 random.randint(0, 255))
            for dy in range(8):
                for dyx in range(8):
                    if y + dy < h and x + dyx < w:
                        px[x + dyx, y + dy] = c
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def _heic() -> bytes:
    return (b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic"
            + b"\x00" * 4000)


def _app(tmp_path):
    srv = MockLLMServer({"front": [{"content": json.dumps(DOC)}] * 6,
                         "quick": [{"content": "ok"}] * 4})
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
    return app, srv


def _turn(tmp_path, data, text="what is this?"):
    app, srv = _app(tmp_path)

    async def file_bytes(fid):
        return data

    app.tg.file_bytes = file_bytes

    async def go():
        await app._route({"photo_file_id": "p1", "text": text,
                          "message_id": 1})
        return await wait_for_text(app, wait=25.0)

    import asyncio
    got = asyncio.run(go())
    texts = [t for k, t in app.tg.sent if k == "text"]
    srv.stop()
    return got, (texts[-1] if texts else ""), app


def _turn_with_server(tmp_path, data, text="what is this?"):
    """_turn, but the mock provider is returned instead of stopped, for a test
    that has to look at what actually reached it."""
    app, srv = _app(tmp_path)

    async def file_bytes(fid):
        return data

    app.tg.file_bytes = file_bytes

    async def go():
        await app._route({"photo_file_id": "p1", "text": text,
                          "message_id": 1})
        return await wait_for_text(app, wait=25.0)

    import asyncio
    got = asyncio.run(go())
    texts = [t for k, t in app.tg.sent if k == "text"]
    return got, (texts[-1] if texts else ""), app, srv


def test_a_very_large_image_is_accepted(tmp_path):
    got, reply, _app_ = _turn(tmp_path, _big_png())
    assert got, "no reply"
    assert "can't read that image" not in reply, reply


def _random_rgb(w, h, quality=95) -> bytes:
    """Per-pixel noise: compresses badly, which is how a phone photo of a
    textured page gets big."""
    im = Image.frombytes("RGB", (w, h), os.urandom(w * h * 3))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def test_a_23_mb_picture_is_shrunk_and_sent(tmp_path):
    """THIS ASSERTION USED TO PIN THE DEFECT (12-17). A 23 MB picture was
    refused with "12 MB" - our own gate, under the provider's measured
    26,214,400 bytes, for a file _shrink brings under a megabyte. It is sent
    now, and the refusal that survives is the provider's own ceiling, pinned
    in tests/test_vision.py and tests/test_vision_big.py.

    IT ASSERTS THE PROVIDER WAS REACHED, like its 13 MB twin: a reply alone
    cannot tell "sent" from "answered without the picture", and a refusal that
    returns a sentence is still a reply."""
    data = _random_rgb(3200, 2400, 100)
    assert len(data) > 12 * 1024 * 1024, len(data)
    got, reply, _app_, srv = _turn_with_server(tmp_path, data)
    assert got, "no reply"
    assert "can't read that image" not in reply, reply
    assert "12 MB" not in reply, reply
    assert srv.requests, "the picture never reached the provider"


def test_a_heic_names_the_format_and_the_way_round(tmp_path):
    got, reply, _app_ = _turn(tmp_path, _heic())
    assert got, "no reply"
    assert "HEIC" in reply, reply
    assert "JPEG" in reply, reply


def test_a_zero_byte_file_says_it_arrived_empty(tmp_path):
    got, reply, _app_ = _turn(tmp_path, b"")
    assert got, "no reply"
    assert "empty" in reply.lower(), reply


def test_a_text_file_is_not_a_picture(tmp_path):
    got, reply, _app_ = _turn(tmp_path, b"hello, this is a text file\n")
    assert got, "no reply"
    assert "isn't a picture" in reply, reply


def test_a_photograph_with_no_page_gets_no_cut_off_warning(tmp_path):
    """The false alarm the boundary measurement found: scattered bright pixels
    are not a page, so the cut-off line must stay quiet."""
    data = _noisy_jpeg(1200, 900, 90)
    got, reply, _app_ = _turn(tmp_path, data, text="put this in a doc")
    assert got, "no reply"
    assert "runs past" not in reply, reply


def _strip_on_desk(width_fraction, cut_bottom=True, h=1200, w=900):
    """A long receipt on a dark desk: narrow, and cut off at the bottom."""
    desk = Image.new("RGB", (w, h), (58, 47, 40))
    page_w = int(w * width_fraction)
    top = 150
    bottom = h + 200 if cut_bottom else h - 150
    d = ImageDraw.Draw(desk)
    d.rectangle([(w - page_w) // 2, top, (w + page_w) // 2, bottom],
                fill="white")
    buf = io.BytesIO()
    desk.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def test_the_solidity_numbers_are_pinned():
    """The gate's finding: the run requirement could go from 30% to 5% with
    every test still green, so the lower side was unpinned. The numbers are
    part of the contract now."""
    assert photo_doc.PAPER_FILL_MIN == 0.55
    assert photo_doc.PAPER_MIN_BOX == 0.02


@pytest.mark.parametrize("fraction", [0.18, 0.25, 0.31, 0.6, 0.95])
def test_a_narrow_page_cut_off_at_the_bottom_still_warns(fraction):
    """Measured against the FRAME, a long receipt (18-25% of the width) got no
    warning at all while pristine main warned - the false negative the gate
    found. The statistic is now relative to the page's own box."""
    data = _strip_on_desk(fraction)
    assert "bottom" in photo_doc.cut_off_sides(data), fraction


@pytest.mark.parametrize("fraction", [0.18, 0.6])
def test_a_narrow_page_wholly_in_frame_does_not_warn(fraction):
    data = _strip_on_desk(fraction, cut_bottom=False)
    assert photo_doc.cut_off_sides(data) == (), fraction


@pytest.mark.parametrize("w,h", [(600, 450), (1200, 900), (2400, 1800),
                                  (4000, 3000)])
def test_pure_noise_reports_no_edges_at_any_size(w, h):
    """The gate's finding: the fill floor did not separate a photograph from a
    page - per-pixel noise measured 0.67 fill at every one of these sizes and
    fired all four edges. Flatness does separate them."""
    assert photo_doc.paper_edges(_per_pixel_noise(w, h)) == ()


@pytest.mark.parametrize("w,h", [(600, 450), (1200, 900)])
def test_block_noise_reports_no_edges(w, h):
    assert photo_doc.paper_edges(_noisy_jpeg(w, h, 90)) == ()


def test_the_flatness_numbers_are_pinned():
    assert photo_doc.PAPER_FLAT_MAX == 12
    assert photo_doc.PAPER_FILL_MIN == 0.55
    assert photo_doc.PAPER_MIN_BOX == 0.02
