"""The photo lane: what he sends as a picture, and what he is told when it
cannot be read.

Both directions are pinned here. In: a real PNG reaches the model as a PNG
with its canvas named, an album carries every frame, a screenshot sent as a
file is a picture and not "unsupported file type". Out: a corrupt file, an
oversize one and an iPhone HEIC are refused with a reason and spend no model
call, a gateway that cannot see is found by the red square and said so, and a
probe that fails for a reason that is not about eyes is not a verdict.

The stand-in for Telegram (tests/test_core.FakeTG) answers every file id with
a real 64x64 PNG, so a photo turn has real bytes to validate.
"""

import asyncio
import base64
import json

from test_core import make_app, run, TINY_PNG, _tiny_png
from stick import vision


def _wired(tmp_path, script, **svc):
    app, srv = make_app(tmp_path, script)
    for k, v in svc.items():
        setattr(app.cfg, k, v)
    app._extra_tools = []
    app._wire_modules()
    return app, srv


def _claims(app):
    """The provider claims image input, the way a config states it."""
    for pr in app.cfg.providers:
        pr.vision = True


def _eyes(app, sees=True):
    """The claim AND the probe's verdict, the way a process holds them: the
    probe has already run, so no scripted reply is spent on it."""
    _claims(app)
    app.llm._eyes = {p.name: sees for p in app.cfg.providers}


def _png(tmp_path, w=900, h=500, name="shot.png"):
    p = tmp_path / name
    p.write_bytes(_tiny_png(w, h))
    return p


def _ask_photo(app, path, text="what does the note in this photo say?",
               mid=-11, name=None):
    run(app.handle({"text": text, "message_id": mid, "source": "app",
                    "app_attachments": [{"name": name or path.name,
                                         "mime": "image/png",
                                         "path": str(path)}]}))


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


# ---------- in: the picture reaches the model ----------

def test_a_png_screenshot_reaches_the_model_as_a_png(tmp_path):
    """The image part carried image/jpeg for every file, whatever it was. A
    PNG screenshot now goes up as image/png, and the text part names the
    canvas so the model knows it is looking at a 900x500 screen and not a
    photograph."""
    app, srv = _wired(tmp_path, [{"content": "It says GATE 4 / CODE 7731."}])
    _eyes(app)
    _ask_photo(app, _png(tmp_path))
    body = json.dumps(srv.requests[0]["messages"])
    assert "data:image/png;base64" in body, body[:400]
    assert "900x500 png" in body, body[:400]
    assert _texts(app)[-1] == "It says GATE 4 / CODE 7731."
    srv.stop()


def test_an_album_of_two_photos_sends_both(tmp_path):
    """An album used to ride as its FIRST photo plus the words "[album of 2
    photo(s)]": the second screenshot was never looked at. Both frames now
    go to the vision model in one turn."""
    app, srv = _wired(tmp_path, [{"content": "Two screens: settings, then "
                                             "the save button."}],
                      album_debounce=0.05)
    _eyes(app)

    async def go():
        await app._route({"media_group_id": "g1", "photo_file_id": "a",
                          "message_id": 1, "text": ""})
        await app._route({"media_group_id": "g1", "photo_file_id": "b",
                          "message_id": 2, "text": ""})
        for _ in range(200):
            if srv.requests:
                return
            await asyncio.sleep(0.05)
        raise AssertionError("the album turn never reached the model")
    run(asyncio.wait_for(go(), timeout=30))
    content = srv.requests[0]["messages"][-1]["content"]
    images = [p for p in content if p.get("type") == "image_url"]
    assert len(images) == 2, content
    assert "2 images" in content[0]["text"], content[0]["text"]
    srv.stop()


def test_a_screenshot_sent_as_a_file_is_routed_to_the_vision_lane(tmp_path):
    """"Send without compression" is the only way to send a crisp
    screenshot, and every one of those arrived as a document, went to
    docread, and came back "unsupported file type" - the pixels never
    reached the model. The mime type decides the lane."""
    from stick.telegram import Telegram
    tg = Telegram("123:abc", [7])
    upd = {"update_id": 1, "message": {
        "message_id": 5, "chat": {"id": 7, "type": "private"},
        "from": {"id": 7}, "caption": "what does this say?",
        "document": {"file_id": "F1", "file_name": "shot.png",
                     "mime_type": "image/png", "file_size": 120000}}}

    async def fake_post(method, **kw):
        return [upd]          # _post() returns the parsed "result"
    tg._post = fake_post

    async def go():
        items = await tg.poll()
        await tg.close()
        return items
    items = run(go())
    assert items and items[0]["photo_file_id"] == "F1", items
    assert "document_file_id" not in items[0]
    assert items[0]["text"] == "what does this say?"


