"""A probe that could not run is not a probe that found a leak.

His box went into a restart loop on the new preflight probe. Every start
attempt said "the probe ran and the confinement did not hold" and quoted two
inner errors: a canary path under /var/lib/solus that does not exist inside
the sandbox, and a write to / that correctly hit a read-only filesystem.
Neither is evidence about the sandbox. They are the probe's own preconditions
not holding, and the old script - one && chain - could not say which link
failed, so any failure read as a leak (main 12-16).
"""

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
