"""A card number he types is not on disk, in any table.

The store boundary already redacts messages.content, and the turn ledger was
added without it: turns.text held "my card number 4111 1111 1111 1111 expires
on friday" verbatim, which is the same defect the messages boundary fixed,
one table over (main 12-16).

What a turn loses by being redacted, stated rather than discovered: the ledger
is read in two places - the "I restarted while I was working on ..." line and
the replay match that stops a restart answering twice - and both now see
"[card number]" where the digits were. The notice names the ask, not the
secret, which is the right way round.

The test scans every table and every column rather than turns.text alone: the
point is that the digits are nowhere, not that one column was fixed.
"""

import asyncio

from test_core import make_app, run

CARD = "4111 1111 1111 1111"


def _every_cell_holding(app, needle: str) -> list:
    found = []
    db = app.store.db
    tables = [r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")]
    for table in tables:
        try:
            cols = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
        except Exception:       # noqa: BLE001 - a shadow table that refuses
            continue
        for col in cols:
            try:
                rows = db.execute(
                    f"SELECT {col} FROM {table} WHERE CAST({col} AS TEXT)"
                    " LIKE ?", (f"%{needle}%",)).fetchall()
            except Exception:   # noqa: BLE001
                continue
            if rows:
                found.append((table, col, len(rows)))
    return found


def test_a_card_number_he_types_is_in_no_table(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "Noted."}],
                                   "memory": [{"content": "NOTHING"}],
                                   "supersede": []})
    app.cfg.burst_debounce = 0.0

    async def go():
        try:
            await app.handle({"text": f"my card number {CARD} expires on friday",
                              "message_id": 1, "chat_id": 555})
        except BaseException:       # noqa: BLE001 - the refusal is not the point
            pass
        await asyncio.sleep(0.3)

    try:
        run(asyncio.wait_for(go(), timeout=25))
    finally:
        srv.stop()
    rows = app.store.db.execute("SELECT text FROM turns").fetchall()
    assert rows, "no turn row was written, so this proves nothing"
    hits = _every_cell_holding(app, CARD)
    assert hits == [], hits
    digits = CARD.replace(" ", "")
    assert _every_cell_holding(app, digits) == []
