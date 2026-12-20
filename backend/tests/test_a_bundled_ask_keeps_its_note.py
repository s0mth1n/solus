"""A bundled ask keeps its note, and the ack says only what was kept (IC-H3).

ONE MESSAGE, TWO ASKS: "remind me at 5pm to call the plumber and note that the
boiler is making a noise". The reminder belongs to the schedule lane and the
note is a fact he dictated. Measured on this tree at 6501eda8, the 12-19
guard ("a schedule operation is not a fact") read the whole message and the
memory writer refused the note half - while the reminder's own ack still said
"and noted that the boiler is making a noise". A sentence that names a note
nothing kept is the worst shape in this product: he has no reason to say it
again.

WHAT THESE TESTS PIN, each at the row or the sentence:
  - the note is kept even when the model sets the reminder and never calls
    remember, because the ack that names it is the one that keeps it;
  - the ack's clause is not decoration: a note it cannot keep is not named;
  - the row is the note he dictated, never the reminder ask it was bundled
    with, whether the model offers the note or his whole message;
  - the cancel shape from 12-19 is still refused, so the guard that made the
    note half red is narrowed and not removed.
"""
import asyncio
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app, run  # noqa: E402

# THE TIME IS NAMED (12-19): "at 5" is an hour nobody chose - 5am or 5pm -
# and set_reminder now refuses it and asks instead (owner ruling 12-17). The
# fixture names a time the product accepts, so what these tests pin is the
# note and the ack, not a parser that used to guess.
BUNDLED = ("remind me at 5pm to call the plumber and note that the boiler is "
           "making a noise")
NOTE = "the boiler is making a noise"
DENTIST = "cancel the reminder that says to call the dentist"


def _drive(script, text=BUNDLED, setup=None):
    app, srv = make_app(tempfile.mkdtemp(), script)
    app.cfg.auto_memory = True
    app.cfg.burst_debounce = 0.0
    if setup is not None:
        setup(app)

    async def go():
        await app._front_turn(text, None, 1)
    run(asyncio.wait_for(go(), timeout=25))
    texts = [t for k, t in app.tg.sent if k == "text"]
    facts = [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]
    reminders = [dict(r) for r in app.store.db.execute(
        "SELECT due, text FROM reminders ORDER BY id")]
    srv.stop()
    return texts, facts, reminders


def test_the_ack_keeps_the_note_it_names():
    """The model sets the reminder and never calls remember. The ack names
    the note, so the note must exist - and the reminder must be the ask, not
    the note it was bundled with."""
    texts, facts, reminders = _drive({"front": [
        {"tool_calls": [("set_reminder", {"text": "call the plumber",
                                          "minutes": 60})]},
        {"content": "Done."}], "memory": [], "supersede": []})
    assert any("plumber" in t and "boiler" in t for t in texts), texts
    assert any("boiler" in f for f in facts), facts
    assert len(reminders) == 1, reminders
    assert reminders[0]["text"] == "call the plumber", reminders
    assert time.time() < reminders[0]["due"], reminders


def test_a_whole_message_offered_as_a_fact_is_stored_as_the_note():
    """The model offers his whole message to remember and sets no reminder,
    so the memory writer is the only keeper here. The row is the note he
    dictated, never the reminder ask beside it."""
    texts, facts, reminders = _drive({"front": [
        {"tool_calls": [("remember", {"kind": "fact", "text": BUNDLED})]},
        {"content": "Noted."}], "memory": [], "supersede": []})
    assert facts == [NOTE], facts
    assert len(reminders) == 1, reminders


def test_a_note_it_cannot_keep_is_not_named():
    """The store keeps nothing (a group turn's "nothing private"). The
    reminder is still set and acked; the ack does not claim a note."""
    def nothing_private(app):
        app.store.remember = lambda *a, **k: 0
    texts, facts, reminders = _drive({"front": [
        {"tool_calls": [("set_reminder", {"text": "call the plumber",
                                          "minutes": 60})]},
        {"content": "Done."}], "memory": [], "supersede": []},
        setup=nothing_private)
    assert len(reminders) == 1, reminders
    assert facts == [], facts
    assert any("plumber" in t for t in texts), texts
    assert not any("boiler" in t for t in texts), texts


def test_a_cancel_is_still_not_a_fact():
    """The 12-19 shape the guard exists for: a cancel must not become a
    durable fact about him."""
    texts, facts, reminders = _drive({"front": [
        {"tool_calls": [("remember", {"kind": "fact", "text": DENTIST})]},
        {"content": "ok"}], "memory": [], "supersede": []}, text=DENTIST)
    assert facts == [], facts
    assert reminders == [], reminders


def test_the_reminder_text_does_not_swallow_the_note():
    """The backstop writes the reminder from his own words when the model set
    none. Its text is the ask; the note is the other lane's."""
    texts, facts, reminders = _drive({"front": [
        {"tool_calls": [("remember", {"kind": "fact", "text": NOTE})]},
        {"content": "Noted."}], "memory": [], "supersede": []})
    assert len(reminders) == 1, reminders
    assert "note that" not in reminders[0]["text"].lower(), reminders
    assert "boiler" not in reminders[0]["text"].lower(), reminders
    assert any("boiler" in f for f in facts), facts
