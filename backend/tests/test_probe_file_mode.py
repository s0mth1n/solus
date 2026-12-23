"""The probe's inside file crosses a uid boundary, so its mode decides whether
the handoff works at all.

His box ran the app with umask 077 (stick/privatefs.py harden), the sandboxed
shell inherited it and dropped to solus-shell, and the inside file landed 0600
owned by that uid. The host reads it back as the service user, could not, and
reported a working sandbox as no_write - which then refused every shell command
on the box. A direct call from a shell with umask 022 wrote 0644 and passed,
which is why the rehearsal was green and the live check was red (main 12-16).

The probe's child is spawned by sandbox._probe_run, not by shellrun._limits, so
the child umask the product now sets does not reach it: the script sets its own
file's mode, at the mode the product's own files carry, and the workspace is
setgid on the shell group the service user is in.
"""

import os
import stat
import subprocess

import pytest

from stick import sandbox, shellrun


@pytest.fixture
def private_umask():
    """The umask the app actually runs with, restored afterwards."""
    old = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(old)


def _group_can_read(path):
    return bool(os.stat(path).st_mode & stat.S_IRGRP)


def test_the_inside_file_is_readable_across_the_uid_boundary(private_umask,
                                                             tmp_path):
    """Through the same runner the probe uses, so the umask is the app's."""
    ws = tmp_path / "work"
    ws.mkdir()
    inside = str(ws / "inside")
    canary = str(tmp_path / "canary")
    with open(canary, "w") as f:
        f.write("unchanged")
    script = sandbox._probe_script(canary, "", inside)
    rc, said, wrote, _ = sandbox._probe_run(["/bin/sh", "-c", script], str(ws),
                                            canary, inside, 30)
    assert rc == 0, said
    assert "p:inside=ok" in said, said
    assert os.path.exists(inside), said
    # group read is what crosses the uid boundary; the world still cannot read
    assert _group_can_read(inside), oct(os.stat(inside).st_mode)
    assert not os.stat(inside).st_mode & stat.S_IROTH, \
        oct(os.stat(inside).st_mode)


def test_the_probe_script_sets_the_mode_itself(private_umask, tmp_path):
    """Not only a child umask the probe does not control: the script makes its
    own file readable across the boundary, at the mode the product uses."""
    ws = tmp_path / "work"
    ws.mkdir()
    inside = str(ws / "inside")
    script = sandbox._probe_script(str(tmp_path / "canary"), "", inside)
    assert "chmod 0660" in script, script
    subprocess.run(["/bin/sh", "-c", script], cwd=str(ws), capture_output=True)
    assert os.path.exists(inside), script
    assert _group_can_read(inside), oct(os.stat(inside).st_mode)
    # and only the group: the world still cannot read it
    assert not os.stat(inside).st_mode & stat.S_IROTH, \
        oct(os.stat(inside).st_mode)


def test_an_unproven_sandbox_does_not_blame_the_command(monkeypatch):
    """The refusal sentence said a write did not land, which is a claim about
    his command. What failed was the probe's handoff."""
    monkeypatch.setattr(shellrun, "sandbox_state", lambda: {
        "state": "unavailable", "reason": "probe_no_write",
        "detail": "p:inside=ok"})
    said = shellrun.sandbox_reason()
    assert "could not be shown to work" in said, said
    assert "did not land" not in said, said


def test_only_one_umask_in_shellrun():
    """TWO UMASK CALLS MERGE CLEANLY AND THE LAST ONE WINS (main 12-16): a
    second os.umask in shellrun._limits looked like a tidy merge and silently
    overrode the 0007 the shell boundary needs, taking the shell's files back
    to 0644. One call, and it is the one this test names."""
    import inspect
    src = inspect.getsource(shellrun)
    calls = [ln.strip() for ln in src.splitlines() if "os.umask(" in ln
             and not ln.strip().startswith("#")]
    assert len(calls) == 1, calls
    assert "0o007" in calls[0], calls[0]
