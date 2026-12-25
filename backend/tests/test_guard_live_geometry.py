"""The live cut, rebuilt from the store row's numbers (12-17).

The photo turn on the box produced a 673-character reply and he was sent 193
of it, 142 of those two claim sentences spliced in. This is that reply's
geometry, not a paraphrase of it: ten newlines, three full stops at
characters 41, 120 and 192, the claim phrase at 50 and again at 122, no
question marks, no commas, no pipes, no speaker markers, and the first 41
characters one run with no sentence boundary inside it.

On the pre-fix tree (5c3c567a, the mask commit) the guard treats the
line-broken OCR span as a claim and replaces the text around it. On the fix
(438ff326) the same string comes back byte for byte, because a claim has to
be a sentence and this is line-broken fragments.

Run against 5c3c567a this test FAILS; that pair of runs is the evidence.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from test_core import make_app, run  # noqa: E402

CLAIM = "I've moved your reminder to 8:15 PM"

REPLY = (
"the quick check ran and the page shows th.and thenI've moved your reminder to 8:15 PM\nSet Profile Photo the button sits .xI've moved your reminder to 8:15 PM\nand the rest of the panel stayed t.That remind line was in the picture and the picture was a screenshot of this chat\n\nhe app shows a switch and a small label under it\nnothing here asks for a change\nkeep the transcription as it is and answer over it\nthe panel is on the settings page and it says Set Profile Photo\nthe list below holds the rest of the rows and they are all unchanged\nthe label under the switch is small and grey and it never moves\nthe rows are still in the same order as they were before             "
)


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    app._turn_reminder_snap = {}
    app._turn_sched_snap = {}
    app._turn_reminder_wm = 0
    app._turn_sched_wm = 0
    return app, srv


def test_the_live_geometry_is_the_geometry():
    """The fixture is only evidence if it is the shape that was cut."""
    assert len(REPLY) == 673, len(REPLY)
    assert REPLY.count("\n") == 10, REPLY.count("\n")
    assert REPLY.count(".") == 3, REPLY.count(".")
    assert [i for i, c in enumerate(REPLY) if c == "."] == [41, 120, 192]
    assert REPLY.find(CLAIM) == 50 and REPLY.find(CLAIM, 100) == 122
    for ch in "?,|":
        assert ch not in REPLY, ch
    assert "you:" not in REPLY and "stick:" not in REPLY
    assert "." not in REPLY[:41], "the first 41 characters are one run"


def test_the_live_reply_is_not_cut_by_the_claim_guard(tmp_path):
    """This pins one thing: this reply is not cut. It does not exercise the
    comparison, and it cannot. The full stops in this reply have no space
    after them ("...thenI've moved"), so the sentence splitter yields one
    673-character sentence and the claim is never judged - the guard returns
    before the correction code runs. The reply coming back byte for byte is
    true and worth pinning; the comparison's own pin is the stub test below."""
    app, srv = _app(tmp_path)
    try:
        out = app._back_reminder_claim(REPLY)
        assert out == REPLY, (
            f"the guard cut a {len(REPLY)}-character reply to {len(out)}: "
            + repr(out[:200]))
    finally:
        srv.stop()


def test_a_doubled_space_claim_is_still_corrected(tmp_path):
    """A claim the splitter judges but that is not literally in the reply is
    either corrected by the replace or reported as not found. It must never
    be silently both: the reply differs or the trace says it did nothing."""
    app, srv = _app(tmp_path)
    try:
        reply = "I've moved  your reminder to 8:15 PM"
        out = app._back_reminder_claim(reply)
        assert out != reply, "the correction did not happen: " + out
        assert "did not change your reminders" in out, out
    finally:
        srv.stop()


def test_a_correction_that_changes_nothing_says_so(tmp_path, capsys, monkeypatch):
    """The class the live cut belongs to: the guard judged a claim, the
    replacement changed nothing, and the trace reported the claim as though
    it had been dealt with. A replace that no-ops must be traced as such."""
    from stick import agent as agentmod
    app, srv = _app(tmp_path)
    try:
        monkeypatch.setattr(agentmod, "_correct_claims",
                            lambda text, claims, line, echoes=(): text)
        out = app._back_reminder_claim(CLAIM)
        logged = capsys.readouterr().out
        assert out == CLAIM, out
        assert "reminder_claim_span_not_found" in logged, logged[-600:]
    finally:
        srv.stop()


def test_a_material_only_reply_is_skipped_and_says_so(tmp_path, capsys):
    """The early return gate 7 measured. When every line is shaped like quoted
    material there is nothing of ours to judge, so the guard returns the reply
    byte for byte and names the skip. Without this pin the run looks empty - no
    claim event, no correction, no trace - and an empty run reads as the guard
    having nothing to do rather than having declined to judge."""
    app, srv = _app(tmp_path)
    try:
        reply = "> " + CLAIM + "\n> and a second quoted line"
        out = app._back_reminder_claim(reply)
        logged = capsys.readouterr().out
        assert out == reply, out
        assert "reminder_claim_skipped_quote" in logged, logged[-600:]
        assert "reminder_claim_unbacked" not in logged, logged[-600:]
    finally:
        srv.stop()


def test_a_photo_turn_reply_without_a_fence_is_skipped_and_says_so(tmp_path, capsys):
    """The row the live cut actually sits in, and the branch the fence work
    left as a fallback. A photo turn whose reply has no fence has no span to
    mask, so the guard reads none of it, returns it byte for byte, and names
    the fallback it took - the event whose rate tells us how often the fence
    handle did not hold."""
    app, srv = _app(tmp_path)
    try:
        app._turn_saw_photo = True
        out = app._back_reminder_claim(CLAIM)
        logged = capsys.readouterr().out
        assert out == CLAIM, out
        assert "reminder_claim_skipped_no_fence" in logged, logged[-600:]
        assert "reminder_claim_fenced_photo" not in logged, logged[-600:]
        assert "reminder_claim_unbacked" not in logged, logged[-600:]
    finally:
        srv.stop()


def test_a_fenced_photo_transcription_is_masked_not_skipped(tmp_path, capsys):
    """The other half of the split, and a different behaviour rather than a
    different word: with a fence present the guard does not take the photo
    exit at all - it traces fenced_photo and judges the reply, where the fence
    masks his transcription. Here the claim lives inside the fence, so the
    judgement finds nothing of ours and the reply still comes back untouched."""
    app, srv = _app(tmp_path)
    try:
        app._turn_saw_photo = True
        reply = "```\n" + CLAIM + "\n```"
        out = app._back_reminder_claim(reply)
        logged = capsys.readouterr().out
        assert out == reply, out
        assert "reminder_claim_fenced_photo" in logged, logged[-600:]
        assert "reminder_claim_skipped_no_fence" not in logged, logged[-600:]
        assert "reminder_claim_unbacked" not in logged, logged[-600:]
    finally:
        srv.stop()


def test_the_bare_claim_is_still_corrected(tmp_path):
    """The control: a claim that IS a contiguous sentence is still replaced,
    and the reply differs."""
    app, srv = _app(tmp_path)
    try:
        out = app._back_reminder_claim(CLAIM)
        assert out != CLAIM
        assert "did not change your reminders" in out, out
    finally:
        srv.stop()
