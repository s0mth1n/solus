"""A denial composed before the write is stale once the write lands (#284).

He asked for a reminder. The model called `schedule_task` and said
"Scheduled.". The claim guard ran BEFORE the reminder backstop, judged that
sentence against a store with no row in it, and replaced it with "I did not
change your reminders: nothing was written, so nothing changed." The backstop
then wrote the row a moment later, so the ack it composes ("Reminder set for
...") and that denial were merged and delivered as ONE message: the true
sentence and a denial of it, in the same breath. The record and the sentence
disagree, which is the shape of the whole class (#256, #255, #28).

WHAT THIS FILE PINS, AND HOW. It drives the real app through `app.handle` and
asserts on THE TEXT HE READS, not on a helper's return value: one message, the
ack, and no denial of it. The helper assertions the first version made could
not fail for the defect - they called `_stale_denial_dropped` directly, so a
tree without the fix went red with an ImportError on the new symbol instead of
with the two sentences he actually got. Here a tree without the fix fails on
the sentence that reached him.

WHY THIS ASK. The guard has a deferral for a reminder ask whose words carry a
cue the time-ask list knows ("remind me ...", "set a reminder ..."): it steps
back and the sentence is judged again after the backstop. A reminder ask the
list does not know - "don't let me forget to stretch at 5:40 pm" is one; the
ask is read from the cue words in `_reminder_asked`, which are wider - still
reaches the guard before the write, and that is the pre-write judgement this
issue is about. Measured on this tree: the guard composes its denial
(`reminder_claim_unbacked`), the backstop writes the row, and the ack is held
for the reply - the live lane's sequence, on a turn the harness can drive.

THE NEGATIVE CONTROL is the other half of the rule: a write that did not land
marks nothing, so the denial is not this fix's to remove and still reaches
him. It is a separate defect that the backstop composes its ack from the
parsed time rather than from the row it wrote, so a failed write is
acknowledged too; that is not #284's and is not pinned here.
"""
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 21, 5, 11, tzinfo=IST)
ASK = "don't let me forget to stretch at 5:40 pm"
DUE = datetime(2026, 12, 21, 17, 40, tzinfo=IST).timestamp()
ACK_OPENS = "Reminder set for Mon 21 Dec, 5:40 PM"
# the sentence the guard composes, quoted as he reads it: the test may not
# import the symbol, because a tree without the fix has no symbol and the
# failure would then be an ImportError rather than the two sentences
DENIAL = ("I did not change your reminders: nothing was written, "
          "so nothing changed.")
STEPS = [{"tool_calls": [("schedule_task",
                          {"when": "at 5:40 pm", "text": "stretch"})]},
         {"content": "Scheduled."}]


def _turn(tmp_path, fail_write=False):
    """One turn of the real app: his clock fixed, the model scripted, the
    reminder write optionally refused."""
    queue = list(STEPS)

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: (NOW if ts is None
                                      else datetime.fromtimestamp(ts, IST))
    if fail_write:
        app.store.reminder_add = lambda *a, **k: None

    async def go():
        await asyncio.wait_for(app.handle({"text": ASK, "message_id": 1}),
                               timeout=60)
        for _ in range(80):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    said = [b for k, b in app.tg.sent if k == "text"]
    rows = [dict(r) for r in app.store.db.execute(
        "SELECT id, due, text, msg_id FROM reminders").fetchall()]
    return app, said, rows


def _traced(app, event):
    """Every trace line with this event name, from the log the app wrote."""
    try:
        lines = open(app._log_path, encoding="utf-8").read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("event") == event:
            out.append(row)
    return out


def test_the_message_he_reads_is_the_ack_and_not_a_denial_of_it(tmp_path):
    """THE LIVE SEQUENCE, driven through the turn.

    The guard's denial is composed before the backstop's write, so the write
    is what makes it stale; the message he reads must be the ack alone. On a
    tree without the fix this is one message carrying both sentences, which is
    what he was sent on the live lane."""
    app, said, rows = _turn(tmp_path)
    # the defect was live in this turn: the guard judged the model's claim
    # against a store that did not yet hold the row
    assert _traced(app, "reminder_claim_unbacked"), \
        [r.get("event") for r in _traced(app, "reminder_backstop")]
    # and the backstop wrote it, for this message
    assert len(rows) == 1, rows
    assert rows[0]["msg_id"] == 1, rows
    assert abs(rows[0]["due"] - DUE) < 1.0, rows
    # THE ASSERTION THE BITE RESTS ON: what he reads
    assert len(said) == 1, said
    assert said[0].startswith(ACK_OPENS), said
    assert DENIAL not in said[0], (
        "he was told the reminder is set and, in the same message, that "
        "nothing was written: " + said[0])


def test_a_write_that_did_not_land_is_still_denied(tmp_path):
    """The control: no row, so nothing was marked stale, so the correction is
    true and reaches him. A fix that stops denying anything is worse than the
    defect (the issue's own words)."""
    app, said, rows = _turn(tmp_path, fail_write=True)
    assert rows == [], rows
    assert _traced(app, "reminder_claim_unbacked"), "the guard did not judge"
    assert any(DENIAL in b for b in said), (
        "a correction with no row behind it was removed: " + str(said))
