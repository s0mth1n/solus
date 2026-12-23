"""VISION rule 35: the order of the evidence checks is a rule. The chain ran
its guards from a local tuple with each ordering decision in a comment, and
nothing asserted the order: swapping two entries left the suite green."""
from stick import agent
from stick.agent import EVIDENCE_ORDER
from test_core import make_app

METHOD = {
    "injected": "_strip_injected",
    "check_back_promise": "_back_check_back_promise",
    "reminder_claim": "_back_reminder_claim",
    "flight_origin": "_back_flight_origin",
    "running_names": "_back_running_names",
    "verify_line": "_back_verify_line",
    "unread_pages": "_back_unread_pages",
    "unheld_sources": "_back_unheld_sources",
    "page_absence": "_back_page_absence_claims",
    "unverified_limits": "_back_unverified_limits",
    "stripped_aggregates": "_back_stripped_aggregates",
    "unearned_counts": "_back_unearned_counts",
    "expired_offers": "_back_expired_offers",
    "price_asof": "_back_price_asof",
    "rule_clash": "_back_rule_clash",
    "figure_correction": "_back_figure_correction",
    "sources_footer": "_sources_footer",
}


def test_the_order_is_declared():
    o = list(EVIDENCE_ORDER)
    assert o[0] == "injected"
    assert o[-1] == "sources_footer"
    assert o.index("unread_pages") < o.index("unheld_sources")
    assert o.index("verify_line") < o.index("sources_footer")
    assert len(o) == len(set(o)) == len(METHOD)
    # the whole order, pinned: moving one guard is a change to this line,
    # made on purpose, not a side effect of a refactor
    assert o == list(METHOD), o


def test_the_chain_runs_in_the_declared_order(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        seen = []
        for name, meth in METHOD.items():
            def rec(r, *a, _n=name, **k):
                seen.append(_n)
                return r
            setattr(app, meth, rec)
        out = app._evidence_chain("x", where="front")
        assert out == "x"
        assert seen == list(EVIDENCE_ORDER), seen
    finally:
        srv.stop()


def test_a_guard_missing_from_the_order_is_refused(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, [])
    try:
        monkeypatch.setattr(agent, "EVIDENCE_ORDER", EVIDENCE_ORDER[:-1])
        try:
            app._evidence_chain("x", where="front")
        except RuntimeError as e:
            assert "sources_footer" in str(e)
        else:
            raise AssertionError("a guard outside the order still ran")
    finally:
        srv.stop()


def test_nothing_added_is_withdrawn_later(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        line = "Checked against: example.org (read this turn)."
        app._back_verify_line = lambda r: r + "\n\n" + line
        out = app._evidence_chain("The fare is 4,200 rupees.", where="front")
        assert out.count(line) == 1, out
    finally:
        srv.stop()
