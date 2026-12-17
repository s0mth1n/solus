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

from solus import health
from solus.store import Store


def test_a_restart_does_not_show_the_previous_process_age(tmp_path):
    st = Store(str(tmp_path))
    st.kv_set("alive_ts", str(time.time() - 173))    # the predecessor's pulse
    got = health._pulse(str(tmp_path), pid=os.getpid())
    assert got["process_age_s"] is not None, got
    assert got["pulse_predates_process"] is True, (
        "a pulse older than this process was accepted as this process's age: "
        f"{got}")
    assert got["alive_age_s"] is None, (
        "health presented the previous process's age as this one's: "
        f"{got['alive_age_s']}")


def test_a_pulse_from_this_process_is_shown(tmp_path):
    st = Store(str(tmp_path))
    st.kv_set("alive_ts", str(time.time() - 3))
    got = health._pulse(str(tmp_path), pid=os.getpid())
    assert got["pulse_predates_process"] is False, got
    assert got["alive_age_s"] is not None, got
    assert 0 <= got["alive_age_s"] < 30, got


def test_the_process_age_comes_from_the_kernel():
    age = health._proc_age_s(os.getpid())
    assert age is not None, "the process's own start time could not be read"
    assert 0 <= age < 86400, age


def test_no_pid_is_not_a_zero_age():
    """A box with no pid file must say nothing, not "started 0 s ago"."""
    assert health._proc_age_s(None) is None
