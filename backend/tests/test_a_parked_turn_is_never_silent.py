"""A turn whose models all fail parks with a sentence, not only a reaction (#60).

Measured 12-19 on main 72e472dc: with two providers and every front call
answering 500, the turn's own retries ran out on the last small wait, and the
park branch spoke only inside `if e.retry_after > 30`. What the owner had was a
sleeping reaction and no text at all. The single-provider 500 case looked fine
only because its wait (60s) is longer than that gate, which is what kept the
gap invisible: the rule is that he is never left in silence while the app waits
on its models, and the gate made the rule depend on how long the wait happened
to be.

So: a turn that parks says one line whatever the last wait was, and the line
names the failure it actually saw, because a rate limit and a model that is
failing are two different facts.
"""
import solus.agent as A
from solus import reacts
from test_core import make_app, run


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _park_without_waiting(monkeypatch):
    """The in-turn ladder sleeps up to 20s a step and the park is what this
    file is about, so the sleep is taken out and nothing else is."""
    monkeypatch.setattr(A, "finite_wait", lambda _w: 0)


def test_two_providers_all_failing_say_a_line_before_parking(tmp_path,
                                                             monkeypatch):
    _park_without_waiting(monkeypatch)
    app, srv = make_app(tmp_path, {"front": [{"status": 500}]},
                        two_providers=True)
    try:
        run(app.handle({"text": "hello there", "message_id": 7}))
        said = _texts(app)
        # today this is [] - the reaction below is the whole of what he got
        assert said, app.tg.sent
        assert any("failing" in s for s in said), said
        assert (7, reacts.QUEUED[0]) in app.tg.reacts, app.tg.reacts
    finally:
        srv.stop()


def test_one_provider_failing_keeps_the_two_lines_it_had(tmp_path,
                                                         monkeypatch):
    """The case that already worked: a 60s wait names itself, then the park
    line. The fix must not take either away, and must not double them."""
    _park_without_waiting(monkeypatch)
    app, srv = make_app(tmp_path, {"front": [{"status": 500}]})
    try:
        run(app.handle({"text": "hello there", "message_id": 7}))
        said = _texts(app)
        assert len(said) == 2, said
        assert "rate-limited" in said[0], said
        assert "answers itself" in said[1], said
    finally:
        srv.stop()


def test_the_park_line_follows_the_failure_it_saw():
    """A long wait is a rate limit; a burst that ran out is models failing.
    The line is never the same sentence for both, because saying
    "rate-limited" about a 5xx sends him to look at quotas that are fine."""
    down = A.AllProvidersDown(60.0, provider="p1", model="m1")
    burst = A.AllProvidersDown(5.0, provider="p1", model="m1")
    assert "rate-limited" in A.Solus._parked_line(None, down)
    assert "failing" in A.Solus._parked_line(None, burst)
