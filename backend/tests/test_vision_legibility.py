"""solus.vision: a page whose text is too small to read is refused, not
guessed at.

Measured 12-17 through a full agent turn on the real vision model: the same
statement page read exactly right at full size (11.2s, all three strings
correct) and, downscaled to 35%, came back with every value wrong and no
hedge - INV-2026-4447 for INV-2026-4471, Rs 4,750.00 for Rs 1,04,750.00, a
GSTIN invented outright. A read with no floor delivers a wrong number as a
fact, so the floor lives here.
"""

import io

import pytest

from solus import vision


def page(scale: float = 1.0, px: int = 12) -> bytes:
    """A statement page: a heading and rows of amounts, the way a real one
    looks after a screenshot pipeline has shrunk it."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (1440, 900), "white")
    d = ImageDraw.Draw(im)
    d.text((30, 20), "SHAH TRADERS - STATEMENT OF ACCOUNT", fill="black",
           font_size=20)
    y = 60
    for i in range(24):
        d.text((30, y), f"{i + 1:02d}-12-2026  UPI/RAVI KUMAR  DR  "
                        f"{1000 + i * 137}.{i:02d}  Ref 4471{i:04d}",
               fill=(20, 20, 20), font_size=px)
        y += px + 5
    if scale != 1.0:
        im = im.resize((int(im.width * scale), int(im.height * scale)),
                       Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_a_page_of_readable_text_is_taken():
    img = vision.read(page())
    assert img["text"]["line_px"] >= vision.LEGIBLE_MIN_PX
    assert img["text"]["lines"] >= vision.LEGIBLE_MIN_LINES


def test_a_page_shrunk_past_legible_is_refused_not_guessed():
    with pytest.raises(vision.ImageRefused) as e:
        vision.read(page(scale=0.35))
    why = e.value.why
    assert "pixels a line" in why
    assert "guessing" in why
    assert "bigger copy" in e.value.hint


def test_the_refusal_names_what_it_could_see():
    with pytest.raises(vision.ImageRefused) as e:
        vision.read(page(scale=0.35))
    why = e.value.why
    assert "lines on a" in why and "picture" in why


def test_a_photo_with_a_small_legible_sign_is_not_refused():
    """Most of the frame is a wall. The rows that carry ink are readable, so
    the picture is taken; the empty wall is not evidence of anything."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (1200, 1600), (210, 205, 195))
    d = ImageDraw.Draw(im)
    d.rectangle([80, 1300, 700, 1520], fill="white")
    for i in range(4):
        d.text((100, 1320 + i * 40), f"ROOM 12{i} - QUIET HOURS 9PM", fill="black",
               font_size=22)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    img = vision.read(buf.getvalue())
    assert img["text"]["line_px"] >= vision.LEGIBLE_MIN_PX


def test_a_picture_with_no_text_is_never_refused_for_a_text_reason():
    from PIL import Image
    im = Image.new("RGB", (900, 900), (30, 60, 90))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    img = vision.read(buf.getvalue())
    assert img["text"] == {}
    assert vision.too_small(img) is None
