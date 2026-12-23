"""A background job that is the FIRST thing to touch a task scratch folder.

The job path made the folder with os.makedirs alone, so it was 0700 for the
app user; bwrap runs as the shell user and refused it (bwrap: Can not chdir to
.../w43: Permission denied), so the job never started. A shell command in the
turn calls make_scratch, which fixes the folder as a side effect - so the bug
only showed when nothing had run a command in that task first, and a test that
ran a shell first would pass on the broken tree.

TWO ASSERTIONS, TWO DIFFERENT STRENGTHS (12-19). The mode is portable: the app
sets 2770 on the folder whether or not a shell-user group exists on the host,
so it is checked everywhere, including the box the bug was found on, where the
group does not exist. The group owner is only checkable where that group
exists, and it is skipped there VISIBLY rather than folded into the same skip
as the mode - a guard that skips in the environment that produced the defect
is not a guard.

TWO TESTS, NOT ONE TEST AND A SKIP (12-21). They used to be one test whose
group lookup sat in a `try` after the mode assertion, with `pytest.skip` in
the `except` - rule 4 of docs/CHECKS-THAT-CANNOT-FAIL.md. On a host with no
SHELL_USER group that reported `skipped` having already asserted the mode, so
the mode's pass was invisible in the summary and the group check read as the
whole test. Now the mode check never skips and the group-owner check decides
before it does any work, which is the shape rule 4 asks for.

The workspace root is pointed at the test's own folder, because this box's
real one is not writable and start_command would fall back to the data dir,
so the test would measure a folder nobody asked it about.
"""
import asyncio
import contextlib
import grp
import os
import shutil

import pytest

from stick import bgjob, shellrun, tools
from test_core import make_app

SHELL_USER = "solus-shell"


def _shell_user_gid():
    """The shell user's gid, or None where this host has no such group.

    PROBED BEFORE ANY WORK (12-21). A None here is "cannot see", never a
    truthy stand-in: the caller skips on it, and the skip happens before the
    job is started rather than after an assertion has already run.
    """
    try:
        return grp.getgrnam(SHELL_USER).gr_gid
    except KeyError:
        return None


@contextlib.contextmanager
def _job_first_to_the_scratch(tmp_path, monkeypatch):
    """A task scratch folder nothing has touched, and the job that made it."""
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(ws))
    monkeypatch.setattr(shellrun, "shell_user", lambda: SHELL_USER)
    app, _srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.is_worker = True
    ctx.task_id = 991
    cwd = shellrun.task_scratch(991)
    shutil.rmtree(cwd, ignore_errors=True)
    assert not os.path.exists(cwd)
    out = asyncio.run(tools.run_tool("start_command", {"command": "sleep 2"},
                                     ctx, app=app))
    # THE JOB IS STOPPED BEFORE THE TEST RETURNS (12-20). The autouse guard
    # fails a test that leaves a process running, and now that the sandbox's
    # child carries the suite's tag (#269) it can see this one: the `sleep 2`
    # was still going when the test ended.
    jid = out.split("started #", 1)[1].split(":", 1)[0] if "started #" in out else ""
    try:
        assert os.path.isdir(cwd), "the job did not make its working folder"
        yield cwd
    finally:
        if jid:
            bgjob.stop(jid, data_dir=str(app.cfg.data_dir), grace=1.0)


def test_a_job_first_to_the_scratch_gets_a_folder_the_shell_user_can_enter(
        tmp_path, monkeypatch):
    with _job_first_to_the_scratch(tmp_path, monkeypatch) as cwd:
        st = os.stat(cwd)
        # portable: 0o2770 against 0o42700 is the whole difference between
        # the folder the shell user can enter and the one bwrap refuses
        assert st.st_mode & 0o7770 == 0o2770, oct(st.st_mode)


def test_a_job_first_to_the_scratch_is_owned_by_the_shell_group(
        tmp_path, monkeypatch):
    gid = _shell_user_gid()
    if gid is None:
        pytest.skip("the group owner needs a " + SHELL_USER
                    + " group on this host")
    with _job_first_to_the_scratch(tmp_path, monkeypatch) as cwd:
        st = os.stat(cwd)
        assert st.st_gid == gid, (st.st_gid, gid)
