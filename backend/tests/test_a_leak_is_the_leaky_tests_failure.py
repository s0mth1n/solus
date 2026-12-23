"""A task a test leaves running is THAT test's failure, not the next one's.

WHAT IT IS FOR. conftest closes the app's store when a test ends. A task the
test started and never stopped keeps going, writes to that closed store, and
sqlite3 raises `ProgrammingError: Cannot operate on a closed database`.
Nothing raises where pytest can see it: asyncio hands the exception to the
loop's own handler ("Task exception was never retrieved") and the run stays
green. The test that leaked it passed, the write is gone, and the next test in
the file is the one a reader blames. That is the shape of #396 (a WAL lost, a
red nobody owns), and the arms that close it are in tests/host_guard.py: a
snapshot of every task on every loop this process has made, taken before a
test and compared at its teardown, plus a handler on each loop that attributes
a task's death to the test that started it. conftest fails the test that
leaked, naming the coroutine and the frame it was parked on, and cancels it
BEFORE the store close that would have turned it into a lost write.

WHY THE LEAK RUNS IN A PYTEST OF ITS OWN. The leak has to happen in a test
whose teardown the guard judges, and this file's run is that pytest's parent -
a leak here would be this suite's own failure, by design. So the leaky test
skips in the parent and the driver below runs it in a child pytest, reading
the child's JUnit report rather than its exit code: WHICH test is named is the
whole finding, and an exit code cannot say it.

THE SECOND TEST IS THE CANFAIL, in the shape the process arm's has: with the
arms turned off (HOST_GUARD_TASKS=0) the same child run is green and the
swallowed ProgrammingError is on its stderr. Without it the driver would pass
for the wrong reason - a guard that reds every test would satisfy it - and the
leak it claims to have caught would be unproven.
"""
import asyncio
import os
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET

import pytest

from test_core import make_app

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                     # backend/
THIS = os.path.join(HERE, "test_a_leak_is_the_leaky_tests_failure.py")
CHILD_VAR = "SOLUS_LEAK_BITE_CHILD"
LEAK = "test_a_leaked_task_is_named_by_its_own_test"
NEIGHBOUR = "test_the_test_that_would_have_been_blamed"
HANDLER_CASE = "test_a_task_that_dies_inside_its_test_is_named"
ARMS_VAR = "HOST_GUARD_TASKS"


def _not_in_the_child():
    """The drivers are the parent's half; the child runs only the leak.

    Without this the child started a child of its own, and the run did not
    end - which is what the first cut of this file did.
    """
    if os.environ.get(CHILD_VAR) == "1":
        pytest.skip("this is the child run the driver above started")


