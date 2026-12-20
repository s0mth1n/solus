"""Setup on a box with no time zone database (Termux), the other end of #293.

The first-run timezone question answered "I could not read that as a timezone"
to every IANA name, because _tz_ok asked a database that was not there. That
is a false statement about his answer, and it left setup one way through:
"ok", which stored the guess without anything having read it.

Both halves are pinned here: a name this box cannot check is not called
invalid, and no zone is stored that nothing could read.
"""
import zoneinfo

from solus import firstrun
from test_first_run_personal import _App, _through_technical


class _NoDatabase:
    """zoneinfo on a box with no database: every key fails, UTC included."""

    def __init__(self, key, *a, **k):
        raise zoneinfo.ZoneInfoNotFoundError(
            f"No time zone found with key {key}")


def _no_database(monkeypatch):
    monkeypatch.setattr(zoneinfo, "ZoneInfo", _NoDatabase)


def _to_the_zone_question(app):
    _through_technical(app)
    firstrun.turn(app, "Cormac")


def test_a_name_is_not_called_invalid_when_the_box_cannot_check_it(
        tmp_path, monkeypatch):
    _no_database(monkeypatch)
    app = _App()
    _to_the_zone_question(app)
    out = firstrun.turn(app, "Asia/Kolkata")
    assert "time zone database" in out, out
    assert "tzdata" in out, out
    assert "I could not read that as a timezone" not in out, out
    assert "timezone" not in firstrun.load(app.cfg.data_dir), \
        firstrun.load(app.cfg.data_dir)


def test_ok_does_not_store_a_guess_nothing_could_check(tmp_path, monkeypatch):
    _no_database(monkeypatch)
    app = _App()
    _to_the_zone_question(app)
    out = firstrun.turn(app, "ok")
    assert "time zone database" in out, out
    assert "timezone" not in firstrun.load(app.cfg.data_dir), \
        firstrun.load(app.cfg.data_dir)


def test_a_word_that_is_not_a_zone_shape_is_still_called_invalid(
        tmp_path, monkeypatch):
    """Shape is not a database check, but "hello" is not an IANA name under
    any database, so the invalid-name answer is the true one there."""
    _no_database(monkeypatch)
    app = _App()
    _to_the_zone_question(app)
    out = firstrun.turn(app, "hello")
    assert "IANA" in out, out
    assert "time zone database" not in out, out
    assert "timezone" not in firstrun.load(app.cfg.data_dir)


def test_a_box_that_can_read_the_name_still_takes_it(tmp_path):
    app = _App()
    _to_the_zone_question(app)
    out = firstrun.turn(app, "Asia/Kolkata")
    assert firstrun.load(app.cfg.data_dir)["timezone"] == "Asia/Kolkata"
    assert "quiet" in out.lower(), out


def test_the_repair_path_does_not_store_a_zone_it_could_not_read(
        tmp_path, monkeypatch):
    _no_database(monkeypatch)
    app = _App()
    st = {"repair": True, "repair_ask": ["timezone"], "repair_done": [],
          "repair_changed": [], "timezone": "Asia/Calcutta"}
    out = firstrun._repair_turn(app, st, "Asia/Kolkata")
    assert "time zone database" in out, out
    assert st["timezone"] == "Asia/Calcutta", st
