"""PARITY checks for the things he sends: photos (A3) and files (A4).

Each check drives the real inbound path (`app.handle` with the attachment
fields the transports really set) and asserts on what reached the model or on
the line he was told - not on a helper existing. The two are here rather than
in parity_checks.py because the drive is an attachment, not a sentence.
"""
import json
import os

from evals.behaviour import Door


def _vision_wired(d):
    """Make the vision lane real: the provider can see, and the capability
    lookup says so. Without this the photo path refuses before it builds a
    turn, and a check about frames would measure the refusal instead."""
    d.app._extra_tools = []
    d.app._wire_modules()
    for pr in d.app.cfg.providers:
        pr.vision = True
    d.app.llm._eyes = {p.name: True for p in d.app.cfg.providers}
    return d


def _png(path, w=400, h=300):
    from test_core import _tiny_png
    with open(path, "wb") as fh:
        fh.write(_tiny_png(w, h))
    return str(path)


def _pdf(path, text):
    from fpdf import FPDF
    doc = FPDF()
    doc.add_page()
    doc.set_font("Helvetica", size=12)
    doc.cell(0, 10, text)
    doc.output(str(path))
    return str(path)


def _bodies(srv):
    return json.dumps(srv.requests)


async def a3_an_album_is_every_frame():
    """A3: an album of photos is every frame.

    Two images in one message both reach the vision turn. The failure this
    pins is the live one (12-16): the app path took atts[0] and dropped the
    rest, so Stick read one receipt and then asked him where the other was.
    """
    script = {"front": [{"content": "Two receipts: 500 and 830."}],
              "worker": []}
    async with Door(script) as d:
        _vision_wired(d)
        one = _png(os.path.join(d.tmp, "one.png"))
        two = _png(os.path.join(d.tmp, "two.png"))
        atts = [{"name": "one.png", "mime": "image/png", "path": one},
                {"name": "two.png", "mime": "image/png", "path": two}]
        await d.app.handle({"text": "read these two receipts", "message_id": 1,
                            "source": "app", "app_attachments": atts})
        body = _bodies(d.srv)
        got = body.count("data:image/png;base64")
        assert got == 2, f"{got} of 2 frames reached the model: {body[:400]}"
        assert "album of 2 photo(s)" in body, body[:400]


async def a4_a_file_he_sends_is_read():
    """A4: a file he sends is read, not guessed.

    A PDF arrives, its text is extracted and carried into the turn that
    answers, and the answer is the model's answer about that text. A file
    that cannot be read is named to him, and the model's guess about it is
    not delivered.
    """
    secret = "quarterly freight total 4,182 rupees"
    script = {"front": [{"content": "The freight total is 4,182 rupees."},
                        {"content": "I read it, it says 99"}],
              "worker": []}
    async with Door(script) as d:
        with open(_pdf(os.path.join(d.tmp, "freight.pdf"), secret),
                  "rb") as fh:
            d.app.tg.file_bytes = _bytes_for(fh.read())
        await d.app.handle({"text": "what is in this?", "message_id": 1,
                            "document_file_id": "f1",
                            "document_name": "freight.pdf"})
        body = _bodies(d.srv)
        assert secret in body, f"the file's text never reached the model: {body[:500]}"
        assert d.texts(), "he was told nothing"
        # a file nothing can read: named, and the model does not get to
        # pretend it read it
        d.app.tg.file_bytes = _bytes_for(b"PK\x03\x04not-really-a-zip")
        await d.app.handle({"text": "and this one?", "message_id": 2,
                            "document_file_id": "f2",
                            "document_name": "part.xyz"})
        said = " ".join(str(t) for t in d.texts())
        assert "part.xyz" in said, said
        assert "it says 99" not in said, said


def _bytes_for(data):
    async def _file_bytes(fid):
        return data
    return _file_bytes


CHECKS = {
    "A3": a3_an_album_is_every_frame,
    "A4": a4_a_file_he_sends_is_read,
}
