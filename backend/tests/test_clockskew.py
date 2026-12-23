"""A wrong clock must not misfire a schedule: a jump or a drift holds it, the
line is said once, and it resumes when the clock agrees again.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import clockskew as C


class Store:
    def __init__(self):
        self.kv = {}

    def kv_get(self, k, default=""):
        return self.kv.get(k, default)

    def kv_set(self, k, v):
        self.kv[k] = v


T0 = 1_800_000_000.0        # a wall clock reading
M0 = 10_000.0               # the monotonic reading at the same moment


def test_a_normal_clock_allows_everything():
    st = Store()
    ok, why = C.allows_run(st, now=T0, mono=M0)
    assert ok is True and why == ""
    # sixty seconds later, both clocks moved sixty seconds
    ok, why = C.allows_run(st, now=T0 + 60, mono=M0 + 60)
    assert ok is True and why == ""


def test_the_clock_going_backwards_holds_the_schedule():
    st = Store()
    C.allows_run(st, now=T0, mono=M0)
    ok, why = C.allows_run(st, now=T0 - 3600, mono=M0 + 60)
    assert ok is False
    assert "moved" in why and "held" in why


def test_the_clock_jumping_forward_holds_the_schedule():
    st = Store()
    C.allows_run(st, now=T0, mono=M0)
    ok, why = C.allows_run(st, now=T0 + 9 * 3600, mono=M0 + 60)
    assert ok is False
    assert "held" in why


def test_a_small_step_is_not_a_jump():
    st = Store()
    C.allows_run(st, now=T0, mono=M0)
    ok, _ = C.allows_run(st, now=T0 + 300, mono=M0 + 60)   # ntp slewing
    assert ok is True


def test_a_clock_running_far_ahead_of_the_monotonic_one_is_wrong():
    st = Store()
    C.observe(st, now=T0, mono=M0)                    # first reading
    o = C.observe(st, now=T0 + 3600, mono=M0 + 60)    # an hour in a minute
    assert o["drift"] is not None
    assert o["state"] in ("jumped", "wrong")
    ok, why = C.allows_run(st, now=T0 + 3660, mono=M0 + 120)
    assert ok is False
    assert "clock" in why


def test_it_says_one_line_per_episode_and_none_when_fine():
    st = Store()
    assert C.line(st, now=T0, mono=M0) == ""          # a good clock: silent
    C.allows_run(st, now=T0, mono=M0)
    C.allows_run(st, now=T0 - 3600, mono=M0 + 60)     # a jump backwards
    first = C.line(st, now=T0 - 3540, mono=M0 + 120)
    assert first.startswith("clock: ")
    assert "Schedules are held" in first
    assert "\n" not in first
    assert C.line(st, now=T0 - 3480, mono=M0 + 180) == ""   # same episode


def test_a_good_clock_again_clears_the_state():
    st = Store()
    C.allows_run(st, now=T0, mono=M0)
    C.allows_run(st, now=T0 - 3600, mono=M0 + 60)
    assert st.kv.get("clock_state") in ('"jumped"', "jumped")
    # the clock is corrected back to where the monotonic one says it should
    # be (this is what an ntp fix looks like): the schedule resumes
    ok, why = C.allows_run(st, now=T0 + 120, mono=M0 + 120)
    assert ok is True and why == ""


def test_the_watch_carries_the_clock_state():
    from stick import watch as W

    class Cfg:
        data_dir = "/tmp"
        app_api = True
        app_port = 9
        telegram_enabled = False
        quiet_start = 23
        quiet_end = 7
        disk_warn_percent = 99
        mem_pause_percent = 99
        mem_resume_percent = 70

    st = Store()
    C.allows_run(st, now=T0, mono=M0)
    C.allows_run(st, now=T0 - 7200, mono=M0 + 60)
    w = W.Watcher(st, Cfg(), None, probe_app=lambda: True)
    w.llm = None
    sig = w.signals()["clock"]
    assert sig["ok"] is False
    assert "held" in sig["detail"]
