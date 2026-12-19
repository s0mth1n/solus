"""One message, several facts, every one of them kept.

THE DEFECT THIS PINS (live 12-19): "i live in kothrud and my brother is called
arjun, and the wedding is on 4 january" stored one thing - the wedding. The
memory step offered the whole sentence as a single candidate, the day composer
read it as one dated statement, wrote the date and answered "stored", so the
place and the person were never offered at all. Sent as three messages, each
one stored; the loss was the sentence, not the facts.

The same shape with no date in it ("my brother is called arjun and my sister is
called meera") stored as ONE row holding two facts, which cannot be corrected
one at a time.

AND THE OTHER END: the intake row written before the extraction is deleted only
when it lands, so a turn cut mid-extraction left a 'pending' row that nothing
ever re-ran - the heartbeat counted it as "waiting to be written" for good. It
comes back out through the same door now.
"""
import asyncio
import time

from test_core import make_app, run

THREE = ("i live in kothrud and my brother is called arjun, and the wedding "
         "is on 4 january")


def _app(tmp_path):
    app, srv = make_app(tmp_path, {
        "front": [{"content": "ok"}] * 8,
        "memory": [{"content": "NOTHING"}] * 8,
        "quick": [{"content": "ok"}] * 8,
    })
    app.cfg.auto_memory = True
    return app, srv


def _live(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL"
        " ORDER BY id").fetchall()]


def _turn(app, text, msg_id):
    async def drive():
        await asyncio.wait_for(
            app.handle({"text": text, "message_id": msg_id}), 30)
        task = getattr(app, "_memory_task", None)
        if task is not None and not task.done():
            await asyncio.wait_for(asyncio.shield(task), 30)
    asyncio.run(drive())


def test_a_sentence_with_three_facts_stores_all_three(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _turn(app, THREE, 1)
        rows = _live(app)
        low = " | ".join(rows).lower()
        assert "kothrud" in low, rows
        assert "arjun" in low, rows
        assert "jan 2027" in low or "january" in low, rows
        # the place and the person are their own rows, not one sentence row
        assert any("kothrud" in r.lower() and "arjun" not in r.lower()
                   for r in rows), rows
        assert any("arjun" in r.lower() and "kothrud" not in r.lower()
                   for r in rows), rows
        # and the message is not left sitting in the intake
        assert app.store.intake_count("pending") == 0, app.store.intake_rows(
            "pending")
    finally:
        srv.stop()


def test_the_same_kind_of_fact_twice_in_one_sentence_is_two_rows(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _turn(app, "my brother is called arjun and my sister is called meera", 2)
        rows = _live(app)
        low = [r.lower() for r in rows]
        assert any("arjun" in r and "meera" not in r for r in low), rows
        assert any("meera" in r and "arjun" not in r for r in low), rows
    finally:
        srv.stop()


def test_a_sentence_that_is_not_a_list_of_facts_is_left_whole(tmp_path):
    """The split must not turn ordinary speech into fragments: "me and my
    brother went to pune" carries one fact and no split, and "me" is not a
    fact at all, so nothing fragmentary is stored for it."""
    from solus import agent as A
    assert A._fact_clauses("me and my brother went to pune") == [
        "me and my brother went to pune"]
    assert A._fact_clauses(THREE) == ["i live in kothrud",
                                      "my brother is called arjun",
                                      "the wedding is on 4 january"]
    app, srv = _app(tmp_path)
    try:
        _turn(app, "me and my brother went to pune", 3)
        rows = _live(app)
        assert not any(r.strip().lower() == "me" for r in rows), rows
        assert not any("went to pune" in r.lower() and "brother" not in
                       r.lower() for r in rows), rows
    finally:
        srv.stop()


def test_a_row_that_cannot_succeed_reaches_a_terminal_state(tmp_path):
    """A pending row that neither completes nor fails must not sit silent:
    three attempts, then a state the heartbeat reports."""
    from solus import heartbeat as hb
    app, srv = _app(tmp_path)
    try:
        rid = app.store.intake_add("the thing that cannot be extracted", 5)
        app.store.db.execute("UPDATE memory_intake SET ts=? WHERE id=?",
                             (time.time() - 600, rid))
        app.store.db.commit()

        async def boom(*a, **k):
            raise RuntimeError("the provider is gone")
        app._auto_remember = boom
        for _ in range(3):
            run(app._intake_sweep())
        rows = app.store.intake_rows("failed", 5)
        assert len(rows) == 1, rows
        assert rows[0]["attempts"] == 3, rows[0]
        assert "RuntimeError" in (rows[0]["last_error"] or ""), rows[0]
        state = hb.build_state(app.store, time.time())
        assert "memory: 1 write(s) failed" in state, state
    finally:
        srv.stop()


def test_boot_sweeps_a_row_the_last_process_left_behind(tmp_path):
    app, srv = _app(tmp_path)
    try:
        rid = app.store.intake_add("i live in kothrud", 6)
        app.store.db.execute("UPDATE memory_intake SET ts=? WHERE id=?",
                             (time.time() - 600, rid))
        app.store.db.commit()
        run(app._boot_recovery())
        assert app.store.intake_count("pending") == 0
        assert any("kothrud" in r.lower() for r in _live(app)), _live(app)
    finally:
        srv.stop()

def test_a_sentence_carrying_one_fact_is_never_split_at_and():
    """The splitter's other failure mode, and the worse one: a sentence that is
    ONE fact cut at an "and" becomes two rows, so the trip loses its date and
    the memory fills with fragments. "the kids next week" is not a fact - it
    carries no verb - and a piece with no verb of its own is part of the
    sentence it came from."""
    from solus import agent as A
    whole = "i am going to goa with my wife and the kids next week"
    assert A._fact_clauses(whole) == [whole]
    for one in ("the kids next week", "with my wife", "next week"):
        assert A._fact_clauses(one) == [one], one
