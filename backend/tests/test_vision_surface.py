"""Every entry point that can send an image to a model is accounted for.

The ast scan in test_vision_lines.py catches a copy of the old sentence after
it ships, but only for phrasings on its list. This is the surface test: it
walks the modules that talk to the vision provider, finds every function that
can put an image in front of a model, and fails if one is not declared here.

Declaring an entry point means saying how it fails:

  SHARED      it answers a vision failure with _vision_failed_line(), the one
              line the product has for "the reader failed on a photo that was
              fine". A lane that stops calling it fails this test.
  PLUMBING    it carries the image or the needs_vision flag to the provider and
              never speaks to him, so it has no line to get right.
  DECLARED    it answers in its own words, on purpose, and the reason is
              written beside it. Adding a fourth kind of answer has to be a
              decision someone makes here, not a thing that ships.

Found 12-16 while auditing the surface after the same sentence was fixed three
times on three paths: the receipt lane was the one entry point composing its own
failure text, and it printed a Python exception name at him. It is routed now -
a vision failure goes to the shared line, "this box has no reader" asks for the
text, and the receipt verdict stays the lane's own.

SCOPE OF THE PATH TESTS, so nobody reads more into them than they say: they
drive receipt.read_bytes with a hand-built app stub and a fake llm that raises
the exception directly. They prove the routing inside receipt.py - which branch
answers which failure - and they do not exercise a real VisionUnavailable
coming out of the provider chain. A real-provider test belongs with the lanes
that own the chain, not here.
"""

import ast
import glob
import os

from test_core import run

STICK = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "stick")

SHARED = {
    "_photo_pdf_turn": "the scan-to-PDF lane",
    "_photo_document_turn": "the photo-document lane, one call per page",
    "_front_turn_inner": "the front photo turn",
}

PLUMBING = {
    "_front_loop_raw": "passes the image and the flag to the provider",
    "chat_stream": "the LLM client's own streaming call",
}

# A declared entry point says which failure it answers itself and which it
# routes. The receipt lane is two halves: a vision failure is the shared
# line's business, and "this is not a receipt" is the lane's own judgement.
DECLARED = {
    "_see": {
        "routed_by": "read_bytes",
        "routes": "a vision failure -> app._vision_failed_line()",
        "answers_itself": "the receipt verdict ('I could not read this as a "
                          "receipt: ...'), which is this lane's judgement",
    },
}


def _png_bytes() -> bytes:
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (120, 160), "white").save(buf, "PNG")
    return buf.getvalue()


def _vision_entry_points():
    """Function name -> module, for every function that can show a model an
    image: it builds the image content (vision.parts), decodes a photo
    (vision.read), or passes needs_vision to the model."""
    found = {}
    for path in sorted(glob.glob(os.path.join(STICK, "*.py"))):
        with open(path, encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for sub in ast.walk(node):
                if not isinstance(sub, ast.Call):
                    continue
                hit = any(kw.arg == "needs_vision" for kw in sub.keywords)
                fn = sub.func
                if (not hit and isinstance(fn, ast.Attribute)
                        and fn.attr in ("parts", "read")
                        and isinstance(fn.value, ast.Name)
                        and fn.value.id == "vision"):
                    hit = True
                if hit:
                    found[node.name] = (os.path.basename(path),
                                        ast.get_source_segment(src, node) or "")
                    break
    return found


def test_every_vision_entry_point_is_declared():
    """A new caller fails here instead of shipping its own sentence."""
    found = set(_vision_entry_points())
    declared = set(SHARED) | set(PLUMBING) | set(DECLARED)
    assert not found - declared, (
        "undeclared vision entry point(s): " + repr(sorted(found - declared)))
    assert not declared - found, (
        "declared but no longer a vision entry point: "
        + repr(sorted(declared - found)))


def test_every_shared_lane_answers_with_the_shared_line():
    points = _vision_entry_points()
    for name in SHARED:
        assert name in points, name
        _module, body = points[name]
        assert "_vision_failed_line" in body, (
            f"{name} can fail on a vision call but does not use the shared "
            f"line ({SHARED[name]})")


def test_plumbing_never_speaks_to_him():
    """The two transport functions must not grow a user-facing sentence."""
    points = _vision_entry_points()
    for name in PLUMBING:
        assert name in points, name
        _module, body = points[name]
        assert "couldn't read" not in body.lower(), name
        assert "_vision_failed_line" not in body, name


def _function_body(name):
    """Source of a named function anywhere in stick/*.py."""
    for path in sorted(glob.glob(os.path.join(STICK, "*.py"))):
        with open(path, encoding="utf-8") as f:
            src = f.read()
        for node in ast.walk(ast.parse(src)):
            if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name == name):
                return ast.get_source_segment(src, node) or ""
    return ""


def test_declared_entry_points_route_their_vision_failure():
    """The declaration is a fact about the code: the named caller must reach
    the shared line, so "declared" cannot mean "box ticked"."""
    points = _vision_entry_points()
    for name, how in DECLARED.items():
        assert name in points, name
        router = _function_body(how["routed_by"])
        assert router, how["routed_by"]
        assert "_vision_failed_line" in router, (
            f"{how['routed_by']} no longer routes a vision failure through "
            f"the shared line ({name})")
        assert "VisionUnavailable" in router, how["routed_by"]


def test_a_receipt_vision_failure_answers_with_the_shared_line():
    """Path test: a provider failure on the receipt lane is the shared line,
    and no Python exception name reaches him."""
    from stick import receipt
    from stick.llm import VisionUnavailable

    class _App:
        def _vision_failed_line(self):
            return "SHARED LINE"

        class llm:
            @staticmethod
            async def chat(*a, **k):
                raise VisionUnavailable("nim-vision")

    rec = run(receipt.read_bytes(_App(), _png_bytes()))
    said = receipt.report(rec)
    assert said == "SHARED LINE", said
    assert "VisionUnavailable" not in said, said


def test_a_receipt_verdict_stays_the_lanes_own_sentence():
    """The other half: a page that is not a receipt is this lane's judgement,
    and it keeps its own words."""
    from stick import receipt
    rec = receipt.Receipt(not_a_receipt="this looks like a bus ticket")
    said = receipt.report(rec)
    assert said.startswith("I could not read this as a receipt:"), said
    assert "bus ticket" in said, said


def test_the_receipt_lane_can_actually_build_a_vision_request():
    """Found while routing this lane (12-16): _see called vision.parts with a
    fourth argument the function does not take, so every receipt read raised
    TypeError and he was told "the image could not be read (TypeError)". The
    call is now asserted against the signature rather than by a comment."""
    import inspect

    from stick import vision

    params = list(inspect.signature(vision.parts).parameters)
    assert params == ["images", "text", "left_out"], params
    body = _function_body("_see")
    assert "vision.parts(kept, _ASK, 0)" in body, body[-400:]


def test_a_receipt_with_no_reader_asks_for_the_text_not_a_retry():
    """The third route, and it must not collapse into the shared line: "the
    reader failed on a good photo" and "this box has no reader" are different
    events, and the second is not something to try again."""
    from stick import receipt
    from stick.llm import NoVisionProvider

    class _App:
        def _vision_failed_line(self):
            return "SHARED LINE"

        class llm:
            @staticmethod
            async def chat(*a, **k):
                raise NoVisionProvider()

    rec = run(receipt.read_bytes(_App(), _png_bytes()))
    said = receipt.report(rec)
    assert "can't read images on this setup" in said, said
    assert "paste the text" in said.lower(), said
    assert said != "SHARED LINE", said
    assert "VisionUnavailable" not in said, said
