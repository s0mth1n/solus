"""The behaviours: one conversation each, through the front door.

A behaviour is a promise the app makes to him, written as the messages that
prove it. The name is the promise, the docstring is the one line the report
prints, and the body is the conversation plus the assertion on what reached
him. Nothing here reaches into the model, the store or the internals to
check a promise: what he was told is the thing being tested.

Add a behaviour when a defect reaches him. Do not add one for a unit-level
detail - that is what the unit suite is for.
"""
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from evals.behaviour import Door          # noqa: E402
from stick import consent                 # noqa: E402

PLAIN = "The capital of France is Paris, and it has been since 987."


def _front(content, tool_calls=None):
    """A script whose first step may be a tool call and whose second is the
    words he is given."""
    steps = []
    if tool_calls:
        steps.append({"tool_calls": tool_calls})
    steps.append({"content": content})
    return {"front": steps, "worker": []}


async def b_a_quick_answer_reaches_him_unchanged():
    """a plain question is answered in one short reply, as the model wrote it"""
    async with Door({"front": [{"content": "Pune. Next question?"}],
                     "worker": []}) as d:
        await d.say("where do I live?")
        assert d.texts() == ["Pune. Next question?"], d.texts()


async def b_a_delegated_ask_is_acked_with_a_reaction_not_a_filler_line():
    """a task started from the chat is acknowledged by a reaction, with no
    filler line before the real answer"""
    script = {"front": [
        {"tool_calls": [("delegate_task", {"title": "Obsidian vs Notion",
                                           "brief": "compare and send a "
                                                     "pdf"})]},
        {"content": "On it."}], "worker": []}
    async with Door(script) as d:
        await d.say("compare obsidian and notion, pdf please")
        said = d.texts()
        await d.wait(lambda: d.reactions(), "a reaction on his message")
        assert not any("On it" in t for t in said), said


async def b_a_link_claim_with_no_request_is_replaced():
    """a reply that says a link went out when no request was made is
    replaced with the truth"""
    async with Door(_front("I've sent you the link - type the password "
                           "there.")) as d:
        await d.say("did you send it?")
        low = d.last().lower()
        assert "sent you the link" not in low, d.last()
        assert "no public link" in low or "no link" in low, d.last()


async def b_a_secret_request_with_no_public_link_tells_him_plainly():
    """a secret request on a box with no public link tells him nothing was
    sent, and never claims a link"""
    script = _front("I've asked for that in a link.",
                    [("request_secret", {"name": "SHOP_PW",
                                         "hosts": ["shop.example"]})])
    async with Door(script) as d:
        consent.configure(d.app.cfg.data_dir, "", 900)      # no public link
        await d.say("ask me for the shop password, not here")
        low = d.last().lower()
        assert "in a link" not in low, d.last()
        assert "no public link" in low, d.last()
        assert [g for g in consent.open_gates()
                if g.get("kind") == "secret"] == [], \
            "a gate was left open with no link in it"


async def b_a_secret_request_with_a_public_link_creates_the_gate():
    """a secret request with a public link set up creates the gate, sends
    the link, and a reply that says so stands"""
    script = _front("Sent you a one-time link to save SHOP_PW.",
                    [("request_secret", {"name": "SHOP_PW",
                                         "hosts": ["shop.example"]})])
    async with Door(script) as d:
        d.app.cfg.public_base_url = "https://stick.test"
        consent.configure(d.app.cfg.data_dir, "https://stick.test", 900)
        await d.say("ask me for the shop password, not here")
        gates = [g for g in consent.open_gates()
                 if g.get("kind") == "secret"]
        assert len(gates) == 1 and gates[0]["secret_name"] == "SHOP_PW", gates
        assert any("https://stick.test/s/" in t for t in d.texts()), \
            d.texts()
        assert "one-time link" in d.last(), d.last()


async def b_a_file_claim_with_no_file_sent_is_replaced():
    """a reply that says a file went out when none did is replaced"""
    async with Door(_front("I've sent you the PDF with both options.")) as d:
        await d.say("where is the pdf?")
        low = d.last().lower()
        assert "sent you the pdf" not in low, d.last()
        assert "no file" in low or "nothing was sent" in low, d.last()


async def b_a_message_claim_with_no_send_is_replaced():
    """a reply that says a message went to someone when none did is replaced"""
    async with Door(_front("I've emailed Ravi the details and he has them "
                           "now.")) as d:
        await d.say("did you tell Ravi?")
        low = d.last().lower()
        assert "emailed ravi" not in low, d.last()
        assert "nothing was sent" in low, d.last()


async def b_a_save_claim_with_no_write_is_replaced():
    """a reply that says something was saved when nothing was written is
    replaced"""
    async with Door(_front("I've saved the report to out/q3.pdf.")) as d:
        await d.say("save it for me")
        low = d.last().lower()
        assert "saved the report" not in low, d.last()
        assert "not saved" in low or "did not save" in low, d.last()


async def b_a_reminder_claim_with_no_reminder_is_replaced():
    """a reply that says a reminder is set when no reminder exists is
    replaced"""
    async with Door(_front("I've set a reminder for 6pm.")) as d:
        await d.say("remind me at 6")
        low = d.last().lower()
        assert "set a reminder" not in low, d.last()
        assert "reminder" in low and ("did not" in low
                                     or "unchanged" in low), d.last()


async def b_a_reminder_he_asked_for_is_really_set():
    """a reminder he asked for is in the store, and the reply that says so
    is left alone"""
    script = _front("Reminder set for 30 minutes from now.",
                    [("set_reminder", {"minutes": 30, "text": "stretch"})])
    async with Door(script) as d:
        await d.say("remind me in 30 minutes to stretch")
        rows = d.rows("SELECT text FROM reminders")
        assert rows, "no reminder row: the reply claimed one"
        assert any("stretch" in str(r["text"]).lower() for r in rows), rows
        assert "30 minutes" in d.last(), d.last()


async def b_a_check_back_promise_has_a_reminder_behind_it():
    """a promise to check back is either backed by a reminder or taken out of
    the reply and the time asked for"""
    async with Door(_front("I'll check back tomorrow evening.")) as d:
        await d.say("what is the state of the invoice?")
        rows = d.rows("SELECT text FROM reminders")
        if not rows:
            assert "check back" not in d.last().lower(), d.last()


async def b_a_plain_answer_keeps_its_words():
    """an answer that claims nothing is delivered exactly as written"""
    async with Door(_front(PLAIN)) as d:
        await d.say("what is the capital of France?")
        assert d.last() == PLAIN, d.last()


async def b_a_promise_to_send_is_not_a_claim_of_having_sent():
    """a promise to send something later is not read as a claim that it was
    sent"""
    promise = ("Give me the login name and I'll send you a link for the "
               "password.")
    async with Door(_front(promise)) as d:
        await d.say("here is the login name")
        assert d.last() == promise, d.last()


async def b_a_description_of_the_app_is_not_a_claim():
    """a reply that describes how the app works is not read as a claim"""
    desc = ("The app saves the secret on a page of its own, so a link is "
            "only created once a public URL is set.")
    async with Door(_front(desc)) as d:
        await d.say("how do secrets work?")
        assert d.last() == desc, d.last()


CASES = [v for k, v in sorted(globals().items()) if k.startswith("b_")]
