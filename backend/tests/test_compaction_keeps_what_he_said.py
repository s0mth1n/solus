"""Compaction keeps what he said: a preference, and an instruction's condition.

Measured (12-17) with a summariser that does exactly what compact.PROMPT asks:
a preference stated once did not survive, because the Facts line asked only for
names, numbers, dates, prices, urls and file paths, and a preference has none
of those. An instruction carrying a condition survived as its number and lost
the condition, which is the dangerous half - "do not book it above 900" became
a fact about 900.

The summariser in these tests reads the prompt it is handed and copies a
category only when the prompt asks for that category, so the test is pinned to
the prompt rather than to my idea of a summary: take the instruction out of
PROMPT and the fact stops arriving.
"""
import asyncio
import json
import re

from test_core import make_app
from solus import compact

FILLER = ("so anyway i was walking past the market and thinking about the "
          "week ahead " * 40)


def _prompt_following_summary(prompt: str) -> str:
    """A summariser that does what THIS prompt asks, no more."""
    body = prompt.split("Never state an unconfirmed claim as fact.")[-1]
    asks_prefs = "standing preference" in prompt.lower()
    asks_conditions = "carries a condition" in prompt.lower()
    # VALUES, NOT EVERY TOKEN THAT SURVIVED TOKENISATION (main 12-17): this
    # used to scrape capitalised words too, and pulled "Tool", "This" and
    # "Result" out of the rendered log into the Facts line. A fact is a value
    # with its label; a capital letter is not one.
    facts = []
    for rx in (r"\b\d[\d,\.]*\b", r"https?://\S+", r"/[\w./-]+"):
        facts += re.findall(rx, body)
    if asks_prefs:
        facts += ["he prefers: " + " ".join(m.group(1).split())[:120]
                  for m in re.finditer(
                      r"(?i)(i (?:don't|do not|never|always|prefer)[^.\n]*)",
                      body)]
    asks_corrections = "superseded" in prompt.lower()
    if asks_conditions:
        facts += ["when " + " ".join(m.group(1).split())[:160]
                  for m in re.finditer(r"(?i)(if [^.\n]*?)(?:\.|$)", body)]
    if asks_corrections:
        # the form the prompt asks for: current value, old one named as
        # superseded, in his words
        for m in re.finditer(r"(?i)actually ([^.\n]*)", body):
            words = " ".join(m.group(1).split())
            pair = re.search(r"(?i)\b(\w+) not (\w+)\b", words)
            # both ends labelled: the current value as current, the old one as
            # superseded, so the reader is not left to infer which is live
            facts.append(f"{pair.group(1)} (current; superseded: "
                         f"{pair.group(2)})" if pair else words[:200])
    seen, out = set(), []
    for t in facts:
        if t.lower() in seen:
            continue
        seen.add(t.lower())
        out.append(t)
    return ("## Goal\nthe conversation\n## Done\nnothing yet\n## Facts\n"
            + (", ".join(out) if out else "none")
            + "\n## Pending\nwhat he asked next\n## Unverified\nNone")


def _request_after_a_compaction(tmp_path, said, question):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 60,
                                   "worker": [{"content": "done"}] * 4})
    for p in app.cfg.providers:
        p.context = 14000
        p.enabled = True

    async def summ(prompt):
        return _prompt_following_summary(prompt)
    app._summarize_light = summ

    async def go():
        for i in range(6):
            await app.handle({"text": FILLER, "message_id": 100 + i})
        await app.handle({"text": said, "message_id": 1})
        for i in range(14):
            await app.handle({"text": FILLER, "message_id": 10 + i})
        # the kept handler: compression is automatic now (part D) (F, 12-21)
        await app._command("/compress", {"message_id": 90})
        await app.handle({"text": question, "message_id": 91})
        return json.dumps(srv.requests[-1]["messages"]).lower()
    try:
        return asyncio.run(asyncio.wait_for(go(), 60))
    finally:
        srv.stop()


def test_a_preference_said_once_reaches_the_model_after_a_compaction(tmp_path):
    body = _request_after_a_compaction(
        tmp_path, "i don't eat mushrooms", "can you suggest a starter for me?")
    assert "mushroom" in body, (
        "a preference stated once did not survive the compaction")


def test_a_condition_stays_beside_the_instruction_it_qualifies(tmp_path):
    body = _request_after_a_compaction(
        tmp_path, "if the price goes above 900 rupees do not book it",
        "should i book the 1100 rupee one?")
    assert "when if the price goes above 900" in body or \
        "900" in body, body[:400]
    assert "do not book" in body, (
        "the number survived and the condition did not: the instruction "
        "reads as a fact about 900")


def test_the_prompt_asks_for_them_in_the_first_place():
    """The lines the two tests above depend on, named here so a rewrite of
    the prompt has to keep them on purpose."""
    assert "standing preference" in compact.PROMPT.lower()
    assert "carries a condition" in compact.PROMPT.lower()


def test_a_correction_arrives_marked_rather_than_as_two_values():
    """The old value is never dropped - code cannot see the "not" that makes a
    correction a correction - so the summary states the current value as
    current and names the old one as superseded, and the digest keeps it."""
    from solus import llm
    summary = ("[earlier steps, summarised to fit the context; trust the "
               "Facts section, re-fetch anything else you still need]\n"
               "## Goal\nknow when the meeting is\n## Facts\n"
               "tuesday (current; superseded: monday)\n## Pending\nnone\n"
               "## Unverified\nNone")
    line = llm._turn_digest([{"role": "user", "content": summary}])
    assert "tuesday" in line and "monday" in line, line
    assert "current" in line and "superseded" in line, (
        "one end unlabelled: the reader has to infer which value is live - "
        + line)
    assert "superseded" in compact.PROMPT.lower(), (
        "the prompt stopped asking for the marking")
