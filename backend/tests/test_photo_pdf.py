"""Photos of a page become one PDF he can send on.

The pages go in in his order, corrected enough to read on paper, with a text
layer only where text was actually read; a page that could not be read stays
as its image and is named in the reply; a photo that is not a page is left out
and named too; and the reply says the page count, the size and where the file
went.
"""

import json
import os

from test_core import make_app, run

from solus import photo_pdf
from solus.telegram import Telegram
import pytest

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")

READ = {
    "pages": [
        {"photo": 1, "is_document": True, "what": "rent agreement page",
         "readable": True,
         "text": "RENT AGREEMENT - PAGE 1\nRent: 18,500 per month\n"
                 "Signed: R. Kulkarni",
         "why_not": ""},
        {"photo": 2, "is_document": True, "what": "rent agreement page",
         "readable": False, "text": "",
         "why_not": "too dark to read"},
    ],
    # the model names the page it read first; the file must not inherit it
    "document": "Rent Agreement - page 1",
}

WITH_SHELF = {
    "pages": [
        {"photo": 1, "is_document": True, "what": "rent agreement page",
         "readable": True, "text": "RENT AGREEMENT - PAGE 1", "why_not": ""},
        {"photo": 2, "is_document": False, "what": "a shelf of bottles",
         "readable": False, "text": "", "why_not": "not a document"},
    ],
    "document": "Rent Agreement",
}

NONE_A_PAGE = {
    "pages": [{"photo": 1, "is_document": False, "what": "a shelf",
               "readable": False, "text": "", "why_not": "not a document"}],
    "document": "",
}


def _wired(tmp_path, script):
    app, srv = make_app(tmp_path, script)
    for pr in app.cfg.providers:
        pr.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    app._extra_tools = []
    app._wire_modules()
    return app, srv


def _bytes(name):
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


async def _send_album(app, caption, names, mid=1):
    tg = Telegram("x", allowed_users=[1])
    updates = []
    for i, name in enumerate(names):
        updates.append({"update_id": mid + i, "message": {
            "message_id": mid + i, "from": {"id": 1},
            "chat": {"id": 1, "type": "private"}, "date": 0,
            "media_group_id": "g1", "caption": caption if i == 0 else "",
            "photo": [{"file_id": name, "width": 620, "height": 840}]}})

    async def fake_post(method, **kw):
        return updates if method == "getUpdates" else True

    async def file_bytes(fid):
        return _bytes(fid)

    tg._post = fake_post
    app.tg.file_bytes = file_bytes
    for item in await tg.poll():
        await app._route(item)
    import asyncio
    for _ in range(80):
        await asyncio.sleep(0.05)
        if not [t for t in app._album_tasks.values() if not t.done()]:
            break
    await asyncio.sleep(0.05)


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _docs(app):
    return [b for k, b in app.tg.sent if k == "doc"]


def test_two_pages_become_one_pdf_in_order(tmp_path):
    app, srv = _wired(tmp_path, {"front": [{"content": json.dumps(READ)}]})
    run(_send_album(app, "scan these into a pdf", ["page-1.jpg",
                                                   "page-2.jpg"]))
    docs = _docs(app)
    assert len(docs) == 1, _texts(app)
    path = docs[0]
    assert path.endswith(".pdf")
    assert os.path.basename(path) == "rent-agreement.pdf"
    pytest.importorskip("pypdf")
    from pypdf import PdfReader
    reader = PdfReader(path)
    assert len(reader.pages) == 2                 # one page per photo
    text = "\n".join((p.extract_text() or "") for p in reader.pages)
    assert "RENT AGREEMENT" in text               # the text that was read
    reply = _texts(app)[-1]
    assert "Made rent-agreement.pdf from 2 photos - 2 pages" in reply
    assert "KB" in reply and "saved at" in reply
    assert "Page 2: I couldn't read its text (too dark to read)" in reply
    srv.stop()


