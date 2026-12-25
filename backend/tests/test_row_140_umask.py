"""Row 140: the app does not reach for the process umask.

privatefs.harden() set the whole process umask to 077 from the app object's
constructor. One asyncio process, so the mode of every file anything else
wrote from then on - another coroutine during the turn, a thread, the host
that embeds the agent, the next test - depended on whether an app had been
built earlier in the same process.

What these tests hold, by the mode a file actually lands with:

  * work that runs beside or after an app turn gets the mode its own writer
    asked for, under the umask its process already had;
  * importing the entry module (the embedded host does, for acquire_lock)
    leaves the host's umask alone;
  * the files the agent writes for him are still private under a loose
    umask, by their own mode;
  * a program that owns its process (`python -m stick`, the task worker)
    still runs private, set once, first.

Each test sets the loose umask itself and puts the old one back, so nothing
here depends on what ran before it.
"""
import asyncio
import os
import stat
import subprocess
import sys
import threading

import pytest

from stick import docgen, memfiles
from test_core import make_app, run

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOOSE = 0o022          # an ordinary login umask: new files 0644


def mode_of(path):
    return stat.S_IMODE(os.stat(str(path)).st_mode)


@pytest.fixture
def loose_umask():
    old = os.umask(LOOSE)
    try:
        yield
    finally:
        os.umask(old)


def _write(path):
    with open(path, "w") as f:
        f.write("not his")


def test_work_beside_and_after_an_app_turn_keeps_its_own_mode(tmp_path,
                                                              loose_umask):
    """A coroutine writing during the turn, a thread, and a write after the
    turn: each lands 0644, the mode this process's umask gives, not 0600
    because an app was built and ran a turn in the same process."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    during, after, threaded = (elsewhere / "during.txt",
                               elsewhere / "after.txt",
                               elsewhere / "thread.txt")
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        async def turn_with_a_neighbour():
            async def neighbour():
                await asyncio.sleep(0)       # the turn has started
                _write(during)
            await asyncio.gather(
                app.handle({"text": "hello", "message_id": 1}), neighbour())
        run(turn_with_a_neighbour())
        t = threading.Thread(target=_write, args=(threaded,))
        t.start()
        t.join()
        _write(after)
    finally:
        srv.stop()
    got = {p.name: mode_of(p) for p in (during, threaded, after)}
    assert got == {"during.txt": 0o644, "thread.txt": 0o644,
                   "after.txt": 0o644}, {k: oct(v) for k, v in got.items()}


def _child(code, tmp_path):
    """A fresh interpreter, so no module is already imported and the umask
    is the one the snippet sets. Prints the mode of a file it then writes."""
    probe = str(tmp_path / "probe.txt")
    src = ("import os, sys\n"
           f"sys.path.insert(0, {BACKEND!r})\n"
           f"os.umask({LOOSE})\n"
           + code +
           f"\nopen({probe!r}, 'w').close()\n"
           f"print('MODE=%o' % (os.stat({probe!r}).st_mode & 0o777))\n")
    out = subprocess.run([sys.executable, "-I", "-c", src], cwd=str(tmp_path),
                         capture_output=True, text=True, timeout=120,
                         env={**os.environ, "PYTHONWARNINGS": "ignore"})
    lines = [ln for ln in out.stdout.splitlines() if ln.startswith("MODE=")]
    assert lines, (out.stdout[-800:], out.stderr[-800:])
    return int(lines[-1][5:], 8)


def test_importing_the_entry_module_leaves_the_host_umask_alone(tmp_path):
    """The embedded host imports stick.__main__ for acquire_lock; a host's
    own file written after that import is the host's mode."""
    got = _child("import stick.embed\n"
                 "from stick.__main__ import acquire_lock\n", tmp_path)
    assert got == 0o644, oct(got)


def test_the_agents_own_files_are_private_under_a_loose_umask(tmp_path,
                                                             loose_umask):
    """The files that were private are still private, now by their own
    mode: an inbound attachment, a split part, a memory file, a document."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        data = str(app.cfg.data_dir)
        inbound = app._save_inbound("note.txt", b"hello")
        memfiles.write(data, "user", "a fact about him")
        memory = memfiles.path_of(data, "user")
        out = os.path.join(data, "out")
        os.makedirs(out, exist_ok=True)
        pdf = os.path.join(out, "report.pdf")
        docgen.build_pdf("Report", "The freight total is 1000 rupees.",
                         pdf, data_dir=data)
        big = os.path.join(out, "big.bin")
        with open(big, "wb") as f:
            f.write(b"x" * 9000)
        parts, _why = run(app._split_for_channel(big, "big.bin", 4096))
        assert parts, "the file was not split, so there is nothing to check"
        got = {"inbound": mode_of(inbound), "memory": mode_of(memory),
               "pdf": mode_of(pdf), "part": mode_of(parts[0][0])}
    finally:
        srv.stop()
    loose = {k: oct(v) for k, v in got.items() if v & 0o077}
    assert not loose, loose
    # and the control: the test's own file in the same folder is not his
    _write(os.path.join(out, "mine.txt"))
    assert mode_of(os.path.join(out, "mine.txt")) == 0o644


def test_the_program_still_runs_private_from_its_first_line(tmp_path):
    """`python -m stick` owns its process: whatever it writes, even on a
    path that exits early, is private."""
    got = _child("import runpy\n"
                 "sys.argv = ['stick', '--check', '/nonexistent/config.yaml']\n"
                 "try:\n"
                 "    runpy.run_module('stick', run_name='__main__')\n"
                 "except SystemExit:\n"
                 "    pass\n", tmp_path)
    assert got == 0o600, oct(got)


def test_the_task_worker_still_runs_private(tmp_path):
    """The worker is its own process and no longer gets the umask from the
    app object it builds, so it sets it first. With no task id it stops
    straight away - after the umask, before anything else."""
    got = _child("import runpy\n"
                 "sys.argv = ['stick.workerd']\n"
                 "try:\n"
                 "    runpy.run_module('stick.workerd', run_name='__main__')\n"
                 "except (IndexError, SystemExit):\n"
                 "    pass\n", tmp_path)
    assert got == 0o600, oct(got)
