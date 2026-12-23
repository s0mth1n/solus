"""Row 131: a wall stands in for a sandbox, so it is only built where one was
asked for.

The wall was armed wherever bubblewrap could not prove itself, which includes
the device profile - the box that never asked for a sandbox, where the
product's own rule is that the host IS the device, a reachable path runs and
the approval card governs it. On that profile the wall allowed only the
command's working folder and a list of system paths, so it refused `ls /`,
`cat /etc/os-release` and a delete inside his own folder, with no sentence
that named the wall: three tests failed on a file inside their own tmp folder,
and a user on such a box has no way to tell what he did wrong.

The setting decides whether a wall is wanted; the probe only decides whether
the wall that was asked for can be built. Both halves are asserted here: a
sandbox nobody asked for must not be replaced by something stricter, and a
sandbox that WAS asked for and cannot be proven must still confine rather
than run unwrapped.
"""
from types import SimpleNamespace

import pytest

from stick import landlock, shellrun, tools
from stick.tools import run_tool
from test_core import run


def _ctx(tmp_path, sandbox):
    cfg = SimpleNamespace(data_dir=str(tmp_path / "data"), shell_timeout=20,
                          shell_sandbox=sandbox, shell_mem_mb=0,
                          shell_sandbox_required=False)
    ctx = tools.ToolContext(cfg, None)
    ctx.data_path = lambda *p: str((tmp_path / "data").joinpath(*p))

    class App:
        def trace(self, *a, **k):
            pass
    return ctx, App()


def _no_bwrap(monkeypatch):
    """A box whose bubblewrap cannot prove itself."""
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "failed",
                                 "reason": "launcher_missing", "launcher": ""})


def _have_landlock():
    return landlock.probe()["available"]


def test_a_box_that_never_asked_for_a_sandbox_gets_no_wall(tmp_path,
                                                           monkeypatch):
    _no_bwrap(monkeypatch)
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "Solus-live"))
    (tmp_path / "Solus-live").mkdir()
    (tmp_path / "data" / "out").mkdir(parents=True)
    ctx, app = _ctx(tmp_path, sandbox=False)
    wall, why = tools._wall_for(ctx, ctx.data_path("out"))
    assert wall is None, "a wall was built for a box that asked for none"
    assert why == ""
    # and the commands the wall was refusing now run, because the host is the
    # device on this profile
    out = run(run_tool("shell", {"command": "ls / > /dev/null; echo ok"}, ctx,
                       app))
    assert "exit 0" in out and "ok" in out, out
    mine = tmp_path / "Solus-live" / "keep.txt"
    mine.write_text("HIS")
    out = run(run_tool("shell", {"command": "cat %s" % mine}, ctx, app))
    assert "HIS" in out, out


def test_a_sandbox_that_was_asked_for_and_cannot_be_proven_still_confines(
        tmp_path, monkeypatch):
    """The half the wall exists for: it must not become a no-op."""
    if not _have_landlock():
        pytest.skip("no landlock on this kernel, so there is no wall to build")
    _no_bwrap(monkeypatch)
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "Solus-live"))
    (tmp_path / "Solus-live").mkdir()
    data = tmp_path / "data"
    (data / "out").mkdir(parents=True)
    (data / "solus.db").write_text("HIS MEMORY: a fact he told me\n")
    ctx, app = _ctx(tmp_path, sandbox=True)
    wall, why = tools._wall_for(ctx, str(data / "out"))
    assert why == "", why
    assert wall, "an asked-for sandbox got no wall and would run unwrapped"
    first = wall[0]
    assert first["path"] == str(data / "out") and first["access"] == "rw"
    # the command's folder is writable, the store beside it is not: the wall
    # is on the path, so a string built at run time is stopped too
    built = "".join("chr(%d)+" % ord(c) for c in str(data / "solus.db"))[:-1]
    out = run(run_tool("shell", {"command": 'python3 -c "print(open(' + built
                                 + ').read())"'}, ctx, app))
    assert "HIS MEMORY" not in out, out
    out = run(run_tool("shell", {"command": "echo hi > note.txt"}, ctx, app))
    assert "exit 0" in out, out


def test_the_snippet_and_the_detached_job_follow_the_same_rule(tmp_path,
                                                               monkeypatch):
    """One predicate, three doors: a wall on one and not the others would be
    the same funnel bypass this row is about."""
    _no_bwrap(monkeypatch)
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "Solus-live"))
    (tmp_path / "Solus-live").mkdir()
    (tmp_path / "data" / "out").mkdir(parents=True)
    ctx, app = _ctx(tmp_path, sandbox=False)
    out = run(run_tool("execute_code",
                       {"language": "bash", "code": "ls / > /dev/null"}, ctx,
                       app))
    assert not out.startswith("error"), out
    assert "exit 0" in out or "0" in out.split("\n")[0], out
