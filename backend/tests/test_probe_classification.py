"""A probe that could not run is not a probe that found a leak.

His box went into a restart loop on the new preflight probe. Every start
attempt said "the probe ran and the confinement did not hold" and quoted two
inner errors: a canary path under /var/lib/solus that does not exist inside
the sandbox, and a write to / that correctly hit a read-only filesystem.
Neither is evidence about the sandbox. They are the probe's own preconditions
not holding, and the old script - one && chain - could not say which link
failed, so any failure read as a leak (main 12-16).
"""

import os

from solus import sandbox, shellrun

HIS_ERRORS = (
    "/bin/bash: line 1: /var/lib/solus/solus-probe-outside-13869: "
    "No such file or directory /bin/bash: line 1: "
    "/solus-sandbox-root-probe: Read-only file system")


def _run_with(monkeypatch, said, wrote=False, canary="unchanged"):
    monkeypatch.setattr(sandbox, "_probe_run",
                        lambda *a, **k: (1, said, wrote, canary))
    return sandbox.probe("/tmp/ws-probe-test", "/usr/bin/bwrap",
                         use_cache=False)


def test_a_probe_that_cannot_run_is_unknown_not_a_leak(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "build_argv",
                        lambda *a, **k: ["/bin/true"])
    rep = _run_with(monkeypatch, HIS_ERRORS)
    assert rep[1] == "probe_could_not_run", rep
    # and unknown must not be reported as the confinement having failed
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "probe_could_not_run"})
    assert shellrun.sandbox_kind() == "could_not_run"


def test_a_real_leak_still_refuses(monkeypatch):
    monkeypatch.setattr(sandbox, "build_argv", lambda *a, **k: ["/bin/true"])
    rep = _run_with(monkeypatch,
                    "p:inside=ok p:canary=readable p:canary_write=allowed "
                    "p:root_write=denied p:net=blocked p:done=1", wrote=True)
    assert rep[1] == "probe_leaked", rep
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "probe_leaked"})
    assert shellrun.sandbox_kind() == "ran"


def test_an_open_network_is_still_a_leak(monkeypatch):
    monkeypatch.setattr(sandbox, "build_argv", lambda *a, **k: ["/bin/true"])
    rep = _run_with(monkeypatch,
                    "p:inside=ok p:canary=absent p:canary_write=denied "
                    "p:root_write=denied p:net=open p:done=1", wrote=True)
    assert rep[1] == "probe_leaked", rep


def test_a_clean_run_is_confined(monkeypatch):
    monkeypatch.setattr(sandbox, "build_argv", lambda *a, **k: ["/bin/true"])
    rep = _run_with(monkeypatch,
                    "p:inside=ok p:canary=absent p:canary_write=denied "
                    "p:root_write=denied p:net=blocked p:done=1", wrote=True)
    assert rep[0] is True and rep[1] == "", rep


def test_a_drop_that_fails_is_not_the_sandbox_failing(monkeypatch):
    """His box: setpriv --reuid=<shell user> fails inside the probe process, so
    bwrap never starts. The sandbox is fine; the drop is not. Measure without
    it, say so, and stop attempting it."""
    monkeypatch.setattr(sandbox, "build_argv", lambda *a, **k: ["/bin/true"])
    calls = []

    def fake(argv, cwd, canary, inside, timeout):
        calls.append(list(argv))
        if "--reuid=997" in argv:
            return 1, "setpriv: setresuid failed: Operation not permitted", \
                   False, "unchanged"
        return 0, ("p:inside=ok p:canary=absent p:canary_write=denied "
                   "p:root_write=denied p:net=blocked p:done=1"), True, \
               "unchanged"

    monkeypatch.setattr(sandbox, "_probe_run", fake)
    monkeypatch.setattr(sandbox, "_DROP_FAILED", False, raising=False)
    ok, why, detail, _ = sandbox.probe("/tmp/ws-probe-drop", "/bin/bwrap",
                                       use_cache=False,
                                       prefix=["setpriv", "--reuid=997", "--"])
    assert ok is True, (why, detail)
    assert "drop_failed" in detail, detail
    assert len(calls) == 2, calls
    assert sandbox.drop_failed() is True


