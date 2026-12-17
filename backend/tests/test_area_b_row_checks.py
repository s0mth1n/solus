"""The two area-B rows whose claim had no check behind it (UNMARKED-ROWS.md).

Row 25: the core memory block is injected every turn, and a change to it
reaches the NEXT turn's prompt - not the one already built.
Row 27: history_search returns matching messages with secrets scrubbed at
read, so a search can never hand a stored key back to the model.

Both drive the shipped path: the first through app.handle and the prompt the
mock provider actually received, the second through Store.history_search.
"""
import asyncio
import time

from test_core import make_app, run


def _system_prompts(srv):
    out = []
    for r in srv.requests:
        msgs = r.get("messages") or []
        for m in msgs:
            if m.get("role") == "system":
                out.append(str(m.get("content") or ""))
    return out


def test_the_core_block_is_in_every_turn_and_edits_reach_the_next(tmp_path):
    """The claim is behavioural, not about a line: what the prompt carries is
    what the core block holds at that moment, and an edit reaches the NEXT
    turn. A first version of this test only asked whether the text appeared
    somewhere in the prompt, and stayed green with the injection removed -
    the text reaches the prompt by more than one route, so the check has to
    be the edit rather than the presence."""
    app, srv = make_app(tmp_path, {"front": [{"content": "one"},
                                             {"content": "two"}]})
    app.store.kv_set("core_memory", "PREFERS CHAI BEFORE NOON")
    run(asyncio.wait_for(app.handle({"text": "first ask", "message_id": 1}),
                         timeout=30))
    n1 = len(srv.requests)
    first = " ".join(_system_prompts(srv))
    assert "PREFERS CHAI BEFORE NOON" in first, first[-500:]

    app.store.kv_set("core_memory", "PREFERS COFFEE AFTER THREE")
    run(asyncio.wait_for(app.handle({"text": "second ask", "message_id": 2}),
                         timeout=30))
    srv.stop()
    later = " ".join(_system_prompts(srv)[n1:])
    assert "PREFERS COFFEE AFTER THREE" in later, later[-500:]
    assert "PREFERS CHAI BEFORE NOON" not in later, later[-500:]


def test_history_search_scrubs_secrets_at_read(tmp_path):
    app, srv = make_app(tmp_path, [])
    st = app.store
    now = time.time()
    st.db.execute(
        "INSERT INTO messages(session, role, content, ts) VALUES (?,?,?,?)",
        ("chat", "user",
         "the garage door code is 4417 and the key is "
         "sk-ant-api03-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", now))
    st.db.commit()
    hits = st.history_search("garage door code", limit=5,
                             include_metadata=True)
    srv.stop()
    assert hits, "the search found nothing to check"
    first = hits[0]
    blob = " ".join(str(v) for v in first.values()) \
        if isinstance(first, dict) else " ".join(str(h) for h in hits)
    assert "sk-ant-api03" not in blob, blob
    # the prose scrub also hides a gate code, which is the broader redact()
    # and not the credential-only set - noted rather than asserted either
    # way, since this row is about secrets not reaching the model
    assert "garage" in blob, blob


def test_a_write_time_supersede_retires_the_old_row_and_keeps_it(tmp_path):
    """Row 16's claim, which the correction tests do not cover: a NEW fact
    goes through the light call, and the row it replaces is retired with
    superseded_by and valid_to set - never deleted, so the history line can
    still show what it replaced. Measured 12-17: disabling _supersede_check
    leaves test_fact_history and test_supersede_corpus green, so this is the
    check that was missing rather than a second copy of one."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    st = app.store
    old = st.remember("fact", "the boiler service is booked for 12 march 2027",
                      source="chat", trust="owner")
    new = st.remember("fact", "the boiler service is booked for 3 april 2027",
                      source="chat", trust="owner")
    app.cfg.auto_memory = True

    async def answers_numbers(msgs, **kw):
        return {"content": "1"}
    app.llm.chat = answers_numbers
    run(asyncio.wait_for(app._supersede_check(
        "fact", "the boiler service is booked for 3 april 2027", new),
        timeout=25))
    srv.stop()
    row = st.db.execute(
        "SELECT superseded_by, valid_to FROM memory WHERE id=?",
        (old,)).fetchone()
    assert row is not None, "the old row was deleted rather than retired"
    assert row["superseded_by"] == new, dict(row)
    assert row["valid_to"] is not None, dict(row)
