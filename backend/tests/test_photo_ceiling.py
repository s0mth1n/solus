"""A phone photo is shrunk before it is sent, not refused and not 5xx'd.

Measured 12-16 on a real camera photograph: nim-vision answered 5xx twice at
1280x1920 / 393 KB, and read the same photograph at 800x1200 / 159 KB in 15
seconds. A phone photo is 1280x1920 by default, so refusing the size would
refuse the normal case and "send it smaller" asks him to do our resizing.

What is pinned here: a picture past the ceiling goes out smaller, the header
read stays stdlib and still says what arrived, a picture inside the ceiling
is sent byte for byte, a phone photo's EXIF rotation is applied instead of
being handed over sideways, and the size actually sent is recorded.
"""

import base64
import io

import pytest
from PIL import Image

from stick import vision


def _jpeg(path, w, h, quality=90):
    im = Image.new("RGB", (w, h), "white")
    for i in range(0, w, 40):            # some ink, so the encode is real
        for j in range(0, h, 40):
            im.putpixel((i, j), (0, 0, 0))
    im.save(path, "JPEG", quality=quality)
    return open(path, "rb").read()


def _png(path, w, h):
    im = Image.new("RGB", (w, h), "white")
    im.save(path, "PNG")
    return open(path, "rb").read()


def test_a_phone_photo_is_shrunk_before_it_is_sent(tmp_path):
    data = _jpeg(tmp_path / "page.jpg", 1280, 1920)
    img = vision.read(data, "page.jpg")
    assert img.get("shrunk") is True, img
    assert max(img["width"], img["height"]) <= vision.MAX_SIDE, img
    assert img["size"] < len(data), (img["size"], len(data))
    assert img["mime"] == "image/jpeg", img
    assert img["original"]["width"] == 1280, img
    assert img["original"]["size"] == len(data), img
    sent = base64.b64decode(img["b64"])
    with Image.open(io.BytesIO(sent)) as back:
        assert back.size == (img["width"], img["height"]), back.size


def test_a_picture_inside_the_ceiling_is_sent_byte_for_byte(tmp_path):
    data = _png(tmp_path / "shot.png", 1000, 1400)
    img = vision.read(data, "shot.png")
    assert not img.get("shrunk"), img
    assert img["width"] == 1000 and img["height"] == 1400, img
    assert img["b64"] == base64.b64encode(data).decode(), "re-encoded"


def test_a_tall_screenshot_keeps_its_format(tmp_path):
    data = _png(tmp_path / "long.png", 1200, 3000)
    img = vision.read(data, "long.png")
    assert img.get("shrunk") is True, img
    assert img["mime"] == "image/png", img
    assert max(img["width"], img["height"]) <= vision.MAX_SIDE, img


def test_a_phone_photos_rotation_is_applied(tmp_path):
    """A camera JPEG is often stored sideways with an EXIF orientation: the
    model used to be handed the sideways page."""
    path = tmp_path / "rot.jpg"
    im = Image.new("RGB", (1200, 2400), "white")
    exif = im.getexif()
    exif[274] = 6                      # rotate 90 CW to display
    im.save(path, "JPEG", exif=exif)
    img = vision.read(open(path, "rb").read(), "rot.jpg")
    assert img["width"] > img["height"], (img["width"], img["height"])


def test_a_heavy_picture_inside_the_side_limit_is_re_encoded(tmp_path):
    # noise, so the file is genuinely heavy whatever the encoder does with
    # flat colour: a skipped test is a test that never ran
    import os
    w = h = 1500
    raw = os.urandom(w * h * 3)
    path = tmp_path / "heavy.jpg"
    Image.frombytes("RGB", (w, h), raw).save(path, "JPEG", quality=100)
    data = open(path, "rb").read()
    assert len(data) > vision.MAX_SEND_BYTES, len(data)
    img = vision.read(data, "heavy.jpg")
    assert img["size"] <= vision.MAX_SEND_BYTES, (img["size"], len(data))
    assert img["mime"] == "image/jpeg", img
