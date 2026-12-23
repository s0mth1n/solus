"""One worker per job, in its own folder (epic #271, rule 2, issue #48).

The rule has three parts, and the issue's premise is that none of them is
built. What is in the tree: `shellrun.scratch_root()` is
`<workspace>/.stick-out`, `shellrun.task_scratch(id)` is `.stick-out/w<id>`,
and `remove_task_scratch(id)` removes it - called from the `finally` of
`agent._worker`, which is the coroutine `_start_worker` runs for every job.

`agent._worker_run` is the inner coroutine `_worker` awaits, and driving it
directly skips that `finally`, so these tests drive `_worker`. That is not a
detail: a test that drove `_worker_run` would report a folder left behind by
a path no job takes.

A test here that passes on the tree as it stands is the answer to "is this
part built?", not a failure of the test.
"""
import asyncio
import os

from stick import shellrun
from test_core import make_app


def _scratch(tid):
    return shellrun.task_scratch(tid)


def _app_with_workspace(tmp_path, monkeypatch, worker_script):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(ws))
    return make_app(tmp_path, {"worker": worker_script})


def _folder_with_a_file(tid):
    """A job's own folder, with the worker's own file already in it."""
    folder = _scratch(tid)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "written.txt"), "w") as fh:
        fh.write("the worker's own file\n")
    return folder


def test_a_finished_jobs_folder_is_gone(tmp_path, monkeypatch):
    """Done: the worker answers, and its folder goes with it."""
    app, srv = _app_with_workspace(
        tmp_path, monkeypatch, [{"content": "WORKER RESULT"}])
    tid = app.store.task_create("a job", "do the thing")
    folder = _folder_with_a_file(tid)
    try:
        asyncio.run(app._worker(tid, "a job", "do the thing"))
    finally:
        srv.stop()
    assert app.store.task_get(tid)["status"] == "done"
    assert not os.path.exists(folder), (
        "a finished job left its folder behind: " + folder
        + " (scratch root now " + shellrun.scratch_root() + ", contents "
        + repr(sorted(os.listdir(folder)) if os.path.isdir(folder) else None)
        + ")")


def test_a_job_that_ended_on_an_error_leaves_no_folder(tmp_path, monkeypatch):
    """Failed: the worker ends on an error, and its folder goes with it."""
    app, srv = _app_with_workspace(
        tmp_path, monkeypatch, [{"content": "unused"}])
    tid = app.store.task_create("a job", "do the thing")
    folder = _folder_with_a_file(tid)

    async def boom(*_a, **_k):
        raise RuntimeError("the worker broke")

    app._worker_run = boom
    try:
        asyncio.run(app._worker(tid, "a job", "do the thing"))
    except BaseException:
        pass
    finally:
        srv.stop()
    assert not os.path.exists(folder), \
        "a job that ended on an error left its folder behind"


def test_two_jobs_have_two_folders(tmp_path, monkeypatch):
    """Each job's folder is its own, so the same relative name in both is two
    files and not one."""
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(ws))
    one, two = _scratch(43), _scratch(44)
    assert one != two
    for folder, body in ((one, "job one\n"), (two, "job two\n")):
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "same.txt"), "w") as fh:
            fh.write(body)
    with open(os.path.join(one, "same.txt")) as fh:
        assert fh.read() == "job one\n"
    with open(os.path.join(two, "same.txt")) as fh:
        assert fh.read() == "job two\n"


async def _slow_worker(*_a, **_k):
    """A job that is still running when the stop lands."""
    await asyncio.sleep(30)
    return ""


async def _running_job(app, tid):
    """A job with a folder, still running. The folder is made here because in
    the tree it is the first shell command that makes it, and this test is
    about what happens to it at the end, not about who made it."""
    folder = _folder_with_a_file(tid)
    app._worker_run = _slow_worker
    app._start_worker(tid, "a job", "do the thing")
    for _ in range(100):
        if app._task_running(tid):
            await asyncio.sleep(0.05)
            return folder
        await asyncio.sleep(0.01)
    raise AssertionError("the job never started")


def test_a_stopped_jobs_folder_is_gone(tmp_path, monkeypatch):
    """Stopped by the owner: the worker is cancelled, and the folder goes with
    it - a stop that leaves the folder is a stop that leaks a folder per job."""
    app, srv = _app_with_workspace(
        tmp_path, monkeypatch, [{"content": "unused"}])
    tid = app.store.task_create("a job", "do the thing")

    async def scenario():
        await _running_job(app, tid)
        folder = _scratch(tid)
        assert os.path.isdir(folder)
        await app.stop_all()
        await asyncio.sleep(0.2)
        return folder

    try:
        folder = asyncio.run(scenario())
    finally:
        srv.stop()
    assert not os.path.exists(folder), \
        "a stopped job left its folder behind"


def test_a_parked_jobs_folder_is_gone(tmp_path, monkeypatch):
    """Parked: the worker is cancelled and the brief kept, so the next resume
    starts again - the folder of the run that was parked goes."""
    app, srv = _app_with_workspace(
        tmp_path, monkeypatch, [{"content": "unused"}])
    tid = app.store.task_create("a job", "do the thing")

    async def _say(*_a, **_k):
        return None

    async def scenario():
        await _running_job(app, tid)
        folder = _scratch(tid)
        assert os.path.isdir(folder)
        app._say = _say
        app._react_pick = lambda *a, **k: None
        await app._park(app.store.task_get(tid), "pause", None)
        await asyncio.sleep(0.2)
        return folder

    try:
        folder = asyncio.run(scenario())
    finally:
        srv.stop()
    assert not os.path.exists(folder), \
        "a parked job left its folder behind"


def test_the_cleanup_cannot_reach_a_file_the_owner_kept(tmp_path, monkeypatch):
    """The third part: what the cleanup deletes is the scratch, and a
    deliverable is not in it. The delivered tree is
    `<data_dir>/out/w<id>` and the scratch is `<workspace>/.stick-out/w<id>`,
    so removing the scratch cannot take a file the owner kept."""
    app, srv = _app_with_workspace(
        tmp_path, monkeypatch, [{"content": "unused"}])
    tid = app.store.task_create("a job", "do the thing")
    folder = _folder_with_a_file(tid)
    kept_dir = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(kept_dir, exist_ok=True)
    kept = os.path.join(kept_dir, "report.pdf")
    with open(kept, "w") as fh:
        fh.write("the file he kept\n")
    try:
        shellrun.remove_task_scratch(tid)
    finally:
        srv.stop()
    assert not os.path.exists(folder), "the scratch survived its own removal"
    assert os.path.isfile(kept), "the cleanup took a file the owner kept"
