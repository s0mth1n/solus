"""The front turn never does a slow thing itself, and every exception says why.

Rule 1 of docs/plans/workers.md, item #284. The per-call cap in
`agent._front_tool` is real and `tests/test_front_tool_timeout.py` already
pins that a tool which never returns is cut at it, said once, and that the cap
is the product's own formula.

What was unpinned is the other half. Thirteen tools plus three name families
sit outside that cap: they can run for as long as the whole turn allows
(front_timeout, 240s by default), which is the front doing a slow thing. The
list was a bare set of names, so the reason for each lived in a comment and in
whoever wrote it, and a name added tomorrow would have been exempt for no
recorded reason with nothing to notice.

These tests hold the list to its reasons. `agent.front_cap_reason` is the one
decision the cap and this audit both read, so they cannot disagree.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from stick import agent as A  # noqa: E402
from stick import tools  # noqa: E402

#: The front tools whose own work can outrun the per-call cap. Each one has to
#: be exempt, because the cap would otherwise cut real work off mid-flight and
#: tell him it did not finish.
CAN_EXCEED_THE_CAP = {"shell"}

#: The front tools that may park on an owner approval card, whose own clock
#: governs: a per-call timeout would cut the card off under him.
MAY_PARK_ON_A_CARD = {
    "set_reminder", "schedule_task", "manage_schedule", "watch", "watch_stop",
    "commitment", "skills_admin", "agent_settings", "messaging_admin",
    "service_set",
}

#: Tools that start work somewhere else and return at once. Nothing is on this
#: turn, so the cap has nothing to cut.
HANDS_OFF_AT_ONCE = {"delegate_task", "delegate_group"}

#: Whole families dispatched here rather than declared in FRONT_TOOLS.
FAMILIES = ("browser_", "phone_", "mcp__")

#: The shortest a reason may be and still be a reason rather than a placeholder.
MIN_REASON = 30


#: Names the front path answers without offering them as front tools. The door
#: refuses a model's call for a name the turn never offered, but our own code
#: reaches these by name, and shell is on the exemption list above.
DISPATCHED_ON_THE_FRONT = {"shell", "execute_code", "mail_send",
                           "calendar_manage", "mailbox_send"}


def _front_names():
    return ({t["function"]["name"] for t in tools.FRONT_TOOLS}
            | DISPATCHED_ON_THE_FRONT)


def _audit(names, reasons, prefixes, families=FAMILIES):
    """Every problem with the exemption list, as sentences. Empty is good.

    Split out so the tests below can feed it doctored lists: a checker that
    has never been seen to fail is the thing this file exists to prevent."""
    problems = []
    exempt = set(reasons) | set(prefixes)
    for name, why in sorted(reasons.items()):
        if len((why or "").strip()) < MIN_REASON:
            problems.append(f"{name} is exempt with no reason recorded")
    for prefix, why in sorted(prefixes.items()):
        if len((why or "").strip()) < MIN_REASON:
            problems.append(f"{prefix}* is exempt with no reason recorded")
    for name in sorted(set(reasons) - names):
        problems.append(f"{name} is exempt but is not a front tool any more")
    for prefix in sorted(set(prefixes) - set(families)):
        problems.append(f"{prefix}* is exempt but is not a declared family")
    wanted = (CAN_EXCEED_THE_CAP | MAY_PARK_ON_A_CARD | HANDS_OFF_AT_ONCE)
    for name in sorted(wanted - exempt):
        problems.append(
            f"{name} can be slow or park on the front and is not exempt: the "
            "per-call cap will cut it")
    for name in sorted(exempt - wanted - {p for p in prefixes}):
        problems.append(f"{name} is exempt and nothing says it has to be")
    for name in sorted(names - exempt):
        if A.front_cap_reason(name):
            problems.append(f"{name} is capped by this audit but exempt in "
                            "the product")
    return problems


def test_the_real_exemption_list_holds_together():
    """The product's own list: every entry has a reason, every entry needs one,
    and every front tool that is not exempt is bounded by the per-call cap."""
    problems = _audit(_front_names(), dict(A._FRONT_PARK_REASONS),
                      dict(A._FRONT_PARK_PREFIXES))
    assert problems == [], problems


def test_every_exempt_tool_answers_with_its_reason():
    """front_cap_reason is the single decision: a name is exempt and says why,
    or it is capped and says nothing."""
    for name in sorted(MAY_PARK_ON_A_CARD | CAN_EXCEED_THE_CAP
                       | HANDS_OFF_AT_ONCE):
        why = A.front_cap_reason(name)
        assert why, f"{name} is on the list and has no reason"
        assert len(why) >= MIN_REASON, why
    for name in sorted(_front_names() - set(A._FRONT_PARK_REASONS)):
        assert A.front_cap_reason(name) == "", (
            f"{name} is capped but answers with a reason")
    for prefix in FAMILIES:
        assert A.front_cap_reason(prefix + "anything"), prefix


def test_an_exemption_with_no_reason_is_a_red():
    """Take one reason out and the audit says so. This is the shape of the
    defect: a name on the list for no recorded reason."""
    reasons = dict(A._FRONT_PARK_REASONS)
    reasons["shell"] = ""
    problems = _audit(_front_names(), reasons, dict(A._FRONT_PARK_PREFIXES))
    assert any("shell is exempt with no reason" in p for p in problems), problems


def test_an_exemption_the_work_does_not_need_is_a_red():
    """An exemption nobody can justify is the same defect in the other
    direction: it lets a slow thing run on the front for no reason."""
    reasons = dict(A._FRONT_PARK_REASONS)
    reasons["weather"] = ("some reason long enough to pass the length check "
                          "but not true of this tool")
    problems = _audit(_front_names(), reasons, dict(A._FRONT_PARK_PREFIXES))
    assert any("weather is exempt and nothing says" in p for p in problems), problems


def test_a_slow_tool_left_capped_is_a_red():
    """The failure this file is named for: a tool whose own work can outrun the
    cap, left inside the cap. Dropping shell's exemption is how that happens."""
    reasons = dict(A._FRONT_PARK_REASONS)
    reasons.pop("shell", None)
    problems = _audit(_front_names(), reasons, dict(A._FRONT_PARK_PREFIXES))
    assert any("shell can be slow or park" in p for p in problems), problems
    assert "shell" not in (set(reasons) | set(A._FRONT_PARK_PREFIXES))
