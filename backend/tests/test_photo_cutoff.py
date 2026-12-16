"""A page that runs past the edge of the photo is named, not passed off as whole.

Ported from pagescan (7RPlus-GmbH/pagescan, src/pagescan/edges.py @ 0baa2d62):
a page is found by its paper mask - bright, low-saturation pixels, S<100 and
V>100 in HSV - and pagescan reports how much of the image that mask covers.
We take the mask and ask the other question: does it reach an edge of the
photo? If it does, the page continues past the frame and part of it was never
photographed, so the reply has to say so.

Measured on three framings of one bill before this was written: whole page on a
desk 0.307 coverage and no edge; page off the bottom 0.367 and the bottom edge;
page filling the frame 0.976 and all four edges.
"""

import io
import json
import os

from PIL import Image, ImageDraw

from test_core import make_app, run, wait_for_text

from solus import photo_doc
from solus.telegram import Telegram

PAGE = {
    "title": "Corner Cafe - Supplier Bill",
    "blocks": [{"type": "paragraph", "text": "Bill no. 2291"}],
    "unclear": [],
}
DESK = (58, 47, 40)


def _page(w=520, h=420) -> Image.Image:
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    d.text((20, 20), "CORNER CAFE - SUPPLIER BILL", fill="black", font_size=22)
    d.text((20, 80), "Bill no. 2291   12 Mar 2026", fill="black", font_size=16)
    return im


def _jpeg(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def _whole_page_in_frame() -> bytes:
    """The page sits on a desk with room on every side."""
    canvas = Image.new("RGB", (900, 1100), DESK)
    canvas.paste(_page(), (190, 340))
    return _jpeg(canvas)


def _page_off_the_bottom() -> bytes:
    """The page continues past the bottom edge of the photo."""
    canvas = Image.new("RGB", (900, 1100), DESK)
    canvas.paste(_page(), (190, 700))
    return _jpeg(canvas)


def _wired(tmp_path, script):
    app, srv = make_app(tmp_path, script)
    for pr in app.cfg.providers:
        pr.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    app._extra_tools = []
    app._wire_modules()
    return app, srv


async def _deliver(app, data):
    tg = Telegram("x", allowed_users=[1])
    updates = [{"update_id": 1, "message": {
        "message_id": 1, "from": {"id": 1},
        "chat": {"id": 1, "type": "private"}, "date": 0,
        "caption": "put this in a doc",
        "photo": [{"file_id": "p1", "width": 900, "height": 1100}]}}]

    async def fake_post(method, **kw):
        return updates if method == "getUpdates" else True

    async def file_bytes(fid):
        return data

    tg._post = fake_post
    app.tg.file_bytes = file_bytes
    for item in await tg.poll():
        await app._route(item)


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_whole_page_in_frame_names_no_edge():
    assert photo_doc.paper_edges(_whole_page_in_frame()) == ()


def test_a_page_off_the_bottom_names_the_bottom():
    assert photo_doc.paper_edges(_page_off_the_bottom()) == ("bottom",)


def test_a_page_filling_the_frame_names_every_edge():
    assert photo_doc.paper_edges(_jpeg(_page())) == (
        "top", "right", "bottom", "left")


def test_a_file_that_is_not_an_image_names_nothing():
    assert photo_doc.paper_edges(b"not an image at all") == ()


def test_the_line_says_which_edge_and_what_to_do():
    line = photo_doc.cut_off_line(("bottom",))
    assert "runs past the bottom edge" in line
    assert "whole page in view" in line
    assert photo_doc.cut_off_line(()) == ""


def test_the_turn_says_the_page_runs_past_the_edge(tmp_path):
    app, srv = _wired(tmp_path, {"front": [{"content": json.dumps(PAGE)}]})

    async def go():
        await _deliver(app, _page_off_the_bottom())
        return await wait_for_text(app)

    try:
        assert run(go()), "no reply"
        reply = _texts(app)[-1]
        assert "runs past the bottom edge" in reply, reply
        assert [b for k, b in app.tg.sent if k == "doc"], "no file made"
    finally:
        srv.stop()


def test_the_turn_stays_quiet_when_the_page_is_whole(tmp_path):
    app, srv = _wired(tmp_path, {"front": [{"content": json.dumps(PAGE)}]})

    async def go():
        await _deliver(app, _whole_page_in_frame())
        return await wait_for_text(app)

    try:
        assert run(go()), "no reply"
        reply = _texts(app)[-1]
        assert "runs past" not in reply, reply
    finally:
        srv.stop()


def test_a_page_filling_the_whole_photo_is_not_called_cut_off():
    """All four sides paper is a perfect capture or a screenshot, not proof
    that something was cut - so it says nothing."""
    assert photo_doc.paper_edges(_jpeg(_page())) == (
        "top", "right", "bottom", "left")
    assert photo_doc.cut_off_sides(_jpeg(_page())) == ()


def _too_close(text_at="bottom") -> bytes:
    """A page photographed from too close: paper fills the frame, and a line
    of text runs off the named edge."""
    im = _page()
    d = ImageDraw.Draw(im)
    if text_at == "bottom":
        d.text((40, 420 - 8), "Total 1,180", fill="black", font_size=26)
    else:
        d.text((-14, 200), "Received by: R. Kulkarni", fill="black",
               font_size=20)
    return _jpeg(im)


def test_a_page_photographed_too_close_names_the_edge_the_text_runs_off():
    """The case the paper mask cannot see: paper on every border, ink on one."""
    bottom = _too_close("bottom")
    assert photo_doc.paper_edges(bottom) == (
        "top", "right", "bottom", "left")
    assert photo_doc.cut_off_sides(bottom) == ("bottom",)
    left = _too_close("left")
    assert photo_doc.cut_off_sides(left) == ("left",)


def test_a_dark_desk_is_not_ink():
    """The first version of the ink signal counted any dark border pixel and
    fired on the desk in this case. Ink has to sit on paper."""
    whole = _whole_page_in_frame()
    assert photo_doc.paper_edges(whole) == ()
    assert photo_doc.ink_edges(whole) == ()
    assert photo_doc.cut_off_sides(whole) == ()


def test_the_turn_names_the_edge_when_the_page_is_too_close(tmp_path):
    app, srv = _wired(tmp_path, {"front": [{"content": json.dumps(PAGE)}]})

    async def go():
        await _deliver(app, _too_close("bottom"))
        return await wait_for_text(app)

    try:
        assert run(go()), "no reply"
        reply = _texts(app)[-1]
        assert "runs past the bottom edge" in reply, reply
        assert [b for k, b in app.tg.sent if k == "doc"], "no file made"
    finally:
        srv.stop()
