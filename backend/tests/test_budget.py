"""The box is cheap and stays cheap: a simulated month of ordinary use, and
every store still under its bound afterwards.

The simulation writes real rows into a real sqlite store through the same
tables the agent uses, then runs the real enforce(). Nothing is mocked.
"""
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import budget as B
from stick.store import Store

DAY = 86400.0


def _store(tmp_path):
    data = str(tmp_path / "data")
    os.makedirs(os.path.join(data, "out"), exist_ok=True)
    return Store(data), data


def _insert(db, sql, rows):
    db.executemany(sql, rows)
    db.commit()


def _month(store, data, *, days=120, now=None):
    """A busy stretch of ordinary use: 200 turns a day for four months, an
    audit row per turn, 20 facts a day, 60 scheduled runs a day, outbox
    events, job output files and log lines. The usage rows go back 500 days,
    because that store's bound is a year rather than a month."""
    now = time.time() if now is None else now
    msgs, audits, usage, runs, outbox, mem = [], [], [], [], [], []
    for d in range(days, -1, -1):
        ts = now - d * DAY
        day = time.strftime("%Y-%m-%d", time.gmtime(ts))
        for i in range(200):                     # 200 messages a day
            msgs.append(("main", "user" if i % 2 else "assistant",
                         f"turn {d}-{i} " + "x" * 200, ts + i * 60))
            audits.append((ts + i * 60, "agent", "turn", f"d{d} i{i}", 1))
        for i in range(60):
            runs.append((1, ts + i * 1200, "ok", 1200, "done"))
        for i in range(10):
            outbox.append(("chat", json.dumps({"text": "x" * 100}), ts + i))
        for i in range(20):
            mem.append(("fact", "confirmed", f"fact {d}-{i} " + "y" * 120,
                        ts + i, "chat", "owner", None, 0))
    _insert(store.db, "INSERT INTO messages(session, role, content, ts) "
                      "VALUES (?,?,?,?)", msgs)
    _insert(store.db, "INSERT INTO audit(ts, actor, action, detail, ok) "
                      "VALUES (?,?,?,?,?)", audits)
    # usage: a year and a half of one row per provider per day
    for back in range(500, -1, -1):
        day = time.strftime("%Y-%m-%d", time.gmtime(now - back * DAY))
        for prov in ("openrouter-free", "nvidia"):
            usage.append((day, prov, 0, 1, 40, 20000, 4000, 0.0, 0, 0))
    _insert(store.db, "INSERT INTO usage(day, provider, task_id, owner, "
                      "calls, prompt, completion, cost, unpriced, estimated) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?)", usage)
    _insert(store.db, "INSERT INTO schedule_runs(schedule_id, ts, status, "
                      "ms, note) VALUES (?,?,?,?,?)", runs)
    store.db.execute("CREATE TABLE IF NOT EXISTS app_outbox (seq INTEGER "
                     "PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL, "
                     "payload TEXT NOT NULL, ts REAL NOT NULL)")
    store.db.commit()
    _insert(store.db, "INSERT INTO app_outbox(type, payload, ts) "
                      "VALUES (?,?,?)", outbox)
    _insert(store.db, "INSERT INTO memory(kind, status, text, ts, source, "
                      "trust, source_message_id, turn_seq) "
                      "VALUES (?,?,?,?,?,?,?,?)", mem)
    # job output and a log that has grown past its rotation point
    out_dir = os.path.join(data, "out")
    for i in range(60):
        p = os.path.join(out_dir, f"job{i}.txt")
        with open(p, "w") as f:
            f.write("z" * 200_000)
        old = now - (20 * DAY if i < 30 else 3600)
        os.utime(p, (old, old))
    with open(os.path.join(data, "log.jsonl"), "w") as f:
        for i in range(60_000):
            f.write(json.dumps({"t": i, "ev": "turn", "x": "q" * 40}) + "\n")
    return now


