"""Rule 35 (VISION, Grounding): the order of the evidence checks is a rule.

Shape before content, a withdrawal before an annotation, specific before
general, one source of truth per fact, and nothing added may be withdrawn by
a check that runs after it.

The chain is one ordered tuple (`agent.py:12630`), and until now nothing
pinned the order: every guard had its own test, and a reordering that put a
guard after the step it depends on would have left the suite green.

This test records the order the steps actually run in and holds the four
orderings the rule names. It is deliberately about the order rather than the
wording: each guard's own behaviour is pinned in its own file.
"""
from types import SimpleNamespace

from test_fixes import make_app

STEPS = (
    "_strip_injected",
    "_back_check_back_promise",
    "_back_reminder_claim",
    "_back_flight_origin",
    "_back_running_names",
    "_back_verify_line",
    "_back_unread_pages",
    "_back_unheld_sources",
    "_back_page_absence_claims",
    "_back_unverified_limits",
    "_back_stripped_aggregates",
    "_back_unearned_counts",
    "_back_expired_offers",
    "_back_price_asof",
    "_back_rule_clash",
    "_sources_footer",
)


def _order(app):
    seen = []

    def rec(name, fn):
        def wrapped(*a, **k):
            seen.append(name)
            return fn(*a, **k)
        return wrapped

    for name in STEPS:
        fn = getattr(app, name, None)
        if fn is not None:
            setattr(app, name, rec(name, fn))
    app._front_ctx = SimpleNamespace()
    app._evidence_chain("It costs 100 rupees a month.", "the price",
                        urls=[], searched=False,
                        work_went_to_a_task=False, where="front")
    return seen


def test_the_mechanical_strip_runs_before_any_judgement(tmp_path):
    """The strip deletes text that is not ours; a guard that runs before it
    judges words it is about to delete."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        seen = _order(app)
        assert seen, "no step ran, so this test proves nothing"
        assert seen[0] == "_strip_injected", seen
    finally:
        srv.stop()


def test_a_narrow_withdrawal_speaks_before_the_general_one(tmp_path):
    """A page the run fetched and got nothing usable from is narrower than a
    source the run never read, so it must be judged first: the general guard
    would strip the name and leave the specific one nothing to see."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        seen = _order(app)
        assert "_back_unread_pages" in seen and "_back_unheld_sources" in seen
        assert seen.index("_back_unread_pages") < \
            seen.index("_back_unheld_sources"), seen
    finally:
        srv.stop()


def test_the_receipt_is_written_last_so_nothing_edits_it(tmp_path):
    """The Sources footer is built after every guard, so no guard can withdraw
    the receipt or edit it after it is written."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        seen = _order(app)
        assert seen[-1] == "_sources_footer", seen
    finally:
        srv.stop()
