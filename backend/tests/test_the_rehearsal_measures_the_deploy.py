"""#398: two rehearsal checks were red on a deploy that was not broken.

The deploy rehearsal's step 5 and step 7 were red on `9ee4fe4a` and on #331's
run, green on main's own run, and neither line said whether the deploy had
broken or the check had. Both were the check:

  * step 5 waited 45s for a fresh poll stamp and called the poller wedged
    without one, while one hung read costs 50s (45s read timeout plus a 5s
    backoff) and a turn blocks the poll loop for as long as it runs. The app's
    own rule - health.POLL_DEAF_S and agent.Solus.POLL_STALL_S, both 150s - is
    the only defensible line, and the rehearsal was drawing a tighter one.

  * step 7 ANDed "the reply text is in some row" with "the row count did not
    change" and printed "9 rows, same as before" whatever had happened. The
    `messages` table also holds the app's own boot lines, so a boot that said
    something new changed the count with nothing lost; and a red could not say
    which half it was, though rows gone across a reboot is real data loss and
    a missing reply is a store-path question.

These cases pin the corrected verdicts: the window is the product's own, a
wedged poller still fails, a live turn still excuses a quiet one, and the
reboot check names which half failed while a boot line is not a loss.
"""
import json
import sqlite3
import threading
import time

from stick import rehearsal, smoke


# ---------------------------------------------------- the poller's own limit
def test_the_poll_limit_is_the_products_own_rule():
    """Pinned to the app's two rules so neither can drift back to 45s."""
    from stick import health
    from stick.agent import Stick
    assert rehearsal.POLL_DEAF_LIMIT_S == health.POLL_DEAF_S
    assert rehearsal.POLL_DEAF_LIMIT_S == Stick.POLL_STALL_S
    assert rehearsal.POLL_STAMP_WAIT_S == rehearsal.POLL_DEAF_LIMIT_S
    assert rehearsal.POLL_AGE_LIMIT_S == rehearsal.POLL_DEAF_LIMIT_S


def test_the_window_outlasts_one_hung_read_and_its_backoff():
    """45s did not: a poll behind one hung read stamps at 51s (measured)."""
    assert rehearsal.POLL_STAMP_WAIT_S > 45 + 5


# ------------------------------------------------------- the stamp verdict
def _store_with_stamp(tmp_path, stamp):
    path = tmp_path / "solus.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO kv(k, v) VALUES ('tg_last_poll', ?)",
                 (str(stamp),))
    conn.commit()
    conn.close()
    return str(tmp_path)


def _log(tmp_path, *lines):
    path = tmp_path / "agent-1.log"
    out = []
    for ln in lines:
        out.append((json.dumps(ln) if isinstance(ln, dict) else str(ln))
                   + "\n")
    path.write_text("".join(out))
    return str(path)


def _turn(mid=41):
    return {"ts": time.time(), "event": "turn_path", "path": "chat",
            "lane": "front", "mid": mid}


def test_a_stamp_that_moves_passes_the_check(tmp_path):
    d = _store_with_stamp(tmp_path, 100.0)
    log = _log(tmp_path, "solus up")

    def _move():
        time.sleep(1.0)
        conn = sqlite3.connect(str(tmp_path / "solus.db"), timeout=10)
        conn.execute("UPDATE kv SET v='140' WHERE k='tg_last_poll'")
        conn.commit()
        conn.close()

    threading.Thread(target=_move, daemon=True).start()
    ok, _busy, why = rehearsal._poll_round_trip(d, log, 100.0,
                                                  seconds=20.0)
    assert ok, why
    assert "140" in why


def test_a_wedged_poller_fails_the_check(tmp_path):
    """RED the way it should be red: nothing moves and nothing explains it."""
    d = _store_with_stamp(tmp_path, 100.0)
    log = _log(tmp_path, "solus up", _turn(), {"event": "turn_end", "mid": 41})
    ok, busy, why = rehearsal._poll_round_trip(d, log, 100.0,
                                                 seconds=1.5)
    assert not ok and busy is False, why
    assert "wedged" in why and "no turn" in why, why


def test_a_live_turn_excuses_a_quiet_poller(tmp_path):
    """GREEN with a turn open: the poll loop and the turn are one loop."""
    d = _store_with_stamp(tmp_path, 100.0)
    log = _log(tmp_path, "solus up", _turn())
    ok, busy, why = rehearsal._poll_round_trip(d, log, 100.0,
                                                 seconds=1.5)
    assert ok and busy is True, why
    assert "turn" in why


