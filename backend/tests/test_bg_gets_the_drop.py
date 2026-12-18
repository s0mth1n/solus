"""A background job gets the same setpriv prefix a command in a turn gets.

THE FAULT (main 12-18, measured on the live box). The unit runs as the user
that holds the keys and carries CAP_SETUID and CAP_SETGID so a shell command
can change to the shell user. bwrap refuses to start when the process that
execs it holds capabilities ("bwrap: Unexpected capabilities but not setuid,
old file caps config?"), so the caps have to be used for the uid change and
cleared before bwrap execs.

The in-turn path did that through shellrun._exec_prefix and worked. bgjob
built its own argv and exec'd bwrap itself, so on the live box every
background job died on its first line while the in-turn shell ran fine - and
the install's proof, which only asked about the in-turn path, called the box
healthy.
"""
import subprocess

from solus import bgjob, sandbox, shellrun


IDENT = {"user": "solus-shell", "uid": 997, "gid": 989, "set": True,
         "can_drop": True, "reaches_secrets": False, "why": "",
         "effective": "solus-shell", "runs_as_shell_user": True}


def _box(monkeypatch, tmp_path, *, can_drop=True, bwrap=None):
    monkeypatch.setattr(sandbox, "_DROP_FAILED", False, raising=False)
    monkeypatch.setattr(sandbox, "_DROP_WHY", "", raising=False)
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "passed", "reason": "", "detail": "",
                                 "no_proc": False, "launcher": "/bin/bwrap",
                                 "drop": False})
    monkeypatch.setattr(shellrun, "shell_identity",
                        lambda *a, **k: dict(IDENT, can_drop=can_drop))
    monkeypatch.setattr(
        shellrun, "bwrap_argv",
        lambda *a, **k: list(bwrap) if bwrap is not None else
        ["/bin/bwrap", "--dev-bind", "/", "/", "--", "/bin/sh", "-c", "x"])
    seen = {}

    class _P:
        pid = 4242

        def __init__(self, argv, **kw):
            seen["argv"] = list(argv)
            seen["kw"] = kw

    monkeypatch.setattr(subprocess, "Popen", _P)
    return seen


def test_the_job_is_launched_through_the_drop_and_the_cap_clear(monkeypatch,
                                                                tmp_path):
    seen = _box(monkeypatch, tmp_path)
    r = bgjob.start("echo hi", data_dir=str(tmp_path), cwd=str(tmp_path))
    argv = seen["argv"]
    assert argv[0] == "setpriv", argv[:3]
    assert "--reuid=997" in argv and "--regid=989" in argv
    assert "--ambient-caps=-all" in argv and "--inh-caps=-all" in argv
    assert argv.index("--ambient-caps=-all") > argv.index("--reuid=997")
    # bwrap is exec'd by setpriv, after the prefix's own "--"
    assert argv[argv.index("--", argv.index("--reuid=997")) + 1] == "/bin/bwrap"
    # and the record still says the job is confined
    assert r["sandboxed"] is True
    assert r["sandbox_reason"] == ""


def test_a_box_that_cannot_drop_still_clears_the_caps(monkeypatch, tmp_path):
    """Without the drop the caps still have to go, or bwrap will not start on
    that box at all."""
    seen = _box(monkeypatch, tmp_path, can_drop=False)
    bgjob.start("echo hi", data_dir=str(tmp_path), cwd=str(tmp_path))
    argv = seen["argv"]
    assert argv[:3] == ["setpriv", "--ambient-caps=-all", "--inh-caps=-all"]
    assert "/bin/bwrap" in argv


def test_an_unconfined_job_is_still_plain(monkeypatch, tmp_path):
    """No proven sandbox means no bwrap and no prefix: the job runs as the
    app user, which is what the record then says."""
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "off", "reason": "no bwrap here"})
    monkeypatch.setattr(sandbox, "_DROP_FAILED", False, raising=False)
    seen = _box(monkeypatch, tmp_path)
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "off", "reason": "no bwrap here"})
    r = bgjob.start("echo hi", data_dir=str(tmp_path), cwd=str(tmp_path))
    assert seen["argv"][:1] != ["setpriv"]
    assert seen["argv"][0].endswith("sh")
    assert r["sandboxed"] is False
    assert r["sandbox_reason"] == "no bwrap here"
