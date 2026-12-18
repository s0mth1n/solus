"""The approval card: what it says, when it stops being tappable, and that an
ignored one is mentioned once. Driven through the real app with a fake clock.
"""
import asyncio
import time as _time
from datetime import datetime

from solus import agent as ag
from solus import brief
from test_core import make_app, turns_called

TZ = None


def _app(tmp_path, monkeypatch):
    global TZ
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    TZ = app._local_now().tzinfo
    return app, srv


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


def test_a_spend_card_names_the_amount_and_the_target(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    line = app._card_sentence("checkout", "spend", "4,850 rupees",
                              "shop.example")
    assert line == "Spend 4,850 rupees at shop.example?"
    srv.stop()


def test_a_spend_card_with_no_amount_is_not_sent(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)

    async def go():
        try:
            await app._ask_approval(1, "pay --amount ?", "", label="checkout",
                                    kind="spend", needs=("amount",))
            return "sent"
        except ag.ApprovalIncomplete as e:
            return f"refused:{e.missing}"
    assert _run(go()) == "refused:amount"
    assert app.tg.sent == []          # nothing reached him
    srv.stop()


def test_a_workers_own_words_are_carried_not_summarised(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    wants = ("send the fare comparison PDF to Suresh on WhatsApp, the one "
             "with the 4,850 rupee option")
    assert app._card_sentence("x", "send", "", "", wants=wants) == wants
    srv.stop()


def test_a_card_expires_and_nothing_happens(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    app.cfg.approval_ttl_minutes = 30
    done = {"edits": []}

    async def edit(mid, text, **kw):
        done["edits"].append(text)
    app.tg.edit_message = edit

    async def go():
        task = asyncio.create_task(app._ask_approval(
            1, "rm -rf /tmp/x", "", label="clean up", kind="command"))
        await asyncio.sleep(0.2)
        tid = list(app.pending_approvals)[0]
        app.pending_approvals[tid]["expires"] = _time.time() - 60
        await app._callback({"callback_id": "c1", "data": f"ap:{tid}",
                             "message_id": 5})
        done["granted"] = app.pending_approvals.get(tid, {}).get("granted")
        task.cancel()
    _run(go())
    assert any("expired" in t and "Nothing happened" in t
               for t in done["edits"]), done["edits"]
    assert done["granted"] is not True
    srv.stop()


def test_an_ignored_card_is_mentioned_once(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    app.pending_approvals[99] = {"summary": "pay 4,850 rupees at shop.example",
                                 "answered": False, "granted": False}
    first = brief.build(app)
    assert "Waiting on you:" in first and "4,850" in first
    second = brief.build(app)
    assert "Waiting on you:" not in second      # said once, never again
    srv.stop()



def test_a_card_expires_even_with_watches_paused(tmp_path, monkeypatch):
    """Expiry is the card's own clock: the real sweeper loop runs while the
    app is paused, and the watch loop is never started at all."""
    app, srv = _app(tmp_path, monkeypatch)
    app.pause("test: watches paused")      # a real pause, not a flag poked in
    assert app.paused is True
    app.cfg.approval_ttl_minutes = 30
    done = {}

    async def go():
        card = asyncio.create_task(app._ask_approval(
            1, "rm -rf /tmp/x", "", label="clean up", kind="command"))
        await asyncio.sleep(0.2)
        tid = list(app.pending_approvals)[0]
        app.pending_approvals[tid]["expires"] = _time.time() - 1
        sweeper = asyncio.create_task(app._approval_loop())
        await asyncio.sleep(0.2)
        done["pending"] = tid in app.pending_approvals
        done["row"] = app.store.approval_get(f"ap-{tid}")
        sweeper.cancel()
        card.cancel()
    _run(go())
    assert done["pending"] is False                    # closed by the sweeper
    assert done["row"] is not None
    assert done["row"]["status"] == "expired"          # and recorded as such
    srv.stop()


def test_he_answers_a_card_by_typing(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)

    async def go():
        task = asyncio.create_task(app._ask_approval(
            1, "checkout --total 4850", "", label="checkout", kind="spend",
            amount="4,850 rupees", target="shop.example",
            needs=("amount", "target")))
        await asyncio.sleep(0.2)
        tid = list(app.pending_approvals)[0]
        await app.handle({"text": "go ahead", "message_id": 77})
        await asyncio.sleep(0.3)
        await app.handle({"text": "yes", "message_id": 78})
        await asyncio.sleep(0.3)
        task.cancel()
        return True
    assert _run(go()) is True
    said = [t for k, t in app.tg.sent if k == "text"]
    approved = [t for t in said if "Approved by your reply" in t]
    assert len(approved) == 1, said              # one answer, one action
    # THE SECOND ANSWER GRANTS NOTHING MORE, AND HE IS ANSWERED (12-16).
    # This used to pin a sentence ("already answered" or "no card waiting");
    # the intent is that a word typed at a card that is already settled
    # neither grants a second time nor disappears into silence.
    assert len(said) >= 3, said                  # card, approval, a reply
    assert not any("Approved by your reply" in t for t in said[2:]), said
    srv.stop()


def test_a_typed_answer_with_no_card_grants_nothing_and_is_answered(
        tmp_path, monkeypatch):
    """A bare yes with no card and nothing else open grants nothing, and it
    is not silence either: the turn goes on and he gets a reply. The sentence
    is not pinned - it was a card talking about cards when he had asked about
    work, and it was removed on purpose (12-16)."""
    app, srv = _app(tmp_path, monkeypatch)

    async def go():
        await app.handle({"text": "yes", "message_id": 79})
        await asyncio.sleep(0.3)
    _run(go())
    said = [t for k, t in app.tg.sent if k == "text"]
    assert said, "a typed yes with nothing open was answered with silence"
    assert not app.pending_approvals, app.pending_approvals
    srv.stop()


def test_two_cards_open_asks_which_one(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)

    async def go():
        t1 = asyncio.create_task(app._ask_approval(
            1, "a", "", label="first card", kind="command"))
        await asyncio.sleep(0.2)
        t2 = asyncio.create_task(app._ask_approval(
            2, "b", "", label="second card", kind="command"))
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 80})
        await asyncio.sleep(0.3)
        answered = [p for p in app.pending_approvals.values()
                    if p.get("answered")]
        t1.cancel()
        t2.cancel()
        return answered
    assert _run(go()) == []
    said = [t for k, t in app.tg.sent if k == "text"]
    assert any("Which one?" in t for t in said), said
    srv.stop()



def test_a_typed_answer_before_the_card_exists_grants_nothing(tmp_path,
                                                              monkeypatch):
    """The one timing that could go wrong: his answer lands before the card is
    registered. It must say so and grant nothing, never fire a card that does
    not exist yet."""
    app, srv = _app(tmp_path, monkeypatch)
    done = {}

    async def go():
        card = asyncio.create_task(app._ask_approval(
            1, "checkout --total 4850", "", label="checkout", kind="spend",
            amount="4,850 rupees", target="shop.example",
            needs=("amount", "target")))
        await app.handle({"text": "yes", "message_id": 71})   # no wait
        await asyncio.sleep(0.3)
        done["granted"] = [p.get("granted")
                           for p in app.pending_approvals.values()]
        card.cancel()
    _run(go())
    said = [t for k, t in app.tg.sent if k == "text"]
    # nothing granted by the early answer, and the card still reached him
    assert not any(g for g in done["granted"]), done["granted"]
    assert any("Spend 4,850 rupees" in t for t in said), said
    srv.stop()


# ---- a card nobody answers is not a refusal (12-17) --------------------

def test_an_expired_card_says_why_it_was_not_granted(tmp_path, monkeypatch):
    """False is not one thing. A card that ran out of time must not be
    reported as his refusal: the caller decides whether to count a strike,
    what to write in the record and what to tell the model, and it can only
    do that if the reason survives the call."""
    app, srv = _app(tmp_path, monkeypatch)
    done = {}

    async def go():
        asked = {}
        card = asyncio.create_task(app._ask_approval(
            7, "chmod 777 out.txt", "", label="chmod", kind="command",
            outcome=asked))
        await asyncio.sleep(0.2)
        tid = list(app.pending_approvals)[0]
        app.pending_approvals[tid]["expires"] = _time.time() - 1
        await app._expire_cards()
        done["granted"] = await asyncio.wait_for(card, timeout=10)
        done["status"] = asked.get("status")
    _run(go())
    assert done["granted"] is False
    assert done["status"] == "expired", done["status"]
    srv.stop()


def test_an_ignored_card_is_not_a_refusal(tmp_path, monkeypatch):
    """The worker that asked must not be told he said no, and the card must
    not count toward the three-refusals stop.

    Driven through the real worker path: a scripted worker asks for a carded
    command, the card's window passes with no answer, and the next model call
    sees what the tool actually returned.
    """
    script = {"front": [
        {"tool_calls": [("delegate_task", {"title": "chmod the file",
                                           "brief": "make out.txt world "
                                                    "writable"})]},
        {"content": "On it."}],
        "worker": [
            {"tool_calls": [("shell", {"command": "chmod 777 out.txt"})]},
            {"content": "Report."}]}
    app, srv = make_app(tmp_path, script)
    seen = {}

    async def go():
        await app.handle({"text": "make out.txt world writable",
                          "message_id": 1})
        for _ in range(200):
            if app.pending_approvals:
                break
            await asyncio.sleep(0.05)
        tid = list(app.pending_approvals)[0]
        app.pending_approvals[tid]["expires"] = _time.time() - 1
        await app._expire_cards()
        for _ in range(300):
            if not app.store.running_tasks():
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)
        seen["denials"] = dict(app._denials)
        seen["results"] = [str(m.get("content") or "") for req in srv.requests
                           for m in (req.get("messages") or [])
                           if m.get("role") == "tool"]
    _run(go())
    assert not any(seen["denials"].values()), seen["denials"]
    joined = " ".join(seen["results"])
    assert "did not approve" not in joined, joined[:300]
    assert "went unanswered" in joined, joined[:300]
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()


def test_the_front_turn_says_unanswered_not_refused(tmp_path, monkeypatch):
    """The model gets the same distinction on the front path, or it reports
    to him that he refused something he never saw."""
    app, srv = _app(tmp_path, monkeypatch)
    app.cfg.shell_sandbox = False
    done = {}

    async def go():
        call = asyncio.create_task(app._front_command_gate(
            "shell", {"command": "chmod 777 out.txt"}))
        await asyncio.sleep(0.2)
        tid = list(app.pending_approvals)[0]
        app.pending_approvals[tid]["expires"] = _time.time() - 1
        await app._expire_cards()
        done["said"] = await asyncio.wait_for(call, timeout=10)
    _run(go())
    said = str(done["said"])
    assert said, "the gate let an unanswered card through"
    assert "did not approve" not in said, said
    assert "no answer" in said or "unanswered" in said, said
    srv.stop()


def test_the_same_command_is_one_card_not_two(tmp_path, monkeypatch):
    """He is not asked the same question twice (12-17).

    The same command asked again while its card is open used to put a second
    identical card in front of him, and answering one left the other waiting
    until it expired. The second ask waits on the card he already has.
    """
    app, srv = _app(tmp_path, monkeypatch)
    done = {}

    async def go():
        t1 = asyncio.create_task(app._ask_approval(
            1, "chmod 777 out.txt", "k1", label="first", kind="command"))
        await asyncio.sleep(0.2)
        t2 = asyncio.create_task(app._ask_approval(
            2, "chmod 777 out.txt", "k1", label="second", kind="command"))
        await asyncio.sleep(0.3)
        done["cards"] = len([b for k, b in app.tg.sent if k == "text"
                             and "Okay to run this" in b])
        tid = list(app.pending_approvals)[0]
        await app._callback({"callback_id": "c1", "data": f"ap:{tid}",
                             "message_id": 5})
        done["answers"] = [await asyncio.wait_for(t, timeout=10)
                           for t in (t1, t2)]
    _run(go())
    assert done["cards"] == 1, done["cards"]
    assert done["answers"] == [True, True], done["answers"]
    srv.stop()


def test_two_spend_cards_are_never_merged(tmp_path, monkeypatch):
    """A spend is a different question even when the words match: one tap
    must never approve two payments (12-17)."""
    app, srv = _app(tmp_path, monkeypatch)

    async def go():
        t1 = asyncio.create_task(app._ask_approval(
            1, "checkout --total 4850", "", label="checkout", kind="spend",
            amount="4,850 rupees", target="shop.example",
            needs=("amount", "target")))
        await asyncio.sleep(0.2)
        t2 = asyncio.create_task(app._ask_approval(
            2, "checkout --total 4850", "", label="checkout", kind="spend",
            amount="4,850 rupees", target="shop.example",
            needs=("amount", "target")))
        await asyncio.sleep(0.3)
        cards = len([b for k, b in app.tg.sent if k == "text"
                     and "Spend 4,850 rupees" in b])
        t1.cancel()
        t2.cancel()
        return cards
    assert _run(go()) == 2
    srv.stop()
