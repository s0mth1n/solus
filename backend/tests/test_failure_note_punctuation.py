"""The "One thing did not go through: <reason>." note ends the reason once
(12-19).

The note always added a full stop, and _owner_safe_failure only trimmed a
trailing "." from the reason. A reason that ends in a question - the month-end
refusal from PR #75, "...takes a day from the 1st to the 28th - which day
should it be?" - reached him as "which day should it be?.". The join now
keeps the reason's own end mark and adds a full stop only when it has none.
"""
import asyncio

import pytest

from solus import agent as ag
from test_core import make_app, run


@pytest.mark.parametrize("reason,want", [
    ("which day should it be?", "which day should it be?"),
    ("that is not allowed!", "that is not allowed!"),
    ("could not read the time", "could not read the time."),
    ("could not read the time.", "could not read the time."),
    ("it said \"no\"", "it said \"no\"."),
    ("is it (really) the 31st?)", "is it (really) the 31st?)"),
    ("wait\u2026", "wait\u2026"),
])
def test_the_note_ends_the_reason_once(reason, want):
    note = ag._failure_note(reason)
    assert note == f"One thing did not go through: {want}", note
    for bad in ("?.", "!.", "..", "\u2026."):
        assert not note.endswith(bad), note


def test_the_month_end_refusal_is_said_without_a_stray_full_stop(tmp_path):
    """End to end: he asks for a reminder on the 31st, the parser refuses it
    with a question, the model claims success, and the forced note carries
    the question as it is (seen live: "...which day should it be?.")."""
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("schedule_task", {
            "when": "the 31st of every month at 9am",
            "text": "pay the card bill"})]},
        {"content": "all set!"}],
        "worker": [{"content": "done"}]})
    app.cfg.timezone = "Asia/Kolkata"

    async def go():
        await app.handle(
            {"text": "remind me to pay the card bill on the 31st of every "
                     "month at 9am", "message_id": 1})
        await asyncio.sleep(0.4)
    try:
        run(asyncio.wait_for(go(), timeout=30))
    finally:
        srv.stop()
    texts = [b for k, b in app.tg.sent if k == "text"]
    notes = [t for t in texts if "did not go through" in t]
    assert notes, texts
    joined = " ".join(notes)
    assert "which day should it be?" in joined, joined
    assert "?." not in joined, joined
    assert app.store.schedules_all() == []
