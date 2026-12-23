"""A photo of a page becomes a file he can open and edit.

"put this in a doc", "make this a pdf", "type this up" - with a photo - is a
request for a file, not for a description of a picture. These tests drive the
real front door (a Telegram update batch through poll(), then handle()) with a
real photograph of a bill, and pin what comes back: a real .docx (or PDF)
named for the document, a table with the columns the page had, the line that
says it was read from a photo, an unreadable value left visibly marked instead
of guessed, and one reply that says what was made and how many words were read.
"""

import os
import re
import zipfile

from test_core import make_app, run, wait_for_text

from stick.telegram import Telegram

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
BILL = os.path.join(FIXTURES, "supplier-bill.jpg")

# what a vision model returns for this page: the bill's own table, and one
# value it could not read
PAGE = {
    "title": "Corner Cafe - Supplier Bill",
    "blocks": [
        {"type": "paragraph", "text": "Bill no. 2291    12 Mar 2026"},
        {"type": "table",
         "columns": ["Item", "Qty", "Rate", "Amount"],
         "rows": [["coffee beans", "2", "210", "420"],
                  ["milk", "5", "62", "310"],
                  ["cups", "50", "9", "450"],
                  ["Total", "", "", "1,180"]]},
        {"type": "paragraph", "text": "Received by: R. Kulkarni"},
        {"type": "paragraph", "text": "Stamp: [?1?9?]"},
    ],
    "unclear": ["[?1?9?]"],
}


def _wired(tmp_path, script):
    app, srv = make_app(tmp_path, script)
    for pr in app.cfg.providers:
        pr.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    app._extra_tools = []
    app._wire_modules()
    return app, srv


def _photo_update(mid=1, caption="put this in a doc", name="supplier-bill.jpg"):
    msg = {"message_id": mid, "from": {"id": 1},
           "chat": {"id": 1, "type": "private"}, "date": 0,
           "photo": [{"file_id": "p1", "width": 520, "height": 420}]}
    if caption:
        msg["caption"] = caption
    return {"update_id": mid, "message": msg}


async def _deliver(app, updates, files):
    tg = Telegram("x", allowed_users=[1])

    async def fake_post(method, **kw):
        return updates if method == "getUpdates" else True

    async def file_bytes(fid):
        return files[fid]

    tg._post = fake_post
    app.tg.file_bytes = file_bytes
    for item in await tg.poll():
        await app.handle(item)


def _bill_bytes():
    with open(BILL, "rb") as f:
        return f.read()


def _sent(app):
    return app.tg.sent


def _docx_text(path):
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    return xml, re.sub(r"<[^>]+>", "", xml)


def test_put_this_in_a_doc_returns_an_editable_file_named_for_it(tmp_path):
    app, srv = _wired(tmp_path, {"front": [{"content": __import__("json")
                                            .dumps(PAGE)}]})
    run(_deliver(app, [_photo_update()], {"p1": _bill_bytes()}))

    docs = [b for k, b in _sent(app) if k == "doc"]
    assert len(docs) == 1, _sent(app)
    path = docs[0]
    assert os.path.basename(path) == "corner-cafe-supplier-bill.docx", path
    xml, text = _docx_text(path)
    # a real table with the page's own columns, not a paragraph of numbers
    assert "<w:tbl>" in xml
    assert xml.count("<w:gridCol ") == 4
    for col in ("Item", "Qty", "Rate", "Amount"):
        assert col in text
    assert "coffee beans" in text and "1,180" in text
    # it says where it came from, and what it could not read
    assert "Read from a photo he sent." in text
    assert "transcription, not the original" in text
    assert "[?1?9?]" in text
    assert "Not read with confidence" in text
    srv.stop()


def test_the_reply_says_what_it_made_and_how_many_words(tmp_path):
    import json
    app, srv = _wired(tmp_path, {"front": [{"content": json.dumps(PAGE)}]})
    run(_deliver(app, [_photo_update()], {"p1": _bill_bytes()}))
    reply = [b for k, b in _sent(app) if k == "text"][-1]
    assert reply.startswith("Made corner-cafe-supplier-bill.docx from your "
                            "photo - ")
    words = int(re.search(r"- (\d+) words read", reply).group(1))
    assert words >= 20, reply
    assert "4 rows across 4 columns" in reply, reply
    assert "couldn't read marked [?like this?]" in reply, reply
    srv.stop()


