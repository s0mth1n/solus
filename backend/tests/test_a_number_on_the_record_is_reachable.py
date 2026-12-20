"""A person with a number on their record is reachable by name (issue 314).

Measured live: a person with a WhatsApp number and no Telegram chat could not
be reached by name. send_person answered "no WhatsApp number on their record",
showed no card, and made zero Graph API calls - while the number was on the
record. The cause was a select list: `people._rows` and `people._keeper` read
six columns and `wa_phone` was not one of them, so the dict `channel_for` was
handed never carried the number and the WhatsApp channel reported its own
`why_not` line. The app blamed his record for something his record had.

What is held here:

  * the card names WhatsApp as the channel, the send happens once, and it
    reaches the number on the record;
  * the negative, because the whole defect is a refusal naming the wrong
    cause: a person with neither channel still gets a refusal, and it names
    both channels rather than blaming a record that has nothing on it.

The resolver now reads the row whole (outbound._whole_record) instead of a
column list, so a channel added to the registry cannot be starved by a select
that does not know about it.
"""
import asyncio

from solus import agent as ag
from solus import outbound, people, tools

from test_outbound import PEOPLE_ON, _app, _person

WORDS = "Running late, I'll be there by 8."
NUMBER = "919000000001"


class _WA:
    """A WhatsApp transport stand-in: records the number WA_TO held."""

    def __init__(self):
        self.sent = []

    async def send(self, text, reply_to=None, buttons=None):
        from solus.whatsapp import WA_TO
        self.sent.append((WA_TO.get(), text))
        return 4242


def _send(app, **args):
    """Call send_person straight, tap the card, return (result, cards)."""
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
        for _ in range(600):
            if t.done():
                break
            pend = dict(app.pending_approvals)
            fresh = [cid for cid in pend if cid not in seen]
            if fresh:
                cid = fresh[0]
                seen.add(cid)
                cards.append(str((pend[cid].get("card") or {}).get("text")
                                 or ""))
                await app.handle({"callback_id": "cb1",
                                  "data": f"ap:{cid}", "message_id": 99})
                continue
            await asyncio.sleep(0.02)
        return await asyncio.wait_for(t, timeout=30)

    return asyncio.run(go()), cards


def test_a_number_on_the_record_is_reached_by_name(tmp_path):
    app, srv = _app(tmp_path, [])
    try:
        app.wa = _WA()
        pid = people.ensure(app.store, "Priya")
        app.store.people_set_phone(pid, "+91 90000 00001")
        # no Telegram chat on the record: WhatsApp is the only way
        got, cards = _send(app, name="Priya", words=WORDS)
        assert len(cards) == 1, cards
        assert "WhatsApp" in cards[0], cards[0]
        assert app.wa.sent == [(NUMBER, WORDS)], app.wa.sent
        assert "Sent to Priya on WhatsApp" in got, got
        row = app.store.outbound_last(pid)
        assert row["status"] == "sent", row
        assert row["channel"] == "whatsapp", row
    finally:
        srv.stop()


def test_a_person_with_neither_channel_is_refused_with_the_true_reason(
        tmp_path):
    app, srv = _app(tmp_path, [])
    try:
        app.wa = _WA()
        people.ensure(app.store, "Priya")
        got, cards = _send(app, name="Priya", words=WORDS)
        assert cards == [], cards
        assert got.startswith("error: I have no way to reach Priya"), got
        assert "Telegram" in got and "WhatsApp" in got, got
        assert app.wa.sent == [], app.wa.sent
    finally:
        srv.stop()


def test_the_resolver_reads_the_row_whole_not_a_column_list(tmp_path):
    """The unit shape of the cause: a dict from people.find carries no
    wa_phone, and the resolver still finds the number when it has the store."""
    app, srv = _app(tmp_path, [])
    try:
        pid = people.ensure(app.store, "Priya")
        app.store.people_set_phone(pid, "+91 90000 00001")
        exact, _others = people.find(app.store, "Priya")
        assert "wa_phone" not in exact[0], exact[0]      # the cause, pinned
        assert outbound.channel_for(exact[0])[0] == ""   # without the store
        key, address, name = outbound.channel_for(exact[0], app.store)
        assert (key, address, name) == ("whatsapp", NUMBER, "WhatsApp")
    finally:
        srv.stop()
