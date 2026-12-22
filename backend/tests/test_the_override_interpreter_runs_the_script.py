"""The interpreter CANFAIL_PYTHON names is the one that runs the script.

WHY THIS EXISTS BESIDE THE LOOP TEST. `test_the_python_override_is_not_a_loop`
proves the script comes back with a bare name in the override. On a tree where
the variable is never read at all it comes back just as fast, having done
nothing - measured on 12-22: `1 passed in 0.62s` against main's `canfail.py`,
which has no override code in it. A timeout can only catch a loop in code that
runs; it cannot tell "the override worked" from "the override was ignored".
That is the same defect the sweep exists to find: a pin that reads as a check
and measures nothing.

So this test makes the override observable. The override is pointed at a
stand-in interpreter that writes a byte to a file before exec'ing the real one.
If the script never reads the variable, the file is never written and this
fails; if it reads it, the file is written.

It also bounds the re-exec at one. The stand-in is exactly the shape the
comparison in `_reexec_under_override` does not catch on its own - a wrapper,
not the interpreter - so without the "already re-execed once" guard the script
would bounce between the wrapper and the interpreter for ever. A loop never
returns, so the timeout here is an assertion, not a convenience.
"""
import os
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
SCRIPT = os.path.join(BACKEND, "scripts", "canfail.py")


def test_the_named_interpreter_runs_the_script_and_runs_it_once(tmp_path):
    marker = tmp_path / "ran"
    shim = tmp_path / "python-that-records-it-was-run"
    shim.write_text(
        "#!/bin/sh\nprintf 'x' >> %s\nexec %s \"$@\"\n"
        % (shlex.quote(str(marker)), shlex.quote(os.path.abspath(sys.executable))),
        encoding="utf-8")
    shim.chmod(0o755)
    env = dict(os.environ, CANFAIL_PYTHON=str(shim))
    proc = subprocess.run(
        [sys.executable, SCRIPT, "--only", "no-entry-is-named-this"],
        capture_output=True, text=True, env=env, cwd=BACKEND, timeout=60)
    assert proc.returncode in (1, 2), (
        proc.returncode, proc.stdout[-400:], proc.stderr[-400:])
    assert marker.exists(), (
        "CANFAIL_PYTHON was set to %r and the script never ran it: the "
        "override is named and ignored" % str(shim))
    ran = marker.read_text(encoding="utf-8")
    assert ran == "xx", (
        "the stand-in ran %d time(s): once for the pytest check and once for "
        "the script itself is two, and more than that is the re-exec looping"
        % len(ran))
