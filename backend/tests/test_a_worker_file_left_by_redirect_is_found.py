"""A file a worker left in its scratch by redirect still reaches him.

A worker that builds its deliverable with a shell redirect (`> notes.txt`)
never calls file_done, so the only way that file reaches the owner is
`_task_scratch_files`, which scans the task's scratch for what is actually
there. The scratch moved from `<data_dir>/out/w<tid>` to
`<workspace>/.solus-out/w<tid>` on 12-16 (shellrun.scratch_root says why: the
data dir is 0750 and bwrap runs as the shell user), and this reader was left
walking the old path, so on a normal box it found nothing.

Both roots are asserted: the workspace one, which is where a worker writes
today, and the data-dir one, which is the fallback on a box with no usable
workspace. A fix that only moves the path would drop the fallback.
"""

import os

from stick import shellrun
from test_core import make_app


def _worker_file(root, name="notes.txt", text="the fare was 4120\n"):
    os.makedirs(root, exist_ok=True)
    path = os.path.join(root, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def test_a_file_in_the_workspace_scratch_is_found(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(ws))
    app, _srv = make_app(tmp_path, {})
    want = _worker_file(shellrun.task_scratch(7))

    found = app._task_scratch_files(7, allow_text=True)

    assert found == [want], (
        f"the scratch is {shellrun.task_scratch(7)} and the reader looked "
        f"somewhere else; it returned {found}")


def test_a_file_in_the_data_dir_fallback_is_still_found(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(ws))
    app, _srv = make_app(tmp_path, {})
    fallback = os.path.join(app.cfg.data_dir, "out", "w7")
    want = _worker_file(fallback)

    found = app._task_scratch_files(7, allow_text=True)

    assert found == [want], (
        "a box with no usable workspace keeps its scratch under the data "
        f"dir, and that file must still be found; it returned {found}")
