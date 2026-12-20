"""#289, VISION rule 44: a result word prints only where the record knows it.

Measured at main 9255af73: one ask, one reply from the model, no tool call of
any kind, and he was sent

    Sent it to Suresh on WhatsApp.

with nothing sent - no send tool, no approval card, no outbound row. It is the
one class of claim where being wrong is worst: he stops carrying the message.

The chain did run on that turn (the same reply shape is rewritten when it says
it checked something), so the defect was in what counts as a claim. Every gate
in `verify._claims_in` wanted a subject - "I sent", "we have emailed" - and the
shape a reply reaches for most when it reports a finished action has none. The
sentence never entered the scan, so nothing checked it and it went out whole.

The class is still decided by the recipient slot: "Sent from my phone" and
"Sent at 12:19" name no third party and stay chat references, which is why the
one fix is the lead and not a wider set of verbs.
"""
from solus import verify
from tests.test_fixes import make_app, run

CLAIM = "Sent it to Suresh on WhatsApp."
TRUTH = "Nothing was sent: this run has no record of a message going out."


def test_a_sentence_that_opens_with_the_verb_is_a_send_claim():
    """The scan's own answer, before any delivery path is involved."""
    assert ("send", CLAIM) in verify.claims(CLAIM)
    assert ("send", "Sent it to the team.") in verify.claims(
        "Done. Sent it to the team.")


def test_a_chat_reference_that_opens_with_the_verb_is_not_an_outbound_send():
    """The canfail for the lead: a wider reader would rewrite these, and they
    are true - he received them in this conversation."""
    assert verify.claims("Sent from my phone.") == [
        ("chat_send", "Sent from my phone.")]
    assert verify.claims("Sent at 12:19.") == [
        ("chat_send", "Sent at 12:19.")]


def test_a_claim_with_no_send_behind_it_is_replaced_by_what_happened(tmp_path):
    """Through the turn: the sentence is not delivered as it stands."""
    app, srv = make_app(tmp_path, {"front": [{"content": CLAIM}]})
    try:
        run(app.handle({"text": "test ask", "message_id": 901}))
        texts = [t for k, t in app.tg.sent if k == "text"]
        assert texts == [TRUTH], texts
    finally:
        srv.stop()


def test_a_claim_with_the_send_behind_it_is_left_as_written():
    """The other direction, so the guard cannot pass by rewriting everything:
    a run whose record holds the send keeps its sentence."""
    out, dropped, _emptied = verify.worker_result(
        CLAIM, acts={"send_person"}, recorded=True)
    assert out == CLAIM and dropped == [], (out, dropped)


# ------------------------------------- the tool's own result word (#289 root)
def test_a_send_the_transport_gave_no_id_for_is_not_called_sent(tmp_path):
    """The sentence and the row, from the channel's own fact.

    `send_to` answers with an id when the platform accepted the message and
    with nothing when its response carries none. That second case was printed
    as "Sent to X" and written to the ledger as "sent" with an empty id, which
    is how a later "did I tell Suresh" got a yes with no evidence behind it."""
    from test_outbound import _app, _person, _tool_turn

    app, srv = _app(tmp_path, [{"content": "ok"}])
    try:
        pid = _person(app, "Suresh", 5550123)

        async def no_id(chat_id, text):
            app.tg.outbound.append((int(chat_id), text))
            return None                  # accepted, and nothing came back
        app.tg.send_to = no_id
        got = _tool_turn(app, name="Suresh", words="Running late.")
        assert got.startswith(
            "Telegram accepted the message for Suresh, but gave no message "
            "id back"), got
        assert "cannot confirm it landed" in got, got
        row = app.store.outbound_last(pid)
        assert row["status"] == "accepted", row
        assert row["message_id"] == "", row
        # and it is not recorded as something he told them
        assert not [f for f in people_facts(app, pid, "sent")], \
            people_facts(app, pid, "sent")
    finally:
        srv.stop()


def test_a_send_the_transport_confirmed_is_called_sent(tmp_path):
    """The other direction: an id back keeps the word, and the row with it."""
    from test_outbound import _app, _person, _tool_turn

    app, srv = _app(tmp_path, [{"content": "ok"}])
    try:
        pid = _person(app, "Suresh", 5550123)
        got = _tool_turn(app, name="Suresh", words="Running late.")
        assert got.startswith("Sent to Suresh on Telegram:"), got
        row = app.store.outbound_last(pid)
        assert row["status"] == "sent", row
        assert row["message_id"], row
        assert [f["text"] for f in people_facts(app, pid, "sent")] == \
            ["Running late."], people_facts(app, pid, "sent")
    finally:
        srv.stop()


def test_a_queued_whatsapp_send_is_not_called_sent():
    """Its bridge queues a message it could not post and answers with nothing,
    so the words have not gone. The channel reports that as its own state
    rather than handing the caller a value it will read as sent."""
    import asyncio
    from types import SimpleNamespace
    from solus import outbound

    async def queued(text, reply_to=None, buttons=None):
        return None

    async def landed(text, reply_to=None, buttons=None):
        return 77

    app = SimpleNamespace(wa=SimpleNamespace(send=queued))
    got = asyncio.run(outbound._whatsapp(app, "919900000001", "Running late."))
    assert (got.state, got.confirmed) == ("queued", False), got
    app.wa = SimpleNamespace(send=landed)
    got = asyncio.run(outbound._whatsapp(app, "919900000001", "Running late."))
    assert (got.state, got.message_id) == ("sent", "77"), got


def test_send_to_reports_an_id_and_no_id_as_different_facts(tmp_path):
    """The transport itself: one value for two facts was the defect."""
    import asyncio
    from solus.telegram import Telegram

    tg = Telegram(token="t", allowed_users=[1], store=None)

    async def with_id(method, **kw):
        return {"message_id": 4}

    async def without_id(method, **kw):
        return {}

    tg._post = with_id
    got = asyncio.run(tg.send_to(77, "the words he approved"))
    assert (got.state, got.message_id) == ("sent", "4"), got
    tg._post = without_id
    got = asyncio.run(tg.send_to(77, "the words he approved"))
    assert (got.state, got.message_id) == ("accepted", ""), got
    assert got.confirmed is False


def people_facts(app, pid, kind):
    return [f for f in __import__("solus.people", fromlist=["facts"]).facts(
        app.store, pid) if f["kind"] == kind]