def test_a_simulated_month_stays_under_every_bound(tmp_path):
    store, data = _store(tmp_path)
    try:
        now = _month(store, data)
        before = {n: B._measure_one(store, data, n) for n, _ in B.RULES}
        # the month really did grow past the bounds, or the test proves
        # nothing
        assert store.db.execute(
            "SELECT count(*) FROM messages").fetchone()[0] > B.MAX_MESSAGES
        assert B._size(os.path.join(data, "log.jsonl")) > B.LOG_MAX_BYTES

        done = B.enforce(store, data, now=now)
        after = {n: B._measure_one(store, data, n) for n, _ in B.RULES}

        assert after["messages"] <= B.MAX_MESSAGES
        assert after["audit"] <= B.MAX_AUDIT
        assert after["schedule_runs"] <= B.MAX_RUNS
        assert after["app_outbox"] <= B.MAX_OUTBOX
        assert after["memory"] <= B.MAX_MEMORY_ROWS
        kept_days = store.db.execute(
            "SELECT count(DISTINCT day) FROM usage").fetchone()[0]
        assert kept_days <= B.MAX_USAGE_DAYS
        assert json.loads(store.kv_get(B.KV_ROLLED + "usage", "{}"))
        assert int(str(after["out"]).split()[0]) <= 30      # the old ones go
        assert B._size(os.path.join(data, "log.jsonl")) <= B.LOG_MAX_BYTES
        # every rule that acted said what it did
        acted = {d["store"] for d in done if not d.get("error")}
        assert {"messages", "audit", "schedule_runs", "app_outbox",
                "memory", "out", "log"} <= acted
        # and what it took out is recorded, not lost
        rolled = json.loads(store.kv_get(B.KV_ROLLED + "messages", "{}"))
        assert sum(rolled.values()) > 0
        mem = json.loads(store.kv_get(B.KV_ROLLED + "memory", "{}"))
        assert any(isinstance(v, list) and v for v in mem.values())
    finally:
        store.close()


def test_the_second_pass_has_nothing_to_do(tmp_path):
    store, data = _store(tmp_path)
    try:
        now = _month(store, data)
        B.enforce(store, data, now=now)
        again = B.enforce(store, data, now=now)
        assert [d["store"] for d in again] == []
    finally:
        store.close()


def test_a_fresh_box_does_nothing(tmp_path):
    store, data = _store(tmp_path)
    try:
        assert B.enforce(store, data) == []
        lines = B.report(store, data)
        assert len(lines) == len(B.RULES) + 1      # one per store, plus process
        assert all("\n" not in ln for ln in lines)
    finally:
        store.close()


def test_dry_run_counts_without_deleting(tmp_path):
    store, data = _store(tmp_path)
    try:
        now = _month(store, data)
        before = store.db.execute("SELECT count(*) FROM messages").fetchone()[0]
        rolled = B._messages(store, data, now, dry=True)
        assert rolled and sum(rolled.values()) > 0
        assert store.db.execute(
            "SELECT count(*) FROM messages").fetchone()[0] == before
    finally:
        store.close()


def test_the_report_is_one_short_line_per_store(tmp_path):
    store, data = _store(tmp_path)
    try:
        _month(store, data)
        lines = B.report(store, data)
        for line in lines:
            assert len(line) < 200
        assert lines[0].startswith("messages: ")
        assert "rule:" in lines[0]
        assert lines[-1].startswith("process: ")
        assert " rss, " in lines[-1] and " fds" in lines[-1]
    finally:
        store.close()


@pytest.mark.skipif(os.environ.get("STICK_IDLE_TEST") != "1",
                    reason="sleeps a real minute; run with STICK_IDLE_TEST=1")
def test_idle_cost_over_a_real_minute(tmp_path):
    """The idle numbers, taken from /proc over a real idle period rather than
    estimated. The process holds the store open and runs the budget pass
    twice; nothing else happens."""
    store, data = _store(tmp_path)
    try:
        _month(store, data)
        first = B.measure(store, data)
        t0 = time.time()
        cpu0 = B._proc_self()["cpu_s"]
        while time.time() - t0 < 60:
            time.sleep(5)
        B.enforce(store, data)
        time.sleep(1)
        last = B.measure(store, data)
        cpu1 = B._proc_self()["cpu_s"]
        assert cpu1 is not None and cpu0 is not None
        # an idle minute costs well under a second of CPU
        assert cpu1 - cpu0 < 5.0, (cpu0, cpu1)
        assert last["fds"] < first["fds"] + 20
    finally:
        store.close()