def test_markers_on_stdout_survive_a_precondition_on_stderr():
    """`stderr or stdout` threw the measurement away (main 12-16).

    On his box the probe always prints its own expected preconditions on
    stderr - the canary is not bound inside, / is read-only inside - while the
    markers are on stdout. The reader took stderr and the verdict rested on
    noise. Both streams are kept now, and this runs a real command rather than
    a monkeypatched runner, because the bug was in the reader.
    """
    rc, said, wrote, canary = sandbox._probe_run(
        ["/bin/sh", "-c",
         "echo p:inside=ok; echo p:canary=absent; echo p:done=1; "
         "echo '/solus-sandbox-root-probe: Read-only file system' >&2"],
        "/tmp", "/tmp/nonexistent-canary-xyz", "/tmp/nonexistent-inside", 10)
    assert "p:inside=ok" in said, said
    assert "p:canary=absent" in said, said
    assert "Read-only file system" in said, said
    # the marker says the write landed and the outside read did not find it:
    # that is the contradiction, not a silent no_write
    assert sandbox._verdict(said, False, "unchanged") == "contradiction"
    assert sandbox._verdict(said, True, "unchanged") == "confined"


def test_a_host_that_refuses_proc_and_a_drop_still_gets_measured(monkeypatch):
    """The combination his box needs: no private /proc AND no drop.

    The kernel refuses bwrap a private /proc, so every attempt must take the
    no-proc path; and the setpriv prefix fails there, so the drop has to go
    too. The old chain built its second retry with proc back at True, so the
    pair was never tried and the box reported unknown.
    """
    def fake_build(cmd, ws, out, launcher=None, shell=None, proc=True, **k):
        # carry the proc flag into the argv so the fake runner can see it
        return ["/bin/true", "--proc" if proc else "--noproc"]

    monkeypatch.setattr(sandbox, "build_argv", fake_build)
    calls = []

    def fake(argv, cwd, canary, inside, timeout):
        calls.append(list(argv))
        prefixed = "--reuid=997" in argv
        if "--proc" in argv:
            return 1, ("bwrap: Can't mount proc on /newroot/proc: "
                       "Operation not permitted"), False, "unchanged"
        if prefixed:
            return 1, "setpriv: setresuid failed: Operation not permitted", \
                   False, "unchanged"
        return 0, ("p:inside=ok p:canary=absent p:canary_write=denied "
                   "p:root_write=denied p:net=blocked p:done=1"), True, \
               "unchanged"

    monkeypatch.setattr(sandbox, "_probe_run", fake)
    monkeypatch.setattr(sandbox, "_DROP_FAILED", False, raising=False)
    ok, why, detail, _ = sandbox.probe("/tmp/ws-probe-both", "/bin/bwrap",
                                       use_cache=False,
                                       prefix=["setpriv", "--reuid=997", "--"])
    assert ok is True, (why, detail)
    assert len(calls) == 3, calls
    # with proc and the drop, without proc, then without either
    assert "--proc" in calls[0] and "--reuid=997" in calls[0], calls
    assert "--proc" not in calls[1] and "--reuid=997" in calls[1], calls
    assert "--proc" not in calls[2] and "--reuid=997" not in calls[2], calls
    assert "drop_failed" in detail, detail


def test_a_host_that_refuses_proc_even_without_the_flag_keeps_its_label(
        monkeypatch):
    """The label the rewrite lost, and the case that justifies keeping it.

    A host that refuses /proc for a private PID namespace is worked around by
    leaving /proc out. A host that refuses it even then is a different problem
    with a different fix, and the doctor has words for it. Deleting the words
    would have hidden that case behind "the probe could not run".
    """
    def fake_build(cmd, ws, out, launcher=None, shell=None, proc=True, **k):
        return ["/bin/true", "--proc" if proc else "--noproc"]

    monkeypatch.setattr(sandbox, "build_argv", fake_build)

    def fake(argv, cwd, canary, inside, timeout):
        return 1, ("bwrap: Can't mount proc on /newroot/proc: "
                   "Operation not permitted"), False, "unchanged"

    monkeypatch.setattr(sandbox, "_probe_run", fake)
    ok, why, detail, _ = sandbox.probe("/tmp/ws-probe-noproc", "/bin/bwrap",
                                       use_cache=False)
    assert ok is False
    assert why == "probe_no_proc_failed", (why, detail)


