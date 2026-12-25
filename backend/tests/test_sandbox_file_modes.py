"""Files that cross the sandbox's uid boundary have to be readable across it.

The shell runs as a different user from the daemon (shellrun drops to the
shell user before the shell starts), so the scratch folder is shared through
a group: shellrun._share_with_shell makes it 2770 stick:<shell group>. Two
directions cross that boundary and both were broken by the process umask of
0077 that privatefs.harden() sets at boot:

  daemon -> child: codeexec writes the snippet it is about to run into the
  scratch and chmods it 0600, so the interpreter running as the shell user
  cannot read it at all;
  child -> daemon: a file the shell writes comes out 0600 owned by the shell
  user, so the daemon (same group, different uid) cannot read what it asked
  for.

Both are asserted here by mode, which is what decides the read. The uid drop
itself needs root and is not part of this test.
"""
import os
import tempfile
import stat

from stick import codeexec, privatefs, shellrun


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_the_snippet_handed_to_the_sandbox_is_readable_by_its_group(tmp_path,
                                                                   monkeypatch):
    seen = {}

    def fake_run(cmd, cwd, timeout, out_file, *, err_file=None, **kw):
        # the script is named on the command line: catch it while it exists
        script = cmd.split()[-1]
        seen["path"] = script
        seen["mode"] = _mode(script)
        out_file.write(b"ok\n")
        return 0, ""

    monkeypatch.setattr(codeexec.shellrun, "run", fake_run)
    codeexec.run("python", "print('hi')", str(tmp_path / "cwd"),
                 data_dir=tempfile.mkdtemp())
    assert seen.get("mode") is not None, "the snippet was never written"
    # group read is the whole point: the interpreter is another uid
    assert seen["mode"] & 0o040, oct(seen["mode"])
    assert seen["mode"] & 0o004 == 0, "still not world readable"


def test_a_file_the_shell_writes_is_readable_by_the_daemon(tmp_path):
    privatefs.harden()                      # the umask the app runs under
    out_dir = tmp_path / "scratch"
    out_dir.mkdir()
    import subprocess
    with open(tmp_path / "out.txt", "wb") as fo:
        rc, note = shellrun.run("printf hello > made.txt", str(out_dir),
                                data_dir=tempfile.mkdtemp(),
                                timeout=10, out_file=fo, sandbox=False)
    assert rc == 0, note
    made = out_dir / "made.txt"
    assert made.exists(), os.listdir(out_dir)
    mode = _mode(str(made))
    assert mode & 0o040, oct(mode)          # the daemon's group can read it
    assert mode & 0o004 == 0, "not world readable"
