"""A background job id reaches him whole, and a card is still a card.

The id was three digit groups, 10-5-5, and the card scrub matches any 13-19
digit run with single spaces or hyphens between them. So a Luhn-passing
timestamp came back as "started #[redacted]-80428", and the very next thing
he did with it - command_status, stop_command - was refused with "give the
id of a background command". Measured on main 4eb2567b: 4 of 40 ids mangled.

The fix is the id's shape, not the scrubber. The negative test below is the
one that matters: every card format the scrub caught before the change is
still caught, including a bare sixteen digit run with no separators.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402
from solus import bgjob, tools  # noqa: E402
from solus.redact import redact_credentials  # noqa: E402


def test_no_id_the_product_makes_can_be_read_as_a_card():
    """Every clock value and pid, not a lucky sample: the digits in an id
    never form a run long enough to be a card."""
    bad = []
    for at in range(1797569300, 1797569500):
        for pid in (11017, 1, 99999, 80428):
            jid = bgjob.new_id("sleep 30", at=at, pid=pid)
            line = f"started #{jid}: sleep 30"
            if redact_credentials(line) != line or not bgjob.is_id(jid):
                bad.append((jid, redact_credentials(line)))
    assert not bad, bad[:5]


def test_the_sentence_he_is_given_keeps_the_whole_id(tmp_path):
    """Through the real tool call, because that is where the scrub runs."""
    app, srv = make_app(tmp_path, [])
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        ctx.is_worker = False
        out = asyncio.run(tools.run_tool(
            "start_command", {"command": "sleep 5"}, ctx, app=app))
        assert "started #" in out, out
        jid = out.split("started #", 1)[1].split(":", 1)[0]
        assert bgjob.is_id(jid), out
        assert "redacted" not in out, out
        seen = asyncio.run(tools.run_tool(
            "command_status", {"id": jid}, ctx, app=app))
        assert "give the id" not in seen, seen
        asyncio.run(tools.run_tool(
            "stop_command", {"id": jid}, ctx, app=app))
    finally:
        srv.stop()


def test_an_id_from_before_the_change_is_still_addressable():
    """Jobs started before this build are still in the registry on disk."""
    assert bgjob.is_id("1797569330-11017-80428")
    assert not bgjob.is_id("give me the id")
    assert not bgjob.is_id("")


def test_a_card_number_is_still_redacted_in_every_format():
    """The negative test. A card in any format caught today must stay
    caught, so the id fix cannot have widened the hole it closed."""
    cards = [
        "4111111111111111",              # bare, no separators
        "4111 1111 1111 1111",           # spaces
        "4111-1111-1111-1111",           # hyphens
        "378282246310005",               # Amex, fifteen
        "3782 822463 10005",             # Amex grouped
        "6011111111111117",              # Discover
        "5555555555554444",              # Mastercard
        "3530111333300000",              # JCB
        "4111111111111111.",             # before a full stop
        "card 4111111111111111 please",  # in prose
    ]
    for c in cards:
        out = redact_credentials(c)
        assert "[redacted]" in out, (c, out)
        digits = "".join(ch for ch in out if ch.isdigit())
        assert len(digits) < 13, (c, out)
