"""A fresh process must not report the process before it as its own age.

On the last deploy the unit was active while the app was still booting and
health said "alive 173 s" - the previous process's last pulse, still sitting in
kv, presented as this process's uptime. A number that can belong to a
predecessor is worse than no number: it reads as a healthy, long-running agent
at the exact moment nothing has started yet.

Two halves, both pinned here: the agent writes its own pulse at boot, before
the loops start, and health refuses to show a pulse that is older than the
process it is asking about.
"""

import os
import time

from stick import health
from stick.store import Store


def test_a_restart_does_not_show_the_previous_process_age(tmp_path):
    # THE PREDECESSOR'S PULSE IS OLDER THAN THIS PROCESS, NOT OLDER THAN 173 S
    # (12-19). "now minus 173" was the predecessor's only while the test
    # runner was younger than 173 s; on a full run the worker that reached
    # this file was 367 s old, the pulse was one it could have written, and
    # health was right to show it. The pulse is placed before the process's
    # own start, which is what makes it a predecessor's.
    start = health._proc_start_wall(os.getpid())
    assert start is not None, "the process's own start could not be read"
    st = Store(str(tmp_path))
    st.kv_set("alive_ts", str(start - 173))          # the predecessor's pulse
    got = health._pulse(str(tmp_path), pid=os.getpid())
    assert got["process_age_s"] is not None, got
    assert got["pulse_predates_process"] is True, (
        "a pulse older than this process was accepted as this process's age: "
        f"{got}")
    assert got["alive_age_s"] is None, (
        "health presented the previous process's age as this one's: "
        f"{got['alive_age_s']}")


def test_a_pulse_from_this_process_is_shown(tmp_path):
    # A PULSE THIS PROCESS COULD HAVE WRITTEN (12-17): "now minus three
    # seconds" was only this process's pulse because the test runner happened
    # to be older than three seconds, and under the old clamped-to-zero age it
    # passed for that wrong reason. The pulse is placed after the process's own
    # start, which is the property being tested.
    # AND A SECOND AGO, NOT A SECOND AFTER THE START (12-19): "start + 1" is
    # as old as the runner, which was 367 s on a full run, and "< 30" then
    # measured the runner's age, not the pulse's. The age shown must be the
    # pulse's own.
    start = health._proc_start_wall(os.getpid())
    pulse = max(start + 0.5, time.time() - 1)
    st = Store(str(tmp_path))
    st.kv_set("alive_ts", str(pulse))
    got = health._pulse(str(tmp_path), pid=os.getpid())
    assert got["pulse_predates_process"] is False, got
    assert got["alive_age_s"] is not None, got
    assert 0 <= got["alive_age_s"] < 30, got
    assert abs(got["alive_age_s"] - (time.time() - pulse)) <= 1.0, got


def test_the_process_age_comes_from_the_kernel():
    age = health._proc_age_s(os.getpid())
    assert age is not None, "the process's own start time could not be read"
    assert 0 <= age < 86400, age


def test_no_pid_is_not_a_zero_age():
    """A box with no pid file must say nothing, not "started 0 s ago"."""
    assert health._proc_age_s(None) is None


def test_the_process_age_is_a_wall_clock_not_a_clamped_zero():
    """THE CLOCK THE AGE COMES FROM (main 12-17).

    /proc/uptime and the starttime in /proc/<pid>/stat are two clocks that do
    not have to agree: inside a container with a time namespace the
    subtraction comes out negative, the clamp makes it 0.0, and every process
    reads as "up 0s". Measured on his VPS on 12-17: health said "up 0s" about
    a process 382 s old and a pulse written 6.7 s ago, so the box took the
    degraded path and the install check was skipped. The age must agree with
    the process's own wall-clock start, which is the clock the pulse is in.
    """
    start = health._proc_start_wall(os.getpid())
    age = health._proc_age_s(os.getpid())
    assert start is not None, "the process's start could not be read"
    assert age is not None, "the process's age could not be read"
    assert abs((time.time() - start) - age) <= 1.0, (start, age)


def test_a_pulse_is_judged_against_the_process_start(tmp_path, monkeypatch):
    """A pulse newer than the process start is this process's, and one older
    than the start is the predecessor's - compared as timestamps, so a wrong
    age cannot bend the answer, and a real pulse older than the old five
    second tolerance is still accepted."""
    now = time.time()
    monkeypatch.setattr(health, "_proc_start_wall", lambda pid: now - 30.0)
    st = Store(str(tmp_path))
    st.kv_set("alive_ts", str(now - 12.0))     # written by this process
    got = health._pulse(str(tmp_path), pid=os.getpid())
    assert got["pulse_predates_process"] is False, got
    assert got["alive_age_s"] is not None, got
    st.kv_set("alive_ts", str(now - 173.0))    # the predecessor's pulse
    got = health._pulse(str(tmp_path), pid=os.getpid())
    assert got["pulse_predates_process"] is True, got
    assert got["alive_age_s"] is None, got
