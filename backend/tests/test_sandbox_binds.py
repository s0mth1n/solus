"""Two ways the sandbox's own layout lied about what it provides.

12-17, sandbox reach probe:
- `--tmpfs /tmp` was appended AFTER the interpreter-prefix binds, so a python
  (or an app) that lives under /tmp was shadowed by the fresh tmpfs: the bind
  was in the argv and the path was not there inside. Harmless on an install
  under /opt and wrong on any box where the venv or the app lives under /tmp.
- the absolute-path rewriter matched its pass-through roots with `startswith`
  and no separator, so `/etcX` and `/tmpfoo` counted as "inside /etc" and
  "inside /tmp": not rewritten into the scratch, and the command then failed
  with a read-only-filesystem error instead of the note that says where the
  write went.
"""
import os
import tempfile

from solus import sandbox, shellrun


def _run(cmd, cwd, timeout=30):
    fd, path = tempfile.mkstemp()
    os.close(fd)
    f = open(path, "w+")
    try:
        rc, note = shellrun.run(cmd, cwd, timeout, f, net=False, sandbox=True)
        f.seek(0)
        return rc, note, f.read()
    finally:
        f.close()
        os.unlink(path)


def test_an_interpreter_under_tmp_is_visible_inside(tmp_path, monkeypatch):
    """The bind has to land on top of the /tmp tmpfs, not under it."""
    prefix = tmp_path / "venv"
    prefix.mkdir()
    (prefix / "MARKER").write_text("visible\n")
    monkeypatch.setattr(sandbox.sys, "prefix", str(prefix))
    monkeypatch.setattr(sandbox.sys, "base_prefix", str(prefix))
    rc, note, out = _run(f"cat {prefix}/MARKER", str(tmp_path))
    assert "visible" in out, (rc, note, out)


def test_the_tmp_tmpfs_comes_before_every_bind_under_tmp(tmp_path,
                                                         monkeypatch):
    prefix = tmp_path / "venv"
    prefix.mkdir()
    monkeypatch.setattr(sandbox.sys, "prefix", str(prefix))
    monkeypatch.setattr(sandbox.sys, "base_prefix", str(prefix))
    argv = sandbox.build_argv("true", str(tmp_path), str(tmp_path),
                              launcher="/bin/bwrap")
    tmpfs_at = [i for i, a in enumerate(argv)
                if a == "--tmpfs" and argv[i + 1] == "/tmp"]
    assert tmpfs_at, argv
    under_tmp = [i for i, a in enumerate(argv) if a.startswith("/tmp/")]
    assert under_tmp, "no bind under /tmp to check"
    assert tmpfs_at[0] < min(under_tmp), (tmpfs_at, under_tmp, argv)


def test_a_path_that_only_shares_a_prefix_is_rewritten(tmp_path):
    out = str(tmp_path)
    new, moved = shellrun.reroute_absolute_paths(
        "mkdir -p /etcX/probe /tmpfoo", out)
    assert "rootfs/etcX/probe" in new, new
    assert "rootfs/tmpfoo" in new, new
    assert ("/etcX/probe", os.path.join(out, "rootfs/etcX/probe")) in moved


def test_a_real_path_under_a_pass_through_root_is_left_alone(tmp_path):
    out = str(tmp_path)
    new, moved = shellrun.reroute_absolute_paths(
        "cat /etc/solus/key /tmp/x /usr/bin/env", out)
    assert new == "cat /etc/solus/key /tmp/x /usr/bin/env", new
    assert moved == [], moved


def test_a_write_to_etcx_lands_in_the_scratch_and_says_so(tmp_path):
    rc, note, out = _run("mkdir -p /etcX/probe && echo MADE", str(tmp_path))
    assert "MADE" in out, (rc, note, out)
    assert "rootfs/etcX/probe" in note, note
    assert os.path.isdir(os.path.join(str(tmp_path), "rootfs", "etcX",
                                      "probe"))
