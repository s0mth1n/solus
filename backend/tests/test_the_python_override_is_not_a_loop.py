"""CANFAIL_PYTHON is read once, and a bare name does not re-exec for ever.

#499: the guard compared `abspath(CANFAIL_PYTHON)` with `sys.executable`. With
a path that holds. With a bare name it never does, because `abspath("python")`
is cwd-relative while `sys.executable`, after the exec, is the resolved path -
so the first process exec'd the interpreter and the second one exec'd itself
again, for ever. Measured on 12-21: exit 124 with no output at all, the loop
eating the whole timeout.

The test runs the real script with the override set to the running
interpreter's own name and requires it to come back. A loop does not come back,
so the timeout is the assertion, and a refusal or a "no entries" is an answer.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
SCRIPT = os.path.join(BACKEND, "scripts", "canfail.py")


def test_a_bare_override_name_does_not_reexec_the_script_for_ever():
    name = os.path.basename(sys.executable)
    # THE NAME HAS TO RESOLVE TO AN INTERPRETER THAT HAS PYTEST, or the run
    # stops at the refusal instead of reaching the loop: measured, with the
    # old guard this test passed in 1.4s because `which("python")` on this
    # box found a python without pytest and the override was refused before
    # any exec. The interpreter's own directory first makes the name mean
    # the interpreter that is running this test, which is the shape #499
    # reported - a bare name that resolves, execs, and then never matches.
    here = os.path.dirname(os.path.abspath(sys.executable))
    env = dict(os.environ, CANFAIL_PYTHON=name,
               PATH=here + os.pathsep + os.environ.get("PATH", ""))
    proc = subprocess.run(
        [sys.executable, SCRIPT, "--only", "no-entry-is-named-this"],
        capture_output=True, text=True, env=env, cwd=BACKEND, timeout=45)
    # 1 is "no entries to check" and 2 is the named interpreter refusing for
    # want of pytest: both are answers. A loop produces neither and dies on
    # the timeout above, which fails the test with TimeoutExpired.
    assert proc.returncode in (1, 2), (
        proc.returncode, proc.stdout[-400:], proc.stderr[-400:])
