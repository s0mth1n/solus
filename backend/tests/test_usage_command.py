"""`/usage` says how much of today is gone (12-16).

The numbers were already in the store and the cap was already enforced; the
question "how much of today have I used" had no answer in chat. This is a
reading, not a turn: no model call, and nothing is written except the usage the
calls themselves record.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import usage
from tests.test_core import make_app, run


class _Prov:
    name = "p1"
    price_in = 1.0
    price_out = 1.0

    def api_key(self):
        return "k"

    def enabled(self):
        return True


def _app(tmp_path):
    app, _srv = make_app(tmp_path, [])
    said = []

    async def _say(text, *a, **k):
        said.append(text)

    app._say = _say
    return app, said


def test_usage_reports_today_against_the_cap(tmp_path):
    app, said = _app(tmp_path)
    usage.record(app.store, _Prov(), 100, 50)
    usage.set_budget(app.store, tokens=1000)
    assert run(app._command("/usage", {"message_id": 1})) is True
    text = said[-1]
    assert "Today:" in text and "1 call" in text and "150 tokens" in text
    assert "Cap: 1000 tokens" in text
    assert "% used" in text
    assert "Yesterday:" in text


def test_with_no_cap_it_says_so_rather_than_showing_zero(tmp_path):
    app, said = _app(tmp_path)
    usage.record(app.store, _Prov(), 10, 10)
    assert run(app._command("/usage", {"message_id": 2})) is True
    assert "Cap: none set" in said[-1]


def test_a_hit_cap_says_what_it_does(tmp_path):
    app, said = _app(tmp_path)
    usage.record(app.store, _Prov(), 900, 200)
    usage.set_budget(app.store, tokens=1000)
    assert run(app._command("/usage", {"message_id": 3})) is True
    assert "hit:" in said[-1] and "paused" in said[-1]


def test_usage_makes_no_model_call(tmp_path):
    app, said = _app(tmp_path)
    before = app.llm.calls if hasattr(app.llm, "calls") else None
    assert run(app._command("/usage", {"message_id": 4})) is True
    assert before == (app.llm.calls if hasattr(app.llm, "calls") else None)
    assert said


def test_usage_is_in_the_command_list(tmp_path):
    app, _said = _app(tmp_path)
    names = [c["name"] for c in app._commands()["commands"]]
    assert "/usage" in names
