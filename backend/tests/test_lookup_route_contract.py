"""The parts of docs/LOOKUP-ROUTE-CONTRACT.md that describe the build.

The file is a contract: sections 2, 3, 6 and 7 are the design and its
acceptance criteria, and the header there says so. Two things in it describe
code that exists today and are pinned here: the nine fields `route_record`
emits (the trace entry every number is computed from), and the shape of the
decision the router returns.
"""
from stick import lookup


def test_route_record_emits_exactly_the_nine_fields_the_contract_names():
    """Section 1/5: proposition, class, band, stored_age_days, stored_origin,
    action, retrieved, tool, state - and nothing else, because the four
    numbers are computed from these."""
    p = lookup.Proposition(text="the shoot is on friday", cls="S")
    d = lookup.Decision(action="answer-plain", fetch=False, state="PLAIN",
                        why="S needs no retrieval")
    rec = lookup.route_record(p, d)
    assert sorted(rec) == sorted([
        "proposition", "class", "band", "stored_age_days", "stored_origin",
        "action", "retrieved", "tool", "state"]), sorted(rec)
    assert rec["action"] == "answer-plain"
    assert rec["retrieved"] is False
    assert rec["proposition"] == "the shoot is on friday"


def test_the_decision_carries_action_fetch_state_and_why():
    """Section 5: Decision(action, fetch, state, why) is what the caller
    reads; a decision without a reason cannot be reviewed later."""
    d = lookup.Decision(action="fetch", fetch=True, state="UNKNOWN",
                        why="a live claim with only the owner's own copy")
    assert (d.action, d.fetch, d.state) == ("fetch", True, "UNKNOWN")
    assert d.why, "a decision with no reason is not reviewable"


def test_the_reply_side_enforcer_runs_after_the_answer_exists():
    """Section 2, the one sentence there about the build: back_claims takes a
    finished reply and returns the reply plus one record per proposition it
    touched - it cannot decide the turn should have looked, which is the gap
    the rest of the file is about."""
    out, records = lookup.back_claims("the shoot is on friday",
                                      fetched_ok=False, searched=False)
    assert isinstance(out, str)
    assert isinstance(records, list)