def test_a_file_named_like_a_picture_that_is_really_a_pdf_is_refused_by_name(
        tmp_path):
    """The name is not the truth: a shot.png that is really a PDF is not
    sent to a vision model as pixels. It is refused with what it actually
    is, and he is told to send the file itself."""
    app, srv = _wired(tmp_path, [{"content": "should never be asked"}])
    _eyes(app)
    p = tmp_path / "shot.png"
    p.write_bytes(b"%PDF-1.4\nnot really a pdf body")
    _ask_photo(app, p, name="shot.png")
    said = _texts(app)[-1]
    assert "PDF" in said and "can't read that image" in said, said
    assert srv.requests == []
    srv.stop()


# ---------- out: refused with a reason, no model call ----------

def test_a_corrupt_image_is_refused_with_a_reason_and_no_model_call(tmp_path):
    """A damaged file used to be dropped silently (the turn answered from
    imagination), then it was sent anyway and the provider answered 422
    "media could not be screened", which cooled the vision entry down for
    every photo after it. It is now refused before a call is spent."""
    app, srv = _wired(tmp_path, [{"content": "should never be asked"}])
    _eyes(app)
    p = tmp_path / "broken.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"not really a png body")
    _ask_photo(app, p)
    said = _texts(app)[-1]
    assert "can't read that image" in said, said
    assert "damaged" in said, said
    assert srv.requests == [], "a broken image must not cost a model call"
    srv.stop()


def test_a_13_mb_picture_is_shrunk_not_refused(tmp_path):
    """THIS ASSERTION USED TO PIN THE DEFECT (12-17). It expected a 13 MB
    picture to be refused with "the most I can send is 12 MB" - a number of
    ours, well under the provider's measured 26,214,400 bytes, for a picture
    _shrink would have brought under a megabyte. The refusal was the bug."""
    app, srv = _wired(tmp_path, [{"content": "a small picture"}])
    _eyes(app)
    p = tmp_path / "huge.png"
    p.write_bytes(_tiny_png(64, 64) + b"\x00" * (13 * 1024 * 1024))
    _ask_photo(app, p)
    said = _texts(app)[-1]
    assert "can't read that image" not in said, said
    assert srv.requests, "the picture never reached the provider"
    srv.stop()


def test_a_30_mb_picture_is_shrunk_and_sent(tmp_path):
    """NO BYTE REFUSAL IS LEFT (12-17). The 26,214,400-byte ceiling came from
    a single provider response and could not be reproduced when it was checked
    (the API took a 22.7 MB body and dropped a 25.3 MB one with no status), so
    it is not a number a sentence may name. _shrink brings a 30 MB file under
    a megabyte, which is the work the gate was standing in front of."""
    app, srv = _wired(tmp_path, [{"content": "a small picture"}])
    _eyes(app)
    p = tmp_path / "enormous.png"
    p.write_bytes(_tiny_png(64, 64) + b"\x00" * (30 * 1024 * 1024))
    _ask_photo(app, p)
    said = _texts(app)[-1]
    assert "can't read that image" not in said, said
    assert srv.requests, "the picture never reached the provider"
    srv.stop()


def test_a_heic_photo_is_refused_with_what_to_send_instead(tmp_path):
    """An iPhone photo is the common case the old code called "unsupported
    file type". The reason now names HEIC and says what to send."""
    app, srv = _wired(tmp_path, [{"content": "should never be asked"}])
    _eyes(app)
    p = tmp_path / "IMG_0042.HEIC"
    p.write_bytes(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic"
                  + b"\x00" * 64)
    _ask_photo(app, p, name="IMG_0042.HEIC")
    said = _texts(app)[-1]
    assert "HEIC" in said and "JPEG" in said, said
    assert srv.requests == []
    srv.stop()


