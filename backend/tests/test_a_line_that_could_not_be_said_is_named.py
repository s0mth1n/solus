"""A line that could not be said is a fact in the log, not nothing.

The same shape as a lost write, one layer up: a notice, warning or refusal
whose send raises inside `except Exception: pass` goes nowhere and leaves no
record, so the product goes quiet and nothing downstream can tell that it
decided not to tell him. 30 sites in agent.py had a silent handler around a
send; each now traces line_unsaid with where it happened and what failed.

This file pins the shape on one site, and the trace names the site so a reader
does not have to guess which of thirty dropped it.
"""
from test_core import make_app, run


def test_a_line_that_could_not_be_said_is_named(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        traced = []
        real = app.trace
        app.trace = lambda ev, **kw: (traced.append((ev, kw)), real(ev, **kw))

        async def boom(*a, **kw):
            raise RuntimeError("the channel refused")
        app._say = boom
        run(app.app_secret_saved("the bank login"))
        evs = [e for e, _ in traced]
        assert "line_unsaid" in evs, traced
        detail = [kw for e, kw in traced if e == "line_unsaid"][0]
        assert detail["where"] == "app_secret_saved", detail
        assert detail["err"] == "RuntimeError", detail
    finally:
        srv.stop()
