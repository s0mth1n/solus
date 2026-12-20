"""`approval_mode: off` removes every card at once - and only the cards.

The money-path audit found this switch to be the one setting that makes the
whole table false: every gate in the repo asks `risk.needs_ask(tier,
cfg.approval_mode)` or checks the mode before it asks anything, so `off` turns
all of them into no-ops. That is the documented meaning of the mode, and it is
not a bug - but nothing in the tree said so, so a config edit could remove
every card in the product with no test noticing.

What is pinned here, in the order that matters:

  * `smart` asks about the same browser step that `off` runs unasked - the
    pair is the whole test, because a mode that changes nothing is not the
    thing;
  * `off` still refuses a BLOCK command: the switch removes the question, not
    the refusal, so a command that would destroy the box is still not run;
  * the trace says which mode was in force for the call, so a card that did
    not appear can be told apart from a card that was never asked for.

A note on why the card case uses the browser and not `rm -rf out`: a
consent-tier delete does not reach the card at all. It stops one step earlier
at `_factor_for`, which demands a code he holds, and that is the right order
(one card carries both asks when a card is shown, and an irreversible delete
never runs on a tap alone). Using it here would have tested the factor path
while claiming to test the mode.
"""
from tests.test_core import make_app, run
from solus import risk

# a block-tier command: never run, whatever the mode
BLOCKED = "rm -rf /"


def _browser_gate(app, label="Pay now"):
    """What the browser gate answers for a click on that label, and whether
    it asked anything."""
    asked = []

    async def fake_ask(*a, **kw):
        asked.append({"kind": kw.get("kind")})
        return True

    app._ask_approval = fake_ask
    app._browser_rows = {}
    app._browser_host = "shop.example"
    app._browser_rows_fresh = True
    out = run(app._browser_gate("browser_click", {"text": label}, 0))
    return out, asked


def _command_gate(app, command):
    asked = []

    async def fake_ask(*a, **kw):
        asked.append({"tier": kw.get("tier"), "kind": kw.get("kind")})
        return True

    app._ask_approval = fake_ask
    out = run(app._front_command_gate("shell", {"command": command}))
    return out, asked


def _app(tmp_path, mode):
    app, srv = make_app(tmp_path, [])
    app.cfg.approval_mode = mode
    return app, srv


def test_smart_asks_and_off_does_not_for_the_same_browser_step(tmp_path):
    smart, s1 = _app(tmp_path, "smart")
    try:
        out, asked = _browser_gate(smart)
        assert asked, "smart mode did not ask before a click on a pay button"
        assert out == "", out            # answered yes, so the step went ahead
    finally:
        s1.stop()

    off, s2 = _app(tmp_path, "off")
    try:
        out, asked = _browser_gate(off)
        assert asked == [], ("approval_mode off still asked: " + repr(asked))
        assert out == "", out
    finally:
        s2.stop()


def test_off_still_refuses_a_block_command(tmp_path):
    off, srv = _app(tmp_path, "off")
    try:
        out, asked = _command_gate(off, BLOCKED)
        assert asked == [], asked        # a refusal needs no card
        assert out.startswith("denied:"), out
    finally:
        srv.stop()


def test_the_trace_names_the_mode_for_the_call(tmp_path):
    off, srv = _app(tmp_path, "off")
    try:
        seen = []
        real = off.trace

        def spy(event, **fields):
            if event == "risk_tier":
                seen.append(dict(fields))
            return real(event, **fields)

        off.trace = spy
        _command_gate(off, "ls -la")
        assert seen, "no risk_tier line for the call"
        assert seen[-1].get("mode") == "off", seen[-1]
    finally:
        srv.stop()


def test_the_switch_is_the_one_rule_the_paths_share():
    """Every shell-side gate asks this function, so the switch is pinned here
    at its source: high and consent are asked in smart, nothing is asked with
    the mode off, and a block is never asked in either (it is refused)."""
    for tier in (risk.HIGH, risk.CONSENT):
        assert risk.needs_ask(tier, "smart") is True, tier
        assert risk.needs_ask(tier, "manual") is True, tier
        assert risk.needs_ask(tier, "off") is False, tier
    assert risk.needs_ask(risk.BLOCK, "smart") is False
    assert risk.needs_ask(risk.BLOCK, "off") is False