def test_a_photo_telegram_will_not_hand_over_says_its_size(tmp_path):
    app, srv = _wired(tmp_path, [{"content": "should never be asked"}])
    _eyes(app)
    run(app.handle({"photo_file_id": "F9", "photo_too_big": 24 * 1024 * 1024,
                    "text": "", "message_id": 3}))
    said = _texts(app)[-1]
    assert "24 MB" in said and "20 MB" in said, said
    assert srv.requests == []
    srv.stop()


# ---------- the red square: does this entry actually see? ----------

def test_a_blind_gateway_is_found_by_the_red_square_and_the_turn_says_so(
        tmp_path):
    """A gateway can drop the image from the body and answer 200 from the
    text alone; a model that never saw the picture then describes it from
    imagination. One red square settles it: an answer that never says "red"
    means this entry cannot see, and the turn says so instead of guessing."""
    app, srv = _wired(tmp_path, [{"content": "I can't see any image here."}])
    _claims(app)
    _ask_photo(app, _png(tmp_path))
    assert app.llm._eyes == {"p1": False}, app.llm._eyes
    assert len(srv.requests) == 1, "only the probe should have been asked"
    probe = json.dumps(srv.requests[0]["messages"])
    assert "What colour is this image" in probe
    assert "data:image/png;base64" in probe
    said = _texts(app)[-1]
    assert "can't read images" in said, said
    srv.stop()


def test_a_model_that_names_the_colour_is_trusted_and_reads_the_photo(
        tmp_path):
    app, srv = _wired(tmp_path, [{"content": "Red."},
                                 {"content": "The note says GATE 4."}])
    _claims(app)
    _ask_photo(app, _png(tmp_path))
    assert app.llm._eyes == {"p1": True}, app.llm._eyes
    assert len(srv.requests) == 2, [json.dumps(r)[:200] for r in srv.requests]
    turn = srv.requests[1]["messages"][-1]["content"]
    assert any(p.get("type") == "image_url" for p in turn), turn
    assert _texts(app)[-1] == "The note says GATE 4."
    srv.stop()


def test_a_probe_that_fails_on_the_network_is_not_a_verdict(tmp_path):
    """503, a timeout, a 429 or a thinking model that spent its cap say
    nothing about whether the entry can see: no verdict, and the photo is
    still answered."""
    app, srv = _wired(tmp_path, [{"status": 503},
                                 {"content": "It says GATE 4."}])
    _claims(app)
    _ask_photo(app, _png(tmp_path))
    assert app.llm._eyes == {}, app.llm._eyes
    assert len(srv.requests) == 2, len(srv.requests)
    assert _texts(app)[-1] == "It says GATE 4."
    srv.stop()


def test_a_probe_that_spends_its_cap_on_thinking_is_not_a_verdict(tmp_path):
    """Measured on nim-vision 12-16: a 64-token cap went on reasoning and the
    reply came back empty. That says nothing about eyes, so the entry stays
    in the chain and the photo is still answered."""
    app, srv = _wired(tmp_path, [{"content": ""},
                                 {"content": "It says GATE 4."}])
    _claims(app)
    _ask_photo(app, _png(tmp_path))
    assert app.llm._eyes == {}, app.llm._eyes
    assert _texts(app)[-1] == "It says GATE 4."
    srv.stop()


def test_a_refused_image_request_is_a_verdict(tmp_path):
    """400/415/422 on the image itself is a property of the path, so it is
    remembered: the next photo does not spend another call finding out."""
    app, srv = _wired(tmp_path, [{"status": 400},
                                 {"content": "should not be asked"}])
    _claims(app)
    _ask_photo(app, _png(tmp_path))
    assert app.llm._eyes == {"p1": False}, app.llm._eyes
    assert len(srv.requests) == 1, len(srv.requests)
    srv.stop()


def test_a_proven_eye_is_preferred_over_a_maybe(tmp_path):
    """Two entries claim vision; only one has a verdict. The proven one goes
    first, so a photo is not spent on the maybe."""
    app, srv = make_app(tmp_path, [{"content": "It says GATE 4."}],
                        two_providers=True)
    for pr in app.cfg.providers:
        pr.vision = True
    app.llm._eyes = {"p2": True}
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "look"},
        {"type": "image_url", "image_url": {"url": vision.RED_SQUARE_URL}}]}]
    run(app.llm.chat(msgs, needs_vision=True))
    assert app.llm.last_served == "p2", app.llm.last_served
    srv.stop()


# ---------- the history budget ----------

