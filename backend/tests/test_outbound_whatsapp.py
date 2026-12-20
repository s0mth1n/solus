"""The WhatsApp hole in the outbound registry (row 74, main 12-17).

send_person could not reach anyone on WhatsApp at all: the transport could
always send to a number, and the registry could only name a Telegram chat. A
missing registry entry is a whole surface unreachable, which is worse than a
missing feature, because the refusal reads like "I have no way to reach them"
when the way was there.

PEER READ, since the owner's rule is port rather than write: nanobot, cloned
shallow at HEAD, nanobot/channels/registry.py::discover_plugins discovers
channel packages with pkgutil and loads a descriptor from each self-contained
package (manifest.py, runtime.py, validation.py, and a whatsapp package beside
telegram and email), and contracts.py types those per-channel contracts. Their
shape is discovery over packages; ours is a static dict and the gap was one
entry in it, so nothing was ported here and the commit says so.

HOW MUCH OF THOSE TWO FILES WAS READ, measured with wc on the clone after the
commit that first cited them: registry.py is 117 lines and contracts.py is 674,
and what was read was the first 45 and the first 40. The claims above come from
the part that was read and from `ls` of the channel packages, which is complete;
the rest of both files was not read, and the earlier commit described a partial
read as a read. Nothing in the port depends on the unread part - the change is
one entry in our own registry - but the record should not claim more than it
did.
"""
import asyncio
import types

from solus import outbound, people, tools
from test_core import make_app


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


class _WA:
    """A WhatsApp transport stand-in: records what it was asked to send, and
    the number WA_TO held at that moment."""

    def __init__(self):
        self.sent = []

    async def send(self, text, reply_to=None, buttons=None):
        from solus.whatsapp import WA_TO
        self.sent.append((WA_TO.get(), text))
        return 4242


def test_a_person_with_a_number_is_reachable_on_whatsapp(tmp_path):
    app, _srv = make_app(tmp_path, [{"content": "ok"}])
    pid = people.ensure(app.store, "Suresh")
    app.store.people_set_phone(pid, "+91 90000 00001")
    row = app.store.db.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
    key, address, name = outbound.channel_for(row)   # a Row, not a dict
    assert (key, address, name) == ("whatsapp", "919000000001", "WhatsApp"), (
        key, address, name)


def test_a_person_with_both_still_goes_to_telegram(tmp_path):
    """Pinned so a later reorder of the registry is a deliberate change: the
    channel is named on the card, and which one a person gets is a decision."""
    app, _srv = make_app(tmp_path, [{"content": "ok"}])
    pid = people.ensure(app.store, "Suresh")
    app.store.people_set_phone(pid, "919000000001")
    app.store.db.execute("UPDATE people SET tg_chat_id=77 WHERE id=?", (pid,))
    app.store.db.commit()
    row = app.store.db.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
    assert outbound.channel_for(row)[0] == "telegram"


def test_a_person_with_neither_says_which_channels_were_tried(tmp_path):
    app, _srv = make_app(tmp_path, [{"content": "ok"}])
    pid = people.ensure(app.store, "Suresh")
    row = app.store.db.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
    key, why, _name = outbound.channel_for(row)
    assert key == ""
    assert "Telegram" in why and "WhatsApp" in why, why


def test_the_words_go_to_that_number_and_the_context_is_restored(tmp_path):
    app, _srv = make_app(tmp_path, [{"content": "ok"}])
    app.wa = _WA()
    from solus.whatsapp import WA_TO
    before = WA_TO.get(None)

    mid = _run(outbound.deliver(app, "whatsapp", "919000000001", "running late"))
    assert mid == 4242
    assert app.wa.sent == [("919000000001", "running late")], app.wa.sent
    # the owner's own chat is exactly where it was
    assert WA_TO.get(None) == before


def test_no_transport_is_a_sentence_not_a_traceback(tmp_path):
    app, _srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        _run(outbound.deliver(app, "whatsapp", "919000000001", "hi"))
    # the failure is a SendFailed now (#93): what it carries is the sentence
    # about the box, and the raw RuntimeError stays on `.raw` for the ledger
    except outbound.SendFailed as e:
        assert "not set up on this box" in str(e), e
    else:
        raise AssertionError("a box with no WhatsApp transport sent anyway")


def test_the_number_is_stored_as_digits_and_a_short_one_is_refused(tmp_path):
    app, _srv = make_app(tmp_path, [{"content": "ok"}])
    ctx = types.SimpleNamespace(is_worker=False)
    said = _run(tools._person({"op": "phone", "name": "Suresh",
                               "phone": "+91 90000 00001"}, ctx, app))
    assert "Noted" in said, said
    row = app.store.db.execute(
        "SELECT wa_phone FROM people WHERE name='Suresh'").fetchone()
    assert row["wa_phone"] == "919000000001", row["wa_phone"]

    said = _run(tools._person({"op": "phone", "name": "Suresh",
                               "phone": "12345"}, ctx, app))
    assert "7 to 15" in said, said
    row = app.store.db.execute(
        "SELECT wa_phone FROM people WHERE name='Suresh'").fetchone()
    assert row["wa_phone"] == "919000000001", "a refused number overwrote one"


def test_the_store_strips_a_number_for_any_caller_not_just_the_tool(tmp_path):
    """The tool strips to digits before it calls the store, so this case is the
    only thing pinning the store's own contract. Mutation-checked: storing the
    raw string leaves every other case green, because the tool had already
    cleaned it - the defence in depth was there and unpinned."""
    app, _srv = make_app(tmp_path, [{"content": "ok"}])
    pid = people.ensure(app.store, "Suresh")
    app.store.people_set_phone(pid, "+91 90000 00001")
    row = app.store.db.execute(
        "SELECT wa_phone FROM people WHERE id=?", (pid,)).fetchone()
    assert row["wa_phone"] == "919000000001", row["wa_phone"]
