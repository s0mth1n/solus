"""A numbered question answered the way people answer one.

Measured on the two-pending branch before this row: the app asked "Which one?
1) cmd-0; 2) cmd-1. Say 'yes 1' or 'no 2'." and "1", "the first one", "the
card" all fell through to the model with the question dropped. A question
that only accepts its own phrasing is a trap.

Now the question remembers itself for ten minutes and a plain answer picks
from it: a number, an ordinal, "the card", "the job". A number that does not
say yes or no gets the question again, saying what is missing. A message that
is not a pick at all - a new instruction - is left to the turn, and the
question is not swallowed.
"""
import asyncio
import json
import time

from test_core import make_app, run
from stick.agent import _pick_index


def _app(tmp_path, front=4):
    return make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * front,
                               "worker": [{"content": "done"}] * 4})


def _card(app, tid=1, label="card-0"):
    return asyncio.create_task(app._ask_approval(tid, "cmd-0", "",
                                                label=label, kind="command"))


def _offer_app(tmp_path):
    app, srv = _app(tmp_path)
    tid = app.store.task_create(
        "One-page monsoon history PDF",
        "Write a one-page history of the monsoon in India as a PDF", 1)
    app.store.task_finish(tid, "interrupted", "restart", [])
    app.store.kv_set("rerun_offer", json.dumps([tid]))
    app.store.kv_set("rerun_offer_ts", str(time.time()))
    return app, srv, tid


def _send(app, text, mid):
    run(app.handle({"text": text, "message_id": mid}))
    run(asyncio.sleep(0.4))


def _said(app):
    return [t for k, t in app.tg.sent if k == "text"]


def test_pick_index_reads_the_plain_shapes():
    assert _pick_index("1") == 1
    assert _pick_index("2.") == 2
    assert _pick_index("the first one") == 1
    assert _pick_index("second") == 2
    assert _pick_index("last") == -1
    assert _pick_index("write me a poem about rain") == 0


def test_a_number_picks_the_card(tmp_path):
    app, srv, tid = _offer_app(tmp_path)

    async def go():
        card = _card(app)
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 940})
        await asyncio.sleep(0.3)
        await app.handle({"text": "1", "message_id": 941})
        await asyncio.sleep(0.4)
        card.cancel()
    run(go())
    srv.stop()
    assert any("Approved by your reply" in t for t in _said(app)), _said(app)
    assert json.loads(app.store.kv_get("rerun_offer", "[]")), \
        "picking the card consumed the job"


def test_the_job_by_name_runs_the_job(tmp_path):
    app, srv, tid = _offer_app(tmp_path)

    async def go():
        card = _card(app)
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 942})
        await asyncio.sleep(0.3)
        await app.handle({"text": "the job", "message_id": 943})
        await asyncio.sleep(0.4)
        card.cancel()
    run(go())
    srv.stop()
    titles = [t["title"] for t in app.store.tasks()]
    assert sum("monsoon" in t.lower() for t in titles) == 2, titles
    assert not any("Approved by your reply" in t for t in _said(app)), _said(app)


def test_an_ordinal_picks_the_card(tmp_path):
    app, srv, tid = _offer_app(tmp_path)

    async def go():
        card = _card(app)
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 944})
        await asyncio.sleep(0.3)
        await app.handle({"text": "the first one", "message_id": 945})
        await asyncio.sleep(0.4)
        card.cancel()
    run(go())
    srv.stop()
    assert any("Approved by your reply" in t for t in _said(app)), _said(app)


def test_two_cards_and_a_bare_number_ask_again_and_act_on_nothing(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a = asyncio.create_task(app._ask_approval(
            1, "cmd-a", "", label="first", kind="command"))
        await asyncio.sleep(0.2)
        b = asyncio.create_task(app._ask_approval(
            2, "cmd-b", "", label="second", kind="command"))
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 946})
        await asyncio.sleep(0.3)
        await app.handle({"text": "1", "message_id": 947})
        await asyncio.sleep(0.4)
        a.cancel()
        b.cancel()
    run(go())
    srv.stop()
    said = _said(app)
    assert any("yes or no" in t for t in said), said
    assert not any("Approved by your reply" in t for t in said), said


def test_a_new_instruction_is_not_swallowed_by_the_question(tmp_path):
    """The instruction reaches the turn, and the question is not answered by
    it.

    The evidence used to be the start line ("Writing that now"), which this
    test could read because the ack went out the moment the task started.
    5cb4a761 changed that on purpose - "the start line waits, so a task that
    answers quickly says one thing" - so a fast task now says only its answer
    and the ack is no longer the thing that proves anything. What the test
    claims survives the change: the front was handed the new instruction as
    his words, no pick was invented from it, and the card is still waiting.
    """
    app, srv, tid = _offer_app(tmp_path)
    live_after = []

    async def go():
        card = _card(app)
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 948})
        await asyncio.sleep(0.3)
        await app.handle({"text": "write me a poem about rain",
                          "message_id": 949})
        await asyncio.sleep(0.4)
        live_after.append([p for p in app.pending_approvals.values()
                           if not p.get("answered")])
        card.cancel()
    run(go())
    srv.stop()
    said = _said(app)
    # THE INSTRUCTION REACHED THE TURN AS HIS WORDS (12-17): a substring
    # search over every message would also pass on the string appearing in a
    # system prompt - and in this fixture "poem about rain" does appear in the
    # worker's own system prompt - which proves the text reached the model,
    # not that it reached it as something he said
    def _as_his_words(messages):
        for m in messages or []:
            if m.get("role") != "user":
                continue
            body = m.get("content")
            if not isinstance(body, str):
                continue
            if "owner now says" in body and "poem about rain" in body:
                return True
        return False

    assert any(_as_his_words(r.get("messages")) for r in srv.requests), (
        "the new instruction never reached the model as his words: the "
        "question ate it")
    # and it was not read as an answer to the question
    assert not any("Approved by your reply" in t for t in said), said
    assert live_after and live_after[0], (
        "the card was resolved by a message that was not an answer")