def test_the_images_of_the_turn_being_answered_are_never_pruned(tmp_path):
    """Ten photos in an album are one message. A count that kept two would
    silently cut eight frames of the thing he just sent, so the current turn
    sits outside the budget while older screenshots are bounded by it."""
    from stick.llm import _prune_old_results
    _img = {"type": "image_url",
            "image_url": {"url": "data:image/png;base64,AAAA"}}
    old_turn = {"role": "user", "content": [{"type": "text", "text": "first"}]
                + [dict(_img) for _ in range(12)]}
    msgs = [{"role": "system", "content": "s"}, old_turn,
            {"role": "assistant", "content": "seen it"},
            {"role": "user", "content": [{"type": "text", "text": "these nine"}]
             + [dict(_img) for _ in range(9)]}]
    out = _prune_old_results(msgs)
    kept_old = [p for p in out[1]["content"] if p.get("type") == "image_url"]
    now = [p for p in out[-1]["content"] if p.get("type") == "image_url"]
    assert len(kept_old) == 10, "older screenshots ride past the count"
    assert len(now) == 9, "the frames he just sent were cut"


def test_a_very_old_image_past_the_byte_budget_is_replaced(tmp_path):
    from stick.llm import _prune_old_results
    big = "data:image/png;base64," + "A" * 2_000_000
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "one"},
        {"type": "image_url", "image_url": {"url": big}}]},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "and now this"}]
    out = _prune_old_results(msgs, keep_image_bytes=500_000)
    assert out[0]["content"][1]["type"] == "text", out[0]["content"][1]


def test_a_text_turn_carries_no_image_parts(tmp_path):
    app, srv = _wired(tmp_path, [{"content": "Pune."}])
    run(app.handle({"text": "where do I live?", "message_id": 1}))
    body = json.dumps(srv.requests[0]["messages"])
    assert "image_url" not in body
    srv.stop()


# ---------- the module itself ----------

def test_vision_names_the_format_from_the_bytes_not_the_name():
    assert vision.sniff(TINY_PNG)["fmt"] == "png"
    assert vision.sniff(TINY_PNG)["width"] == 64
    # a jpeg name on png bytes is still a png
    assert vision.sniff(TINY_PNG)["mime"] == "image/png"
    assert vision.name_kind("IMG_1.JPEG") == "jpeg"
    assert vision.sniff(b"%PDF-1.4") is None


# a real 32x24 JPEG (no imaging library on the box to build one)
JPEG_32x24 = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAA0JCgsKCA0LCgsODg0PEyAVExISEyccHhcgLikxMC4p"
    "LSwzOko+MzZGNywtQFdBRkxOUlNSMj5aYVpQYEpRUk//2wBDAQ4ODhMREyYVFSZPNS01T09PT09P"
    "T09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT0//wAARCAAYACADASIA"
    "AhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQA"
    "AAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3"
    "ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWm"
    "p6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEA"
    "AwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSEx"
    "BhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElK"
    "U1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3"
    "uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD0uiii"
    "gAooooAKKKKACiiigD//2Q==")


def test_vision_reads_a_jpeg_header_and_refuses_a_truncated_one():
    got = vision.read(JPEG_32x24)
    assert (got["width"], got["height"], got["mime"]) == \
        (32, 24, "image/jpeg")
    with __import__("pytest").raises(vision.ImageRefused) as e:
        vision.read(JPEG_32x24[:20])
    assert "damaged" in e.value.line()


def test_vision_refuses_an_absurd_canvas():
    import struct
    import zlib

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff))
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", 20000, 20000, 8, 0, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(b"\x00"))
           + chunk(b"IEND", b""))
    with __import__("pytest").raises(vision.ImageRefused) as e:
        vision.read(png)
    # THE SENTENCE CHANGED ON PURPOSE (12-17): this canvas is not "larger than
    # the model takes" - the model would have been shown 1600 px of it - it is
    # a picture _shrink could not make a smaller copy of, and the refusal says
    # so in our own terms. The behaviour (refused) is unchanged.
    assert "smaller copy" in e.value.line(), e.value.line()


def test_vision_fit_bounds_one_turn(tmp_path):
    imgs = [{"width": 10, "height": 10, "fmt": "png", "size": 1000,
             "mime": "image/png", "b64": "A"} for _ in range(14)]
    kept, left = vision.fit(imgs)
    assert len(kept) == vision.MAX_IMAGES and left == 4
