"""Row 139: "gone" must not be told as "died" when our own record was lost.

A job whose exit file could not be created reads exactly like a job that died
without one: the registry has no exit status either way. The child says which
it is in its own log, and the report now says it too.
"""
import json
import os

from solus import bgjob


def _registry(tmp_path, log_text):
    data = str(tmp_path)
    log = os.path.join(data, "bg-1.log")
    with open(log, "w", encoding="utf-8") as f:
        f.write(log_text)
    exit_file = os.path.join(data, "bg", "1.exit")      # never created
    rows = {"1": {"id": "1", "cmd": "sleep 30", "pid": 0, "token": "",
                  "started": 1000.0, "log": log, "exit_file": exit_file,
                  "status": "running"}}
    with open(os.path.join(data, "bg_jobs.json"), "w", encoding="utf-8") as f:
        json.dump(rows, f)
    return data


def test_a_lost_record_is_not_reported_as_a_death(tmp_path):
    data = _registry(tmp_path, "bash: line 1: cannot create "
                     + os.path.join(str(tmp_path), "bg", "1.exit")
                     + ": Directory nonexistent\n")
    res = bgjob.status("1", data_dir=data)
    assert res["status"] == "gone", res
    assert res.get("record_lost") is True, res
    line = bgjob.render(res)
    assert "could not write its exit file" in line, line
    assert "may have restarted" not in line, line


def test_a_job_that_died_without_a_record_still_says_so(tmp_path):
    data = _registry(tmp_path, "working...\n")
    res = bgjob.status("1", data_dir=data)
    assert res["status"] == "gone", res
    assert not res.get("record_lost"), res
    assert "may have restarted" in bgjob.render(res)
