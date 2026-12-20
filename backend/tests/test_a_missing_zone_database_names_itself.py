"""A box with no time zone database: the turn used to die before the model was
called and the owner was told "Something broke on my side. Try again?" - a
retry that could never work, because the database is not going to appear
(#293).

Termux is that box: no /usr/share/zoneinfo and no tzdata package to install,
so every zone name fails, UTC included, and the config default (Asia/Calcutta)
is unresolvable. The fix is the dependency (tzdata in requirements.txt) plus
this: when the database is missing anyway, the reason is named where it is
known instead of flattened into the retry line.
"""
import os
import zoneinfo

import pytest

from solus import dates
from solus.agent import _human_error
from tests.test_core import make_app, run


class _NoDatabase:
    """zoneinfo on a box with no database: every key fails, UTC included."""

    def __init__(self, key, *a, **k):
        raise zoneinfo.ZoneInfoNotFoundError(
            f"No time zone found with key {key}")


def _no_database(monkeypatch):
    monkeypatch.setattr(zoneinfo, "ZoneInfo", _NoDatabase)


def test_a_turn_without_a_zone_database_says_what_is_missing(tmp_path,
                                                            monkeypatch):
    _no_database(monkeypatch)
    app, srv = make_app(tmp_path, [{"content": "hi there"}])
    try:
        run(app.handle({"text": "say hi", "message_id": 1}))
    finally:
        srv.stop()
    said = [b for k, b in app.tg.sent if k == "text"]
    assert len(said) == 1, said
    assert "time zone database" in said[0], said[0]
    assert "Asia/Calcutta" in said[0], said[0]
    assert "tzdata" in said[0], said[0]
    assert "try again" not in said[0].lower(), said[0]
    # it stopped before the model: no provider was asked for an answer it
    # could not produce
    assert srv.calls == []


def test_a_zone_error_arriving_as_text_is_never_the_retry_line(monkeypatch):
    """Some paths stringify the error instead of raising it (a worker's
    reason, a reminder's failure), so the translation lives in _human_error
    too. Which of the two causes it names depends on the box, and both are
    honest: no database at all, or a name this box does not know."""
    raw = ("zoneinfo._common.ZoneInfoNotFoundError: 'No time zone found "
           "with key Asia/Calcutta'")
    line = _human_error(raw)
    assert "Asia/Calcutta" in line, line
    assert "try again" not in line.lower(), line
    _no_database(monkeypatch)
    line = _human_error(raw)
    assert "time zone database" in line and "tzdata" in line, line
    assert "try again" not in line.lower(), line


def test_a_name_this_box_does_not_know_is_not_called_a_missing_database(
        monkeypatch):
    real = zoneinfo.ZoneInfo

    class _OnlyUtc:
        def __new__(cls, key, *a, **k):
            if str(key) == "UTC":
                return real("UTC")
            raise zoneinfo.ZoneInfoNotFoundError(
                f"No time zone found with key {key}")
    monkeypatch.setattr(zoneinfo, "ZoneInfo", _OnlyUtc)
    with pytest.raises(dates.ZoneUnavailable) as err:
        dates.load("Mars/Olympus")
    line = err.value.sentence()
    assert "Mars/Olympus" in line and "not a zone this box knows" in line, line
    assert "time zone database" not in line, line


def test_the_default_zone_answers_when_the_database_is_there(tmp_path):
    """The other half: a box that has the database (every normal install,
    now including the phone's) answers the default config normally. The
    guard must not turn a working box into a refusing one."""
    app, srv = make_app(tmp_path, [{"content": "hi there"}])
    try:
        run(app.handle({"text": "say hi", "message_id": 1}))
    finally:
        srv.stop()
    assert app.tg.sent == [("text", "hi there")]


def test_doctor_calls_a_missing_database_a_missing_package(tmp_path,
                                                           monkeypatch):
    from solus import doctor
    _no_database(monkeypatch)
    app, srv = make_app(tmp_path, [])
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("timezone: Asia/Calcutta\n")
    d = doctor.doctor(app, str(cfg_path))
    srv.stop()
    chk = [c for c in d["checks"] if c["id"] == "config:timezone"]
    assert chk, [c["id"] for c in d["checks"]]
    assert chk[0]["level"] == "fail", chk[0]
    assert "tzdata" in chk[0]["message"], chk[0]


def test_tzdata_is_declared_where_an_install_reads_it():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "requirements.txt")) as f:
        req = f.read().lower()
    assert "tzdata" in req, "a documented install must get the database"
