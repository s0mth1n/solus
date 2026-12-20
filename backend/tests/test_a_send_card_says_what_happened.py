"""A send card's answer reads as a sentence, and the answer is said once.

Measured live at e34f973f (issue #276). He says "message Priya to say I'll be
10 minutes late"; the card is right. Tap Approve and the card is edited to

    Approved. The card to I'll be 10 minutes late.

- a whole clause spliced into a noun slot written for a command ("the card to
cmd-a"). Deny reads "Denied. The card to I'm on my way now will not run." The
typed path said the sentence twice for one answer: it edited the card to the
sentence and then sent the same string as its own message.

What must not change: a command card still reads "the card to <command>", and
two live cards are still told apart by number.
"""
import asyncio

from test_core import make_app, run

WORDS = "I'll be 10 minutes late"


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 4,
                               "worker": [{"content": "done"}] * 4})


def _card(app, kind="send", summary=WORDS, label="message to Priya"):
    """The card the send tool raises: the words as the command, the person as
    the label (tools.py:11500)."""
    return asyncio.create_task(app._ask_approval(
        7, summary, "", kind=kind, label=label,
        needs=("target",), target="Priya"))


def _said(app):
    return [str(t) for k, t in app.tg.sent if k == "text"]


def _card_text(app):
    """What the card was edited to, as the fake transport recorded it."""
    out = []
    for call in getattr(app.tg, "edits", []) or []:
        if isinstance(call, dict):
            out.append(str(call.get("text") or ""))
        elif isinstance(call, (list, tuple)) and call:
            out.append(str(call[-1]))
        else:
            out.append(str(call))
    return out


def test_a_send_card_tapped_approve_does_not_splice_the_words(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        c = _card(app)
        await asyncio.sleep(0.4)
        tid = next(iter(app.pending_approvals))
        await app._callback({"data": f"ap:{tid}", "callback_id": "cb1",
                             "message_id": 900, "chat_id": 1,
                             "from_id": getattr(app.tg, "owner_id", None)})
        await asyncio.sleep(0.2)
        c.cancel()
    run(go())
    srv.stop()
    joined = " | ".join(_said(app) + _card_text(app))
    assert "The card to I'll be" not in joined, joined
    assert "will be sent" in joined, joined
    assert WORDS in joined, joined


def test_a_send_card_tapped_deny_does_not_splice_the_words(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        c = _card(app)
        await asyncio.sleep(0.4)
        tid = next(iter(app.pending_approvals))
        await app._callback({"data": f"deny:{tid}", "callback_id": "cb2",
                             "message_id": 901, "chat_id": 1,
                             "from_id": getattr(app.tg, "owner_id", None)})
        await asyncio.sleep(0.2)
        c.cancel()
    run(go())
    srv.stop()
    joined = " | ".join(_said(app) + _card_text(app))
    assert "The card to I'll be" not in joined, joined
    assert "will not be sent" in joined, joined


def test_a_typed_answer_says_the_sentence_once(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        c = _card(app)
        await asyncio.sleep(0.4)
        await app.handle({"text": "yes", "message_id": 902})
        await asyncio.sleep(0.3)
        c.cancel()
    run(go())
    srv.stop()
    texts = _said(app)
    hits = [t for t in texts if "will be sent" in t]
    assert len(hits) == 1, texts


def test_a_command_card_still_reads_the_card_to_its_command(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        c = _card(app, kind="command", summary="cmd-a",
                   label="a background task")
        await asyncio.sleep(0.4)
        tid = next(iter(app.pending_approvals))
        await app._callback({"data": f"ap:{tid}", "callback_id": "cb3",
                             "message_id": 903, "chat_id": 1,
                             "from_id": getattr(app.tg, "owner_id", None)})
        await asyncio.sleep(0.2)
        c.cancel()
    run(go())
    srv.stop()
    joined = " | ".join(_said(app) + _card_text(app)).lower()
    assert "the card to cmd-a" in joined, joined
