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
    # PLAIN WORDS, NO MODEL CALL (F, 12-21): /usage is a local read, so the
    # words for it are answered in agent._USAGE_PLAIN, not through the model.
    run(app.handle({"text": "how much have I used today", "message_id": 1}))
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
    run(app.handle({"text": "am I near the cap?", "message_id": 1}))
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


def test_an_emptied_claim_on_a_file_that_is_there_is_done(tmp_path):
    """#449: the disk decides, and it decides yes.

    The whole report is a claim, so `emptied` is true - and at base that
    skipped the disk check and ended the row failed even though the file is
    on disk. The claim is backed, so the run is done."""
    (tmp_path / "out").mkdir(parents=True, exist_ok=True)
    (tmp_path / "out" / "report.md").write_text("the numbers")
    app, srv = make_app(tmp_path, {"worker": [
        {"content": "I wrote out/report.md with the numbers in it."
                    "\nSTATUS: DONE"}], "front": []})
    tid = app.store.task_create("Write report", "write out/report.md")
    run(app._worker_run(tid, "Write report", "write out/report.md"))
    srv.stop()
    row = app.store.db.execute(
        "SELECT status, result FROM tasks WHERE id=?", (tid,)).fetchone()
    assert row["status"] == "done", (row["status"], row["result"])
    assert "report.md" in (row["result"] or "")


def test_an_emptied_claim_on_an_unreadable_path_does_not_stand(tmp_path):
    """#449: a path the claim parser cannot read is not a path the disk
    backed.

    `_missing` is empty both when the file is there and when _CLAIMED_PATH
    could not read the name - an absolute path is the second case - so
    "nothing missing" must not be read as "backed". The claim is corrected on
    the record and the row does not end done."""
    claim = "/tmp/nowhere-xyz/report.md"
    app, srv = make_app(tmp_path, {"worker": [
        {"content": f"I wrote {claim} with the numbers in it.\nSTATUS: DONE"}],
        "front": []})
    tid = app.store.task_create("Write report", f"write {claim}")
    run(app._worker_run(tid, "Write report", f"write {claim}"))
    srv.stop()
    row = app.store.db.execute(
        "SELECT status, result FROM tasks WHERE id=?", (tid,)).fetchone()
    assert row["status"] != "done", row["status"]
    # the claim does not stand on the record: the corrected sentence does
    assert claim not in (row["result"] or ""), row["result"]
    assert "report.md" in (row["result"] or ""), row["result"]
