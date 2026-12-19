"""The live burst shape, as a test (#57).

Issue #57 was filed from a live observation: five messages sent together
while a task ran, and a duplicate task titled from a fragment. The
live-testing lane re-ran it on this head and the duplicate does not happen:
one task, the amendment and the fragment recorded as owner notes on it, and
the no-overlap request answered as its own question rather than folded in.

This file is that transcript, as a test, so the shape is held rather than
remembered. The messages are the lane's own words; the judge is patched to a
deterministic answer, as the other steering tests do, because what is under
test is what happens to a message once the judge has spoken.
"""
import asyncio

from test_core import make_app

# the live transcript, at dbc14afd: one task, then three messages 1.2s apart
TASK_ASK = "research the best standing desks under 300 dollars and write it up"
AMENDMENT = "also check what the same desks cost in euros"
NEW_WORK = "book me a table at a Sichuan restaurant on Friday night"
FRAGMENT = "and keep it short"


def _wait_for(pred, tries=400, gap=0.05):
    async def _w():
        for _ in range(tries):
            if pred():
                return True
            await asyncio.sleep(gap)
        return False
    return _w()


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_the_live_burst_shape_holds(tmp_path):
    """One task, two notes, and the no-overlap ask answered on its own."""
    app, srv = make_app(tmp_path, {
        "front": [
            {"tool_calls": [("delegate_task", {"title": "standing desks",
                                               "brief": TASK_ASK})]},
            {"content": "On it."},
            # the no-overlap ask is answered, not folded into the running task
            {"content": "Which Sichuan place - do you have one in mind?"},
            {"content": "answered"},
        ],
        "worker": [
            {"delay": 5.0,
             "tool_calls": [("write_file", {"path": "w.txt",
                                            "content": "step one"})]},
            {"delay": 0.2, "content": "done\nSTATUS: DONE"}]})
    app.cfg.burst_debounce = 0.5
    app.cfg.chain_hold = 0.5
    app.cfg.chain_max_hold = 4.0

    async def judge(text, task):
        return text in (AMENDMENT, FRAGMENT)

    app._is_steer = judge

    async def go():
        turn = asyncio.create_task(app.handle(
            {"text": TASK_ASK, "message_id": 1}))
        assert await _wait_for(lambda: app.store.tasks())
        assert await _wait_for(
            lambda: any(r["status"] == "running" for r in app.store.tasks()))
        for mid, text in ((2, AMENDMENT), (3, NEW_WORK), (4, FRAGMENT)):
            await app._route({"text": text, "message_id": mid})
            await asyncio.sleep(1.2)
        await asyncio.wait_for(turn, timeout=30)
        await _wait_for(
            lambda: all(r["status"] != "running" for r in app.store.tasks()))
        await asyncio.sleep(1.0)

    try:
        asyncio.run(asyncio.wait_for(go(), timeout=60))
    finally:
        srv.stop()

    rows = app.store.tasks()
    assert len(rows) == 1, (
        "the burst started a second task: "
        + repr([r["title"] for r in rows]))
    told = " ".join(
        " ".join(str(m.get("content", "")) for m in (r.get("messages") or []))
        for r in srv.requests if "Update from the owner" in
        " ".join(str(m.get("content", "")) for m in (r.get("messages") or [])))
    # both notes reached the worker and were consumed, as in the live run
    assert AMENDMENT in told, told
    assert FRAGMENT in told, told
    assert any("Sichuan" in t for t in _texts(app)), _texts(app)



def test_the_judge_is_asked_before_a_command_path_claims_the_message(tmp_path):
    """THE GATE ABOVE THE COMMAND PATH (12-19, #57).

    The steer check ran only after _plain_command, so a message a command path
    claims - a pending pick, a verbosity word, a fragment of a burst - was
    never offered to the judge at all, and the work it amended answered him in
    the wrong words. This pins the order rather than one regex: a command path
    that claims everything is installed while one task runs, and the message
    must reach the judge and the task without ever reaching that path.
    """
    app, srv = make_app(tmp_path, {
        "front": [{"tool_calls": [("delegate_task", {"title": "standing desks",
                                                     "brief": TASK_ASK})]},
                  {"content": "On it."}],
        "worker": [{"delay": 5.0,
                    "tool_calls": [("write_file", {"path": "w.txt",
                                                   "content": "step one"})]},
                   {"delay": 0.2, "content": "done\nSTATUS: DONE"}]})
    app.cfg.burst_debounce = 0.5
    app.cfg.chain_hold = 0.5
    app.cfg.chain_max_hold = 4.0

    async def judge(text, task):
        return text == AMENDMENT

    app._is_steer = judge
    claimed = []

    async def claiming_command(text, item):
        claimed.append(text)
        return True                     # a path that claims every message

    async def go():
        turn = asyncio.create_task(app.handle(
            {"text": TASK_ASK, "message_id": 1}))
        assert await _wait_for(
            lambda: any(r["status"] == "running" for r in app.store.tasks()))
        app._plain_command = claiming_command
        await app._route({"text": AMENDMENT, "message_id": 2})
        await asyncio.sleep(1.5)
        await asyncio.wait_for(turn, timeout=30)
        await _wait_for(
            lambda: all(r["status"] != "running" for r in app.store.tasks()))
        await asyncio.sleep(0.5)

    try:
        asyncio.run(asyncio.wait_for(go(), timeout=60))
    finally:
        srv.stop()

    assert claimed == [], (
        "a command path claimed the message before the judge saw it: "
        + repr(claimed))
    told = " ".join(
        " ".join(str(m.get("content", "")) for m in (r.get("messages") or []))
        for r in srv.requests if "Update from the owner" in
        " ".join(str(m.get("content", "")) for m in (r.get("messages") or [])))
    assert AMENDMENT in told, told
