"""A card answered from its link is closed in the chat, not left looking live.

Measured live at e34f973f (issue #279). He opens the card's link and approves
there: the page says Approved, exactly one message goes to the recipient - and
the card in the chat is never touched. Its buttons are still there, the text
still asks "Send this to Priya on Telegram?", and tapping Approve on it answers
"No longer waiting for an answer." That is the state `_card_say`'s own
docstring names: a card that was never edited still looks live.

The answer reaches this process through the store, not through the tap, so the
poll in `_await_approval` is the only place that knows. It closes the card now,
with the same sentence the tap uses.
"""
import asyncio

from test_core import make_app, run

WORDS = "I'll be 10 minutes late"


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 4,
                               "worker": [{"content": "done"}] * 4})


def _card(app):
    return asyncio.create_task(app._ask_approval(
        7, WORDS, "", kind="send", label="message to Priya",
        needs=("target",), target="Priya"))


def _card_text(app):
    out = []
    for call in getattr(app.tg, "edits", []) or []:
        if isinstance(call, dict):
            out.append(str(call.get("text") or ""))
        elif isinstance(call, (list, tuple)) and call:
            out.append(str(call[-1]))
        else:
            out.append(str(call))
    return " | ".join(out)


def test_a_card_approved_elsewhere_is_closed_in_the_chat(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        c = _card(app)
        await asyncio.sleep(0.4)
        tid = next(iter(app.pending_approvals))
        # the page approves the gate: the row changes, the tap never happens
        app.store.approval_answer(f"ap-{tid}", True, choice="once")
        await asyncio.sleep(0.6)
        c.cancel()
    run(go())
    srv.stop()
    text = _card_text(app)
    assert text, "the card was never edited"
    assert "approved" in text.lower(), text
    assert WORDS in text, text


def test_a_card_denied_elsewhere_is_closed_in_the_chat(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        c = _card(app)
        await asyncio.sleep(0.4)
        tid = next(iter(app.pending_approvals))
        app.store.approval_answer(f"ap-{tid}", False, choice="deny")
        await asyncio.sleep(0.6)
        c.cancel()
    run(go())
    srv.stop()
    text = _card_text(app)
    assert text, "the card was never edited"
    assert "denied" in text.lower(), text
    assert "will not be sent" in text, text
