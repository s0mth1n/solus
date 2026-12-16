"""A file the task made can be gone by the time he opens the report.

Measured 12-16: the app's report payload listed a removed file exactly as it
listed a present one, so the view showed a file whose tap 404'd. The record
stays (it is what the task produced), and each entry now carries `gone`, the
same vocabulary _inbound_files already uses.
"""
import asyncio
import json
import os

from tests.test_core import make_app


def _done_task_with(tmp_path, names):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out = os.path.join(str(tmp_path), "out")
    os.makedirs(out, exist_ok=True)
    paths = []
    for name in names:
        p = os.path.join(out, name)
        with open(p, "wb") as f:
            f.write(b"%PDF-1.4 test")
        paths.append(p)
    tid = app.store.task_create("invoice", "make the invoice")
    app.store.db.execute(
        "UPDATE tasks SET status='done', files=? WHERE id=?",
        (json.dumps(paths), tid))
    app.store.db.commit()
    return app, srv, tid, paths


def test_a_removed_file_is_marked_gone_in_the_report(tmp_path):
    app, srv, tid, paths = _done_task_with(tmp_path, ["kept.pdf", "removed.pdf"])
    try:
        os.remove(paths[1])
        rep = asyncio.run(app._subagent_control(f"subagent:{tid}"))
        files = rep["subagent"]["files"]
    finally:
        srv.stop()
    by_name = {f["name"]: f for f in files}
    assert by_name["kept.pdf"]["gone"] is False, files
    assert by_name["removed.pdf"]["gone"] is True, files
    # the entry stays: the record is what the task produced
    assert by_name["removed.pdf"]["path"] == paths[1]


def test_a_present_file_is_not_marked_gone(tmp_path):
    app, srv, tid, _paths = _done_task_with(tmp_path, ["kept.pdf"])
    try:
        rep = asyncio.run(app._subagent_control(f"subagent:{tid}"))
        files = rep["subagent"]["files"]
    finally:
        srv.stop()
    assert files and all(f["gone"] is False for f in files), files
