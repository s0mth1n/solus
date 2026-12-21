"""A card re-resolves its recipient at the tap (issue 280).

The card pins the handle it was built from, and the refusals in `send_person`
run at ask time only. So a record corrected while the card was open still sent
to the old handle, and a person deleted while it was open still received at
their last known handle - and both answered "Sent to Priya on Telegram". The
message reaches the wrong person and the answer says it did not.

What is held here, in the order that matters:

  * the edit case, which is the one that matters: the handle changes while the
    card is open, so the first tap must not send, a second card must name the
    new handle, and only that second tap sends - to the new handle;
  * the deletion case: nothing is sent, the card is closed with the reason,
    and the tool says so rather than reporting a send;
  * the unchanged case: one card, one send, no second question (so the fix
    cannot pass by asking twice about everything).

The edit case is written first on purpose: a test that only covers deletion
passes with the bug still there for the edit.
"""
import asyncio

from solus import agent as ag
from solus import people, tools

from test_outbound import PEOPLE_ON, _app, _person

WORDS = "Running late, I'll be there by 8."


def _send(app, mutate=None, answers=("ap", "ap"), **args):
    """Call send_person straight, tap every card it raises, and let MUTATE run
    after the first card is built but before it is answered.

    Returns (tool result, the card texts in order, the handles it asked
    about)."""
    cards = []

    async def go():
        ctx = tools.ToolContext(app.cfg, app.store)
        ctx.is_worker = False
        ctx.enabled_toolsets = set(PEOPLE_ON)

        async def call():
            tok = ag._TURN_TEXT.set("")
            try:
                return await tools.run_tool("send_person", args, ctx, app)
            finally:
                ag._TURN_TEXT.reset(tok)

        t = asyncio.create_task(call())
        seen = set()
        taps = 0
        for _ in range(600):
            if t.done():
                break
            pend = dict(app.pending_approvals)
            fresh = [cid for cid in pend if cid not in seen]
            if fresh:
                cid = fresh[0]
                seen.add(cid)
                card = (pend[cid].get("card") or {})
                cards.append(str(card.get("text") or ""))
                if mutate is not None and taps == 0:
                    mutate(app)
                answer = answers[min(taps, len(answers) - 1)]
                taps += 1
                await app.handle({"callback_id": f"cb{taps}",
                                  "data": f"{answer}:{cid}",
                                  "message_id": 99})
                continue
            await asyncio.sleep(0.02)
        return await asyncio.wait_for(t, timeout=30)

    return asyncio.run(go()), cards


def test_a_corrected_handle_is_asked_again_and_the_old_one_gets_nothing(
        tmp_path):
    app, srv = _app(tmp_path, [])
    try:
        pid = _person(app, "Priya", 555001)

        def correct(app):
            app.store.db.execute(
                "UPDATE people SET tg_chat_id = 555009 WHERE id = ?", (pid,))
            app.store.db.commit()

        got, cards = _send(app, mutate=correct, name="Priya", words=WORDS)
        # the first tap sent nothing, and a second card named the new handle
        assert len(cards) == 2, cards
        assert "555009" in cards[1], cards[1]
        # exactly one message, to the handle the record holds now
        assert app.tg.outbound == [(555009, WORDS)], app.tg.outbound
        assert "Sent to Priya" in got, got
        # and the ledger says where it went
        row = app.store.outbound_last(pid)
        assert row["status"] == "sent", row
    finally:
        srv.stop()


def test_a_deleted_person_gets_nothing_and_the_card_says_so(tmp_path):
    app, srv = _app(tmp_path, [])
    try:
        pid = _person(app, "Priya", 555001)

        def delete(app):
            app.store.db.execute("DELETE FROM people WHERE id = ?", (pid,))
            app.store.db.commit()

        got, cards = _send(app, mutate=delete, name="Priya", words=WORDS)
        assert app.tg.outbound == [], app.tg.outbound
        assert got.startswith("Not sent:"), got
        assert "no longer in your people" in got, got
        # nothing claimed as sent, and the ledger keeps the attempt
        assert not [r for r in app.store.outbound_for(pid)
                    if r["status"] == "sent"]
        # the card was closed with the reason rather than left tappable
        closed = [b for k, b in app.tg.edits if "Not sent:" in b]
        assert closed, app.tg.edits
        assert "no longer in your people" in closed[-1], closed[-1]
    finally:
        srv.stop()


def test_an_unchanged_record_sends_on_the_first_tap(tmp_path):
    app, srv = _app(tmp_path, [])
    try:
        _person(app, "Priya", 555001)
        got, cards = _send(app, name="Priya", words=WORDS)
        assert len(cards) == 1, cards          # no second question
        assert app.tg.outbound == [(555001, WORDS)], app.tg.outbound
        assert "Sent to Priya" in got, got
    finally:
        srv.stop()


def test_a_no_on_the_second_card_sends_nothing(tmp_path):
    app, srv = _app(tmp_path, [])
    try:
        pid = _person(app, "Priya", 555001)

        def correct(app):
            app.store.db.execute(
                "UPDATE people SET tg_chat_id = 555009 WHERE id = ?", (pid,))
            app.store.db.commit()

        got, cards = _send(app, mutate=correct, answers=("ap", "deny"),
                           name="Priya", words=WORDS)
        assert len(cards) == 2, cards
        assert app.tg.outbound == [], app.tg.outbound
        assert "second card" in got, got
        assert not [r for r in app.store.outbound_for(pid)
                    if r["status"] == "sent"]
    finally:
        srv.stop()


def test_a_person_whose_handle_was_removed_is_not_sent_to(tmp_path):
    """The row survives, the way to reach them does not: that is the same
    "no longer resolves" case as a deletion, not a send to the last handle."""
    app, srv = _app(tmp_path, [])
    try:
        pid = _person(app, "Priya", 555001)

        def strip(app):
            app.store.db.execute(
                "UPDATE people SET tg_chat_id = NULL WHERE id = ?", (pid,))
            app.store.db.commit()

        got, cards = _send(app, mutate=strip, name="Priya", words=WORDS)
        assert app.tg.outbound == [], app.tg.outbound
        assert got.startswith("Not sent:"), got
        assert "no longer be reached" in got or "no longer" in got, got
    finally:
        srv.stop()
