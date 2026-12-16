"""A phone's 108 megapixels is not an edge case, it is a phone.

Two refusals used to fire before the picture was ever shrunk, and both named a
limit the provider never stated:

- "larger than the model takes" for anything over 50 megapixels, when the
  model is never shown more than 1600 px of the picture;
- "the most I can send is 12 MB", when the provider's own measured ceiling is
  26,214,400 bytes and anything under it can be shrunk to fit.

The rule these tests pin: a refusal may only name a limit we measured on the
provider. Our own packaging numbers decide what we do, never what we tell him
the model can take.
"""

import io
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402
from PIL import Image  # noqa: E402

from solus import vision  # noqa: E402

# the one number in this file that came from the provider: a 400
# "payload below 26214400 bytes" at 36 MB, measured on nim-vision 12-16
PROVIDER_MAX = 26_214_400


def _jpeg(w, h, quality=85, noise=False):
    im = Image.new("RGB", (w, h), (238, 238, 238))
    if noise:
        import random
        random.seed(11)
        im.putdata([(random.randrange(256), random.randrange(256),
                     random.randrange(256)) for _ in range(w * h)])
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def test_a_108_megapixel_photo_is_shrunk_and_sent():
    """12000x9000 is a phone's full-resolution frame. It used to be refused
    with a sentence about what the model takes."""
    data = _jpeg(12000, 9000)
    out = vision.read(data)
    assert out.get("shrunk") is True, out.get("shrunk")
    assert max(out["width"], out["height"]) <= vision.MAX_SIDE, out["width"]
    assert len(out["b64"]) > 0


def test_a_photo_above_our_old_cap_is_sent_because_the_provider_takes_it():
    """Between 12 MB and the provider's ceiling: refused before, sent now."""
    data = _jpeg(4800, 3600, quality=95, noise=True)
    assert len(data) > 12 * 1024 * 1024, len(data)
    assert len(data) < PROVIDER_MAX, len(data)
    out = vision.read(data)
    assert max(out["width"], out["height"]) <= vision.MAX_SIDE
    assert out.get("shrunk") is True


def test_a_photo_over_the_providers_ceiling_is_refused_in_its_terms():
    data = _jpeg(4800, 3600, quality=100, noise=True)
    if len(data) <= PROVIDER_MAX:          # the fixture must actually be over
        pytest.skip("fixture came out under the provider ceiling")
    with pytest.raises(vision.ImageRefused) as e:
        vision.read(data)
    why = e.value.why
    assert "25 MB" in why or "26214400" in why, why
    assert "model takes" not in why, why
    assert e.value.hint, "a refusal he cannot act on is a dead end"


def test_no_refusal_blames_the_model_for_our_own_pixel_ceiling():
    """The sentence is the defect: it wore the provider's authority for a
    number we invented."""
    import inspect
    src = inspect.getsource(vision)
    assert "larger than the model takes" not in src, (
        "the pixel refusal still names the model for our own ceiling")