def test_the_page_is_straightened_cropped_and_not_washed_out(tmp_path):
    from PIL import Image
    src = os.path.join(FIXTURES, "page-2.jpg")
    out = str(tmp_path / "fixed.jpg")
    got = photo_pdf.correct(src, out)
    assert got["corrected"] is True
    assert abs(got["angle"]) >= 2.0, got        # the 4.5 degree skew found
    fixed = Image.open(out)
    original = Image.open(src)
    # straightened: what is left of the skew is under a degree
    assert abs(photo_pdf._estimate_skew(fixed.convert("L"))) <= 1.0
    # cropped: the desk and the blank page are gone, the writing is not
    assert fixed.width * fixed.height < original.width * original.height
    gray = fixed.convert("L")
    mask = photo_pdf._ink_mask(gray)
    assert mask is not None
    box = mask.getbbox()
    coverage = ((box[2] - box[0]) * (box[3] - box[1])) / (fixed.width *
                                                          fixed.height)
    assert coverage > 0.6, coverage
    mean = sum(gray.histogram()[i] * i for i in range(256)) \
        / (fixed.width * fixed.height)
    assert 60 < mean < 245, mean                # legible, not blown out


def test_a_photo_that_is_not_a_page_is_left_out_and_named(tmp_path):
    app, srv = _wired(tmp_path, {"front": [{"content":
                                            json.dumps(WITH_SHELF)}]})
    run(_send_album(app, "scan these into a pdf", ["page-1.jpg",
                                                   "not-a-page.jpg"]))
    pytest.importorskip("pypdf")
    from pypdf import PdfReader
    reader = PdfReader(_docs(app)[0])
    assert len(reader.pages) == 1
    reply = _texts(app)[-1]
    assert "from 1 photo" in reply
    assert "Photo 2 looks like a shelf of bottles, not a page, so I left it " \
           "out." in reply
    srv.stop()


def test_when_nothing_is_a_page_it_says_so(tmp_path):
    app, srv = _wired(tmp_path, {"front": [{"content":
                                            json.dumps(NONE_A_PAGE)}]})
    run(_send_album(app, "scan this into a pdf", ["not-a-page.jpg"]))
    assert not _docs(app)
    assert "None of those look like a page" in _texts(app)[-1]
    srv.stop()


async def _send_album_until_text(app, caption, names, mid=1, wait=40.0):
    """Send as an album and wait inside the loop for a reply."""
    import asyncio
    tg = Telegram("x", allowed_users=[1])
    updates = []
    for i, name in enumerate(names):
        updates.append({"update_id": mid + i, "message": {
            "message_id": mid + i, "from": {"id": 1},
            "chat": {"id": 1, "type": "private"}, "date": 0,
            "media_group_id": "g1", "caption": caption if i == 0 else "",
            "photo": [{"file_id": name, "width": 620, "height": 840}]}})

    async def fake_post(method, **kw):
        return updates if method == "getUpdates" else True

    async def file_bytes(fid):
        return _bytes(fid)

    tg._post = fake_post
    app.tg.file_bytes = file_bytes
    for item in await tg.poll():
        await app._route(item)
    deadline = asyncio.get_running_loop().time() + wait
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.2)
        if _texts(app):
            return


def test_a_failed_read_says_so_and_promises_no_file(tmp_path):
    """The failure path, asserted on the failed call.

    With the vision call forced to 500 the read cannot succeed, so the reply
    must be the honest line and must not promise or report a file. Main's
    version answered "Building that now" and then sent nothing (12-16).
    """
    import httpx
    app, srv = _wired(tmp_path, {"front": [{"content": json.dumps(READ)}]})
    app.llm._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(500, text="boom")))
    try:
        run(_send_album_until_text(app, "scan this into a pdf",
                                   ["page-1.jpg"]))
        said = " ".join(_texts(app)).lower()
        assert said, "no reply at all on a failed read"
        assert "couldn't read" in said, said
        assert "building that now" not in said, said
        assert "saved at" not in said, said
        assert not _docs(app), _docs(app)
    finally:
        srv.stop()
