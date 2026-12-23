"""A card number he types never reaches the disk, not even the message log.

PARITY C6, second half: the composer stopped storing it as a fact, but the
chat log row and the FTS index built from it still held the digits, so one
"not stored" message left six rows with the number in the database. The store
boundary redacts what goes into messages, and the scrub script cleans a store
that already has one.
"""
import asyncio
import os
import sqlite3
import sys

from test_core import make_app, run

CARD = "my card number 4111 1111 1111 1111 expires on friday"


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 20,
                               "memory": [{"content": "NOTHING"}] * 8,
                               "quick": [{"content": "ok"}] * 6})


def _send(app, text, mid):
    async def go():
        await app.handle({"text": text, "message_id": mid, "chat_id": 555})
        await asyncio.sleep(0.2)

    run(go())


def _places_with(needle, path):
    """Every table.column in the database holding the needle."""
    con = sqlite3.connect(path)
    out = {}
    for (t,) in con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')"):
        try:
            cols = [c[1] for c in con.execute("PRAGMA table_info(%s)" % t)]
        except sqlite3.OperationalError:
            continue
        for c in cols:
            try:
                n = con.execute(
                    "SELECT COUNT(*) FROM %s WHERE CAST(%s AS TEXT) LIKE ?"
                    % (t, c), ("%%%s%%" % needle,)).fetchone()[0]
            except sqlite3.OperationalError:
                continue
            if n:
                out["%s.%s" % (t, c)] = n
    con.close()
    return out


def test_the_number_is_nowhere_in_the_database(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, CARD, 1)
    path = os.path.join(str(tmp_path), "stick.db")
    srv.stop()
    found = _places_with("4111", path)
    assert found == {}, found


def test_the_chat_history_shows_the_redacted_line(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, CARD, 1)
    rows = [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE role='user' ORDER BY id")]
    assert rows, "nothing was logged"
    assert all("4111" not in r for r in rows), rows
    assert all("[redacted]" in r for r in rows), rows
    srv.stop()


def test_an_ordinary_message_is_logged_as_he_sent_it(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, "the shoot is on friday", 1)
    rows = [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE role='user' ORDER BY id")]
    assert rows and "the shoot is on friday" in rows[0], rows
    srv.stop()


def test_the_scrub_script_cleans_a_store_that_already_has_one(tmp_path):
    # a store written before the boundary redaction: one message row and its
    # index entry carry the number
    db = os.path.join(str(tmp_path), "stick.db")
    con = sqlite3.connect(db)
    con.executescript(
        "CREATE TABLE messages(id INTEGER PRIMARY KEY, session TEXT,"
        " role TEXT, content TEXT, ts REAL);"
        "CREATE VIRTUAL TABLE vault_fts USING fts5(source, ref, text);")
    con.execute("INSERT INTO messages(session, role, content, ts)"
                " VALUES ('chat','user',?,0)", (CARD,))
    con.execute("INSERT INTO vault_fts(source, ref, text)"
                " VALUES ('message','1',?)", (CARD,))
    con.commit()
    con.close()

    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "scripts"))
    import scrub_secret_facts as scrub

    _argv = sys.argv
    sys.argv = ["scrub_secret_facts.py", str(tmp_path)]
    try:
        assert scrub.main() == 1, "the dry run should report a match"
    finally:
        sys.argv = _argv
    assert _places_with("4111", db), "the dry run must not change anything"
    sys.argv = ["scrub_secret_facts.py", str(tmp_path), "--yes"]
    try:
        assert scrub.main() == 0
    finally:
        sys.argv = _argv
    found = _places_with("4111", db)
    assert found == {}, found
    con = sqlite3.connect(db)
    row = con.execute("SELECT content FROM messages WHERE id=1").fetchone()[0]
    fts = con.execute("SELECT text FROM vault_fts").fetchone()[0]
    con.close()
    assert "[redacted]" in row and "[redacted]" in fts, (row, fts)
