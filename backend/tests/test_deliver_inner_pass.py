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


# ------------------------------------------------- the four failure branches
# that wrote a row, a line and a delivered mark in one breath

SHRUG = ('I do not know what "deploy check 8b996b40" refers to. '
         "Say the word and I'll try again.")
REPORT = ("I was unable to complete this task. Here's what I found and what "
          "is still open.\n\n"
          + "The deploy log shows three runs; the second failed at the "
            "migration step and the third was cancelled. " * 8
          + "\n" + SHRUG)


def test_a_refused_say_as_is_line_does_not_close_the_task(tmp_path):
    """A line composed where the worker's absence was already known. Refused,
    the task used to close anyway."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("read the library page", "b", origin_msg=3)
    seen = _traced(app)
    _refuse(app)
    try:
        _run_branch(app, tid, ok=False, say_as_is=True,
                    text="The library page would not open, so nothing was "
                         "checked.")
        assert not _delivered(app, tid)
        assert _said_any(app, "library page") == []
        assert "say_as_is_not_said" in [e for e, _f in seen]
    finally:
        srv.stop()


def test_a_refused_kept_report_does_not_close_the_task(tmp_path):
    """The shrug's report is the content, and the question follows it. Refused,
    neither the row nor the mark may stand."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("deploy check", "b", origin_msg=3)
    seen = _traced(app)
    _refuse(app)
    try:
        _run_branch(app, tid, ok=False, text=REPORT)
        assert not _delivered(app, tid)
        assert _said_any(app, "unable to complete") == []
        kept = [f for e, f in seen if e == "referent_shrug_kept_report"]
        assert kept and kept[-1]["said"] is False, kept
    finally:
        srv.stop()


def test_a_refused_referent_question_does_not_close_the_task(tmp_path):
    """A bare shrug is only the question. Refused, the task stays open."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("deploy check", "b", origin_msg=3)
    seen = _traced(app)
    _refuse(app)
    try:
        _run_branch(app, tid, ok=False, text=SHRUG)
        assert not _delivered(app, tid)
        assert _said_any(app, "do not know what") == []
        asked = [f for e, f in seen if e == "referent_shrug_asked"]
        assert asked and asked[-1]["said"] is False, asked
    finally:
        srv.stop()


def test_a_refused_blocked_report_does_not_close_the_task(tmp_path):
    """A blocked report is the full message. Refused, the task used to be
    closed with the report still only in the row."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("fetch the folder", "b", origin_msg=3)
    app.store.task_finish(tid, "blocked",
                          "Blocked: I need access to that folder.", [])
    seen = _traced(app)
    _refuse(app)
    try:
        _run_branch(app, tid, ok=False,
                    text="Blocked: I need access to that folder.")
        assert not _delivered(app, tid)
        assert _said_any(app, "need access to that folder") == []
        assert "blocked_report_not_said" in [e for e, _f in seen]
    finally:
        srv.stop()


def test_a_blocked_report_that_landed_closes_the_task_once(tmp_path):
    """The other half: delivered, the report is one row and the task closes."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("fetch the folder", "b", origin_msg=3)
    app.store.task_finish(tid, "blocked",
                          "Blocked: I need access to that folder.", [])
    try:
        _run_branch(app, tid, ok=False,
                    text="Blocked: I need access to that folder.")
        assert _delivered(app, tid)
        assert len(_said_any(app, "need access to that folder")) == 1
    finally:
        srv.stop()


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


# ------------------------------------------------ the sentence that says the
# file came back under the wrong name: the files landed, the sentence may not

def _mismatch_payload(tmp_path, app):
    tid = app.store.task_create("Critique less harsh", "rebuild it",
                                origin_msg=3)
    app.store.kv_set(f"expect_name:{tid}", "critique-new.pdf")
    wrong = tmp_path / "critique.pdf"
    wrong.write_bytes(b"%PDF-1.4\nThe critique, rebuilt.\n")
    app.store.task_finish(tid, "done", "Here is the rebuilt critique.",
                          [str(wrong)])
    return tid, {"task_id": tid, "ok": True,
                 "text": "Here is the rebuilt critique.",
                 "files": [str(wrong)]}


def test_a_refused_name_mismatch_is_traced_as_not_told(tmp_path):
    """The file did land, so the task is delivered either way. What must not
    happen is a row claiming he was told the name changed when the sentence
    was refused."""
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    seen = _traced(app)
    tid, res = _mismatch_payload(tmp_path, app)

    async def refuse(text, *a, **k):
        return None
    app.tg.send = refuse
    try:
        asyncio.run(asyncio.wait_for(app._deliver(res), 30))
        told = [f for e, f in seen if e == "delivered_name_mismatch"]
        assert told and told[-1]["said"] is False, told
        assert _said_any(app, "rather than critique-new.pdf") == []
    finally:
        srv.stop()


def test_a_name_mismatch_that_landed_is_traced_as_told(tmp_path):
    """The other half: said, it is one row and the trace says so."""
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    seen = _traced(app)
    tid, res = _mismatch_payload(tmp_path, app)
    try:
        asyncio.run(asyncio.wait_for(app._deliver(res), 30))
        told = [f for e, f in seen if e == "delivered_name_mismatch"]
        assert told and told[-1]["said"] is True, told
        assert len(_said_any(app, "rather than critique-new.pdf")) == 1
    finally:
        srv.stop()


# ---------------------------------------- the two marks that mean "closed, not
# said". Both are decisions, not moves: the record is right and nothing was said

def test_a_silent_schedule_closes_its_task_without_claiming_a_line(tmp_path):
    """He set the schedule to silent, so the result lives in /runs and the
    chat hears nothing. The mark is right - it keeps the delivery sweep from
    speaking for a silence he asked for - and the trace must not call it a
    delivery."""
    app, srv = make_app(tmp_path, [])
    seen = _traced(app)
    tid = app.store.task_create("morning prices", "b", origin_msg=3)
    app.store.kv_set(f"task_silent:{tid}", "1")
    try:
        _run_branch(app, tid, ok=True, text=ANSWER)
        assert _delivered(app, tid)
        assert [k for k, _b in app.tg.sent] == [], app.tg.sent
        marked = [f for e, f in seen if e == "schedule_silent_marked"]
        assert marked and marked[-1]["said"] is False, marked
    finally:
        srv.stop()


def test_a_suppressed_late_failure_closes_the_task_and_says_it_said_nothing(
        tmp_path):
    """The ask was answered already, so a failure for it is not a second
    message. The row closes and the trace says no line went with it."""
    app, srv = make_app(tmp_path, [])
    seen = _traced(app)
    tid = app.store.task_create("fare check", "cheapest fare", origin_msg=3)
    app.store.kv_set("ask_said:3", '{"tid": 99, "mid": 7, "text": "x"}')
    try:
        _run_branch(app, tid, ok=False,
                    text="That one failed: the page would not load.")
        assert _delivered(app, tid)
        assert [k for k, _b in app.tg.sent] == [], app.tg.sent
        told = [f for e, f in seen if e == "late_failure_suppressed"]
        assert told and told[-1]["said"] is False, told
    finally:
        srv.stop()
