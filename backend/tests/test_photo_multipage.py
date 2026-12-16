"""A multi-page album where one page fails: the file names its own gap.

Measured live 12-16 before this was written: three photos in one album - page 1
legible, page 2 near-blank, page 3 legible - with "put this in a doc" produced
a one-page file named "rent-agreement-page-1.docx", a reply of "90 words read",
and no mention of either missing page. Page 3 was legible and was dropped.

The lane sent every image in one call under a prompt that asks for ONE
document, so the model returned one page and the lane accepted it. Now every
page gets its own read, the blocks carry the page they came from (ported from
unstructured, Unstructured-IO/unstructured, unstructured/partition/pdf.py
lines 586-590: the element builder inside `enumerate(..., start=...)` with
page_number in the metadata), and the pages that failed are named in the file
and in the reply.
"""

import json

from test_core import run, wait_for_text
from test_photo_to_doc import PAGE, _bill_bytes, _deliver, _sent, _wired

from solus.telegram import Telegram

PAGE_THREE = {
    "title": "Rent Agreement",
    "blocks": [{"type": "paragraph", "text": "Signed on page three."}],
    "unclear": [],
}


def _album_update(mid, caption, fid):
    msg = {"message_id": mid, "from": {"id": 1},
           "chat": {"id": 1, "type": "private"}, "date": 0,
           "media_group_id": "g1",
           "photo": [{"file_id": fid, "width": 520, "height": 420}]}
    if caption:
        msg["caption"] = caption
    return {"update_id": mid, "message": msg}


async def _album(app, files, caption="put this in a doc"):
    """An album arrives as a media group through poll(), which is where the
    product merges the frames into one item with photo_file_ids."""
    updates = [_album_update(i + 1, caption if i == 0 else "", fid)
               for i, fid in enumerate(files)]

    async def fake_post(method, **kw):
        return updates if method == "getUpdates" else True

    async def file_bytes(fid):
        return _bill_bytes()

    tg = Telegram("x", allowed_users=[1])
    tg._post = fake_post
    app.tg.file_bytes = file_bytes
    for item in await tg.poll():
        await app._route(item)
    # the album is merged by a debounce task: wait for it before reading the
    # result, the way test_photo_pdf does
    import asyncio
    for _ in range(80):
        await asyncio.sleep(0.05)
        if not [t for t in app._album_tasks.values() if not t.done()]:
            break
    await asyncio.sleep(0.05)
    return await wait_for_text(app)


def _texts(app):
    return [b for k, b in _sent(app) if k == "text"]


def _docs(app):
    return [b for k, b in _sent(app) if k == "doc"]


def _docx(path):
    import re
    import zipfile
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", xml))


def test_the_middle_page_failing_is_named_in_the_reply(tmp_path):
    app, srv = _wired(tmp_path, {"front": [
        {"content": json.dumps(PAGE)},
        {"content": "I can't make out this page."},          # page 2 fails
        {"content": json.dumps(PAGE_THREE)},
    ]})
    try:
        assert run(_album(app, ["p1", "p2", "p3"])), "no reply"
        reply = _texts(app)[-1]
        assert "Page 2" in reply, reply
        assert "couldn't read it" in reply, reply
        assert "not in the file" in reply, reply
        # the pages that did read are named
        assert "1" in reply and "3" in reply, reply
    finally:
        srv.stop()


def test_the_file_says_it_is_multi_page_and_names_the_gap(tmp_path):
    app, srv = _wired(tmp_path, {"front": [
        {"content": json.dumps(PAGE)},
        {"content": "I can't make out this page."},
        {"content": json.dumps(PAGE_THREE)},
    ]})
    try:
        assert run(_album(app, ["p1", "p2", "p3"])), "no reply"
        docs = _docs(app)
        assert len(docs) == 1, docs
        name = docs[0].rsplit("/", 1)[-1]
        assert "-page-1" not in name, name        # the old misleading name
        assert "2-pages" in name, name            # two pages were read
        body = _docx(docs[0])
        assert "Signed on page three." in body     # the legible page survived
        assert "Page 2 could not be read" in body  # the gap is in the file
    finally:
        srv.stop()


def test_every_page_read_is_in_the_file_in_order(tmp_path):
    app, srv = _wired(tmp_path, {"front": [
        {"content": json.dumps(PAGE)},
        {"content": json.dumps(PAGE_THREE)},
    ]})
    try:
        assert run(_album(app, ["p1", "p2"])), "no reply"
        docs = _docs(app)
        assert len(docs) == 1, docs
        body = _docx(docs[0])
        assert body.index("Page 1") < body.index("Page 2"), body[:400]
        assert "Page 1" in body and "Page 2" in body
    finally:
        srv.stop()


def test_one_photo_still_reads_as_one_document(tmp_path):
    """The single-photo path must not grow a page heading or a page list."""
    app, srv = _wired(tmp_path, {"front": [{"content": json.dumps(PAGE)}]})

    async def go():
        await _deliver(app, [_album_update(1, "put this in a doc", "p1")],
                       {"p1": _bill_bytes()})
        return await wait_for_text(app)

    try:
        assert run(go()), "no reply"
        reply = _texts(app)[-1]
        assert "from your photo" in reply, reply
        assert "Page 1" not in reply, reply
        body = _docx(_docs(app)[0])
        assert "Page 1" not in body, body[:300]
    finally:
        srv.stop()
