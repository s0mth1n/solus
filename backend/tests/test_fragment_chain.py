"""Fragment chains: his #1 requirement. A thought sent as several short
messages at human typing gaps (2-10s) is held, stitched, answered once."""
import asyncio
import time

from test_core import make_app, run, turns_called
from stick.agent import _chain_open



async def _until(cond, cap):
    """Return as soon as cond() is truthy, or after cap seconds. A fixed sleep
    before an assert is what made these tests fail on a loaded runner (main
    CI, 3 of 22 runs); the assert after it still decides."""
    loop = asyncio.get_running_loop()
    end = loop.time() + cap
    while not cond() and loop.time() < end:
        await asyncio.sleep(0.05)

def test_chain_open_shape():
    mk = lambda *t: [{"text": x} for x in t]
    assert _chain_open(mk("my gate code is"))                 # short, no end
    assert _chain_open(mk("also the blue one"))               # continuation
    assert _chain_open(mk("research laptops under 60k and"))  # connector tail
    assert _chain_open(mk("wait,"))
    assert not _chain_open(mk("research laptops under 60k."))
    # textspeak has no full stops: a no-punct statement of ANY length is
    # a live fragment (his corpus: 4-8 word statements, median gap 7s)
    assert _chain_open(mk("arjun said the farmhouse gate code"))
    # SPEC (main, 12-11 12:50): fragment-ness is decided by form and
    # overlap, never by punctuation alone - three directions, pinned here.
    assert _chain_open(mk("research laptops under 60k and"))       # connector
    assert _chain_open(mk("book the tokyo flight",
                          "what is the time in tokyo now"))        # overlap
    # a self-contained question with nothing shared with the turn before it
    # is a NEW REQUEST (dogfood G4: a zero-overlap question mid-build must
    # not be absorbed into the build)
    assert not _chain_open(mk("what is the time in tokyo now"))
    assert not _chain_open(mk("fix the pdf export",
                              "what is the time in tokyo now"))
    # terminal punctuation closes it - unless the burst is already a chain
    assert not _chain_open(mk("save that as a fact please."))
    assert _chain_open(mk("the code is 4417.", "save it."), in_chain=True)
    assert not _chain_open(mk("a", "what time is the flight?"),
                           in_chain=True)   # new request never holds
    assert not _chain_open([])


def _calls_with(srv, needle):
    out = []
    for r in srv.requests:
        blob = " ".join(str(m.get("content", ""))
                        for m in (r.get("messages") or []))
        if needle in blob:
            out.append(blob)
    return out


def test_chain_held_and_answered_once(tmp_path):
    # THE RETRY TAKES THE SECOND STEP (12-17): the first answer claims a save
    # with no tool call behind it, which is the claim-without-call retry's
    # trigger, so the stitched turn is re-asked once before anything goes out.
    # The fixture used to script that second step as the NOTHING sentinel, and
    # since the retry landed the sentinel became the answer to the retried
    # turn: the chain was stitched and then answered with silence. It scripts
    # the retry's answer now, and what this holds is the property the test was
    # written for - stitched once, never answered mid-chain, answered once.
    app, srv = make_app(tmp_path, {"front": [{"content": "saved it"},
                                             {"content": "Saved that as a "
                                                         "fact."}] * 5,
                                   "worker": [{"content": "done"}]})
    app.cfg.burst_debounce = 0.2
    app.cfg.chain_hold = 0.4
    app.cfg.chain_max_hold = 10

    async def go():
        await app._route({"text": "my gate code is", "message_id": 1})
        await asyncio.sleep(0.35)          # past the debounce: held, not sent
        assert _calls_with(srv, "gate code") == []
        await app._route({"text": "4417 for the main door", "message_id": 2})
        await asyncio.sleep(0.35)
        assert _calls_with(srv, "gate code") == []
        await app._route({"text": "save that as a fact please.",
                          "message_id": 3})
        # WAIT FOR THE ANSWER, NOT FOR A FIXED SECOND (12-23): on a loaded
        # CI runner the stitched turn could take longer than 1.0 s and the
        # test saw nothing sent. Then wait a little more, so a second answer
        # would still be caught.
        await _until(lambda: app.tg.sent, 15)
        await asyncio.sleep(0.6)
    run(go())
    calls = _calls_with(srv, "gate code")
    # one turn: the retry re-asks the SAME stitched turn, never a fragment of
    # it, so every call carries all three messages. Pinning a call count would
    # red this test again the next time the turn grows a step for a reason
    # that has nothing to do with the chain.
    assert 1 <= len(calls) <= 2, calls
    for _c in calls:
        assert "4417 for the main door" in _c \
            and "save that as a fact please." in _c          # stitched
    assert len(app.tg.sent) == 1                             # answered once
    assert "Saved that as a fact." in app.tg.sent[0][1]
    srv.stop()


