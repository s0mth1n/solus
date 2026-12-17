"""Row 119: the cost and usage digest inside chat.

The row's claim is about the chat answer, not about the /v1 routes
(tests/test_usage.py::test_usage_endpoints covers those). So this drives the
front door with /usage and asserts the reply is the digest, and that answering
it cost no model call - a reading of the store, not a turn.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from test_fixes import make_app, run  # noqa: E402

from solus import usage  # noqa: E402


def test_usage_in_chat_answers_with_the_digest_and_no_model_call(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    usage.record(app.store, app.cfg.providers[0], 1200, 300)
    run(app.handle({"text": "/usage", "message_id": 1}))
    srv.stop()
    said = [t for k, t in app.tg.sent if k == "text"]
    assert said, "no reply to /usage"
    reply = said[-1]
    assert "Today:" in reply                 # the day's calls and tokens
    assert "1500" in reply                 # 1200 in + 300 out
    assert srv.requests == []                # a reading, not a turn


def test_the_digest_names_the_cap_it_is_measured_against(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    usage.set_budget(app.store, usd=2.0)
    run(app.handle({"text": "/usage", "message_id": 1}))
    srv.stop()
    reply = [t for k, t in app.tg.sent if k == "text"][-1]
    assert "Cap:" in reply and "2.00" in reply

