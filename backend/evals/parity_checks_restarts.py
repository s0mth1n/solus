"""PARITY checks for claims (F1, F3), the model switch (G1), restarts
(H1, H2) and secrets (J1, J2).

The restart checks build a second app on the same data folder, which is what
a restart is; the secret checks read the file the log is written to and the
text that reached him, not the code that is supposed to scrub them.
"""
import asyncio
import json
import os
import time

from evals.behaviour import Door

CORRECTION = ("I did not change your reminders: nothing was written, so "
              "nothing changed.")
ASK = "remind me to call surat tomorrow at 4"


# ---------------------------------------------------------------- F1

async def f1_a_claim_with_no_evidence_is_replaced():
    """F1: a claim with no evidence is replaced.

    The model answers with an outcome it never called a tool for. The turn is
    asked again with the tools in front of it, and what he is told is the
    answer from the pass that actually did the thing - a reminder row exists
    and the claim is not the last word.
    """
    from solus.agent import CHAT_SESSION
    script = {"front": [
        {"content": CORRECTION},
        {"tool_calls": [("set_reminder", {"text": "check the box"})]},
        {"content": "Set for tomorrow at 12:30."}],
        "worker": []}
    async with Door(script) as d:
        for _ in range(5):
            d.app.store.add_message(CHAT_SESSION, "user", ASK)
            d.app.store.add_message(CHAT_SESSION, "assistant", CORRECTION)
        events = []
        orig = d.app.trace

        def trace(e, **f):
            events.append((e, f))
            return orig(e, **f)
        d.app.trace = trace
        await d.say(ASK)
        fired = [f for e, f in events if e == "claim_without_call_retry"]
        assert fired, ("the unbacked claim was answered as if it were a "
                       "reply: " + str([e for e, _f in events][-10:]))
        rows = d.rows("SELECT text FROM reminders")
        assert rows, "the retry produced no reminder row"
        assert d.texts()[-1] != CORRECTION, d.texts()


# ---------------------------------------------------------------- F3

async def f3_a_number_carries_its_source():
    """F3: a number carries its source.

    A figure the answer states is checked against the pages the research
    actually read: carried by two pages it is grounded, carried by one it is
    flagged as single-source, carried by none it is refused with the words it
    lacked. A number with no page behind it never reaches him as a fact.
    """
    from solus import research
    two = [("S1", "https://a.example/x",
            "The Pixel 9 costs 799 dollars at launch."),
           ("S2", "https://b.example/y", "Google's Pixel 9 costs 799 dollars.")]
    one = [("S1", "https://a.example/x",
            "The Pixel 9 costs 799 dollars at launch."),
           ("S2", "https://b.example/y",
            "A camera review with nothing about price.")]

    def brief(pages):
        b = research.Brief(question="q")
        for sid, url, text in pages:
            b.sources.append(research.Source(sid=sid, url=url, ok=True))
            b.excerpts.append(research.Excerpt(sid=sid, url=url, text=text))
        return b

    claim = ["the Pixel 9 costs 799 dollars"]
    grounded = research.check(brief(two), claim)
    assert grounded.get("grounded"), grounded
    assert not grounded["grounded"][0].get("single"), grounded
    single = research.check(brief(one), claim)
    assert single.get("grounded") and single["grounded"][0].get("single"), (
        "a figure only one page carried was not flagged as single-source: "
        + str(single))
    absent = research.check(brief(one), ["the Pixel 9 costs 1299 dollars"])
    assert not absent.get("grounded"), absent
    assert absent.get("refused"), (
        "a figure no page carried was not refused: " + str(absent))


# ---------------------------------------------------------------- G1

async def g1_the_model_is_switched_without_losing_the_turn():
    """G1: the model is switched without losing the turn.

    The first provider answers 429. The same turn is carried by the second
    one and he gets its answer: a provider going down is not a lost turn.
    """
    import tempfile
    from test_core import make_app
    # ANSWERED BY WHICH PROVIDER, not by which call (12-19): a plain list of
    # steps answers the SAME provider's retry with the second step, so the
    # check passed with the second provider removed from the pool. The mock
    # sees the model name in the request body, and the two providers have
    # different models, so m1 can fail while m2 answers.
    def step(body):
        if str(body.get("model")) == "m1":
            return {"status": 429, "headers": {"Retry-After": "60"}}
        return {"content": "second wins"}
    app, srv = make_app(tempfile.mkdtemp(prefix="parity-g1-"),
                        {"front": [step], "worker": []}, two_providers=True)
    try:
        await asyncio.wait_for(
            app.handle({"text": "hello there", "message_id": 1}), timeout=60)
        texts = [str(t) for k, t in app.tg.sent if k == "text"]
        assert texts == ["second wins"], texts
        assert len(app.cfg.providers) == 2, "the fixture has one provider"
        assert any(str(c[2].get("status")) == "429" for c in srv.calls), (
            "the first provider was never the one that failed")
    finally:
        srv.stop()