def _child(tmp_path, arms: bool, only: str = ""):
    """Run this file in a pytest of its own; return (process, junit path)."""
    env = dict(os.environ, **{CHILD_VAR: "1"})
    env.pop(ARMS_VAR, None)
    if not arms:
        env[ARMS_VAR] = "0"
    junit = str(tmp_path / ("junit-arms-%s.xml" % ("on" if arms else "off")))
    which = ["-k", only] if only else []
    proc = subprocess.run(
        # -s on purpose: the loop's own handler writes the swallowed
        # ProgrammingError to stderr, and pytest captures and discards stderr
        # for a test that passed - which is exactly the run this test reads.
        # --log-cli-level because asyncio reports it through the "asyncio"
        # logger, and pytest's logging capture takes that too.
        [sys.executable, "-m", "pytest", "-q", "-s", "--log-cli-level=ERROR",
         "-p", "no:cacheprovider",
         "-p", "no:randomly", "--timeout=120"] + which + [
         THIS, "--junitxml=" + junit],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    return proc, junit


def _cases(junit: str) -> dict:
    """{test name: (outcome, what it failed with)} from a JUnit report."""
    out = {}
    for case in ET.parse(junit).getroot().iter("testcase"):
        bad = case.find("failure")
        if bad is None:
            bad = case.find("error")
        said = ""
        if bad is not None:
            said = (bad.get("message") or "") + "\n" + (bad.text or "")
        out[case.get("name", "")] = ("bad" if bad is not None else "ok", said)
    return out


def test_a_task_a_test_leaked_is_that_tests_failure(tmp_path):
    """The leaky test reds by name, and the test after it is untouched."""
    _not_in_the_child()
    proc, junit = _child(tmp_path, arms=True)
    said = proc.stdout + proc.stderr
    assert os.path.exists(junit), said
    cases = _cases(junit)
    assert LEAK in cases, "the child never ran the leaky test:\n" + said
    outcome, why = cases[LEAK]
    assert outcome == "bad", (
        "the leaky test passed: the harness did not notice a task it left "
        "running, which is the swallowed write this file exists to name:\n"
        + said)
    assert "left tasks running" in why, why
    assert "_leaky_write" in why, (
        "the failure did not name the coroutine it found: " + why)
    assert "test_a_leak_is_the_leaky_tests_failure.py:" in why, (
        "the failure did not name the frame the task was parked on: " + why)
    assert cases.get(NEIGHBOUR, ("missing", ""))[0] == "ok", (
        "the test AFTER the leak was the one that broke, which is the "
        "blindness this arm exists to end:\n" + said)


def test_with_the_arms_off_the_same_leak_is_swallowed(tmp_path):
    """The canfail: no arms, no failure, and the write's error on stderr."""
    _not_in_the_child()
    proc, junit = _child(tmp_path, arms=False)
    said = proc.stdout + proc.stderr
    assert os.path.exists(junit), said
    cases = _cases(junit)
    assert cases.get(LEAK, ("missing", ""))[0] == "ok", (
        "with the arms off the leaky test did not pass, so the driver above "
        "is not measuring the harness:\n" + said)
    assert "Task exception was never retrieved" in said, (
        "nothing reported the task's death, so the leak was not the silent "
        "one this file claims:\n" + said)
    assert "Cannot operate on a closed database" in said, (
        "the leaked task did not write to a closed store, so it was not the "
        "lost write the arms exist to catch:\n" + said)
    assert cases.get(HANDLER_CASE, ("missing", ""))[0] == "ok", (
        "with the arms off the task that dies inside its test was failed "
        "anyway, so something other than the handler arm is judging it:\n"
        + said)


def test_a_task_that_dies_inside_its_test_is_named_by_the_handler(tmp_path):
    """THE HANDLER ARM'S OWN BITE, alone: nothing here leaves a live task.

    A task that dies before its test's teardown cannot be caught by the
    snapshot - `tasks_leaked` skips a task that is already done - so this is
    the case only the loop handler can name. It runs by itself (-k) so the
    snapshot arm cannot be what reds it.
    """
    _not_in_the_child()
    proc, junit = _child(tmp_path, arms=True, only=HANDLER_CASE)
    said = proc.stdout + proc.stderr
    assert os.path.exists(junit), said
    cases = _cases(junit)
    assert HANDLER_CASE in cases, "the child never ran the handler's case:\n" + said
    outcome, why = cases[HANDLER_CASE]
    assert outcome == "bad", (
        "a task that died inside its test left the test green: the handler "
        "arm did not attribute it:\n" + said)
    assert "a task it started failed after it" in why, why
    assert "RuntimeError: the handler arm's own error" in why, (
        "the failure did not carry the exception's own text: " + why)
    assert "_dies_before_teardown" in why, (
        "the failure did not name the coroutine that died: " + why)


def test_a_leaked_task_is_named_by_its_own_test(tmp_path):
    """THE LEAK: a task on a loop in a thread, started and never stopped.

    It writes to the app's store a moment after this test returns - by then
    conftest has closed that store, which is what the guard has to judge
    BEFORE it does.
    """
    if os.environ.get(CHILD_VAR) != "1":
        pytest.skip("the leak runs in the pytest of its own that the driver "
                    "above starts: here it would be this suite's failure")
    app, _srv = make_app(tmp_path, {"front": [{"content": "Noted."}]})
    loop = asyncio.new_event_loop()
    started = threading.Event()

    async def _leaky_write():
        started.set()
        await asyncio.sleep(0.4)        # the test is over by now
        app.store.kv_set("leak", "1")   # ProgrammingError once it is closed

    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    loop.call_soon_threadsafe(loop.create_task, _leaky_write())
    assert started.wait(5), "the leaked task never started"
    # THE STORE IS CLOSED HERE, IN THE TEST'S OWN BODY, ON PURPOSE (12-21).
    # Waiting for conftest's teardown to close it makes this bite depend on
    # fixture order: `_no_host_side_effects` is torn down before
    # `_close_what_a_test_built` (autouse fixtures are ordered by name), and
    # its reap() polls /proc for up to a second - so the task woke and wrote
    # into a LIVE store, nothing was swallowed, and the canfail had no
    # evidence to find. Closing here makes the lost write the test's own act.
    app.store.close()
    # and then: no stop, no cancel, no join. That is the point.


def test_a_task_that_dies_inside_its_test_is_named(tmp_path):
    """THE HANDLER ARM'S CASE: a task that raises and dies in the test.

    Nothing is left running, so the snapshot has nothing to see by the time
    teardown asks; the loop reports the death while this test is still the one
    running, and the handler attributes it here.
    """
    if os.environ.get(CHILD_VAR) != "1":
        pytest.skip("the handler's case runs in the pytest of its own that "
                    "the driver above starts")
    loop = asyncio.new_event_loop()

    async def _dies_before_teardown():
        raise RuntimeError("the handler arm's own error")

    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    loop.call_soon_threadsafe(loop.create_task, _dies_before_teardown())
    # long enough for the task to die and for the loop to say so, and short
    # enough that it is still inside this test when it does
    time.sleep(0.6)


def test_the_test_that_would_have_been_blamed(tmp_path):
    """The test after the leak: it works, and before the arms it was the one
    running when the swallowed exception surfaced."""
    if os.environ.get(CHILD_VAR) != "1":
        pytest.skip("runs with the leak, in the pytest of its own above")
    time.sleep(1.5)                    # long enough for the leak to die and
    app, _srv = make_app(tmp_path, {"front": [{"content": "Noted."}]})  # be read
    app.store.kv_set("neighbour", "1")
    assert app.store.kv_get("neighbour") == "1"