def test_complete_request_not_held(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "on it"},
                                             {"content": "NOTHING"}] * 5,
                                   "worker": [{"content": "done"}]})
    app.cfg.burst_debounce = 0.2
    app.cfg.chain_hold = 0.4
    app.cfg.chain_max_hold = 10

    async def go():
        await app._route({"text": "what is the time in tokyo now?",
                          "message_id": 1})
        # one debounce, no hold; waited for rather than slept for (12-23)
        await _until(lambda: _calls_with(srv, "tokyo"), 15)
        await asyncio.sleep(0.4)
    run(go())
    assert len(_calls_with(srv, "tokyo")) == 1
    srv.stop()


def test_chain_gives_up_after_max_hold(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"},
                                             {"content": "NOTHING"}] * 5,
                                   "worker": [{"content": "done"}]})
    app.cfg.burst_debounce = 0.15
    app.cfg.chain_hold = 0.2
    app.cfg.chain_max_hold = 0.5

    async def go():
        await app._route({"text": "my gate code is", "message_id": 1})
        await asyncio.sleep(1.2)           # holds, then answers as it stands
    run(go())
    assert len(_calls_with(srv, "gate code")) == 1
    srv.stop()


def test_stop_bypasses_chain_hold(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}] * 6,
                                   "worker": [{"content": "done"}]})
    app.cfg.burst_debounce = 0.2
    app.cfg.chain_hold = 5
    app.cfg.chain_max_hold = 30

    async def go():
        await app._route({"text": "my gate code is", "message_id": 1})
        await asyncio.sleep(0.3)
        await app._route({"text": "stop", "message_id": 2})
        await asyncio.sleep(0.3)
        await app._route({"text": "never mind all that.", "message_id": 3})
        await asyncio.sleep(0.6)
    run(go())
    calls = _calls_with(srv, "gate code")
    # stop is a hard boundary: the held chain answers NOW (never after the
    # 5s hold) and the follow-up is its own turn
    assert 1 <= len(calls) <= 2
    srv.stop()


def test_bare_ack_answers_immediately(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "glad it helped"}]})
    app.cfg.burst_debounce = 0.05
    app.cfg.chain_hold = 30          # a hold here would hang the test

    async def go():
        await app._route({"text": "ok thanks", "message_id": 1})
        await asyncio.sleep(0.4)
    run(go())
    texts = [t for k, t in app.tg.sent if k == "text"]
    assert texts == ["glad it helped"]
    srv.stop()


def test_app_front_door_stitches_chain(tmp_path):
    """POST /v1/message lands on handle(): the shared front door, so the
    app path gets the same merge and chain hold as Telegram (dogfood: the
    gate-code chain through the app made 3 turns and no fact)."""
    script = {"front": [
        {"tool_calls": [("remember", {"kind": "fact",
                                      "text": "the gate code is 4417"})]},
        {"content": "saved, 4417"}]}
    app, srv = make_app(tmp_path, script)
    app.cfg.burst_debounce = 0.15
    app.cfg.chain_hold = 0.4
    app.cfg.chain_max_hold = 30

    async def go():
        await app.handle({"text": "the gate code is", "message_id": 1})
        await asyncio.sleep(0.25)            # typing gap, past debounce
        await app.handle({"text": "4417, save it.", "message_id": 2})
        await asyncio.sleep(1.2)
    run(go())
    turns = [r for r in srv.requests
             if not any(m.get("role") == "tool"
                        for m in r.get("messages", []))
             and any("gate code" in str(m.get("content", ""))
                     for m in r.get("messages", [])
                     if m.get("role") == "user")]
    # ONE stitched turn, not one per fragment
    assert len(turns) == 1
    assert "the gate code is" in str(turns[0]["messages"]) \
        and "4417" in str(turns[0]["messages"])
    srv.stop()


import pytest