def test_the_inside_path_is_absolute_and_named_once(tmp_path):
    """The host reads this file after the sandbox wrote it, so both halves must
    use the same path. On his box the write went to the shell's cwd and the
    read went to the host's, and a working sandbox was called no_write."""
    ws = str(tmp_path / "work")
    os.makedirs(ws, exist_ok=True)
    inside = os.path.join(ws, "inside")
    script = sandbox._probe_script("/canary/x", "", inside)
    assert inside in script, script
    assert "> inside " not in script and "> inside 2" not in script, script


def test_the_write_lands_where_the_host_looks_from_another_cwd(tmp_path):
    """The real script, run from a directory that is not the workspace - the
    way a bind can leave the shell somewhere else. The host then looks at its
    own path and finds the file, because the script names it absolutely."""
    import subprocess as sp
    ws = tmp_path / "work"
    ws.mkdir()
    inside = ws / "inside"
    script = sandbox._probe_script("/nonexistent-canary-xyz", "", str(inside))
    sp.run(["/bin/sh", "-c", script], cwd="/tmp", capture_output=True)
    assert inside.exists(), f"the write did not land at {inside}"
    assert inside.read_text().strip() == "checked"


def test_the_verdict_never_contradicts_the_markers_it_prints(monkeypatch):
    """On the real box the verdict said "a write inside it did not land" while
    printing p:inside=ok in the same sentence. A verdict that prints its own
    contradicting evidence is worse than a wrong one: the reader stops
    trusting the rest of the output.

    Here the sandbox says the write landed and the parent's read of the same
    path finds nothing - the two halves are looking at different files. The
    verdict must refuse to conclude and say which two facts conflict, never
    report no_write.
    """
    monkeypatch.setattr(sandbox, "build_argv", lambda *a, **k: ["/bin/true"])
    marks = ("p:inside=ok p:canary=absent p:canary_write=denied "
             "p:root_write=denied p:net=blocked p:done=1")
    monkeypatch.setattr(sandbox, "_probe_run",
                        lambda *a, **k: (0, marks, False, "unchanged"))
    ok, why, detail, _ = sandbox.probe("/tmp/ws-probe-contradiction",
                                       "/bin/bwrap", use_cache=False)
    assert ok is False
    assert why == "probe_self_contradiction", (why, detail)
    assert "p:inside=ok" in detail and "did not find it" in detail, detail


def test_agreement_is_still_a_pass(monkeypatch):
    """The same markers with the write actually found outside: a pass."""
    monkeypatch.setattr(sandbox, "build_argv", lambda *a, **k: ["/bin/true"])
    marks = ("p:inside=ok p:canary=absent p:canary_write=denied "
             "p:root_write=denied p:net=blocked p:done=1")
    monkeypatch.setattr(sandbox, "_probe_run",
                        lambda *a, **k: (0, marks, True, "unchanged"))
    ok, why, detail, _ = sandbox.probe("/tmp/ws-probe-agree", "/bin/bwrap",
                                       use_cache=False)
    assert ok is True, (why, detail)


def test_a_write_that_genuinely_did_not_land_is_still_no_write(monkeypatch):
    monkeypatch.setattr(sandbox, "build_argv", lambda *a, **k: ["/bin/true"])
    marks = ("p:inside=failed p:canary=absent p:canary_write=denied "
             "p:root_write=denied p:net=blocked p:done=1")
    monkeypatch.setattr(sandbox, "_probe_run",
                        lambda *a, **k: (1, marks, False, "unchanged"))
    ok, why, detail, _ = sandbox.probe("/tmp/ws-probe-nowrite", "/bin/bwrap",
                                       use_cache=False)
    assert ok is False
    assert why in ("probe_no_write", "probe_workspace_unwritable"), (why, detail)


