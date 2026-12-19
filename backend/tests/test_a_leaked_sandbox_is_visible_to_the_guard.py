"""A sandboxed command a test leaves behind is found and reaped (12-20, #255).

tests/host_guard.py finds a leftover by reading SOLUS_TEST_PROCESS_TAG out of
/proc/<pid>/environ, and the autouse guard in conftest.py reaps by that tag
after every test. The sandboxed child's environment is built by
shellrun.scrub_env from an allowlist, and the allowlist did not carry that
name - so a sandboxed command that outlived its test was invisible to the
guard. Measured before the fix: a plain child with the tag set was found
(`tagged()` returned its pid), a sandboxed `sleep 5` was not (`tagged()`
returned []), and the process kept running.

Why it matters beyond tidiness: a live sandbox holds its namespaces, and a
run that leaks them across twelve thousand tests ends in bwrap's own
"Creating new namespace failed: Resource temporarily unavailable", which
reads as four unrelated red tests (#255).

The second test is the canfail: with the name taken back out of the
allowlist, the same running command is invisible again. Without it the first
test would pass for the wrong reason - an unsandboxed child inherits the whole
environment and would be found either way - so it also asserts that a
sandboxed command is actually running.
"""
import os
import signal
import threading
import time

import pytest

import host_guard
from solus import shellrun


def _proven_box():
    st = shellrun.sandbox_state()
    if str(st.get("state", "")).lower() != "passed":
        pytest.skip("this box cannot prove a sandbox: " + str(st.get("reason")))
    return st


def _start(tmp_path, scope="leaked"):
    """Start a sandboxed command that sleeps, and wait until it is running.

    The working folder and the data folder are separate on purpose: a command
    whose working folder covers the data folder is refused before it runs
    (the store would be readable), and the refusal would make this test
    measure nothing.
    """
    work = tmp_path / "work"
    data = tmp_path / "data"
    work.mkdir(exist_ok=True)
    data.mkdir(exist_ok=True)
    out = open(data / "out", "w+")
    started = []

    def go():
        try:
            shellrun.run(f"sleep 30 # {scope}", str(work), 60, out,
                         sandbox=True, data_dir=str(data), scope=scope)
        finally:
            started.append(True)

    t = threading.Thread(target=go, daemon=True)
    t.start()
    deadline = time.time() + 15
    while time.time() < deadline and not shellrun.running():
        time.sleep(0.02)
    assert shellrun.running(), "the sandboxed command never started"
    return t


def _stop(scope="leaked"):
    """Stop the job, then make sure nothing of it is left.

    The scope kill is the product's own stop, and it is what a test should
    reach for. It is not enough on its own here: on a loaded runner it had
    not finished by the time the test returned (measured on CI, run
    50545800505, where this test was one of six reported as leaving
    "bwrap ...; sleep 30" behind), and the autouse guard fails a test that
    leaves anything. So the tag this test exists to make visible is also the
    thing that lets it clean up deterministically: kill what still carries it
    and wait until nothing does.
    """
    shellrun.kill_scope(scope)
    tag = os.environ.get(host_guard.TAG_VAR, "")
    deadline = time.time() + 20
    while time.time() < deadline:
        left = host_guard.tagged(tag) if tag else []
        if not left and not shellrun.running():
            return
        for pid in left:
            try:
                os.kill(int(pid), signal.SIGKILL)
            except (OSError, ValueError):
                pass
        time.sleep(0.05)


def test_a_running_sandboxed_command_carries_the_suites_tag(tmp_path):
    """The guard's own instrument finds a sandboxed command while it runs."""
    _proven_box()
    tag = os.environ[host_guard.TAG_VAR]
    t = _start(tmp_path)
    try:
        deadline = time.time() + 10
        found = []
        while time.time() < deadline and not found:
            found = host_guard.tagged(tag)
            if not found:
                time.sleep(0.05)
        assert found, ("a sandboxed command was running and the guard could "
                       "not see it: it would never be reaped, and it keeps "
                       "its namespaces for the rest of the run")
    finally:
        _stop()
        t.join(timeout=15)


def test_without_the_name_in_the_allowlist_the_sandbox_is_invisible(
        tmp_path, monkeypatch):
    """The canfail: take the name out and the guard loses the sandbox again.

    This is what the suite did before the fix, stated as a test, so the first
    test cannot go green because an unsandboxed child inherited the tag.
    """
    _proven_box()
    monkeypatch.setattr(
        shellrun, "ENV_ALLOW",
        tuple(x for x in shellrun.ENV_ALLOW
              if x != host_guard.TAG_VAR))
    tag = os.environ[host_guard.TAG_VAR]
    t = _start(tmp_path, scope="invisible")
    try:
        deadline = time.time() + 2.0
        while time.time() < deadline:
            time.sleep(0.05)
        assert shellrun.running(), "nothing was running to be invisible"
        assert host_guard.tagged(tag) == [], (
            "the guard saw a sandboxed command with the name taken out of the "
            "allowlist, so the first test is not measuring what it claims")
    finally:
        _stop("invisible")
        t.join(timeout=15)
