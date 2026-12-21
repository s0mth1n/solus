"""A read that never ran is not a read that found nothing (main 12-21).

#434, from the rig: "no calendar events" beside "Google is not connected".
Two reads had failed and the answer said the calendar was empty - a failed
read reported as an empty one.

THE MARKER FIRST. A tool result that starts with "error" is a failure to
every reader the product has: the audit row's ok flag, the claim check, the
model's own instructions. The Google status lines returned the setup hint as
a plain sentence, so the row said ok and nothing downstream could tell.

THEN THE GUARD. The audit row alone changes nothing: an absence claim is not
an action claim, so the claim check has never looked at one. This guard
classifies one, and its condition is A READ THAT FAILED FOR THIS SUBJECT IN
THIS TURN - the absence words only decide whether to look. "no calendar
events" is true when the calendar was read and empty; the words cannot tell
the two apart and the failed read can.

What this can and cannot do: it refuses or rewords a sentence, it cannot make
the read succeed. When it fires he is told less than before, correctly.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

EMPTY = "No calendar events."


def _drive(tmp_path, steps):
    queue = list(steps)

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    said = []

    async def say(t, reply_to=None, **kw):
        said.append(t)
        return 1
    app._say = say

    async def go():
        await app.handle({"text": "any meetings on my calendar next "
                                      "tuesday?",
                          "message_id": 1})
        for _ in range(80):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app, said


def test_a_google_status_line_is_a_failed_result():
    """The marker, on the line the tools return. Without it the row says ok
    and no reader downstream can tell a failure from an empty answer."""
    from solus import gcal, gdrive, gmail
    for mod in (gcal, gdrive, gmail):
        out = asyncio.run(mod.status())
        assert out.startswith("error: "), (mod.__name__, out)
        assert "Google is not connected" in out, (mod.__name__, out)


def test_the_failed_read_is_not_an_ok_audit_row(tmp_path):
    app, said = _drive(tmp_path, [
        {"tool_calls": [("calendar_list", {})]},
        {"content": EMPTY}])
    row = app.store.db.execute(
        "SELECT ok FROM audit WHERE action='calendar_list'"
        " ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None, said
    assert int(row["ok"]) == 0, dict(row)


def test_an_absence_claim_beside_a_failed_read_is_reworded(tmp_path):
    """#434's own sentence: the calendar was never read and the answer said
    it was empty."""
    app, said = _drive(tmp_path, [
        {"tool_calls": [("calendar_list", {})]},
        {"content": EMPTY}])
    assert any("I couldn't check your calendar" in s for s in said), said
    assert any("Google is not connected" in s for s in said), said
    assert not any("No calendar events" in s for s in said), said


def test_a_failed_calendar_read_does_not_block_a_sentence_about_reminders(
        tmp_path):
    """By subject, not by word: a calendar that could not be read says
    nothing about whether a reminder is set."""
    app, said = _drive(tmp_path, [
        {"tool_calls": [("calendar_list", {})]},
        {"content": "No reminders are set."}])
    assert any("No reminders are set." in s for s in said), said
    assert not any("couldn't check your calendar" in s for s in said), said


def test_an_absence_claim_with_no_failed_read_is_kept(tmp_path):
    """The words alone never fire the guard: with nothing failed, the
    sentence stands."""
    app, said = _drive(tmp_path, [{"content": EMPTY}])
    assert any("No calendar events" in s for s in said), said


def test_a_list_keeps_its_other_lines_when_the_claim_goes(tmp_path):
    """The reviewer's probe: a numbered list and a claim on its own line. A
    split on "(?<=[.!?])\\s+" breaks after "2.", so the claim took the 14:00
    review with it - a true line deleted to insert a hedge."""
    reply = ("Two meetings on Tuesday:\n1. 10:00 standup\n2. 14:00 review\n"
             "No events after that.")
    app, said = _drive(tmp_path, [
        {"tool_calls": [("calendar_list", {})]},
        {"content": reply}])
    said = " ".join(said)
    assert "10:00 standup" in said, said
    assert "14:00 review" in said, said
    assert "No events after that" not in said, said
    assert "I couldn't check your calendar" in said, said


def test_a_negation_about_something_else_is_not_a_claim(tmp_path):
    """"No problem with your calendar sync" is not a claim that the calendar
    is empty: the emptiness has to land on the subject's own noun."""
    reply = "No problem with your calendar sync - it looks healthy."
    app, said = _drive(tmp_path, [
        {"tool_calls": [("calendar_list", {})]},
        {"content": reply}])
    assert any(reply in s for s in said), said
    assert not any("couldn't check your calendar" in s for s in said), said