@pytest.mark.parametrize("gap", [5, 7, 13])   # his corpus p25/median/p75
def test_real_cadence_fragments_stitch_one_turn(tmp_path, gap):
    """R1 at his REAL cadence (default knobs): fragments `gap` seconds
    apart become ONE turn, answered once, one stitched memory row."""
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("remember", {"kind": "fact",
                        "text": "farmhouse gate code is 4417"})]},
        {"content": "saved"},
        {"content": "NOTHING"}] * 3, "worker": [{"content": "done"}]})
    app.cfg.burst_debounce = 5.0               # the real defaults,
    app.cfg.chain_hold = 14.0                  # not test-fast values
    app.cfg.chain_max_hold = 90.0

    async def go():
        await app._route({"text": "arjun said the farmhouse gate code",
                          "message_id": 1})
        await asyncio.sleep(gap)
        await app._route({"text": "is 4417", "message_id": 2})
        await asyncio.sleep(gap)
        await app._route({"text": "changed it yesterday", "message_id": 3})
        await asyncio.sleep(5 + 14 + 5)        # debounce + hold + margin
    run(asyncio.wait_for(go(), timeout=gap * 2 + 40))
    # one turn = exactly one model call whose last OWNER message carries the
    # stitched text.  The bundle-cover note is a separate trailing user
    # message by design (test_core pins that shape in two places), so the
    # locator skips it rather than assuming the owner text is last.
    def owner_text(r):
        own = [m for m in (r.get("messages") or [])
               if m.get("role") == "user"
               and not str(m.get("content", "")).startswith("[system note:")]
        return str(own[-1].get("content", "")) if own else ""

    # a tool follow-up repeats the owner text deeper in history, so the turn
    # is the call that carries it and no tool result yet
    turns = [r for r in srv.requests
             if not any(m.get("role") == "tool"
                        for m in (r.get("messages") or []))
             and "changed it yesterday" in owner_text(r)]
    assert len(turns) == 1                          # ONE turn
    blob = " ".join(str(m.get("content", ""))
                    for m in turns[0]["messages"])
    assert "farmhouse gate code" in blob \
        and "is 4417" in blob                       # stitched
    assert len(app.tg.sent) == 1                    # answered once
    rows = app.store.db.execute("SELECT text FROM memory").fetchall()
    assert len(rows) == 1 and "4417" in rows[0]["text"]
    srv.stop()


def test_a_gate_code_is_stored_and_comes_back_in_a_later_prompt(tmp_path):
    """RULING (main, 12-11 12:56): a gate code is not a credential.  Pinned
    as a ROUND TRIP - store, retrieve, present in a later prompt with the code
    intact - because the stored path still runs the broad redact(), so a row
    written as "[redacted]" would pass a write assertion and still be
    useless."""
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("remember", {"kind": "fact",
                                      "text": "farmhouse gate code is 4417"})]},
        {"content": "saved"},
        {"content": "it is 4417"},
        {"content": "nothing to add"}]})
    app.cfg.burst_debounce = 0.05
    app.cfg.chain_hold = 0.2

    async def go():
        # no "remember" in the wording: the ruling is about the fact, not
        # about how he asks, and the old head refused this sentence outright
        await app._route({"text": "arjun said the farmhouse gate code is 4417",
                          "message_id": 1})
        await asyncio.sleep(0.9)
        await app._route({"text": "what is the farmhouse gate code",
                          "message_id": 2})
        await asyncio.sleep(0.9)
    run(go())
    rows = app.store.db.execute("SELECT text FROM memory").fetchall()
    assert rows and "4417" in rows[0]["text"]           # stored verbatim
    later = [r for r in srv.requests
             if "what is the farmhouse gate code"
             in str(r.get("messages"))]
    assert later and "4417" in str(later[-1]["messages"])   # and it comes back
    srv.stop()


def test_a_real_credential_is_still_refused_and_the_refusal_is_spoken(tmp_path):
    """The narrow set keeps PINs, passwords, OTPs, cards and keys.  And a
    refusal is never silent: the tool result tells the model to say it, which
    is the same rule as a gate that may not report clean in silence."""
    from stick.tools import looks_secret
    assert not looks_secret("the farmhouse gate code is 4417")
    assert not looks_secret("the building code is 1102")
    for secret in ("my pin is 4821", "password is hunter2",
                   "otp is 903112", "card 4111 1111 1111 1111",
                   "api key: sk-abcdefghijklmnopqrstuvwx"):
        assert looks_secret(secret), secret
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("remember", {"kind": "fact", "text": "my pin is 4821"})]},
        {"content": "I did not save that: it looks like a PIN."}]})
    app.cfg.burst_debounce = 0.05
    app.cfg.chain_hold = 0.2

    async def go():
        await app._route({"text": "my pin is 4821", "message_id": 1})
        await asyncio.sleep(0.9)
    run(go())
    assert not app.store.db.execute("SELECT text FROM memory").fetchall()
    # WHAT HE IS TOLD, NOT WHAT THE MODEL WAS TOLD (12-16). The product answers
    # a secret-looking statement itself: agent.py sets _day_decline, sends it,
    # and returns before any model call, so srv.requests is empty because the
    # model was correctly never asked. This used to assert a model-facing tool
    # result ("not stored", "Say so plainly"), which is a route and not the
    # promise. The promise is that the refusal is never silent: he is told
    # plainly, and nothing is stored - which the line above already checks.
    # Only the part that would be missing if the refusal went silent is
    # asserted, not the whole sentence, so a wording change does not red this.
    told = " ".join(str(t) for k, t in app.tg.sent if k == "text").lower()
    assert "won't store" in told, told
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()


