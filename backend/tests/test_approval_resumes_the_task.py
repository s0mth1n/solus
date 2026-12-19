"""Tapping yes must actually let the work continue (12-18).

Measured on main: `test_approval_flow` took 20.6s because it tapped
"ap:<id>:once", a callback this product never emits - the buttons are
ap:<id>, ap:<id>:always and deny:<id> - so the tap was a silent no-op and the
task sat at `running` for the whole window while a weaker assertion let the
test pass. With the real button the same tap resumes the work in about a
second, which is what these pin: the work moving, not the wording.

These assert the work, not the wording: after the tap the task reaches a
terminal state, and nothing is left waiting that he did not ask for.
"""
import asyncio

import pytest

from test_core import make_app, run


def _script():
    return [
        {"tool_calls": [("delegate_task", {"title": "t", "brief": "b"})]},
        {"content": "On it."},
        {"tool_calls": [("shell", {"command": "git push origin main"})]},
        {"content": "pushed"},
    ]


async def _card_out(app, tries=400):
    for _ in range(tries):
        if any("exact command:" in b and "git push origin main" in b
               for k, b in app.tg.sent if k == "text"):
            return True
        await asyncio.sleep(0.05)
    return False


def _tap_and_watch(tmp_path, seconds=10.0):
    app, srv = make_app(tmp_path, _script())

    async def go():
        await app.handle({"text": "ship it", "message_id": 1})
        assert await _card_out(app), f"no approval ask: {app.tg.sent}"
        tapped = next(iter(app.pending_approvals))
        await app.handle({"callback_id": "cb1",
                          # the button the card actually carries: the card
                          # offers ap:<id>, ap:<id>:always and deny:<id>
                          "data": f"ap:{tapped}", "message_id": 99})
        deadline = seconds
        while deadline > 0:
            st = app.store.tasks()[0]["status"]
            if st != "running":
                break
            await asyncio.sleep(0.05)
            deadline -= 0.05
        return (app.store.tasks()[0]["status"],
                [k for k in app.pending_approvals if k != tapped], tapped)

    try:
        return run(asyncio.wait_for(go(), timeout=60))
    finally:
        srv.stop()


@pytest.mark.usefixtures("proven_sandbox")
def test_the_task_finishes_after_the_owners_tap(tmp_path):
    status, left, tapped = _tap_and_watch(tmp_path)
    assert status != "running", (
        f"the task is still running after the tap on {tapped}: the owner "
        f"answered and the work did not move")


@pytest.mark.usefixtures("proven_sandbox")
def test_the_tap_leaves_nothing_else_waiting(tmp_path):
    """A second card id after one tap means he answered and was asked
    again - which reads as the product ignoring him."""
    _status, left, tapped = _tap_and_watch(tmp_path)
    assert left == [], (
        f"tapped {tapped}, and these are still waiting: {left}")
