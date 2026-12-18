"""A background job that is the FIRST thing to touch a task scratch folder.

The job path made the folder with os.makedirs alone, so it was 0700 for the
app user; bwrap runs as the shell user and refused it (bwrap: Can not chdir to
.../w43: Permission denied), so the job never started. A shell command in the
turn calls make_scratch, which fixes the folder as a side effect - so the bug
only showed when nothing had run a command in that task first, and a test that
ran a shell first would pass on the broken tree.

The shell user is set here on purpose: without it the assertions below are
skipped and the test passes on the broken tree, which is the same trap in a
different shape.
"""
import asyncio
import grp
import os
import shutil

import pytest

from solus import shellrun, tools
from test_core import make_app

SHELL_USER = "solus-shell"


def test_a_job_first_to_the_scratch_gets_a_folder_the_shell_user_can_enter(
        tmp_path, monkeypatch):
    try:
        gid = grp.getgrnam(SHELL_USER).gr_gid
    except KeyError:
        pytest.skip("no " + SHELL_USER + " group on this host")
    monkeypatch.setattr(shellrun, "shell_user", lambda: SHELL_USER)
    app, _srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.is_worker = True
    ctx.task_id = 991
    cwd = shellrun.task_scratch(991)
    shutil.rmtree(cwd, ignore_errors=True)
    assert not os.path.exists(cwd)
    asyncio.run(tools.run_tool("start_command", {"command": "sleep 2"},
                               ctx, app=app))
    assert os.path.isdir(cwd), "the job did not make its working folder"
    st = os.stat(cwd)
    assert st.st_gid == gid, (st.st_gid, gid)
    assert st.st_mode & 0o7770 == 0o2770, oct(st.st_mode)
