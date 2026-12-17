"""An edit changes the thing he named and nothing else.

THE CLAIM THIS DRIVES: the edit brief says "Everything else in it stays as it
is", and until now that sentence was pinned only by the brief's wording - no
test read the file afterwards to see whether the rest survived.

WHAT IS PRODUCT AND WHAT IS HARNESS, stated plainly because it decides what a
green here means. The product half is the plumbing this exercises: the copy the
worker is given, the `Replaces:` target in the brief, and _apply_replacement
putting the returned file back over the delivered path and verifying it
changed. The editor itself is the harness's, in `_edit_one_line` below, and it
is deliberately the most literal possible: it replaces one line and copies
every other byte through. So this proves the product's replace path preserves
everything the editor did not touch; it does not prove any model-driven editor
would, and it would not catch a product editor that rewrote the file, because
there is no product editor on this path - the change comes from the worker.
"""
import os

from test_core import make_app, run

ORIGINAL = (
    "# Critique of the launch doc\n"
    "\n"
    "## Pricing\n"
    "- the tiers are muddled\n"
    "- the annual minimum is unclear\n"
    "\n"
    "## Tone\n"
    "- the opening is harsh\n"
    "\n"
    "## Next steps\n"
    "- send the revised doc to Priya\n"
)


def _edit_one_line(text, old, new):
    """The harness's editor: one line replaced, every other byte untouched."""
    out = []
    hit = 0
    for line in text.split("\n"):
        if line == old:
            out.append(new)
            hit += 1
        else:
            out.append(line)
    assert hit == 1, (hit, old)
    return "\n".join(out)


def _delivered(tmp_path, app, body):
    target = tmp_path / "out" / "w1" / "critique.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body)
    tid = app.store.task_create(
        "Critique edit",
        "change the heading\n\nReplaces: " + str(target))
    return target, tid


def _worker_copy(tmp_path, body, name="critique.md"):
    scratch = tmp_path / "scratch" / "run"
    scratch.mkdir(parents=True, exist_ok=True)
    p = scratch / name
    p.write_text(body)
    return p


def test_an_edit_changes_one_line_and_leaves_every_other_byte(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    try:
        target, tid = _delivered(tmp_path, app, ORIGINAL)
        edited = _worker_copy(
            tmp_path,
            _edit_one_line(ORIGINAL, "# Critique of the launch doc",
                           "# Critique of the launch doc (revised)"))
        res = app._apply_replacement(
            tid, {"task_id": tid, "ok": True, "text": "Changed the heading.",
                  "files": [str(edited)]})
        assert res.get("ok") is not False, res
        now = target.read_text()
        before = ORIGINAL.split("\n")
        after = now.split("\n")
        assert after[0] == "# Critique of the launch doc (revised)", after[0]
        # every other line, in order, byte for byte
        assert after[1:] == before[1:], (after[1:], before[1:])
        assert len(now) == len(ORIGINAL) + len(" (revised)")
        # and the file that landed is the worker's file, byte for byte: the
        # replace path must not re-encode, normalise or append anything
        assert target.read_bytes() == edited.read_bytes()
    finally:
        srv.stop()


def test_an_edit_that_changes_nothing_is_not_reported_as_changed(tmp_path):
    """The other half: a returned file identical to the original is refused."""
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    try:
        target, tid = _delivered(tmp_path, app, ORIGINAL)
        same = _worker_copy(tmp_path, ORIGINAL)
        res = app._apply_replacement(
            tid, {"task_id": tid, "ok": True, "text": "Changed it.",
                  "files": [str(same)]})
        assert res.get("ok") is False, res
        assert target.read_text() == ORIGINAL
    finally:
        srv.stop()
