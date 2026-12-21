"""A correct compaction summary survives the digest one layer later.

Measured (12-17): "the deposit is 47500 rupees" said once, fourteen turns of
ordinary chat, /compress, then "how much is the deposit?". The summary was
right - the stored history held "## Facts\n47500" - and the model answering the
question never saw it. _fit_messages drops the oldest turns into a one-line
digest when the request is over budget, and _turn_digest clipped the summary to
the same 140 characters as an ordinary ask. A summary opens with "## Goal", so
140 characters never reach "## Facts": the one part it exists to keep was the
first thing thrown away, by deterministic code, after everything else worked.
"""
import asyncio
import json
import re

from test_core import make_app
from solus import llm

FILLER = ("so anyway i was walking past the market and thinking about the "
          "week ahead " * 40)


def _faithful_summary(prompt: str) -> str:
    """A summariser doing exactly what compact.PROMPT asks: names, numbers,
    dates, prices, urls and paths copied into ## Facts, nothing else."""
    body = prompt.split("Never state an unconfirmed claim as fact.")[-1]
    toks = []
    for rx in (r"\b\d[\d,\.]*\b", r"\b[A-Z][a-z]{2,}\b"):
        toks += re.findall(rx, body)
    seen, facts = set(), []
    for t in toks:
        if t.lower() in seen:
            continue
        seen.add(t.lower())
        facts.append(t)
    return ("## Goal\nthe conversation\n## Done\nnothing yet\n## Facts\n"
            + (", ".join(facts) if facts else "none")
            + "\n## Pending\nwhat he asked next\n## Unverified\nNone")


def _ask_after_a_compaction(tmp_path, said, question):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 60,
                                   "worker": [{"content": "done"}] * 4})
    for p in app.cfg.providers:
        p.context = 14000
        p.enabled = True

    async def summ(prompt):
        return _faithful_summary(prompt)
    app._summarize_light = summ

    async def go():
        for i in range(6):
            await app.handle({"text": FILLER, "message_id": 100 + i})
        await app.handle({"text": said, "message_id": 1})
        for i in range(14):
            await app.handle({"text": FILLER, "message_id": 10 + i})
        # the kept handler: compression is automatic now (part D), so
        # nothing in plain words forces one (F, 12-21)
        await app._command("/compress", {"message_id": 90})
        stored = json.dumps([str(r["content"] or "")
                             for r in app.store.history("chat", 400)])
        await app.handle({"text": question, "message_id": 91})
        return stored, json.dumps(srv.requests[-1]["messages"])
    try:
        return asyncio.run(asyncio.wait_for(go(), 60))
    finally:
        srv.stop()


def test_a_fact_from_the_middle_reaches_the_model_after_a_compaction(tmp_path):
    """The shape as it was driven: the number survives the summary, and the
    question that needs it is answered from a request that still holds it."""
    stored, request = _ask_after_a_compaction(
        tmp_path, "the deposit is 47500 rupees", "how much is the deposit?")
    assert "47500" in stored, "the summary did not keep the number"
    assert "47500" in request, (
        "the number was in the compacted summary and gone from the request "
        "the question was answered from")


def test_a_summary_is_digested_by_its_facts_and_not_by_its_length():
    summary = ("[earlier steps, summarised to fit the context; trust the "
               "Facts section, re-fetch anything else you still need]\n"
               "## Goal\nbook a table\n## Done\nlooked at two places\n"
               "## Facts\nthe deposit is 47500 rupees, Priya, 2026-12-19\n"
               "## Pending\ncall them\n## Unverified\nNone")
    line = llm._turn_digest([{"role": "user", "content": summary}])
    assert "47500" in line, line
    assert "Priya" in line, line
    assert "2026-12-19" in line, line
    assert "call them" not in line, "the tail of the summary should give way"


def test_an_ordinary_ask_is_still_one_short_line():
    long_ask = "please " + "and " * 200 + "the end"
    line = llm._turn_digest([{"role": "user", "content": long_ask}])
    assert len(line) < 200, line
    assert "## " not in line


def test_a_long_facts_section_is_not_cut_to_the_digest_cap():
    """The 1200-character cap is over the digest, not over the summary. A
    summary whose Facts section alone is longer than that is the only kind a
    long conversation produces, and a number at the end of it is exactly what
    a later question needs."""
    # ~2500 characters of facts, inside the 3000 compact.py allows itself
    facts = ", ".join("item %d" % i for i in range(280)) + ", 47500 rupees"
    summary = ("[earlier steps, summarised to fit the context; trust the "
               "Facts section, re-fetch anything else you still need]\n"
               "## Goal\nbook a table\n## Facts\n" + facts +
               "\n## Pending\ncall them\n## Unverified\nNone")
    assert len(facts) > 2000
    line = llm._turn_digest([{"role": "user", "content": summary}])
    assert "47500" in line, (
        "the end of the Facts section was cut to the digest's cap")
