"""A steer that shares words with the running job folds in as a note; one that
shares nothing is its own ask (VISION rule_22).

WHY THIS IS A TEST AND NOT A CHANGE. The code already does both halves:
`Solus._is_steer` returns early as new work when `_is_new_request(text)` and
`_topic_overlap(text, task) == 0` (trace `steer_skipped_new_topic`), and
`Solus._steer` notes the message on the task. Nothing pinned either half with
the rule's own examples, so a later change to the overlap gate could turn an
unrelated ask into a note on somebody else's job - the ask is then
acknowledged with a reaction, never becomes a task, and he cannot see the loss
or cancel it.

The judge is NOT stubbed: the mock answers its own question ("Is he AMENDING
that task"), which is the only honest way to hold this, because a test that
stubs `_is_steer` holds nothing (COMPARISON row 6). The counter for "was the
judge asked" lives in that same answer, not in a scan of the request log, so a
fixture that cannot find the question cannot silently report zero calls.

MEASURED ON MAIN, and the reason two of these tests are shaped the way they
are: the rule's own example "book me a table on Friday night" is refused by the
*other-subject* gate ("Friday" is a name) rather than the overlap gate, and
"also check ..." is caught by `_AMEND_REFS` before the question guard. Both are
refusals or folds by a different door, so each test says which door it is
pinning instead of pretending they are one.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

TITLE = "Compare standing desk prices"
BRIEF = "compare prices of the three standing desks I sent"
JUDGE_Q = "Is he AMENDING that task"


def _users(body) -> str:
    return "\n".join(str(m.get("content") or "")
                     for m in (body.get("messages") or [])
                     if m.get("role") == "user")


def _app(tmp_path, answers):
    """The app, a judge that answers from `answers` in order, and a worker
    that never finishes - a running task is what a steer is measured against."""
    queue = list(answers)
    asked = []

    def front(body):
        if JUDGE_Q in _users(body):
            asked.append(_users(body))
            return {"content": queue.pop(0) if queue else ""}
        return {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [front],
                                   "worker": [lambda b: {"content": "ok"}]})

    async def _hold(*a, **k):
        await asyncio.sleep(3600)
    app._worker_run = _hold
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))
    return app, srv, events, asked


async def _started(app):
    await app.delegate(TITLE, BRIEF)
    for _ in range(200):
        running = app.store.running_tasks()
        if running:
            return running[0]
        await asyncio.sleep(0.02)
    raise AssertionError("the task never reached running")


def _drive(tmp_path, answers, text):
    app, srv, events, asked = _app(tmp_path, answers)

    async def go():
        task = await _started(app)
        out = await app._maybe_steer(text, 2)
        return task, out
    try:
        task, out = asyncio.run(go())
    finally:
        srv.stop()
    return app, srv, events, asked, task, out


def test_an_ask_that_shares_nothing_never_reaches_the_judge(tmp_path):
    """A new request with no word in common with the running job. The overlap
    gate refuses it before the judge is asked - that early return is what the
    registry mutation deletes, and this is the test that reds when it goes."""
    app, srv, events, asked, task, out = _drive(
        tmp_path, ["AMEND"], "find me a plumber in kothrud")
    assert out is False, "an unrelated ask was swallowed as a note"
    assert any(e == "steer_skipped_new_topic" for e, _f in events), (
        [e for e, _f in events][-12:])
    assert asked == [], "the overlap gate let an unrelated ask reach the judge"
    assert app.store.notes_take(task["id"]) == [], (
        "the ask was noted on the running task")


def test_a_table_booking_during_a_desk_comparison_is_its_own_ask(tmp_path):
    """The rule's own example. On main it is refused by the other-subject gate
    ("Friday" is a name) rather than the overlap gate: a second door, the same
    behaviour - no note, no judge, and the ask stands alone."""
    app, srv, events, asked, task, out = _drive(
        tmp_path, ["AMEND"], "book me a table on Friday night")
    assert out is False, "a table booking was swallowed by a desk comparison"
    assert asked == [], "an unrelated ask reached the judge"
    assert app.store.notes_take(task["id"]) == [], (
        "the ask was noted on the running task")


def test_an_ask_that_shares_words_reaches_the_judge_and_folds(tmp_path):
    app, srv, events, asked, task, out = _drive(
        tmp_path, ["AMEND"], "compare the desks in pune too")
    assert out is True, "an overlapping amendment was not folded in"
    assert asked, "the judge was never asked"
    notes = app.store.notes_take(task["id"])
    assert notes, "the amendment was not noted on the running task"
    assert any("pune" in str(n) for n in notes), notes


def test_an_amendment_phrasing_folds_in_as_a_note(tmp_path):
    """The rule's own amendment example, which reaches the judge through the
    `_AMEND_REFS` bypass rather than the question guard."""
    app, srv, events, asked, task, out = _drive(
        tmp_path, ["AMEND"], "also check what the same desks cost in euros")
    assert out is True, "an amendment phrased with 'also' was not folded in"
    notes = app.store.notes_take(task["id"])
    assert any("euros" in str(n) for n in notes), notes


def test_a_silent_judge_on_an_overlapping_ask_is_new_work(tmp_path):
    """The 12-17 decision: silence falls to NEW. A duplicate job is visible
    and cancellable; an ask noted onto another task is not."""
    app, srv, events, asked, task, out = _drive(
        tmp_path, ["", ""], "compare the desks in pune too")
    assert out is False, (
        "a silent judge swallowed the ask instead of letting it stand alone")
    assert any(e in ("steer_judge_empty_again", "steer_judge_error")
               for e, _f in events), ([e for e, _f in events][-12:],)
    assert app.store.notes_take(task["id"]) == [], (
        "the ask was noted on a task the judge never said it belonged to")
