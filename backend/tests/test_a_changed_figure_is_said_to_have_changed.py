"""A figure that changes after a re-check is announced, never swapped.

The rule lives in the prompt (rule 2): on "are you sure?" the same figures are
checked again, and a fresh check that changes one says the first was
unverified. Only the prompt asked for it, so nothing stopped a reply from
giving 1299 and then 799 with no word about the change - he would read the
second as if it had always been the answer.
"""
from test_core import make_app


def _ask(app, text):
    app._live_turn_text = text


def test_a_changed_figure_is_said_to_have_changed(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        _ask(app, "what is the fare")
        first = app._evidence_chain("The fare is 1299 rupees.")
        assert "1299" in first
        _ask(app, "are you sure?")
        second = app._evidence_chain("The fare is 799 rupees.")
        assert "Correction" in second, second
        assert "1299" in second, second
        assert "799" in second, second
        _ask(app, "are you sure?")
        third = app._evidence_chain("The fare is 799 rupees.")
        assert "Correction" not in third, third
        _ask(app, "what is the fare")
        fourth = app._evidence_chain("The fare is 1450 rupees.")
        assert "Correction" not in fourth, fourth
    finally:
        srv.stop()
