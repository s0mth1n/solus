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
times on three paths: the receipt lane is the one entry point that composes its
own failure text, and it prints a Python exception name at him ("I could not
read this as a receipt: the image could not be read (VisionUnavailable)"). It
is recorded here rather than fixed, because the wording lane owns phrasing.
"""

import ast
import glob
import os

SOLUS = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "solus")

SHARED = {
    "_photo_pdf_turn": "the scan-to-PDF lane",
    "_photo_document_turn": "the photo-document lane, one call per page",
    "_front_turn_inner": "the front photo turn",
}

PLUMBING = {
    "_front_loop_raw": "passes the image and the flag to the provider",
    "chat_stream": "the LLM client's own streaming call",
}

DECLARED = {
    "_see": ("the receipt lane: read_bytes turns a failure into "
             "Receipt(not_a_receipt=...) and the receipt reply prints it, so "
             "it never reaches the shared line - recorded, not fixed"),
}


def _vision_entry_points():
    """Function name -> module, for every function that can show a model an
    image: it builds the image content (vision.parts), decodes a photo
    (vision.read), or passes needs_vision to the model."""
    found = {}
    for path in sorted(glob.glob(os.path.join(SOLUS, "*.py"))):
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


def test_the_receipt_lane_is_the_only_declared_other():
    """When the receipt lane is routed through the shared line, move it to
    SHARED and this test tells you it is time."""
    points = _vision_entry_points()
    for name, reason in DECLARED.items():
        assert name in points, name
        _module, body = points[name]
        assert "_vision_failed_line" not in body, (
            f"{name} now uses the shared line - move it to SHARED ({reason})")