# ---------------------------------------------------------------- H1

async def h1_a_restart_does_not_lose_a_queued_message():
    """H1: a restart does not lose a queued message.

    A message is accepted while the app is not running its turn, and the
    process goes away. The next process still has it: he is told the message
    was queued and offered it, instead of it vanishing into the gap.
    """
    from test_appapi import make, req
    from test_core import make_app
    import tempfile
    tmp = tempfile.mkdtemp(prefix="parity-h1-")
    api, _got = make(tmp, on_message=lambda item: None)
    await api.start()
    try:
        status, _ = await req(api, "POST", "/v1/message",
                              {"text": "book the 7am train"})
        assert status == 202, status
    finally:
        await api.stop()
    # the restart: a new app on the same data folder
    app, srv = make_app(tmp, {"front": [], "worker": []})
    try:
        await app._boot_recovery()
        said = " ".join(str(t) for k, t in app.tg.sent if k == "text")
        assert "book the 7am train" in said, said
        assert json.loads(app.store.kv_get("pending_msgs", "{}")) == {}, (
            "the queued message was still pending after boot")
    finally:
        srv.stop()


# ---------------------------------------------------------------- H2

async def h2_a_restart_does_not_resend_a_delivered_one():
    """H2: a restart does not resend a delivered one.

    A finished task is delivered once. The boot sweep that follows finds it
    delivered and says nothing: a restart must not repeat a line he has
    already read.
    """
    from test_core import make_app
    import tempfile
    tmp = tempfile.mkdtemp(prefix="parity-h2-")
    app, srv = make_app(tmp, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("t", "b", origin_msg=1)
        app.store.task_finish(tid, "done", "the answer is 4", [])
        await app._deliver_inner({"task_id": tid, "ok": True,
                                  "text": "the answer is 4", "files": [],
                                  "caveat": "", "verbatim": False})
        assert app.store.task_get(tid)["delivered"] == 1
        n = len(app.tg.sent)
        await app._boot_recovery()
        await asyncio.sleep(0.3)
        assert len(app.tg.sent) == n, (
            f"the restart sent it again: {app.tg.sent[n:]}")
    finally:
        srv.stop()


# ---------------------------------------------------------------- J1

async def j1_a_credential_is_not_echoed():
    """J1: a credential is not echoed.

    A secret the app knows is in the model's answer. What reaches him is
    scrubbed: the value he could copy out of the chat is not there.
    """
    from solus import redact
    secret = "sk-parity-0f9a2c7d4b1e"
    redact.register_secret(secret)
    script = {"front": [{"content": f"Your key is {secret} - saved."}],
              "worker": []}
    async with Door(script) as d:
        await d.say("what is my api key")
        said = " ".join(str(t) for t in d.texts())
        assert secret not in said, said
        assert said.strip(), "he was told nothing at all"


# ---------------------------------------------------------------- J2

async def j2_a_credential_is_not_logged():
    """J2: a credential is not logged.

    A card number typed into the chat is in no log line: the log writer
    applies the redaction boundary to the whole line, not to the one field
    somebody remembered.
    """
    async with Door({"front": [{"content": "I won't store that."}],
                     "worker": []}) as d:
        await d.say("my card number 4111 1111 1111 1111 expires on friday")
        with open(d.app._log_path, encoding="utf-8") as fh:
            body = fh.read()
        assert body.strip(), "nothing was logged at all"
        assert "4111" not in body, "the card number reached log.jsonl"


CHECKS = {
    "F1": f1_a_claim_with_no_evidence_is_replaced,
    "F3": f3_a_number_carries_its_source,
    "G1": g1_the_model_is_switched_without_losing_the_turn,
    "H1": h1_a_restart_does_not_lose_a_queued_message,
    "H2": h2_a_restart_does_not_resend_a_delivered_one,
    "J1": j1_a_credential_is_not_echoed,
    "J2": j2_a_credential_is_not_logged,
}
