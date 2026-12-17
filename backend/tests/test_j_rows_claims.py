"""Row 119: the cost and usage digest inside chat.

The row's claim is about the chat answer, not about the /v1 routes
(tests/test_usage.py::test_usage_endpoints covers those). So this drives the
front door with /usage and asserts the reply is the digest, and that answering
it cost no model call - a reading of the store, not a turn.
"""
import json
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



def test_a_worker_that_claims_a_file_it_did_not_write_is_not_done(tmp_path):
    """Row 123: a claim is checked against what the run actually produced.

    The worker's closing words say the file is written; nothing on disk backs
    it, so the runner's verdict must not be `done`. Measured before the fix:
    the run sealed done and delivery sent the sentence with files_done 0.
    """
    app, srv = make_app(tmp_path, {"worker": [
        {"content": "I wrote out/report.md with the numbers in it."}],
        "front": []})
    tid = app.store.task_create("Write report", "write out/report.md")
    run(app._worker_run(tid, "Write report", "write out/report.md"))
    srv.stop()
    row = app.store.task_get(tid)
    assert row["status"] != "done", row["status"]
    outcome = json.loads(app.store.kv_get(f"task_outcome:{tid}") or "{}")
    assert outcome.get("stop_reason") == "claimed_file_missing", outcome
    assert any(str(m).endswith("report.md")
               for m in (outcome.get("missing") or [])), outcome


def test_a_worker_that_names_a_file_it_did_write_is_still_done(tmp_path):
    """The other half: the fix must not be "always suspicious".

    A report that names a file which IS there is a normal report, and most
    reports name nothing at all - both stay done.
    """
    (tmp_path / "out").mkdir(parents=True, exist_ok=True)
    (tmp_path / "out" / "report.md").write_text("the numbers")
    app, srv = make_app(tmp_path, {"worker": [
        {"content": "I wrote out/report.md with the numbers in it."}],
        "front": []})
    tid = app.store.task_create("Write report", "write out/report.md")
    run(app._worker_run(tid, "Write report", "write out/report.md"))
    srv.stop()
    assert app.store.task_get(tid)["status"] == "done"


def test_a_report_that_names_no_file_is_untouched(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [
        {"content": "The answer is 4."}], "front": []})
    tid = app.store.task_create("Sum", "what is 2+2")
    run(app._worker_run(tid, "Sum", "what is 2+2"))
    srv.stop()
    assert app.store.task_get(tid)["status"] == "done"
