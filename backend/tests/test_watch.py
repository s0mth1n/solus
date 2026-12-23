"""The self-monitor: a failure noticed and said once, a recovery said once,
nothing on a healthy tick and nothing on a flap.

Every check here is real (a real lock, a real sqlite file, a real disk) with
two injections: the app-api port probe and the provider states.
"""
import asyncio
import fcntl
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import watch as W


class Store:
    """The kv the watcher persists through, on a real sqlite file."""

    def __init__(self, path):
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, "
                        "v TEXT)")
        self.db.commit()

    def kv_get(self, k, default=""):
        row = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return row[0] if row else default

    def kv_set(self, k, v):
        self.db.execute("INSERT INTO kv (k, v) VALUES (?, ?) "
                        "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
        self.db.commit()


class Cfg:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.app_api = True
        self.app_port = 8791
        self.telegram_enabled = False
        self.quiet_start = 23
        self.quiet_end = 7


class Llm:
    def __init__(self, state="ready"):
        self.state = state

    def provider_states(self):
        return [{"name": "p1", "state": self.state},
                {"name": "p2", "state": "disabled"}]


class Clock:
    def __init__(self, ts):
        self.ts = ts

    def __call__(self):
        return self.ts


class Rig:
    def __init__(self, tmp_path, *, hour=12, state="ready", app=True):
        self.data = str(tmp_path / "data")
        os.makedirs(self.data, exist_ok=True)
        self.db = os.path.join(self.data, "stick.db")
        # the watcher's own kv, on its own file, so breaking the store under
        # test does not take the bookkeeping with it
        self.store = Store(str(tmp_path / "kv.db"))
        _make_store(self.db)
        self.lock = open(os.path.join(self.data, "stick.lock"), "w")
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        open(os.path.join(self.data, "stick.pid"), "w").write(str(os.getpid()))
        self.cfg = Cfg(self.data)
        self.llm = Llm(state)
        self.app_ok = app
        self.clock = Clock(_epoch(hour))
        self.sent = []
        self.w = self._watcher()

    def _watcher(self):
        w = W.Watcher(self.store, self.cfg, self.send, now=self.clock,
                      probe_app=lambda: self.app_ok)
        w.llm = self.llm
        return w

    async def send(self, text):
        self.sent.append(text)

    def tick(self):
        # ITS OWN LOOP (main 12-16). asyncio.run() in any earlier test file
        # leaves the policy with no current loop - 3.10 sets it to None on
        # exit - and get_event_loop() then raises "There is no current event
        # loop" instead of making one. So these tests passed alone and failed
        # when test_health ran before them in the same process, which is a test
        # whose environment is part of its answer. Same fix, same reason, as
        # test_code_exec._tool.
        return asyncio.run(self.w.tick())

    def ticks(self, n):
        return [self.tick() for _ in range(n)]

    def close(self):
        self.lock.close()


def _epoch(hour, day=16):
    import time
    return time.mktime((2026, 12, day, hour, 0, 0, 0, 0, -1))


def _make_store(path):
    if os.path.exists(path):
        os.remove(path)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
    con.commit()
    con.close()


def _break_store(rig):
    with open(rig.db, "wb") as f:
        f.write(b"this is not a database")


def _heal_store(rig):
    _make_store(rig.db)


def test_a_healthy_box_says_nothing(tmp_path):
    rig = Rig(tmp_path)
    try:
        # the first pass only records where things stand
        assert rig.ticks(4) == ["baseline", "unchanged", "unchanged",
                                "unchanged"]
        assert rig.sent == []
    finally:
        rig.close()


def test_a_failure_is_said_once_and_the_recovery_once(tmp_path):
    rig = Rig(tmp_path)
    try:
        rig.ticks(2)                      # a baseline
        _break_store(rig)
        assert rig.tick() == "watching"  # first bad read: not yet believed
        assert rig.sent == []
        assert rig.tick() == "sent"       # second: it holds, so it counts
        assert len(rig.sent) == 1
        line = rig.sent[0]
        assert line.startswith("stick: the store will not open")
        assert "doctor --fix" in line      # the one thing to do
        assert "\n" not in line            # one line
        # and it stays quiet while the state does not change
        assert rig.ticks(4) == ["unchanged"] * 4
        assert len(rig.sent) == 1
        # the recovery is said once too
        _heal_store(rig)
        rig.tick()
        assert rig.tick() == "sent"
        assert len(rig.sent) == 2
        assert rig.sent[1] == "stick: the store opens. Nothing to do."
        assert rig.ticks(3) == ["unchanged"] * 3
        assert len(rig.sent) == 2
    finally:
        rig.close()


def test_a_flap_says_nothing(tmp_path):
    rig = Rig(tmp_path)
    try:
        rig.ticks(2)
        for _ in range(3):
            _break_store(rig)
            rig.tick()                    # one bad read
            _heal_store(rig)
            rig.tick()                    # then fine: the candidate resets
        assert rig.sent == []
    finally:
        rig.close()


def test_quiet_hours_hold_a_degraded_line_but_never_a_serve_one(tmp_path):
    rig = Rig(tmp_path, hour=2)
    try:
        rig.cfg.quiet_start, rig.cfg.quiet_end = 23, 7
        assert rig.tick() == "baseline"      # healthy, in quiet hours
        # degraded: the disk. Held, not sent.
        rig.w.signals = lambda: {
            "disk": {"ok": False, "level": "degraded", "detail": "12 MB free"}}
        assert rig.tick() == "watching"
        assert rig.tick() == "held"
        assert rig.sent == []
        # morning: the held line goes out, once
        rig.clock.ts = _epoch(8)
        assert rig.tick() == "sent"
        assert rig.sent == ["stick: 12 MB free - free space under "
                           "/var/lib/stick: `journalctl --vacuum-size=50M` "
                           "and clear old files in data/out."]
        assert rig.tick() == "unchanged"
        assert len(rig.sent) == 1
        # serve level ignores quiet hours
        rig.w.signals = lambda: {
            "store": {"ok": False, "level": "serve",
                      "detail": "the store will not open (X)"}}
        rig.clock.ts = _epoch(3)
        rig.tick()
        assert rig.tick() == "sent"
        assert rig.sent[1].startswith("stick: the store will not open")
    finally:
        rig.close()


def test_a_check_that_cannot_run_is_not_healthy(tmp_path):
    rig = Rig(tmp_path)
    try:
        assert rig.tick() == "baseline"

        def boom():
            raise RuntimeError("probe died")
        rig.w._probe_app = boom
        rig.ticks(2)
        assert len(rig.sent) == 1
        # THE LINE NAMES THE CAUSE, NOT THE CLASS (main 12-16): this pinned
        # "(RuntimeError)", which is the class name the fix removes from every
        # sentence a person reads. The exception's own words are the fact the
        # line has to carry, so the pin is on those.
        assert "the channel check could not run (probe died)" in rig.sent[0]
    finally:
        rig.close()


def test_every_provider_down_for_a_stretch(tmp_path):
    rig = Rig(tmp_path, state="cooldown")
    try:
        rig.ticks(2)                       # starts the clock, not a message
        assert rig.sent == []
        rig.clock.ts += 31 * 60
        rig.tick()
        assert rig.tick() == "sent"
        assert "all 1 providers are unusable (31m)" in rig.sent[0]
        assert "rotate a key" in rig.sent[0]
        # one provider comes back: one recovery line
        rig.llm.state = "ready"
        rig.tick()
        assert rig.tick() == "sent"
        assert "providers ready. Nothing to do." in rig.sent[1]
    finally:
        rig.close()


def test_a_broken_audit_chain_is_reported(tmp_path):
    rig = Rig(tmp_path)
    try:
        assert rig.tick() == "baseline"     # no audit table yet: a skip
        con = sqlite3.connect(rig.db)
        con.executescript("""
            CREATE TABLE audit (id INTEGER PRIMARY KEY, actor TEXT,
                                action TEXT, hash TEXT, prev_hash TEXT);
            INSERT INTO audit VALUES (1,'a','x','h1','');
            INSERT INTO audit VALUES (2,'a','y','h2','WRONG');
            INSERT INTO audit VALUES (3,'a','z','h3','h2');
        """)
        con.commit()
        con.close()
        rig.ticks(2)
        assert len(rig.sent) == 1
        assert "the audit chain breaks at 1 row(s), first id 2" in rig.sent[0]
        assert "keep the log as evidence" in rig.sent[0].lower()
    finally:
        rig.close()


def test_a_restart_does_not_re_say_what_it_already_said(tmp_path):
    rig = Rig(tmp_path)
    try:
        rig.ticks(2)
        _break_store(rig)
        rig.ticks(2)
        assert len(rig.sent) == 1
        # a new process: same kv, same broken store
        rig.w = rig._watcher()
        assert rig.ticks(3) == ["unchanged"] * 3
        assert len(rig.sent) == 1
    finally:
        rig.close()


def test_chain_state_speaks_for_all_four_cases(tmp_path):
    db = str(tmp_path / "x.db")
    assert W.chain_state(db)[0] == "skip"          # no db yet
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
    con.commit()
    con.close()
    assert W.chain_state(db)[0] == "skip"          # a build with no chain
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE audit (id INTEGER PRIMARY KEY, hash TEXT, prev_hash TEXT);
        INSERT INTO audit VALUES (1,'h1','');
        INSERT INTO audit VALUES (2,'h2','h1');
    """)
    con.commit()
    con.close()
    assert W.chain_state(db)[0] == "ok"
    open(db, "wb").write(b"not a database")
    assert W.chain_state(db)[0] == "unknown"       # cannot run: not healthy
