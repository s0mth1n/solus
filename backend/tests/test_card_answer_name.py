"""The answer to a card says which card it answered.

Measured on main ee81920e before this row: two cards live, the ask spells them
out ("1) the card to cmd-a; 2) the card to cmd-b"), he says "yes 1", and the
confirmation reads "Approved by your reply. Running it." - the same line he
would have read if he had picked card 2. The product knew exactly which card
it had just run and did not say, so he has to re-read the question to find out
what happened, and the record of the turn cannot tell him later either.

The rule: the approved line and the denied line name the card in the same
words the ask used for it, on the typed path and on the tap. Naming the wrong
one, or both, is the same failure as naming neither.
"""
import asyncio

from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 4,
                               "worker": [{"content": "done"}] * 4})


def _two_cards(app):
    return (asyncio.create_task(app._ask_approval(
                1, "cmd-a", "", label="first", kind="command")),
            asyncio.create_task(app._ask_approval(
                2, "cmd-b", "", label="second", kind="command")))


def _said(app):
    return [t for k, t in app.tg.sent if k == "text"]


def _by_name(app, name):
    for tid, p in app.pending_approvals.items():
        if p.get("summary") == name:
            return tid
    raise AssertionError(f"no live card for {name}")


def test_picking_a_card_by_number_names_it_in_the_approval(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a, b = _two_cards(app)
        await asyncio.sleep(0.4)
        await app.handle({"text": "yes", "message_id": 930})
        await asyncio.sleep(0.3)
        await app.handle({"text": "yes 1", "message_id": 931})
        await asyncio.sleep(0.4)
        a.cancel()
        b.cancel()
    run(go())
    srv.stop()
    said = _said(app)
    line = [t for t in said if "Approved by your reply" in t][-1]
    assert "the card to cmd-a" in line, said
    assert "cmd-b" not in line, said          # not the other one, and not both


def test_denying_a_card_by_number_names_it(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a, b = _two_cards(app)
        await asyncio.sleep(0.4)
        await app.handle({"text": "no", "message_id": 932})
        await asyncio.sleep(0.3)
        await app.handle({"text": "no 2", "message_id": 933})
        await asyncio.sleep(0.4)
        a.cancel()
        b.cancel()
    run(go())
    srv.stop()
    said = _said(app)
    line = [t for t in said if "Denied by your reply" in t][-1]
    low = line.lower()
    assert "the card to cmd-b" in low, said
    assert "will not run" in low, said
    assert "cmd-a" not in low, said


def test_the_tap_names_the_card_it_answered(tmp_path):
    app, srv = _app(tmp_path)
    edits = []

    async def edit(mid, text, **kw):
        edits.append(text)
    app.tg.edit_message = edit

    async def go():
        a, b = _two_cards(app)
        await asyncio.sleep(0.4)
        tid = _by_name(app, "cmd-b")
        await app._callback({"callback_id": "c1", "data": f"ap:{tid}",
                             "message_id": 7})
        await asyncio.sleep(0.2)
        a.cancel()
        b.cancel()
    run(go())
    srv.stop()
    # the tap's visible answer is the card's own message, edited in place
    done = [e for e in edits if "approved" in e.lower()]
    assert done, edits
    low = done[-1].lower()
    assert "the card to cmd-b" in low, edits
    assert "cmd-a" not in low, edits
    assert "approved" in low, edits
