"""The split says what it knows, and no more (#282).

`gcal._update`'s recurring-split path printed 'Both are on the calendar' while
naming the new series with `new.get("id", "?")`. With no id back from the POST
the sentence asserted that two events existed and named one of them "?" - a
claim the record does not hold. A POST that did not raise is decent evidence
and it is not a read-back, which is why the rest of the repo does not work this
way: `gmail.mail_send` verifies before it says sent, and `gdrive.upload`
refuses to claim without a file id and reads the name and size back.

So: the id when there is one, then `_confirmed`'s read-back; and when there is
none, the sentence says the change is unconfirmed and tells him to read the day
before relying on it. Nothing counts events it has not seen.
"""
import asyncio
from types import SimpleNamespace

import pytest

from stick import gcal, gauth, secrets

from test_gcal_tools import Ctx, Recorder, ev, instance, run, series


@pytest.fixture(autouse=True)
def _connected(tmp_path):
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    yield
    gauth.reset()


@pytest.fixture
def rec(monkeypatch):
    def install(answers):
        r = Recorder(answers)
        monkeypatch.setattr(gcal.gauth, "call", r)
        return r
    return install


def _moved():
    """What the read-back holds: the new series, at the time it was made."""
    return {"id": "series2", "summary": "Standup moved",
            "start": {"dateTime": "2026-12-24T09:30:00+05:30",
                      "timeZone": "Asia/Calcutta"},
            "end": {"dateTime": "2026-12-24T09:45:00+05:30",
                    "timeZone": "Asia/Calcutta"}}


SPLIT = {"action": "update", "event_id": "series1_20261224T040000Z",
         "scope": "following", "summary": "Standup moved"}


def test_the_split_names_the_new_id_and_verifies_it(rec):
    r = rec([instance(),
             series(),                                        # the master
             series(),                                        # the cut
             series(id="series2", summary="Standup moved"),    # the new one
             _moved()])                                        # the read-back
    out = run(gcal.calendar_manage(dict(SPLIT), Ctx()))
    assert "series2" in out, out
    assert "Verified" in out, out
    assert "Both are on the calendar" not in out, out
    # the read-back is a GET on the id the POST gave back
    assert r.calls[-1]["method"] == "GET", r.calls[-1]
    assert r.calls[-1]["url"].endswith("/events/series2"), r.calls[-1]["url"]


def test_no_id_back_means_the_sentence_says_unconfirmed(rec):
    """The defect: a POST with no id in its answer used to print 'Both are on
    the calendar' and name the new series "?"."""
    r = rec([instance(),
             series(),                          # the master
             series(),                          # the cut
             {"summary": "Standup moved"}])     # the new one, no id
    out = run(gcal.calendar_manage(dict(SPLIT), Ctx()))
    assert "Both are on the calendar" not in out, out
    assert "no id" in out, out
    assert "cannot say it is on the calendar" in out, out
    assert "?" not in out.replace("Standup moved", ""), out
    # nothing was read back, because there is no id to read
    assert r.calls[-1]["method"] == "POST", r.calls
