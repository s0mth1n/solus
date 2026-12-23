"""His own words survive compaction, and the note says where to get the rest.

The summary is a paraphrase written by a model that was asked to keep some
categories and not others. Measured (12-17): a summariser doing exactly what
compact.PROMPT asks lost a preference stated once and lost the condition on an
instruction. Widening the prompt still depends on the model obeying it; keeping
his actual sentences does not.

Ported from NousResearch/hermes-agent (MIT) agent/context_compressor.py
(_build_verbatim_user_section, _build_recovery_footer) at 5601d5b8: every real
user message from the compacted region, verbatim, newest-first, under a
character budget, with an override line that is the LAST thing in the note, and
a footer naming the retrieval path. Ours names history_search, which takes a
query and no session, because Solus's store is not per-session.
"""
import asyncio
import json

from test_core import make_app
from stick import compact

FILLER = ("so anyway i was walking past the market and thinking about the "
          "week ahead " * 40)


def _summary(prompt: str) -> str:
    return ("## Goal\nthe conversation\n## Done\nnothing yet\n## Facts\nnone"
            "\n## Pending\nwhat he asked next\n## Unverified\nNone")


def _drive(tmp_path, said, question, turns=14):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 60,
                                   "worker": [{"content": "done"}] * 4})
    for p in app.cfg.providers:
        p.context = 14000
        p.enabled = True

    async def summ(prompt):
        return _summary(prompt)
    app._summarize_light = summ

    async def go():
        for i in range(6):
            await app.handle({"text": FILLER, "message_id": 100 + i})
        await app.handle({"text": said, "message_id": 1})
        for i in range(turns):
            await app.handle({"text": FILLER, "message_id": 10 + i})
        # the kept handler: compression is automatic now (part D), so
        # nothing in plain words forces one (F, 12-21)
        await app._command("/compress", {"message_id": 90})
        note = next((str(r["content"] or "")
                     for r in app.store.history("chat", 400)
                     if "summarised to fit the context" in str(r["content"] or "")),
                    "")
        await app.handle({"text": question, "message_id": 91})
        return note, json.dumps(srv.requests[-1]["messages"])
    try:
        return asyncio.run(asyncio.wait_for(go(), 60))
    finally:
        srv.stop()


def test_a_condition_in_the_final_clause_survives_the_elision(tmp_path):
    """Eliding a long message from the front would cut exactly the half that
    changes what the instruction means."""
    long_ask = ("i need a table for four on saturday evening somewhere quiet "
                + "and with a view of the water " * 40
                + "and if the price goes above 900 rupees do not book it")
    note, _ = _drive(tmp_path, long_ask, "should i book it?")
    assert "do not book it" in note, (
        "the end of a long message was elided away: " + note[-300:])


def test_the_override_line_is_the_last_line_of_the_note(tmp_path):
    note, _ = _drive(tmp_path, "my sister is called Nila", "what is her name?")
    lines = [ln for ln in note.strip().splitlines() if ln.strip()]
    assert lines[-1].strip() == compact.OVERRIDE_LINE, lines[-3:]


def test_the_note_names_the_way_back_to_what_it_replaced(tmp_path):
    note, _ = _drive(tmp_path, "my sister is called Nila", "what is her name?")
    assert "history_search(query=" in note, note[-400:]
    assert "this chat's history and the archive" in note, note[-400:]


def test_his_sentence_reaches_the_model_after_a_compaction(tmp_path):
    """The whole point: the sentence he typed is in the request the next
    question is answered from, whatever the summary did with it."""
    note, request = _drive(tmp_path, "my sister is called Nila",
                           "what is her name?")
    assert "nila" in note.lower(), note[-400:]
    assert "nila" in request.lower(), (
        "his own sentence did not reach the model: " + request[:300])
