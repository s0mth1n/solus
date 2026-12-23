"""The rehearsal's probes read a copy of an install's store, never the live
file: a reader on the live store can reset its shared memory under an app
that lost its lock, and the app dies with SIGBUS (upgrade rehearsal, main CI
5 of 22 runs, on a revision from before the #282 fix)."""
import os
import sqlite3

from stick import rehearsal


def test_every_probe_reads_a_copy(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    live = str(data / "stick.db")
    con = sqlite3.connect(live)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT)")
    con.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, role TEXT,"
                " content TEXT)")
    con.execute("CREATE TABLE memory(id INTEGER PRIMARY KEY)")
    con.execute("INSERT INTO kv VALUES ('tg_last_poll', '1700000000.5')")
    con.execute("INSERT INTO messages(role, content) VALUES ('user', 'hi')")
    con.execute("PRAGMA user_version=7")
    con.commit()                       # left open, like a running app

    opened = []
    real = sqlite3.connect

    def spy(target, *a, **k):
        opened.append(str(target))
        return real(target, *a, **k)
    monkeypatch.setattr(rehearsal.sqlite3, "connect", spy)

    assert rehearsal._poll_stamp(str(data)) == 1700000000.5
    assert rehearsal._count(str(data), "SELECT count(*) FROM messages") == 1
    assert rehearsal._schema(str(data)) == 7
    touched = [p for p in opened if p.replace("file:", "").split("?")[0]
               == live]
    assert not touched, opened
    con.close()
