"""Photos of a page become one PDF he can send on.

The pages go in in his order, corrected enough to read on paper, with a text
layer only where text was actually read; a page that could not be read stays
as its image and is named in the reply; a photo that is not a page is left out
and named too; and the reply says the page count, the size and where the file
went.
"""

import json
import re
import os

from test_core import make_app, run

from stick import photo_pdf
from stick.telegram import Telegram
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


async def _send_album(app, caption, names, mid=1, wait=40.0):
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
    # WAIT FOR THE REPLY, NOT FOR THE FLUSH (12-20). The album is merged by a
    # debounce task that takes itself off _album_tasks the moment it spawns the
    # turn, so "no album task pending" means the turn has STARTED, not that it
    # has answered - and the 0.05s that followed gave a three-page turn 50ms to
    # read every page, correct it and build the PDF. On a loaded runner it took
    # longer than that, the file was not in tg.sent when the test looked, and
    # two tests on main read that as "no PDF at all" (IndexError, no sentence).
    # The file is delivered before the summary line, so a text in tg.sent means
    # the document is there too.
    import asyncio
    deadline = asyncio.get_running_loop().time() + wait
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.1)
        if _texts(app):
            return


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _docs(app):
    return [b for k, b in app.tg.sent if k == "doc"]


def test_two_pages_become_one_pdf_in_order(tmp_path):
    # ONE CALL PER PAGE (12-17): two photos are two reads, so the script is
    # two replies - the album used to be one call with both pages in one
    # answer, and two dense pages exhausted the whole token budget there.
    app, srv = _wired(tmp_path, {"front": [
        {"content": json.dumps({"pages": [READ["pages"][0]],
                                "document": READ["document"]})},
        {"content": json.dumps({"pages": [READ["pages"][1]],
                                "document": READ["document"]})},
    ]})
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
    # THE WHOLE LINE, not two words of it (12-17): "KB" and "saved at" both
    # survive a rewording of the sentence around them, so the test stayed
    # green while the words he reads could change. The sentence's own text is
    # pinned here; the size comes from the product's formatter and the path
    # from the file that was actually written.
    assert re.fullmatch(
        r"Made rent-agreement\.pdf from 2 photos - 2 pages, \d+ KB, saved at "
        r".+\.\nPage 2: I couldn't read its text \(too dark to read\), so it "
        r"is the image alone\.", reply), reply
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
    app, srv = _wired(tmp_path, {"front": [
        {"content": json.dumps({"pages": [WITH_SHELF["pages"][0]],
                                "document": WITH_SHELF["document"]})},
        {"content": json.dumps({"pages": [WITH_SHELF["pages"][1]],
                                "document": WITH_SHELF["document"]})},
    ]})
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
    """Send as an album and wait inside the loop for a reply.

    The wait lives in _send_album now, so this is the same call under the name
    the tests that came later use; kept as a name rather than a second copy of
    the update-building above (12-20).
    """
    return await _send_album(app, caption, names, mid=mid, wait=wait)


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


def _page(n, text, readable=True, why=""):
    return {"content": json.dumps({"pages": [{
        "photo": 1, "is_document": True, "what": f"page {n}",
        "readable": readable, "text": text if readable else "",
        "why_not": why}], "document": "Rent Agreement"})}


def test_three_pages_come_back_in_the_order_they_were_sent(tmp_path):
    """One call per page means the provider never sees the album, so the order
    is the loop's job: page 3 must not land second because its read finished
    first."""
    app, srv = _wired(tmp_path, {"front": [
        _page(1, "PAGE ONE HEADING"), _page(2, "PAGE TWO BODY"),
        _page(3, "PAGE THREE SIGNATURE"),
    ]})
    run(_send_album(app, "scan these into a pdf",
                    ["page-1.jpg", "page-2.jpg", "page-1.jpg"]))
    pytest.importorskip("pypdf")
    from pypdf import PdfReader
    reader = PdfReader(_docs(app)[0])
    assert len(reader.pages) == 3
    got = [(p.extract_text() or "").strip() for p in reader.pages]
    assert "PAGE ONE" in got[0], got
    assert "PAGE TWO" in got[1], got
    assert "PAGE THREE" in got[2], got
    srv.stop()


def test_a_page_whose_read_comes_back_empty_does_not_lose_the_others(tmp_path):
    """Measured 12-17: a dense page at a small token cap returned HTTP 200 with
    content null and finish_reason "length" - nothing raised. The page that
    did that is named, and the pages around it still become the file."""
    app, srv = _wired(tmp_path, {"front": [
        _page(1, "PAGE ONE HEADING"),
        {"content": "The page is too blurry to read."},   # no JSON: unusable
        _page(3, "PAGE THREE SIGNATURE"),
    ]})
    run(_send_album(app, "scan these into a pdf",
                    ["page-1.jpg", "page-2.jpg", "page-1.jpg"]))
    pytest.importorskip("pypdf")
    from pypdf import PdfReader
    reader = PdfReader(_docs(app)[0])
    assert len(reader.pages) == 2, "the pages that came back are the file"
    reply = _texts(app)[-1]
    assert "Page 2: the read came back empty" in reply, reply
    assert "from 2 photos" in reply, reply
    srv.stop()


def test_an_empty_read_is_unusable_not_a_blank_page():
    """The shape measured 12-17: content null, finish_reason "length", HTTP
    200. Nothing raises, so the lane has to treat an empty answer as a page it
    did not get rather than as a page with no text on it."""
    assert photo_pdf.parse("") is None
    assert photo_pdf.parse("   \n  ") is None
    assert photo_pdf.parse("The page is too blurry to read.") is None