# ----------------------------------------------------- the reboot verdict
def _store_with_rows(tmp_path, rows):
    path = tmp_path / "solus.db"
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " session TEXT NOT NULL, role TEXT NOT NULL,"
        " content TEXT NOT NULL, ts REAL NOT NULL, msg_id INTEGER)")
    for role, content in rows:
        conn.execute(
            "INSERT INTO messages(session, role, content, ts) "
            "VALUES ('chat',?,?,?)", (role, content, time.time()))
    conn.commit()
    conn.close()
    return str(tmp_path)


def _add_row(tmp_path, role, content):
    conn = sqlite3.connect(str(tmp_path / "solus.db"))
    conn.execute(
        "INSERT INTO messages(session, role, content, ts) "
        "VALUES ('chat',?,?,?)", (role, content, time.time()))
    conn.commit()
    conn.close()


BOOT_LINE = ("backup: none has been taken yet - the weekly job makes the "
             "first one")
CONVERSATION = [("user", "ping"), ("assistant", smoke.REPLY),
                ("user", "still there?"), ("assistant", smoke.REPLY)]


def test_the_id_is_part_of_the_row(tmp_path):
    """The comparison is by identity, so the reader has to carry it."""
    d = _store_with_rows(tmp_path, CONVERSATION)
    rows = rehearsal._messages(d)
    assert len(rows) == len(CONVERSATION)
    assert [r[0] for r in rows] == [1, 2, 3, 4]
    assert rows[1][1] == "assistant" and smoke.REPLY in rows[1][2]


def test_a_reboot_that_kept_everything_is_green(tmp_path):
    d = _store_with_rows(tmp_path, CONVERSATION)
    before = rehearsal._messages(d)
    ok, why = rehearsal._survival(before, rehearsal._messages(d))
    assert ok, why
    assert "kept" in why


def test_a_boot_line_added_after_the_reboot_is_not_a_loss(tmp_path):
    """THE FALSE RED #398 COULD HAVE BEEN: the count moved, nothing was lost.

    The app writes its own boot lines into `messages` (on a fresh install the
    backup notice is row 1), so the reboot can add a row. Counting rows called
    that data loss; comparing rows does not.
    """
    d = _store_with_rows(tmp_path, [("assistant", BOOT_LINE)] + CONVERSATION)
    before = rehearsal._messages(d)
    _add_row(tmp_path, "assistant", BOOT_LINE)
    after = rehearsal._messages(d)
    assert len(after) == len(before) + 1          # the old check's red
    ok, why = rehearsal._survival(before, after)
    assert ok, why
    assert "added" in why and "not a loss" in why


def test_rows_that_are_gone_are_named_as_lost(tmp_path):
    d = _store_with_rows(tmp_path, CONVERSATION)
    before = rehearsal._messages(d)
    conn = sqlite3.connect(str(tmp_path / "solus.db"))
    conn.execute("DELETE FROM messages WHERE id IN (3, 4)")
    conn.commit()
    conn.close()
    ok, why = rehearsal._survival(before, rehearsal._messages(d))
    assert not ok, why
    assert "rows are gone" in why and "3, 4" in why, why


def test_every_row_kept_and_the_reply_missing_names_the_other_half(tmp_path):
    """Not data loss: the answer is not in the column this check reads."""
    rows = [("user", "ping"), ("assistant", "something else entirely")]
    d = _store_with_rows(tmp_path, rows)
    before = rehearsal._messages(d)
    ok, why = rehearsal._survival(before, rehearsal._messages(d))
    assert not ok, why
    assert "survived" in why and "carries the reply" in why, why
    assert "gone" not in why


def test_lost_rows_and_a_missing_reply_say_both(tmp_path):
    d = _store_with_rows(tmp_path, [("user", "ping"),
                                    ("assistant", "something else")])
    before = rehearsal._messages(d)
    conn = sqlite3.connect(str(tmp_path / "solus.db"))
    conn.execute("DELETE FROM messages WHERE id = 1")
    conn.commit()
    conn.close()
    ok, why = rehearsal._survival(before, rehearsal._messages(d))
    assert not ok, why
    assert "rows are gone" in why and "no surviving row carries the reply" in why
