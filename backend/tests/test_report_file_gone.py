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


def test_a_file_tool_event_that_is_prose_is_not_called_gone(tmp_path):
    """The guard behind `gone`: a file-tool event's detail is sometimes a
    line of prose ("built /data/out.pdf"), not a path. It is evidence and it
    stays, but it was never a file, so it is not marked gone - otherwise the
    payload claims a file disappeared that never existed, which is the same
    defect one branch over, inside the fix for it."""
    app, srv, tid, paths = _done_task_with(tmp_path, ["kept.pdf"])
    try:
        app.store.task_event_add(tid, "file", "pdf", True,
                                 "built /data/out.pdf")
        rep = asyncio.run(app._subagent_control(f"subagent:{tid}"))
        files = rep["subagent"]["files"]
    finally:
        srv.stop()
    prose = [f for f in files if f["path"] == "built /data/out.pdf"]
    assert prose, files
    assert prose[0]["gone"] is False, prose[0]
    assert prose[0]["name"] == "out.pdf", prose[0]
    # the real file is still marked on its own merits
    kept = [f for f in files if f["path"] == paths[0]]
    assert kept and kept[0]["gone"] is False, files
