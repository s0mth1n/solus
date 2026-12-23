"""The pulse asks about kept WALs, so an orphan is never silent for long.

On the box two orphans were written in a row (20:14:07 and 20:22:46) and
neither had a log line nor a record: the store copies the bytes before it
reconnects and the process did not live to say so. health reads the directory
and would name them, but health runs when somebody asks. The pulse runs every
20 s whether or not anyone is looking, so the pulse is where the question has
to be asked (main 12-19).
"""
import asyncio
import inspect
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import agent as agent_mod
from stick import health


class _FakeStore:
    def __init__(self, data_dir):
        self.data_dir = data_dir


class _FakeAgent:
    """Only what the check touches: the store, a trace, and a way to speak."""

    def __init__(self, data_dir):
        self.store = _FakeStore(data_dir)
        self.traced = []
        self.said = []

    def trace(self, kind, **kw):
        self.traced.append((kind, kw))

    async def _poll_say(self, text, **kw):
        self.said.append(text)


def _incident(data_dir, ts):
    """What the store itself recorded, in the kv table the readers use."""
    import json as _json
    import sqlite3
    con = sqlite3.connect(os.path.join(data_dir, "stick.db"))
    con.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
    con.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?,?)",
                ("store_orphan_last", _json.dumps({"ts": ts})))
    con.commit()
    con.close()


def _orphan(data_dir, name, size=1355512, sidecar=False):
    d = os.path.join(data_dir, "orphans")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    with open(p, "wb") as fh:
        fh.write(b"x" * size)
    if sidecar:
        with open(p + ".json", "w", encoding="utf-8") as fh:
            fh.write('{"pid": 503060, "bytes": %d}' % size)
    return p


def _run(fake):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(
        agent_mod.Stick._orphan_dir_check(fake))


def test_a_kept_wal_with_no_record_is_said_once(tmp_path):
    d = str(tmp_path)
    _orphan(d, "stick.db-wal.20261218-201407-503060")
    fake = _FakeAgent(d)
    fresh = _run(fake)
    assert len(fresh) == 1, fresh
    kinds = [k for k, _ in fake.traced]
    assert "store_orphan_unannounced" in kinds, kinds
    line = fake.said[0]
    assert "stick.db-wal.20261218-201407-503060" in line
    assert "1355512 bytes" in line
    assert "not in the database" in line
    # the second pulse is silent: a drumbeat every 20 s is not an announcement
    fake.said.clear()
    assert _run(fake) == []
    assert fake.said == []


def test_a_new_orphan_is_said_even_after_an_old_one_was(tmp_path):
    d = str(tmp_path)
    _orphan(d, "stick.db-wal.20261218-201407-503060")
    fake = _FakeAgent(d)
    _run(fake)
    fake.said.clear()
    _orphan(d, "stick.db-wal.20261218-202246-503060")
    fresh = _run(fake)
    assert [r["file"] for r in fresh] == [
        "stick.db-wal.20261218-202246-503060"], fresh
    assert fake.said, "a new orphan was kept and nothing was said"


def test_a_recorded_orphan_is_not_said(tmp_path):
    d = str(tmp_path)
    _incident(d, 2_000_000_000)          # the store recorded it, after the file
    _orphan(d, "stick.db-wal.20261218-203000-503060", sidecar=True)
    fake = _FakeAgent(d)
    assert _run(fake) == []
    assert fake.said == [], "a recorded orphan is not an unannounced one"


def test_an_empty_directory_says_nothing(tmp_path):
    fake = _FakeAgent(str(tmp_path))
    assert _run(fake) == []
    assert fake.said == [] and fake.traced == []


def test_the_pulse_actually_asks():
    """The check is worth nothing if the loop that runs every 20 s does not
    call it. Red by removal: take the call out of _alive_loop and this fails."""
    src = inspect.getsource(agent_mod.Stick._alive_loop)
    assert "_orphan_dir_check" in src, (
        "the alive loop does not ask about kept WALs, so an orphan is silent "
        "until somebody happens to run health")


def test_the_two_readers_agree(tmp_path):
    d = str(tmp_path)
    _incident(d, 2_000_000_000)
    _orphan(d, "stick.db-wal.20261218-201407-503060")
    _orphan(d, "stick.db-wal.20261218-203000-503060", sidecar=True)
    assert [r["file"] for r in health.orphans_unannounced(d)] == [
        "stick.db-wal.20261218-201407-503060"]
