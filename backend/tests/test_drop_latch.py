"""The latch that turns the privilege drop off, and what it is allowed to do.

`solus/sandbox.py` latches when this box can only confine WITHOUT dropping to
the shell user, and after that `shellrun._exec_prefix` stops dropping for the
life of the process. That is deliberate - his box is exactly the case, and a
command that runs as the app user beats a command that cannot run at all.

What was not deliberate is the condition. The retry without the drop is taken
after ANY failure to run, so a transient one arrived there too, and a security
control switching itself off for the life of the process is not something one
bad moment may do. Measured 12-17: `test_shell_identity`'s drop assertion goes
red in a suite run and green alone, because an earlier probe latched it.

These tests pin the two halves: the latch fires on the drop's own failure and
only on that, and the note on a result never names an identity the command did
not have.
"""

import os

from solus import sandbox, shellrun

CLEAN = ("p:inside=ok p:canary=absent p:canary_write=denied "
         "p:root_write=denied p:net=blocked p:done=1")
DROP_SAID = "setpriv: setresuid failed: Operation not permitted"
TRANSIENT = ("bwrap: Creating new namespace failed: Resource temporarily "
             "unavailable")


def _probe_with(monkeypatch, dropped_said):
    """Run a probe whose attempt WITH the drop fails with dropped_said and
    whose attempt without it confines."""
    monkeypatch.setattr(sandbox, "build_argv", lambda *a, **k: ["/bin/true"])
    monkeypatch.setattr(sandbox, "_DROP_FAILED", False, raising=False)
    monkeypatch.setattr(sandbox, "_DROP_WHY", "", raising=False)

    def fake(argv, cwd, canary, inside, timeout):
        if "--reuid=997" in argv:
            return 1, dropped_said, False, "unchanged"
        return 0, CLEAN, True, "unchanged"

    monkeypatch.setattr(sandbox, "_probe_run", fake)
    return sandbox.probe("/tmp/ws-drop-latch", "/bin/bwrap", use_cache=False,
                         prefix=["setpriv", "--reuid=997", "--"])


def test_the_latch_fires_on_the_drops_own_failure(monkeypatch):
    ok, why, detail, _ = _probe_with(monkeypatch, DROP_SAID)
    assert ok is True, (why, detail)
    assert sandbox.drop_failed() is True
    assert "drop_failed" in detail, detail
    # and it can say WHY, which a latch with no reason cannot
    assert "setresuid" in sandbox.drop_why(), sandbox.drop_why()


def test_a_transient_failure_does_not_switch_the_drop_off_for_good(monkeypatch):
    """The whole point: the box confines without the drop this time, and the
    next command still tries to drop."""
    ok, why, detail, _ = _probe_with(monkeypatch, TRANSIENT)
    assert ok is True, (why, detail)
    assert sandbox.drop_failed() is False, detail
    assert sandbox.drop_why() == ""
    assert "no_drop_this_time" in detail, detail


def test_the_predicate_that_decides_reads_the_words_not_the_shape(monkeypatch):
    assert sandbox._names_the_drop(DROP_SAID) is True
    assert sandbox._names_the_drop(TRANSIENT) is False
    assert sandbox._names_the_drop("") is False
    assert sandbox._names_the_drop("setpriv: setgroups failed") is True


def test_the_note_does_not_name_an_identity_the_command_did_not_have(monkeypatch):
    """The result note used to say "runs as <user>" whenever the identity
    COULD drop, while the prefix skipped the drop - so on a latched box the
    note claimed an identity the command never had. What the note says has to
    be what ran."""
    ident = {"can_drop": True, "uid": 997, "gid": 997, "user": "solus"}
    monkeypatch.setattr(sandbox, "_DROP_FAILED", False, raising=False)
    assert shellrun.drops(ident) is True
    assert "--reuid=997" in shellrun._exec_prefix(ident)
    monkeypatch.setattr(sandbox, "_DROP_FAILED", True, raising=False)
    assert shellrun.drops(ident) is False
    prefix = shellrun._exec_prefix(ident)
    assert "--reuid=997" not in prefix, prefix
    assert shellrun.drop_off() is True


def test_a_passing_probe_still_reports_that_the_drop_is_off(monkeypatch):
    """A passing state used to throw its detail away, which is where the fact
    lived - so the one thing a person needs was dropped exactly when the
    sandbox was working."""
    monkeypatch.setattr(sandbox, "build_argv", lambda *a, **k: ["/bin/true"])
    monkeypatch.setattr(sandbox, "_probe_run",
                        lambda *a, **k: (0, CLEAN, True, "unchanged"))
    # the launcher is stubbed with the probe: what is measured here is the
    # latch, and a box with no bubblewrap must not stop before the probe
    monkeypatch.setattr(sandbox, "resolve_launcher",
                        lambda *a, **k: "/usr/bin/bwrap")
    monkeypatch.setattr(sandbox, "_DROP_FAILED", True, raising=False)
    st = sandbox.state("/tmp/ws-drop-state", use_cache=False)
    assert st["state"] == "passed", st
    assert st.get("drop") is True, st
    monkeypatch.setattr(sandbox, "_DROP_FAILED", False, raising=False)
    st = sandbox.state("/tmp/ws-drop-state", use_cache=False)
    assert st.get("drop") is False, st


def test_the_result_says_the_app_user_when_the_drop_is_off(monkeypatch):
    """The note already speaks about identity, so the case where the drop does
    not happen says it in the same sentence. On his box that is every result,
    which is the point: it is true on every command."""
    ident = {"can_drop": True, "uid": 997, "gid": 997, "user": "solus"}
    monkeypatch.setattr(sandbox, "_DROP_FAILED", False, raising=False)
    assert shellrun._identity_note(ident) == " (runs as solus)"
    monkeypatch.setattr(sandbox, "_DROP_FAILED", True, raising=False)
    said = shellrun._identity_note(ident)
    assert "runs as the app user" in said, said
    assert "solus" not in said, said
    # a box with no shell user at all says nothing rather than something wrong
    assert shellrun._identity_note({"can_drop": False}) == ""
