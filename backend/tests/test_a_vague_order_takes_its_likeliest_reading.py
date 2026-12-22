"""A vague order with one clear likeliest reading is done, and the reading is
named in the reply's first line (VISION rule_43).

WHAT THIS FILE PINS, and why it is not "the question got better". The front
gate on main asks and returns: `_missing_referent` fires, history holds
nothing, and the turn ends with "Which draft?" even when the cheap look found
exactly one draft. So a man who says "send me the old draft again" with one
draft on disk is asked a question whose answer he already gave.

- `test_one_candidate_is_acted_on_and_named`: one draft on disk, the order is
  carried out, the reading is in the first line of the reply, and the line
  offers the correction. **Red on main: the gate returns the question.**
- `test_a_destructive_order_still_asks`: "delete the old draft" asks first and
  deletes nothing. Trust rules win over rule 43.
- `test_two_candidates_ask_with_a_pick`: two drafts tie, so the question names
  both and carries a pick. A guess between two is not a reading.
- `test_a_correction_lands_on_the_task_the_reading_chose`: the reading is
  wrong, he corrects it, and the correction reaches the same task rather than
  starting a second one.
- `test_a_typo_heavy_order_is_not_stopped_by_the_gate`: the gate's job is to
  catch a missing OBJECT, not a misspelt one.

The trace names the reading (`referent_read_taken`, with the phrase and what
it was taken as), so a later check can tell a correct substitution from a
lucky one.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402


def _drive(tmp_path, ask, steps=None, files=("essay-draft.md",)):
    """One turn of the real app, the model scripted, what it was shown kept."""
    out = Path(tmp_path) / "out"
    out.mkdir(parents=True, exist_ok=True)
    for name in files:
        (out / name).write_text("a draft\n", encoding="utf-8")
    queue = list(steps or [{"content": "Here it is."}])
    seen = []

    def step(body):
        seen.append(body)
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    sent = []

    async def say(t, reply_to=None, **kw):
        sent.append(t)
        return True
    app._say = say
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))

    async def go():
        await app.handle({"text": ask, "message_id": 1})
        for _ in range(80):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app, events, sent, seen


def _named(events):
    return [f for e, f in events if e in ("referent_asked", "referent_read_taken")]


def test_one_candidate_is_acted_on_and_named(tmp_path):
    app, events, sent, seen = _drive(tmp_path, "send me the old draft again")
    assert not any(e == "referent_asked" for e, _f in events), (
        "the gate still asked: %r" % (_named(events),))
    read = [f for e, f in events if e == "referent_read_taken"]
    assert read, "the reading was taken and not recorded: %r" % (
        [e for e, _f in events][-12:],)
    assert read[0].get("as") == "essay-draft.md", read[0]
    assert sent, "nothing was said"
    first = sent[0].splitlines()[0]
    assert first.startswith("I took 'the old draft' as essay-draft.md"), (
        "the reading is not the reply's first line: %r" % (sent[0][:300],))
    assert "say which one you meant" in first.lower(), first
    # and the order that reached the model carries the reading, not the phrase
    assert seen, "the turn never reached the model"
    assert "essay-draft.md" in seen[-1], seen[-1][:400]


def test_a_destructive_order_still_asks(tmp_path):
    """The delete lane asks through its own trace (`delete_referent_asked`), so
    the assertion is the behaviour rather than one event name: a question went
    out, and the draft is still there."""
    app, events, sent, seen = _drive(tmp_path, "delete the old draft")
    asked = [e for e, _f in events
             if e in ("referent_asked", "delete_referent_asked")]
    assert asked, "a destructive order was acted on: %r" % (
        [e for e, _f in events][-12:],)
    assert sent and "reply yes" in sent[0].lower(), sent[:1]
    assert (Path(tmp_path) / "out" / "essay-draft.md").exists(), \
        "it deleted something after asking"
    assert app.store.db.execute(
        "SELECT count(*) AS n FROM tasks").fetchone()["n"] == 0, \
        "a destructive order started a task without asking"


def test_two_candidates_ask_with_a_pick(tmp_path):
    app, events, sent, seen = _drive(
        tmp_path, "send me the old draft again",
        files=("essay-draft.md", "letter-draft.md"))
    assert any(e == "referent_asked" for e, _f in events), (
        "two candidates were guessed between: %r" % ([e for e, _f in events],))
    said = " ".join(sent)
    assert "essay-draft.md" in said and "letter-draft.md" in said, said[:400]
    assert "I'd go with" in said, said[:400]


def test_a_correction_lands_on_the_task_the_reading_chose(tmp_path):
    """The reading was wrong and he says so. The correction has to reach the
    task the reading started, not open a second one."""
    app, events, sent, seen = _drive(
        tmp_path, "send me the old draft again",
        steps=[{"content": "Here it is."}, {"content": "Switched to the other."}])
    read = [f for e, f in events if e == "referent_read_taken"]
    assert read, "no reading to correct"
    first_task = read[0].get("task") or read[0].get("task_id")
    assert first_task, "the reading did not record the task it started: %r" % (
        read[0],)

    async def go():
        await app.handle({"text": "no, the letter one", "message_id": 2})
        for _ in range(80):
            await asyncio.sleep(0.02)
    asyncio.run(go())
    tasks = app.store.db.execute(
        "SELECT id FROM tasks ORDER BY id").fetchall()
    assert len(tasks) == 1, (
        "the correction started a second task: %r" % ([r["id"] for r in tasks],))


def test_a_typo_heavy_order_is_not_stopped_by_the_gate():
    from solus.agent import _missing_referent
    assert _missing_referent("remnd me tmrw at 9 to cal the dentst") is None, (
        "a misspelt order was read as a missing object")
