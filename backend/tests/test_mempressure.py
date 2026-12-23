"""Memory pressure: the box stops taking work before the kernel kills it.

The limit used here is the process's own (RLIMIT_AS), so a test can impose
one, and the reading is the process's real resident memory from /proc.
"""
import os
import resource
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import mempressure as M


class Store:
    def __init__(self):
        self.kv = {}

    def kv_get(self, k, default=""):
        return self.kv.get(k, default)

    def kv_set(self, k, v):
        self.kv[k] = v


class Cfg:
    mem_pause_percent = 85
    mem_resume_percent = 70


def _reading(pct, limit=512, rss=None):
    return {"ok": True, "limit_mb": limit, "limit_from": "test",
            "rss_mb": rss if rss is not None else int(limit * pct / 100),
            "used_percent": pct, "available_mb": 1000}


def test_the_limit_is_the_boxes_not_a_guess():
    lim, where = M.limit_mb()
    assert lim > 0
    assert where in ("address-space cap", "cgroup memory.max", "MemTotal")
    m = M.measure()
    assert m["ok"] is True
    assert m["limit_mb"] == lim and m["limit_from"] == where
    assert m["rss_mb"] > 0
    assert m["used_percent"] is not None


def test_it_pauses_at_the_high_mark_and_resumes_below_the_low_one():
    assert M.decide(_reading(50), 85, 70, M.OK) == M.OK
    assert M.decide(_reading(80), 85, 70, M.OK) == M.TIGHT
    assert M.decide(_reading(86), 85, 70, M.OK) == M.PAUSED
    # hysteresis: while paused, 80% is not enough to resume
    assert M.decide(_reading(80), 85, 70, M.PAUSED) == M.PAUSED
    assert M.decide(_reading(69), 85, 70, M.PAUSED) == M.OK


def test_a_reading_that_cannot_be_taken_keeps_the_state():
    bad = {"ok": False, "used_percent": None}
    assert M.decide(bad, 85, 70, M.PAUSED) == M.PAUSED
    assert M.decide(bad, 85, 70, M.OK) == M.OK


def test_it_refuses_new_work_and_says_why():
    g = M.Guard(Store(), Cfg())
    g.sample = lambda: (M.PAUSED, _reading(90), "")
    ok, why = g.allows("a new job")
    assert ok is False
    assert "memory is tight" in why and "90" in why
    assert "a new job" in why
    assert "a new job" in g.held
    # and it is not refused twice in the held list
    g.allows("a new job")
    assert g.held.count("a new job") == 1


def test_it_allows_work_when_there_is_room():
    g = M.Guard(Store(), Cfg())
    g.sample = lambda: (M.OK, _reading(40), "")
    ok, why = g.allows("a new job")
    assert ok is True and why == ""


def test_the_line_names_what_is_paused_and_the_resume_mark():
    line = M.line(M.PAUSED, _reading(90), ["a new job"], 85, 70)
    assert line.startswith("memory: 90%")
    assert "paused: a new job" in line
    assert "under 70%" in line
    assert "resumes on its own" in line
    assert "\n" not in line
    assert "fine" in M.line(M.OK, _reading(40), [], 85, 70)


def test_the_state_is_remembered_across_a_restart():
    store = Store()
    g = M.Guard(store, Cfg())
    g.sample = lambda: (M.PAUSED, _reading(90), "")
    g.allows("a new job")
    assert store.kv.get("mempressure_state") == M.PAUSED
    again = M.Guard(store, Cfg())     # a new process reading the same kv
    assert again.state == M.PAUSED


def test_under_an_imposed_cap_the_limit_is_the_cap(monkeypatch):
    """The whole point: on a box with a cap, the cap is the limit."""
    soft = 300 * 1024 * 1024
    monkeypatch.setattr(resource, "getrlimit",
                        lambda which: (soft, soft))
    lim, where = M.limit_mb()
    assert lim == 300 and where == "address-space cap"


def test_the_watch_carries_the_memory_state(tmp_path):
    from stick import watch as W

    class C:
        data_dir = str(tmp_path)
        app_api = True
        app_port = 9
        telegram_enabled = False
        quiet_start = 23
        quiet_end = 7
        mem_pause_percent = 1        # everything is over this
        mem_resume_percent = 0

    class S:
        def kv_get(self, k, default=""):
            return default

        def kv_set(self, k, v):
            pass

    w = W.Watcher(S(), C(), None, probe_app=lambda: True)
    w.llm = None
    sig = w.signals()["memory"]
    assert sig["ok"] is False
    assert "paused" in sig["detail"]
