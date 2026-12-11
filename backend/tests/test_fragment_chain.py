"""Fragment chains: his #1 requirement. A thought sent as several short
messages at human typing gaps (2-10s) is held, stitched, answered once."""
import asyncio
from test_core import make_app, run
from solus.agent import _chain_open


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
    app, srv = make_app(tmp_path, {"front": [{"content": "saved it"},
                                             {"content": "NOTHING"}] * 5,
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
        await asyncio.sleep(1.0)
    run(go())
    calls = _calls_with(srv, "gate code")
    assert len(calls) == 1                                   # one turn
    assert "4417 for the main door" in calls[0] \
        and "save that as a fact please." in calls[0]        # stitched
    assert app.tg.sent                                       # answered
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
        await asyncio.sleep(0.4)           # one debounce, no hold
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
    # one turn = exactly one model call whose LAST message is the owner
    # text (tool follow-ups repeat it deeper in history)
    turns = [r for r in srv.requests
             if (r.get("messages") or [])
             and r["messages"][-1].get("role") == "user"
             and "changed it yesterday" in str(r["messages"][-1].get("content"))]
    assert len(turns) == 1                          # ONE turn
    blob = " ".join(str(m.get("content", ""))
                    for m in turns[0]["messages"])
    assert "farmhouse gate code" in blob \
        and "is 4417" in blob                       # stitched
    assert len(app.tg.sent) == 1                    # answered once
    rows = app.store.db.execute("SELECT text FROM memory").fetchall()
    assert len(rows) == 1 and "4417" in rows[0]["text"]
    srv.stop()
