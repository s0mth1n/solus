"""The _deliver_inner pass: every write follows the send it claims.

DELIVER_INNER_MAP.md at the repo root maps this function. The defect class is
one shape repeated through it: a row, a trace or a delivered mark written as if
a line landed, whether or not the send went. A refused send then leaves a record
saying he was told, and a task closed with nothing on the wire - which also
disarms the delivery sweep, because it only retries rows that are still open.

A DELIVERY-PATH TEST MUST REFUSE EVERY WAY A LINE CAN LEAVE. Refusing only
tg.send does not drive the path at all: an answer with no files is sent as a
document built from it, so a test that refuses send alone stays green on a path
it never blocked. This harness refuses send, send_document, send_photo,
send_voice and send_album.

Two entry points, on purpose. The tests named for the ordinary path drive
_deliver, because that is what a real turn does. The tests for one branch of the
function call _deliver_inner, because the pipeline above it rewrites the payload
(_deliver flattens a report's newlines long before the branch that reads them)
and a branch test should not depend on which other guards ran first.

Each fix is paired with the test that must stay green: a fix that keeps the
record off a refused send must not keep it off a delivered one.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from test_core import make_app


def _traced(app):
    """Every trace event with its fields, so a test can ask which step
    happened rather than which name appeared: the delivery's steps all share
    the event name deliver_step."""
    seen = []
    orig = app.trace

    def both(event, **fields):
        seen.append((event, fields))
        return orig(event, **fields)
    app.trace = both
    return seen


def _steps(seen):
    return [f.get("step") for e, f in seen if e == "deliver_step"]


def _refuse(app):
    """Refuse every way a line or a file can leave."""
    async def refuse(*a, **k):
        return None
    app.tg.send = refuse
    for name in ("send_document", "send_photo", "send_voice", "send_album"):
        if hasattr(app.tg, name):
            setattr(app.tg, name, refuse)


def _assistant_rows(app):
    return [r[0] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE role='assistant'").fetchall()]


def _delivered(app, tid):
    return bool(app.store.task_get(tid)["delivered"])


def _said_any(app, needle):
    return [r for r in _assistant_rows(app) if needle in r]


ANSWER = "The cheapest fare was 8,400 rupees."


def _run(app, tid, text=ANSWER, ok=True, files=None):
    """Through the real entry point, the way a finished worker's result
    arrives."""
    asyncio.run(asyncio.wait_for(app._deliver(
        {"task_id": tid, "ok": ok, "text": text, "files": files or []}), 30))


def _run_branch(app, tid, **payload):
    """Straight into the function under pass, for one branch of it."""
    res = {"task_id": tid, "ok": True, "text": "", "files": []}
    res.update(payload)
    asyncio.run(asyncio.wait_for(app._deliver_inner(res), 30))


# --------------------------------------------------------------- the ordinary
# path: an answer with no files, which is what most turns produce

def test_a_refused_answer_is_not_marked_delivered(tmp_path):
    """The seventh site, and the worst of them: the path every ordinary answer
    takes. Refuse every send and the task used to close anyway, so the sweep
    had nothing left to retry and the one thing he never heard was that
    nothing arrived."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("fare check", "cheapest fare to Delhi",
                                origin_msg=3)
    _refuse(app)
    try:
        _run(app, tid)
        assert not _delivered(app, tid), (
            "the task was closed with nothing on the wire")
        assert _said_any(app, "8,400") == []
    finally:
        srv.stop()


def test_a_refused_answer_is_traced_as_not_marked(tmp_path):
    """The log has to say which happened: marked, held, or not marked."""
    app, srv = make_app(tmp_path, [])
    seen = _traced(app)
    tid = app.store.task_create("fare check", "cheapest fare to Delhi",
                                origin_msg=3)
    _refuse(app)
    try:
        _run(app, tid)
        assert "not_marked" in _steps(seen), _steps(seen)
    finally:
        srv.stop()


def test_a_refused_answer_does_not_get_a_done_mark(tmp_path):
    """He reads the reaction before the text. A done mark on a turn where
    nothing left says delivered for a line that never went."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("fare check", "cheapest fare to Delhi",
                                origin_msg=3)
    _refuse(app)
    try:
        _run(app, tid)
        assert app.tg.reacts == [], app.tg.reacts
    finally:
        srv.stop()


def test_an_answer_that_landed_is_recorded_once_and_closes_the_task(tmp_path):
    """The other half: with the send working, the row is written and the task
    closes. A fix that keeps the row off a refused send must not keep it off a
    delivered one."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("fare check", "cheapest fare to Delhi",
                                origin_msg=3)
    try:
        _run(app, tid)
        assert _delivered(app, tid)
        assert len(_said_any(app, "8,400")) == 1, _assistant_rows(app)
        assert (3, "\U0001f4af") in app.tg.reacts, app.tg.reacts
    finally:
        srv.stop()


SHRUG = ('I do not know what "deploy check 8b996b40" refers to. '
         "Say the word and I'll try again.")
REPORT = ("I was unable to complete this task. Here's what I found and what "
          "is still open.\n\n"
          + "The deploy log shows three runs; the second failed at the "
            "migration step and the third was cancelled. " * 8
          + "\n" + SHRUG)


def test_a_report_kept_beside_its_shrug_survives_being_flattened():
    """The kept-report branch is only reachable if the helper can find the
    report in the text the delivery path actually has: _back_out_claim rejoins
    it as one line, so a line-based rule threw the report away with the shrug
    and the question replaced it - the live bug the helper was written for."""
    from solus import agent as _agent
    flat = " ".join(REPORT.split())
    kept = _agent._report_without_the_shrug(flat)
    assert kept and "migration step" in kept, kept[:120]
    assert "deploy check 8b996b40" not in kept
    assert "Say the word" not in kept