def test_a_trickle_faster_than_the_debounce_is_still_answered(tmp_path):
    """discord.js MessageCollector's `time` option, ported (Apache-2.0):
    a hard cap on the whole collection, not just on the gap between
    messages. Someone who types faster than the merge window never
    leaves a gap for it to expire - every fragment cancelled and re-armed
    the debounce - so the turn waited until they stopped. The cap starts
    the answer mid-trickle instead."""
    app, srv = make_app(tmp_path, {"front": [{"content": "got it"}] * 4,
                                   "worker": [{"content": "done"}]})
    app.cfg.burst_debounce = 0.5
    app.cfg.chain_hold = 0
    app.cfg.chain_max_hold = 60
    app.cfg.burst_max_wait = 2.0

    async def go():
        async def trickle():
            for i in range(8):
                await app._route({"text": f"fragment {i} of one thought",
                                  "message_id": 100 + i})
                await asyncio.sleep(0.4)

        task = asyncio.create_task(trickle())
        t0 = time.time()
        try:
            while time.time() - t0 < 2.5:
                if _calls_with(srv, "fragment 0 of one thought"):
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(
                f"no turn during the trickle: {srv.requests}")
        finally:
            task.cancel()

    run(go())
    srv.stop()


def test_one_merged_turn_takes_at_most_max_items(tmp_path):
    """discord.js MessageCollector's `max`, ported (Apache-2.0): one
    batch takes at most N messages. A long trickle splits into turns
    instead of growing into one giant prompt, and nothing is dropped."""
    # KEYED (12-17): five fragments at a cap of three are two merged turns
    # (200 and 203), each of which answers "got it" and then answers again
    # because "got it" trips the claim-without-call retry. As one list of six
    # the second turn's retry ate a step written for a turn that never came.
    app, srv = make_app(tmp_path, {"front": {
        200: [{"content": "got it"}, {"content": "got it"}],
        203: [{"content": "got it"}, {"content": "got it"}]},
        "worker": [{"content": "done"}]})
    app.cfg.burst_debounce = 0.3
    app.cfg.chain_hold = 0
    app.cfg.chain_max_hold = 0
    app.cfg.burst_max_items = 3

    async def go():
        for i in range(5):
            await app._route({"text": f"fragment {i} of one thought",
                              "message_id": 200 + i})
            await asyncio.sleep(0.05)
        await asyncio.sleep(2.0)

    run(go())
    srv.stop()
    # count only the turn's OWN prompt (the last user message), not the
    # history that rides with it
    counts = []
    for r in srv.requests:
        users = [str(m.get("content", ""))
                 for m in (r.get("messages") or [])
                 if str(m.get("role", "")) == "user"]
        frag = [u for u in users if "of one thought" in u]
        if not frag:
            continue
        # the turn's own prompt is the last fragment-bearing user message;
        # the earlier ones are the history that rides with it
        counts.append(sum(1 for i in range(5)
                          if f"fragment {i} of one thought" in frag[-1]))
    assert counts, srv.requests
    assert max(counts) <= 3, counts      # never more than the cap in one turn
    assert sum(counts) >= 5, counts      # and none of them is dropped


def test_the_overflow_flush_has_its_own_handle(tmp_path):
    """The capped batch's overflow is a flush of its own, never the
    pending burst task: overwriting _burst_task with it would put a later
    cancel on the overflow instead of the flush in flight, and the
    overflow would be dropped (verifier code read, 12-15)."""
    app, srv = make_app(tmp_path, {"front": [{"content": "got it"}] * 6,
                                   "worker": [{"content": "done"}]})
    app.cfg.burst_debounce = 0.3
    app.cfg.chain_hold = 0
    app.cfg.chain_max_hold = 0
    app.cfg.burst_max_items = 2

    async def go():
        for i in range(4):
            await app._route({"text": f"fragment {i} of one thought",
                              "message_id": 300 + i})
            await asyncio.sleep(0.05)
        # the capped flush has run: waited for rather than slept for (12-23)
        await _until(lambda: getattr(app, "_burst_overflow", None), 15)

    run(go())
    srv.stop()
    overflow = getattr(app, "_burst_overflow", None)
    assert overflow is not None, "the overflow never got its own task"
    assert overflow is not getattr(app, "_burst_task", None), \
        "the overflow took over the pending burst task"
