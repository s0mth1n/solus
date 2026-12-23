"""A schedule operation is not a fact, and a cancel is not a set (live 12-19).

TWO SENTENCES FROM THE SAME ROUTING DEFECT, both measured on the deployed
agent as he would use it:

  - He asked to cancel a reminder and got a new reminder whose text was his
    own cancel instruction. The anchored cancel lane read "cancel the
    reminder ..." and not "I want to cancel the reminder that says to call
    the dentist"; that sentence reached the model, which called set_reminder
    with it as the text. The reminder he meant to stop was still there.
  - Later the product told him "I did not keep what you told me about
    'Cancel the reminder that says to call the dentist'. Say it again and I
    will." The memory extractor had read a cancel as a durable fact about
    him, then the gap check reported the fact it had just refused.

AND THE OTHER DIRECTION: his daily reminder exists only as a memory row
("daily reminder at 12:30 am to check the box") while the reminders and
schedules tables hold nothing, and a later turn read that row back to him as
"Your active reminders right now: ...". A reminder ask became a remember, and
a memory that reads like a schedule was reported as one.

WHAT DECIDES IT: every message that is an operation on a reminder or a
schedule (set, move, change, list, cancel, stop) now goes to the schedule
lanes and is refused by the memory writer and by the set tool. A memory line
that reads like a reminder is not stored, and a legacy one is labelled where
it is read.

WHAT THESE TESTS PIN: the rows that exist afterwards, and the sentence he
receives.
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stick import agent as A  # noqa: E402
from test_core import make_app, run  # noqa: E402

DENTIST = "Cancel the reminder that says to call the dentist"
CANCELS = (
    DENTIST,
    "I want to cancel the reminder that says to call the dentist",
    "please cancel the reminder to call the dentist",
    "can you delete the reminder to call the dentist",
    "stop reminding me to call the dentist",
)


def _drive(tmp_path, ask, seed=None, front=None, memory=None, mid=3):
    queue = list(front or [{"content": "ok"}])

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    mq = list(memory or [{"content": "NOTHING"}])

    def mstep(body):
        return mq.pop(0) if mq else {"content": "NOTHING"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}],
                                   "memory": [mstep],
                                   "supersede": [lambda b: {"content": "no"}]})
    app.cfg.auto_memory = True
    if seed:
        seed(app)
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))

    async def go():
        # A CANCEL IS SHOWN BEFORE IT HAPPENS (no-commands, part C): the turn
        # parks on a card, so the drive answers it the way he would.
        task = asyncio.create_task(app.handle({"text": ask,
                                               "message_id": mid}))
        for _ in range(100):
            await asyncio.sleep(0.02)
            live = [k for k, p in app.pending_approvals.items()
                    if not p.get("answered")]
            if live:
                tid = max(live)
                await app._callback({"data": f"ap:{tid}",
                                     "callback_id": "cb",
                                     "message_id": 91})
                break
        await asyncio.wait_for(task, 60)
        for _ in range(120):
            await asyncio.sleep(0.02)
    run(go())
    srv.stop()
    rem = [dict(r) for r in app.store.db.execute(
        "SELECT id, text FROM reminders").fetchall()]
    sch = [dict(r) for r in app.store.db.execute(
        "SELECT id, text, cron FROM schedules").fetchall()]
    mem = [dict(r) for r in app.store.db.execute(
        "SELECT kind, text FROM memory WHERE superseded_by IS NULL"
    ).fetchall()]
    said = [b for k, b in app.tg.sent if k == "text"]
    return app, srv, events, rem, sch, mem, said


def _seed_dentist(app):
    app.store.reminder_add(time.time() + 3600, "call the dentist")


def test_a_cancel_cancels_in_every_phrasing(tmp_path):
    """The anchored lane knew one word order; the others reached the model,
    which set a reminder whose body was the cancel. Every phrasing must stop
    the reminder that is there and write nothing new."""
    for i, ask in enumerate(CANCELS):
        app, srv, events, rem, sch, mem, said = _drive(
            tmp_path / f"c{i}", ask, seed=_seed_dentist)
        assert rem == [], (ask, rem)
        assert sch == [], (ask, sch)
        assert mem == [], (ask, "a cancel was stored as a fact")
        body = " ".join(said)
        assert "Cancelled" in body, (ask, said)
        assert "call the dentist" in body, (ask, said)


def test_a_cancel_with_nothing_to_cancel_says_so_and_creates_nothing(
        tmp_path):
    app, srv, events, rem, sch, mem, said = _drive(tmp_path, DENTIST)
    assert rem == [] and sch == [] and mem == [], (rem, sch, mem)
    body = " ".join(said)
    assert "nothing is set" in body.lower(), said


def _tool(ask, name, args, app, tmp_path):
    """One tool call as the model would make it, with his message as the
    turn's text - the same context the front path runs it in."""
    from stick import tools as T
    ctx = T.ToolContext(app.cfg, app.store)
    ctx.is_worker = False
    tok = A._TURN_TEXT.set(ask)
    try:
        return asyncio.run(T.run_tool(name, args, ctx, app=app))
    finally:
        A._TURN_TEXT.reset(tok)


def test_the_model_cannot_turn_a_cancel_into_a_reminder(tmp_path):
    """THE LIVE SHAPE: the model calls set_reminder with his cancel
    instruction as the text. The tool refuses, so no row appears."""
    app, srv = make_app(tmp_path, [])
    try:
        app.store.reminder_add(time.time() + 3600, "call the dentist")
        out = _tool(DENTIST, "set_reminder",
                    {"text": DENTIST, "when": "in 1 hour"}, app, tmp_path)
        assert out.startswith("error"), out
        assert "not to set one" in out, out
        rows = [r["text"] for r in app.store.db.execute(
            "SELECT text FROM reminders").fetchall()]
        assert rows == ["call the dentist"], rows
        assert app.store.db.execute(
            "SELECT id FROM schedules").fetchall() == []
    finally:
        srv.stop()


