"""His reminder ask is a row, not a task.

"set a daily reminder at 12:30 am to check the box" came back on the box as
"That reminder change did not go through", with nothing written. The turn
had been delegated: the model called delegate_task, the worker is not
offered set_reminder (by design), so the worker's refusal was the whole
outcome and the guard turned it into the line he saw.

A reminder turn is not offered delegation, and set_reminder stays on it, so
the ask lands on the lane that can write it.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)
# NO TIME ON PURPOSE (12-17): a cadence with a resolved time is set by the
# product itself now, so the model is never called and there is no tools
# array to read. "remind me to check the box" resolves to no time, so the
# turn reaches the model - which is what this test is about.
MSG = "remind me to check the box"


def _offered(tmp_path, text, steps):
    app, srv = make_app(tmp_path, {"front": list(steps), "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    said = []

    async def say(t, reply_to=None, **kw):
        said.append(t)
        return True
    app._say = say

    async def go():
        await app.handle({"text": text, "message_id": 1})
        for _ in range(60):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    names = set()
    for r in srv.requests:
        for t in (r.get("tools") or []):
            fn = (t or {}).get("function") or {}
            if fn.get("name"):
                names.add(fn["name"])
    return names, app, said


def test_a_reminder_turn_is_not_offered_delegation(tmp_path):
    names, app, said = _offered(tmp_path, MSG, [{"content": "ok"}])
    assert "set_reminder" in names, names
    assert "delegate_task" not in names, (
        "a reminder turn was offered delegation, and the worker cannot "
        "write a schedule")


def test_a_work_turn_is_still_offered_delegation(tmp_path):
    names, app, said = _offered(
        tmp_path, "research three standing desks and compare them",
        [{"content": "ok"}])
    assert "delegate_task" in names, names


def test_the_reminder_lands_when_the_model_sets_it(tmp_path):
    steps = [{"tool_calls": [("set_reminder",
                              {"when": "daily at 12:30 am",
                               "text": "check the box"})]},
             {"content": "Done."}]
    # THIS TEST NEEDS THE MODEL'S TURN, so its ask carries a time and no
    # cadence word: the product sets a cadence with a resolved time itself
    # now, and a test of the model's own call has to be a turn the model gets.
    # main 12-17: a cadence is his or it is not set, so a test of the
    # model's own call needs a turn that carries the cadence he wants set.
    # The old ask named a time and no cadence, and the model's "daily"
    # was refused - correctly - as an invented cadence.
    names, app, said = _offered(tmp_path, "remind me every day at 12:30 am "
                                "to check the box", steps)
    rows = app.store.schedules_all()
    assert len(rows) == 1, rows
    assert rows[0]["cron"] == "30 0 * * *", rows[0]["cron"]
