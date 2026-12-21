"""A photo leaves without the record of where it was taken.

The property: when a picture goes to a provider, the metadata is removed from
the bytes that are actually sent, and a test proves the model never receives
it. Not that a prompt asks it to ignore something, and not that a transcription
was trimmed after the fact - the payload that leaves the process is decoded
back out of the data URL the provider receives and read.

These tests drive the real front photo turn (_front_turn_inner), so the bytes
they inspect are the ones the app put on the wire, captured at the mock
provider's request body. That is the only place where "what was sent" is a
fact rather than an intention.
"""

import base64
import io
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from PIL import Image, PngImagePlugin  # noqa: E402

from test_core import make_app, run  # noqa: E402

from solus import vision  # noqa: E402

GPS = {1: "N", 2: (18.0, 31.0, 12.0), 3: "E", 4: (73.0, 51.0, 4.0)}


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "a red square"}]})
    # the provider has eyes: the probe is a network round trip and is not what
    # these tests are about
    app.cfg.providers[0].vision = True
    app.llm._eyes = {"p1": True}
    return app, srv


def _jpeg(path, size=(240, 180), gps=True, exif=True):
    im = Image.new("RGB", size, (200, 30, 30))
    for x in range(0, size[0], 20):
        for y in range(0, size[1], 20):
            im.putpixel((x, y), (0, 0, 0))
    if exif:
        ex = Image.Exif()
        ex[0x010F] = "Google"                 # Make
        ex[0x0110] = "Pixel 8"                # Model
        ex[0x0132] = "2026:12:17 03:00:00"    # DateTime
        if gps:
            ex[0x8825] = GPS                  # the GPS IFD
        im.save(path, "JPEG", exif=ex)
    else:
        im.save(path, "JPEG")
    return path.read_bytes()


def _sent_images(srv):
    """Every image payload that reached the provider, decoded from its data
    URL. This is the wire, not the intention."""
    out = []
    for req in srv.requests:
        for msg in req.get("messages") or []:
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "image_url":
                    continue
                url = (part.get("image_url") or {}).get("url") or ""
                if url.startswith("data:"):
                    out.append(base64.b64decode(url.split(",", 1)[1]))
    return out


def _photo_turn(app, path):
    run(app._front_turn_inner("what is this", "app:" + str(path), None))


def test_the_model_never_receives_a_jpegs_exif(tmp_path):
    """The row: where he was, what device he used, when, all of it in APP1."""
    app, srv = _app(tmp_path)
    try:
        path = tmp_path / "photo.jpg"
        original = _jpeg(path)
        assert b"Exif" in original, "the fixture has no EXIF to remove"
        _photo_turn(app, path)
        sent = _sent_images(srv)
        assert len(sent) == 1, f"{len(sent)} image payloads reached the provider"
        payload = sent[0]
        assert b"Exif" not in payload, "the EXIF block left with the picture"
        assert b"\xff\xe1" not in payload, "an APP1 segment is in the payload"
        assert b"Pixel 8" not in payload, "the device name left with the picture"
        assert b"N\x00\x00\x00\x01" not in payload, "a GPS IFD left with it"
        # the pixels are the message and they are untouched
        assert (Image.open(io.BytesIO(payload)).tobytes()
                == Image.open(io.BytesIO(original)).tobytes())
        assert Image.open(io.BytesIO(payload)).size == (240, 180)
    finally:
        srv.stop()


def test_the_model_never_receives_a_pngs_text_or_xmp(tmp_path):
    app, srv = _app(tmp_path)
    try:
        path = tmp_path / "shot.png"
        im = Image.new("RGB", (120, 90), (10, 120, 200))
        info = PngImagePlugin.PngInfo()
        info.add_text("Author", "tester")
        info.add_text("XML:com.adobe.xmp", "<x:xmpmeta>at home</x:xmpmeta>")
        im.save(path, "PNG", pnginfo=info)
        original = path.read_bytes()
        assert b"tester" in original, "the fixture has no text chunk to remove"
        _photo_turn(app, path)
        sent = _sent_images(srv)
        assert len(sent) == 1, f"{len(sent)} image payloads reached the provider"
        payload = sent[0]
        for needle in (b"tEXt", b"tester", b"xmpmeta"):
            assert needle not in payload, f"{needle!r} left with the picture"
        assert (Image.open(io.BytesIO(payload)).tobytes()
                == Image.open(io.BytesIO(original)).tobytes())
    finally:
        srv.stop()


def test_a_clean_picture_is_sent_byte_for_byte(tmp_path):
    """No metadata means no work: a re-encode on every photo is a quality cost
    he pays for nothing, so the bytes that were read are the bytes that go."""
    app, srv = _app(tmp_path)
    try:
        path = tmp_path / "clean.jpg"
        original = _jpeg(path, exif=False)
        _photo_turn(app, path)
        sent = _sent_images(srv)
        assert len(sent) == 1
        assert sent[0] == original, (
            f"a clean picture was rewritten: {len(original)} bytes in, "
            f"{len(sent[0])} out")
    finally:
        srv.stop()


def test_a_shrunk_picture_does_not_get_its_metadata_back(tmp_path):
    """_shrink re-encodes and applies the EXIF rotation, so the strip has to
    land on its output rather than its input. A big photo is the case where
    the order matters."""
    app, srv = _app(tmp_path)
    try:
        path = tmp_path / "big.jpg"
        original = _jpeg(path, size=(2400, 1800))
        assert b"Exif" in original
        _photo_turn(app, path)
        sent = _sent_images(srv)
        assert len(sent) == 1
        payload = sent[0]
        assert b"Exif" not in payload, "the shrink put the EXIF back"
        assert b"\xff\xe1" not in payload
        im = Image.open(io.BytesIO(payload))
        assert max(im.size) <= vision.MAX_SIDE, im.size
        assert len(payload) < len(original), (
            f"the picture was not shrunk: {len(original)} -> {len(payload)}")
    finally:
        srv.stop()


def test_a_picture_that_cannot_be_cleaned_is_refused():
    """Refusing to strip silently is worse than refusing the picture: a
    container that will not parse is refused in his terms, not sent."""
    truncated = b"\xff\xd8\xff\xe1\x00\x40short"
    try:
        vision.strip_metadata(truncated, "jpeg")
    except vision.ImageRefused as e:
        assert "metadata" in e.why, e.why
        assert e.hint, "a refusal he cannot act on is a dead end"
    else:
        raise AssertionError("a picture with unreadable structure was cleaned")