def test_a_cancel_cannot_be_remembered_by_the_tool(tmp_path):
    """The model's other way out: call remember with the cancel sentence.
    Refused, so a later turn cannot read it back as a live reminder."""
    app, srv = make_app(tmp_path, [])
    try:
        out = _tool(DENTIST, "remember",
                    {"kind": "fact", "text": DENTIST}, app, tmp_path)
        assert out.startswith("refused"), out
        assert app.store.db.execute(
            "SELECT id FROM memory WHERE superseded_by IS NULL"
        ).fetchall() == []
    finally:
        srv.stop()


def test_get_rid_of_is_a_cancel_too(tmp_path):
    """The phrasing the tool test uses, through the real turn: the lane
    answers it and the reminder he named is the one that goes."""
    app, srv, events, rem, sch, mem, said = _drive(
        tmp_path, "please get rid of the reminder to call the dentist",
        seed=_seed_dentist)
    assert rem == [], rem
    assert sch == [] and mem == [], (sch, mem)
    assert "Cancelled" in " ".join(said), said


def test_a_daily_reminder_ask_is_a_row_and_not_a_memory(tmp_path):
    """THE ACCEPTANCE SHAPE, other direction: the schedule row lands, and the
    memory row that later read back as a live reminder does not."""
    # THE EXTRACTOR IS SCRIPTED WITH THE LINE THE LIVE ONE PRODUCED. Left to
    # answer NOTHING, a fixture proves nothing here: the row that hurt him
    # came from the extractor's own output ("daily reminder at 12:30 am to
    # check the box"), so the same line is what the mock returns, and both
    # guards - the operation refusal and the reminder-shaped line filter -
    # have to hold for the table to stay empty.
    app, srv, events, rem, sch, mem, said = _drive(
        tmp_path, "remind me to check the box at 12:30 am every day",
        memory=[{"content": "fact: daily reminder at 12:30 am to check the "
                            "box"}])
    assert len(sch) == 1, sch
    assert sch[0]["cron"] == "30 0 * * *", sch
    assert rem == [], rem
    assert mem == [], ("a reminder ask was stored as a fact about him: "
                       + str(mem))
    assert [f for e, f in events
            if e == "auto_remember_schedule_op_skipped"], \
        [e for e, _f in events][-12:]
    body = " ".join(said)
    assert "12:30" in body, said
    # and nothing tells him a stated time was dropped
    assert "did not keep" not in body, said


def test_a_reminder_shaped_line_is_not_stored_even_when_the_ask_is_not_an_op(
        tmp_path):
    """The second guard on its own: a message that is not an operation, whose
    extraction comes back reading like a reminder row, still writes nothing.
    Without this the line filter would only ever run behind the operation
    refusal, and a proof that removes one guard could not tell the two apart.
    """
    app, srv, events, rem, sch, mem, said = _drive(
        tmp_path, "the dentist rang this morning",
        memory=[{"content": "fact: daily reminder at 12:30 am to check the "
                            "box"}])
    assert mem == [], mem
    assert [f for e, f in events
            if e == "auto_remember_schedule_like_rejected"], \
        [e for e, _f in events][-12:]


def test_a_memory_that_reads_like_a_reminder_is_labelled_not_reported(
        tmp_path):
    """His store holds "daily reminder at 12:30 am to check the box" from
    before the rule. Read as a plain fact it becomes "Your active reminders
    right now: ..."; read with the label it cannot."""
    from stick import sysprompt as S
    app, srv = make_app(tmp_path, [])
    app.cfg.timezone = "Asia/Calcutta"
    app.store.memory_dump = lambda limit=40, now=None: [
        "daily reminder at 12:30 am to check the box"]
    app.store.recall_answer = lambda q: []
    seen = []
    real = S.assemble

    def watched(segments, window, tool_chars=0):
        seen.append(list(segments))
        return real(segments, window, tool_chars)

    S.assemble = watched
    try:
        app._system_parts("hello", lane="front", note="")
    finally:
        S.assemble = real
        srv.stop()
    block = [x for x in seen[0] if "Memory you hold right now" in x][0]
    assert "daily reminder at 12:30 am" in block, block
    assert "not a live reminder" in block, block


def test_the_list_question_reads_the_tables_not_memory(tmp_path):
    """"what are my reminders" was answered from memory. It must read the
    reminders table - and create nothing."""
    app, srv, events, rem, sch, mem, said = _drive(
        tmp_path, "what are my reminders?", seed=_seed_dentist)
    assert len(rem) == 1, rem            # the seeded one, untouched
    assert sch == [] and mem == [], (sch, mem)
    body = " ".join(said)
    assert "call the dentist" in body, said


def test_the_operation_shapes_are_one_predicate():
    for ask in CANCELS:
        assert A._schedule_imperative(ask), ask
        assert A._schedule_op_on_existing(ask), ask
    # a set is the opposite shape and stays allowed
    assert A._schedule_imperative("remind me to call the dentist at 5pm")
    assert not A._schedule_op_on_existing("remind me to call the dentist "
                                          "at 5pm")
    # a fact about his life is neither
    assert not A._schedule_imperative("my gym is on Monday and Wednesday")
    assert not A._schedule_op_on_existing("I cancelled the gym membership")
