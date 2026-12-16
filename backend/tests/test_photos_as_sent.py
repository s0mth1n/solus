"""Photos the way he actually sends them.

Live 12-16, two real receipts in one message: only the first was read. The
app path took atts[0] and threw the rest away, so the second photo never
reached the model - and nothing said so. Solus answered the one receipt it
saw and then asked him where the other receipt was, which is the worst
version of the failure: it looks like his mistake.

What is pinned here: every image in a message reaches the vision turn, with
the count in his own record; and anything that could not ride along is named
in one line instead of vanishing.
"""

import json
import os

from test_core import make_app, _tiny_png, TINY_PNG


def _wired(tmp_path, script, n_providers=1):
    app, srv = make_app(tmp_path, script)

    # the stand-in transport answers every file id with one tiny PNG, which
    # would make a document test prove nothing: read the real path instead,
    # the way Telegram.file_bytes does for "app:" ids
    async def _file_bytes(fid):
        if str(fid).startswith("app:"):
            with open(str(fid)[4:], "rb") as f:
                return f.read()
        return TINY_PNG
    app.tg.file_bytes = _file_bytes
    app._extra_tools = []
    app._wire_modules()
    for pr in app.cfg.providers:
        pr.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    return app, srv


def _img(tmp_path, name):
    p = tmp_path / name
    p.write_bytes(_tiny_png(400, 300))
    return p


def _pdf(tmp_path, name):
    """A real one-page PDF: a truncated stub cannot be parsed, and the point
    here is what happens to a file that rides along, not to a broken one."""
    from fpdf import FPDF
    doc = FPDF()
    doc.add_page()
    doc.set_font("Helvetica", size=12)
    doc.cell(0, 10, "Statement for December 2026: 12,480.00")
    path = tmp_path / name
    doc.output(str(path))
    return path


def _mime(path):
    return ("application/pdf" if str(path).endswith(".pdf")
            else "image/png")


def _ask(app, text, paths, mid=-11):
    atts = [{"name": os.path.basename(p), "mime": _mime(p),
             "path": str(p)} for p in paths]
    import asyncio
    asyncio.run(app.handle({"text": text, "message_id": mid,
                            "source": "app", "app_attachments": atts}))


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_two_images_in_one_message_both_reach_the_model(tmp_path):
    app, srv = _wired(tmp_path, [{"content": "Two receipts: one for 500, one "
                                             "for 830."}])
    a, b = _img(tmp_path, "one.png"), _img(tmp_path, "two.png")
    _ask(app, "read these two receipts", [a, b])
    body = json.dumps(srv.requests[0]["messages"])
    assert body.count("data:image/png;base64") == 2, body[:600]
    assert "album of 2 photo(s)" in body, body[:600]
    srv.stop()


def test_one_image_still_says_nothing_about_an_album(tmp_path):
    app, srv = _wired(tmp_path, [{"content": "One receipt."}])
    a = _img(tmp_path, "one.png")
    _ask(app, "read this receipt", [a])
    body = json.dumps(srv.requests[0]["messages"])
    assert body.count("data:image/png;base64") == 1, body[:600]
    assert "album of" not in body, body[:600]
    srv.stop()


def test_a_file_that_cannot_ride_along_is_named(tmp_path):
    """A PDF beside the photos cannot go to the vision turn on this path, so
    he is told which file was not read instead of it disappearing."""
    app, srv = _wired(tmp_path, [{"content": "Read the receipt."}])
    a = _img(tmp_path, "receipt.png")
    pdf = _pdf(tmp_path, "statement.pdf")
    _ask(app, "receipt and statement", [a, pdf])
    said = " ".join(_texts(app))
    assert "Not read: statement.pdf" in said, said
    assert "Send that one on its own" in said, said
    body = json.dumps(srv.requests[0]["messages"])
    assert body.count("data:image/png;base64") == 1, body[:400]
    srv.stop()


def test_two_files_and_no_image_names_the_one_that_was_not_read(tmp_path):
    app, srv = _wired(tmp_path, [{"content": "Read the statement."}])
    one = _pdf(tmp_path, "one.pdf")
    two = _pdf(tmp_path, "two.pdf")
    _ask(app, "these two statements", [one, two])
    said = " ".join(_texts(app))
    assert "Not read: two.pdf" in said, said
    srv.stop()


def test_a_screenshot_with_small_text_goes_to_the_vision_turn(tmp_path):
    app, srv = _wired(tmp_path, [{"content": "It says: invoice 4471, due "
                                             "18/12/2026, total 12,480.00."}])
    shot = _img(tmp_path, "screenshot.png")
    _ask(app, "what does this screenshot say?", [shot])
    body = json.dumps(srv.requests[0]["messages"])
    assert "400x300 png" in body, body[:400]
    assert "invoice 4471" in _texts(app)[-1], _texts(app)[-1]
    srv.stop()
