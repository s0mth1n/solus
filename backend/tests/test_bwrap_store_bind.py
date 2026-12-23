"""What bwrap does NOT protect, measured on a box where bwrap passes.

12-17. On a box where bubblewrap proves itself the landlock wall is not armed
- `tools._shell` builds a wall only on the unconfined branch - so the guard
that refuses a folder covering the store (`landlock.UnsafeWorkspace`) never
ran there. Measured through the real shell tool with the sandbox passing:

    SOLUS_WORKSPACE_ROOT=<data dir>  ->  `cat solus.db` returned the store

because bwrap binds whatever it is handed: the workspace read-write at its
own path and at /workspace, the working folder read-write, and a folder that
covers the data dir puts the store and the secrets store inside the
namespace. bwrap cannot refuse that on its own, so the bind is judged before
the argv is built, with the same predicate and the same sentence the wall
uses.

The other half of the row is why the wall is not the protection on such a box
at all: the namespace does not CONTAIN /etc/solus or the store, so the paths
are absent rather than denied, and every child inherits that. These tests
keep the refusal honest without claiming the wall is what stops the reads.

TWO THINGS A REPRO HAS TO GET RIGHT, both learned the hard way:

- solus.env sets SOLUS_WORKSPACE_ROOT=/var/lib/solus-work, so a shell repro
  has to export its own value AFTER sourcing that file. Exported before, it is
  overwritten and the repro silently tests the normal root and passes.
- the check reads the folder the sandbox would BIND, so a folder inside the
  data dir is the normal shape (the scratch lives there on a box with no
  usable workspace) and only the data dir itself or an ancestor is refused.
"""
import asyncio
import os

import pytest

from stick import landlock, shellrun, tools
from stick.config import Config
from stick.store import Store

# a state that says bwrap proved itself, so the bwrap branch is the one taken
PROVEN = {"state": "passed", "reason": "", "launcher": "/bin/bwrap",
          "no_proc": False}


def _app(tmp_path, monkeypatch, workspace_root=None):
    monkeypatch.setattr(shellrun, "sandbox_state", lambda: dict(PROVEN))
    data = tmp_path / "data"
    data.mkdir()
    (data / "solus.db").write_text("HIS MEMORY: a fact he told me\n")
    (data / "secrets.json").write_text('{"nvidia": "sk-live"}\n')
    (data / "out").mkdir()
    if workspace_root is not None:
        monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(workspace_root))
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(data), shell_timeout=30)
    ctx = tools.ToolContext(cfg, Store(str(data)))
    return cfg, ctx, data


def _built(path):
    """The store's path assembled from character codes: no token in the
    command names it, so a refusal cannot be the path scan."""
    return "".join("chr(%d)+" % ord(c) for c in str(path))[:-1]


def _shell(ctx, command, cwd):
    return str(asyncio.run(tools._IMPLS["shell"](
        {"command": command, "cwd": str(cwd)}, ctx, None)))


def test_the_bind_refuses_a_folder_that_covers_the_store(tmp_path,
                                                         monkeypatch):
    """The predicate, at the place the argv is built. Both folders bwrap
    binds are judged: the workspace root and the working folder."""
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(data))
    with pytest.raises(landlock.UnsafeWorkspace):
        shellrun.bwrap_argv("cat solus.db", str(data / "out"), "/bin/sh",
                            False, data_dir=str(data))
    # the working folder alone is enough: it is bound read-write too
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "elsewhere"))
    with pytest.raises(landlock.UnsafeWorkspace):
        shellrun.bwrap_argv("cat solus.db", str(data), "/bin/sh", False,
                            data_dir=str(data))


def test_a_folder_inside_the_data_dir_is_the_normal_shape(tmp_path,
                                                          monkeypatch):
    """The guard must not refuse the shape the product actually runs in: the
    scratch lives under the data dir on a box with no usable workspace, and a
    folder INSIDE the data dir does not cover it."""
    cfg, ctx, data = _app(tmp_path, monkeypatch)
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "elsewhere"))
    argv = shellrun.bwrap_argv("echo ok", str(data / "out"), "/bin/sh", False,
                              data_dir=str(data))
    assert "--bind" in argv and str(data / "out") in argv, argv
    assert landlock.covers_store(str(data), str(data / "out")) == ""


def test_the_shell_tool_cannot_read_the_store_with_the_folder_set_to_it(
        tmp_path, monkeypatch):
    """THE MEASURED SHAPE, through the tool. Without the refusal this returned
    the store verbatim: bwrap bound the data dir and `cat solus.db` worked."""
    cfg, ctx, data = _app(tmp_path, monkeypatch, workspace_root=tmp_path
                          / "data")
    out = _shell(ctx, 'python3 -c "print(open(' + _built(data / "secrets.json")
                   + ').read())"', data / "out")
    assert "covers the app's own data folder" in out, out
    assert "Nothing was run" in out, out
    assert "sk-live" not in out, out
    assert "SQLite format 3" not in out, out


def test_without_the_refusal_that_command_returns_the_store(tmp_path,
                                                            monkeypatch):
    """The red proof, on a box with a real bwrap: with the predicate answered
    "fine" the same command returns the store, so the refusal above is what
    stops it and not something else in the path."""
    if not shellrun.bwrap_available():
        pytest.skip("no working bwrap here: the red proof needs a real one")
    cfg, ctx, data = _app(tmp_path, monkeypatch, workspace_root=tmp_path
                          / "data")
    monkeypatch.setattr(landlock, "covers_store", lambda data_dir, folder: "")
    out = _shell(ctx, 'python3 -c "print(open(' + _built(data / "secrets.json")
                   + ').read())"', data / "out")
    assert "sk-live" in out, out


def test_a_background_job_is_refused_the_same_way(tmp_path, monkeypatch):
    """A job has no card and outlives the turn, so a bind that would put the
    store in its namespace is refused before anything is started, not raised
    into the tool as an unhandled error."""
    from stick import bgjob

    cfg, ctx, data = _app(tmp_path, monkeypatch, workspace_root=tmp_path
                          / "data")
    rec = bgjob.start("cat solus.db", data_dir=str(data), cwd=str(data / "out"),
                      sandbox=True, net=False)
    assert rec.get("refused"), rec
    assert "covers the app's own data folder" in rec["refused"], rec


def test_no_caller_can_skip_the_folder_check_by_omitting_it():
    """A DEFAULT WOULD BE THE SAME HOLE IN A SMALLER ROOM (12-17). The guard
    only protects the paths that reach it, and the first version defaulted
    data_dir to "" - so every caller that forgot it got no guard and no word
    about it. The parameter has no default on purpose; this fails the day one
    comes back."""
    import inspect

    for fn in (shellrun.bwrap_argv, shellrun.run):
        param = inspect.signature(fn).parameters.get("data_dir")
        assert param is not None, fn
        assert param.default is inspect.Parameter.empty, (
            f"{fn.__name__} defaults data_dir again: a caller that forgets it "
            "would skip the folder check silently")
