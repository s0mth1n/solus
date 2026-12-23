"""The box filling up: the measurement, the line, what can be reclaimed, the
boot warning, and the rule that it never deletes anything.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import diskguard as D


def _data(tmp_path, *, db_mb=1, backups=0, out=0, logs=0, archive=0):
    d = tmp_path / "data"
    d.mkdir()
    with open(d / "stick.db", "wb") as f:
        f.write(b"x" * (db_mb * 1024 * 1024))
    for sub, count in (("backups", backups), ("out", out),
                       ("archive", archive)):
        if count:
            (d / sub).mkdir()
            for i in range(count):
                with open(d / sub / f"f{i}.bin", "wb") as f:
                    f.write(b"y" * 1024 * 1024)
    if logs:
        with open(d / "log.jsonl", "wb") as f:
            f.write(b"z" * (logs * 1024 * 1024))
    return str(d)


class Store:
    def __init__(self):
        self.kv = {}

    def kv_get(self, k, default=""):
        return self.kv.get(k, default)

    def kv_set(self, k, v):
        self.kv[k] = v


def test_the_breakdown_is_measured_not_guessed(tmp_path):
    d = _data(tmp_path, db_mb=3, backups=2, out=1, logs=1, archive=1)
    m = D.measure(d)
    assert m["ok"] is True
    assert m["parts"]["database"] == 3
    assert m["parts"]["backups"] == 2
    assert m["parts"]["out"] == 1
    assert m["parts"]["logs"] == 1
    assert m["parts"]["archive"] == 1
    assert m["total_mb"] >= 8
    assert m["biggest"] == "database"
    assert m["free_mb"] is not None and m["used_percent"] is not None


def test_the_line_names_every_part_and_what_can_go(tmp_path):
    d = _data(tmp_path, db_mb=3, backups=2, out=1, logs=1)
    m = D.measure(d)
    line = D.line(m, 85)
    assert line.startswith("disk: ")
    for part in ("database 3 MB", "backups 2 MB", "out 1 MB", "logs 1 MB"):
        assert part in line
    assert "can go:" in line and "old backups" in line
    assert "cannot:" in line and "the database" in line
    assert "Warn threshold 85%" in line
    assert "\n" not in line


def test_it_never_deletes_anything(tmp_path):
    d = _data(tmp_path, db_mb=1, backups=3)
    before = sorted(os.listdir(os.path.join(d, "backups")))
    m = D.measure(d)
    D.line(m, 1)                 # a threshold everything is over
    D.reclaimable(m)
    D.boot_line(Store(), d, 1)
    after = sorted(os.listdir(os.path.join(d, "backups")))
    assert after == before
    assert os.path.exists(os.path.join(d, "stick.db"))


def test_the_threshold_is_his(tmp_path):
    d = _data(tmp_path, db_mb=1)
    m = D.measure(d)
    # the same box is over a 1% threshold and under a 100% one
    assert D.over(m, 1) is True
    assert D.over(m, 99) is False


def test_a_check_that_cannot_measure_is_not_healthy(tmp_path):
    missing = str(tmp_path / "nope")
    m = D.measure(missing)
    assert m["ok"] is False
    assert m["error"]
    line = D.line(m)
    assert "cannot measure" in line
    assert "not a healthy reading" in line
    # and it is never treated as over, which would be a false alarm
    assert D.over(m, 85) is False


def test_reclaimable_separates_safe_from_not(tmp_path):
    d = _data(tmp_path, db_mb=2, backups=2, out=1, logs=1, archive=1)
    rows = {r["what"]: r for r in D.reclaimable(D.measure(d))}
    assert rows["old backups"]["safe"] is True
    assert rows["job output files"]["safe"] is True
    assert rows["rotated logs"]["safe"] is True
    assert rows["an exported archive"]["safe"] is False
    assert rows["the database"]["safe"] is False
    for r in rows.values():
        assert r["how"], "every row says how"


def test_a_box_already_over_says_so_once_at_boot(tmp_path):
    d = _data(tmp_path, db_mb=1)
    store = Store()
    first = D.boot_line(store, d, 1)          # over a 1% threshold
    assert first.startswith("disk: ")
    assert D.boot_line(store, d, 1) == ""     # a restart does not repeat it
    # with plenty of room it says nothing at all
    assert D.boot_line(Store(), d, 99) == ""


def test_it_says_nothing_when_there_is_room(tmp_path):
    d = _data(tmp_path, db_mb=1)
    m = D.measure(d)
    assert D.over(m, 99) is False
    assert D.boot_line(Store(), d, 99) == ""


def test_the_watch_uses_the_breakdown_and_the_settable_threshold(tmp_path):
    from stick import watch as W

    d = _data(tmp_path, db_mb=2, backups=1)

    class Cfg:
        data_dir = d
        app_api = True
        app_port = 9
        telegram_enabled = False
        quiet_start = 23
        quiet_end = 7
        disk_warn_percent = 1        # everything is over this

    class St:
        def kv_get(self, k, default=""):
            return default

        def kv_set(self, k, v):
            pass

    w = W.Watcher(St(), Cfg(), None, probe_app=lambda: True)
    w.llm = None
    sigs = w.signals()
    assert sigs["disk"]["ok"] is False
    assert "database 2 MB" in sigs["disk"]["detail"]
    assert "can go:" in sigs["disk"]["detail"]
    # the same box with a sane threshold is fine
    Cfg.disk_warn_percent = 99
    assert W.Watcher(St(), Cfg(), None, probe_app=lambda: True
                     ).signals()["disk"]["ok"] is True