def test_make_this_a_pdf_returns_a_pdf(tmp_path):
    import json
    app, srv = _wired(tmp_path, {"front": [{"content": json.dumps(PAGE)}]})
    run(_deliver(app, [_photo_update(caption="make this a pdf")],
                 {"p1": _bill_bytes()}))
    docs = [b for k, b in _sent(app) if k == "doc"]
    assert len(docs) == 1 and docs[0].endswith(".pdf"), _sent(app)
    with open(docs[0], "rb") as f:
        head = f.read(5)
    assert head == b"%PDF-"
    try:
        from pypdf import PdfReader
    except ImportError:
        PdfReader = None
    if PdfReader is not None:
        text = "\n".join((p.extract_text() or "")
                         for p in PdfReader(docs[0]).pages)
        assert "Read from a photo" in text
        assert "Amount" in text and "coffee beans" in text
    srv.stop()


def test_a_question_about_the_photo_is_not_a_document_ask(tmp_path):
    app, srv = _wired(tmp_path, {"front": [{"content": "It's a cafe bill."}]})
    run(_deliver(app, [_photo_update(caption="what does this say?")],
                 {"p1": _bill_bytes()}))
    assert not [b for k, b in _sent(app) if k == "doc"], _sent(app)
    assert [b for k, b in _sent(app) if k == "text"] == ["It's a cafe bill."]
    srv.stop()


def test_a_page_it_cannot_read_is_said_not_typed_from_imagination(tmp_path):
    app, srv = _wired(tmp_path, {"front": [{"content":
                                            "I can't make out this page."}]})
    run(_deliver(app, [_photo_update()], {"p1": _bill_bytes()}))
    assert not [b for k, b in _sent(app) if k == "doc"], _sent(app)
    reply = [b for k, b in _sent(app) if k == "text"][-1]
    assert "couldn't read that page well enough" in reply
    srv.stop()


async def _deliver_and_wait(app, updates, files):
    await _deliver(app, updates, files)
    return await wait_for_text(app)


def test_a_failed_read_says_so_and_promises_no_file(tmp_path):
    """The failure path, asserted on the failed call."""
    import httpx
    import json as _json
    app, srv = _wired(tmp_path, {"front": [{"content": _json.dumps(PAGE)}]})
    app.llm._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(500, text="boom")))
    try:
        assert run(_deliver_and_wait(app, [_photo_update()],
                                     {"p1": _bill_bytes()})), "no reply"
        texts = [b for k, b in _sent(app) if k == "text"]
        said = " ".join(texts).lower()
        assert "couldn't read" in said, said
        assert "saved at" not in said, said
        assert not [b for k, b in _sent(app) if k == "doc"]
    finally:
        srv.stop()


TIME_WORDS = re.compile(r"(?i)\b(in a few|in a moment|in a bit|minutes?|"
                        r"seconds?|soon|shortly)\b")


def _failure_reply(app, monkeypatch=None):
    import httpx
    import json as _json
    app.llm._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(500, text="boom")))
    assert run(_deliver_and_wait(app, [_photo_update()],
                                 {"p1": _bill_bytes()})), "no reply"
    return [b for k, b in _sent(app) if k == "text"][-1]


def test_the_failed_read_promises_no_time(tmp_path):
    """Path, not string (12-16): a provider failure on this lane must not tell
    him when to come back."""
    import json as _json
    app, srv = _wired(tmp_path, {"front": [{"content": _json.dumps(PAGE)}]})
    try:
        reply = _failure_reply(app)
        assert not TIME_WORDS.search(reply), reply
        assert "not your photo" in reply.lower(), reply
    finally:
        srv.stop()


def test_no_vision_provider_asks_for_the_text_and_promises_no_time(tmp_path):
    """The other branch of the same failure: nothing here can see."""
    import json as _json
    from stick.llm import NoVisionProvider
    app, srv = _wired(tmp_path, {"front": [{"content": _json.dumps(PAGE)}]})

    async def _no_eyes(*a, **k):
        raise NoVisionProvider()

    app.llm.chat = _no_eyes
    try:
        assert run(_deliver_and_wait(app, [_photo_update()],
                                     {"p1": _bill_bytes()})), "no reply"
        reply = [b for k, b in _sent(app) if k == "text"][-1]
        assert not TIME_WORDS.search(reply), reply
        assert "paste the text" in reply.lower(), reply
    finally:
        srv.stop()
