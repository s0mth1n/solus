"""Google Calendar tools: the window, the boundaries, the writes.

The Google call is faked; what is exercised is the time handling (each
boundary in its own zone, a bare time as his wall clock), the event lines, and
the request bodies for create, update, delete and RSVP.
"""

import asyncio
from types import SimpleNamespace

import pytest

from solus import gcal, gauth, secrets


def run(c):
    return asyncio.run(c)


@pytest.fixture(autouse=True)
def _connected(tmp_path):
    """Every tool checks the credential before it calls Google
    (gauth.require), so these tests start from a connected account and fake
    the call itself."""
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    yield
    gauth.reset()


class Ctx:
    def __init__(self, tz="Asia/Calcutta"):
        self.cfg = SimpleNamespace(timezone=tz, data_dir="/tmp")


class Recorder:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    async def __call__(self, method, url, params=None, json=None,
                       headers=None, expect=(200, 201, 204)):
        self.calls.append({"method": method, "url": url, "params": params,
                           "json": json})
        if not self.answers:
            raise AssertionError(f"unexpected call {method} {url}")
        return self.answers.pop(0)


@pytest.fixture
def rec(monkeypatch):
    def install(answers):
        r = Recorder(answers)
        monkeypatch.setattr(gcal.gauth, "call", r)
        return r
    return install


def ev(**kw):
    base = {"id": "e1", "summary": "Standup", "status": "confirmed",
            "htmlLink": "https://calendar.google.com/e1",
            "start": {"dateTime": "2026-12-17T09:30:00+05:30",
                      "timeZone": "Asia/Calcutta"},
            "end": {"dateTime": "2026-12-17T09:45:00+05:30",
                    "timeZone": "Asia/Calcutta"}}
    base.update(kw)
    return base


# ---------- boundaries ----------

def test_a_bare_date_is_an_all_day_event():
    assert gcal.build_boundary("2026-12-17", "Asia/Calcutta") == {
        "date": "2026-12-17"}


def test_a_bare_time_is_his_own_wall_clock():
    assert gcal.build_boundary("2026-12-17T15:00", "Asia/Calcutta") == {
        "dateTime": "2026-12-17T15:00", "timeZone": "Asia/Calcutta"}


def test_an_offset_time_is_moved_into_the_named_zone():
    got = gcal.build_boundary("2026-12-17T09:30:00Z", "Asia/Calcutta")
    assert got["timeZone"] == "Asia/Calcutta"
    assert got["dateTime"].startswith("2026-12-17T15:00")


def test_a_bad_zone_or_date_is_refused_with_the_fix():
    with pytest.raises(gcal.CalError) as e:
        gcal.build_boundary("2026-12-17T15:00", "Mars/Olympus")
    assert "IANA" in str(e.value)
    with pytest.raises(gcal.CalError) as e:
        gcal.build_boundary("17-12-2026", None)
    assert "YYYY-MM-DD" in str(e.value)


def test_a_window_edge_becomes_rfc3339_in_his_zone():
    assert gcal.for_query("2026-12-17", "Asia/Calcutta") \
        == "2026-12-17T00:00:00+05:30"
    assert gcal.for_query("2026-12-17T09:00", "Asia/Calcutta") \
        == "2026-12-17T09:00:00+05:30"
    assert gcal.for_query("2026-12-17T09:00:00Z", "Asia/Calcutta") \
        == "2026-12-17T09:00:00Z"
    assert gcal.for_query(None, "Asia/Calcutta") is None


def test_each_boundary_reports_the_zone_it_was_authored_in():
    """The flight case: authored 17:50 Amsterdam, returned 21:20+05:30 on an
    Asia/Calcutta calendar. The wall clock that was authored is what shows."""
    item = {"start": {"dateTime": "2026-08-21T21:20:00+05:30",
                      "timeZone": "Europe/Amsterdam"}}
    assert gcal._format_time(item, "start") \
        == "2026-08-21T17:50+02:00 (Friday 21 August; Europe/Amsterdam)"


def test_a_cancelled_instance_reports_its_original_start():
    item = {"status": "cancelled",
            "originalStartTime": {"dateTime": "2026-12-17T09:30:00+05:30",
                                  "timeZone": "Asia/Calcutta"}}
    assert "2026-12-17T09:30" in gcal._format_time(item, "start")


# ---------- listing ----------

def test_list_shows_the_window_and_one_line_per_event(rec):
    r = rec([{"items": [ev(), ev(id="e2", summary="1:1")]}])
    out = run(gcal.calendar_list({"time_min": "2026-12-17",
                                  "time_max": "2026-12-18"}, Ctx()))
    assert out.startswith("2 events on primary between "
                          "2026-12-17T00:00:00+05:30")
    assert '- "Standup" (Starts: 2026-12-17T09:30+05:30' in out
    assert "Thursday 17 December" in out
    assert "ID: e1" in out and "ID: e2" in out
    params = r.calls[0]["params"]
    assert params["singleEvents"] == "true"
    assert params["orderBy"] == "startTime"
    assert params["timeMin"] == "2026-12-17T00:00:00+05:30"


def test_list_defaults_to_now_forward(rec):
    r = rec([{"items": []}])
    run(gcal.calendar_list({}, Ctx()))
    assert r.calls[0]["params"]["timeMin"].endswith("Z")


def test_list_reports_no_events_and_more_pages(rec):
    rec([{"items": [], "nextPageToken": "P2"}])
    out = run(gcal.calendar_list({"time_min": "2026-12-17"}, Ctx()))
    assert out.startswith("no events on primary")
    assert "page_token=P2" in out


def test_detailed_list_includes_attendees_and_the_meeting(rec):
    item = ev(description="weekly sync", location="Room 2",
              attendees=[{"email": "ana@x.com", "responseStatus": "accepted"}],
              conferenceData={"entryPoints": [
                  {"entryPointType": "video", "uri": "https://meet/x"}]})
    rec([{"items": [item]}])
    out = run(gcal.calendar_list({"time_min": "2026-12-17",
                                  "detailed": True}, Ctx()))
    assert "Description: weekly sync" in out
    assert "Meeting: https://meet/x" in out
    assert "ana@x.com: accepted" in out


def test_one_event_by_id(rec):
    rec([ev()])
    out = run(gcal.calendar_list({"event_id": "e1"}, Ctx()))
    assert '- "Standup"' in out and "ID: e1" in out


# ---------- create ----------

def test_create_posts_both_boundaries_and_reports_what_was_saved(rec):
    r = rec([ev(summary="Dentist"), ev(summary="Dentist")])
    out = run(gcal.calendar_manage(
        {"action": "create", "summary": "Dentist",
         "start": "2026-12-17T15:00", "end": "2026-12-17T16:00"}, Ctx()))
    body = r.calls[0]["json"]
    assert r.calls[0]["method"] == "POST"
    assert body["start"] == {"dateTime": "2026-12-17T15:00",
                             "timeZone": "Asia/Calcutta"}
    assert body["summary"] == "Dentist"
    # NO EMAIL TO THE GUESTS UNLESS HE ASKS (main 12-18): this used to be
    # "all", which meant a create reached people because nobody said otherwise
    assert r.calls[0]["params"]["sendUpdates"] == "none"
    assert "created" in out and "saved start" in out
    assert "duration: 15 minutes" in out


def test_create_normalises_attendees_and_refuses_a_bad_one():
    with pytest.raises(gcal.CalError) as e:
        gcal._attendee_list(["ana@x.com", "Bob"])
    assert "not an email address" in str(e.value)
    assert gcal._attendee_list("a@x.com, b@y.com") == [{"email": "a@x.com"},
                                                       {"email": "b@y.com"}]


def test_create_refuses_a_missing_summary_or_end():
    with pytest.raises(gcal.CalError) as e:
        run(gcal.calendar_manage({"action": "create", "summary": "",
                                  "start": "2026-12-17T15:00",
                                  "end": "2026-12-17T16:00"}, Ctx()))
    assert "summary" in str(e.value)
    with pytest.raises(gcal.CalError):
        run(gcal.calendar_manage({"action": "create", "summary": "x",
                                  "start": "2026-12-17T15:00"}, Ctx()))


def test_create_with_meet_asks_for_conference_data(rec):
    r = rec([ev(conferenceData={"entryPoints": [
        {"entryPointType": "video", "uri": "https://meet/abc"}]}),
        ev(conferenceData={"entryPoints": [
            {"entryPointType": "video", "uri": "https://meet/abc"}]})])
    out = run(gcal.calendar_manage(
        {"action": "create", "summary": "Call", "start": "2026-12-17T15:00",
         "end": "2026-12-17T16:00", "add_meet": True}, Ctx()))
    assert r.calls[0]["params"]["conferenceDataVersion"] == 1
    assert "requestId" in r.calls[0]["json"]["conferenceData"]["createRequest"]
    assert "meeting: https://meet/abc" in out


def test_an_all_day_event_reports_the_exclusive_end(rec):
    rec([{"id": "e3", "summary": "Trip",
          "start": {"date": "2026-12-17"}, "end": {"date": "2026-12-19"}},
         {"id": "e3", "summary": "Trip",
          "start": {"date": "2026-12-17"}, "end": {"date": "2026-12-19"}}])
    out = run(gcal.calendar_manage(
        {"action": "create", "summary": "Trip", "start": "2026-12-17",
         "end": "2026-12-19"}, Ctx()))
    assert "all-day span: 2 days (end date exclusive)" in out


# ---------- update / delete / respond ----------

def test_update_patches_only_what_is_named(rec):
    r = rec([ev(summary="Dentist moved"), ev(summary="Dentist moved")])
    out = run(gcal.calendar_manage(
        {"action": "update", "event_id": "e1",
         "start": "2026-12-18T10:00"}, Ctx()))
    assert r.calls[0]["method"] == "PATCH"
    assert r.calls[0]["json"] == {
        "start": {"dateTime": "2026-12-18T10:00",
                  "timeZone": "Asia/Calcutta"}}
    assert "updated" in out


def test_update_with_nothing_to_change_is_refused():
    with pytest.raises(gcal.CalError) as e:
        run(gcal.calendar_manage({"action": "update", "event_id": "e1"}, Ctx()))
    assert "nothing to change" in str(e.value)


def test_delete_reads_the_event_then_deletes_it(rec):
    r = rec([ev(), {}])
    out = run(gcal.calendar_manage({"action": "delete", "event_id": "e1"},
                                   Ctx()))
    assert [c["method"] for c in r.calls] == ["GET", "DELETE"]
    assert 'deleted "Standup"' in out


def test_respond_sets_his_status_on_the_guest_list(rec):
    r = rec([ev(attendees=[{"email": "me@x.com", "self": True},
                           {"email": "ana@x.com"}]),
             ev()])
    out = run(gcal.calendar_manage(
        {"action": "respond", "event_id": "e1", "response": "accepted"}, Ctx()))
    patch = r.calls[1]["json"]["attendees"]
    assert patch[0]["responseStatus"] == "accepted"
    assert "accepted" in out


def test_respond_refuses_when_he_is_the_organizer_or_not_invited(rec):
    rec([ev(organizer={"self": True},
            attendees=[{"email": "me@x.com", "self": True}])])
    with pytest.raises(gcal.CalError) as e:
        run(gcal.calendar_manage({"action": "respond", "event_id": "e1",
                                  "response": "declined"}, Ctx()))
    assert "organizer" in str(e.value)
    rec([ev(attendees=[{"email": "ana@x.com"}])])
    with pytest.raises(gcal.CalError) as e:
        run(gcal.calendar_manage({"action": "respond", "event_id": "e1",
                                  "response": "declined"}, Ctx()))
    assert "not on the guest list" in str(e.value)


def test_an_unknown_action_is_refused():
    with pytest.raises(gcal.CalError) as e:
        run(gcal.calendar_manage({"action": "rename"}, Ctx()))
    assert "create, update, delete or respond" in str(e.value)


def test_status_names_the_secrets_when_none_are_stored(tmp_path):
    from solus import secrets
    secrets.configure(str(tmp_path))
    assert "GOOGLE_CLIENT_ID" in run(gcal.status())


def test_a_change_that_reads_back_different_names_the_difference(rec):
    rec([ev(summary="Dentist"),
         ev(summary="Dentist at the other clinic")])
    out = run(gcal.calendar_manage(
        {"action": "create", "summary": "Dentist",
         "start": "2026-12-17T15:00", "end": "2026-12-17T16:00"}, Ctx()))
    assert "reads back different" in out and "other clinic" in out


def test_a_change_that_cannot_be_read_back_is_not_called_verified(
        rec, monkeypatch):
    class Boom:
        def __init__(self):
            self.n = 0

        async def __call__(self, *a, **k):
            self.n += 1
            if self.n == 1:
                return ev(summary="Dentist")
            raise gcal.gauth.GoogleError("backend said no")
    monkeypatch.setattr(gcal.gauth, "call", Boom())
    out = run(gcal.calendar_manage(
        {"action": "create", "summary": "Dentist",
         "start": "2026-12-17T15:00", "end": "2026-12-17T16:00"}, Ctx()))
    assert "reading it back failed" in out and "check the calendar" in out


# ---- free/busy: who is free when -------------------------------------------

def _fb(calendars):
    return {"kind": "calendar#freeBusy", "calendars": calendars}


def test_freebusy_says_everybody_is_free(rec):
    r = rec([_fb({"primary": {"busy": []},
                  "a@example.com": {"busy": []}})])
    out = run(gcal.calendar_freebusy(
        {"time_min": "2026-12-17T15:00", "time_max": "2026-12-17T16:00",
         "calendars": ["primary", "a@example.com"]}, Ctx()))
    assert "everybody is free in the window (1h)" in out, out
    assert "primary: free for the whole window" in out, out
    body = r.calls[0]["json"]
    assert r.calls[0]["method"] == "POST"
    assert body["timeMin"].startswith("2026-12-17T15:00")
    assert [i["id"] for i in body["items"]] == ["primary", "a@example.com"]
    assert body["timeZone"] == "Asia/Calcutta"


def test_freebusy_names_who_is_busy_and_when(rec):
    rec([_fb({"primary": {"busy": []},
              "b@example.com": {"busy": [
                  {"start": "2026-12-17T15:15:00+05:30",
                   "end": "2026-12-17T15:45:00+05:30"}]}})])
    out = run(gcal.calendar_freebusy(
        {"time_min": "2026-12-17T15:00", "time_max": "2026-12-17T16:00",
         "calendars": "primary,b@example.com"}, Ctx()))
    assert "not everybody is free: b@example.com" in out, out
    assert "1 busy block, 30m of 1h" in out, out
    assert "Thu 15:15-Thu 15:45" in out, out
    assert "primary: free for the whole window" in out, out


def test_a_block_that_starts_before_the_window_still_counts(rec):
    """A meeting that began at 14:30 and runs to 15:20 makes him busy at 15:00,
    and the API clips it to the window. The line has to say that instead of
    printing a 15:00 start that never happened."""
    rec([_fb({"primary": {"busy": [
        {"start": "2026-12-17T14:30:00+05:30",
         "end": "2026-12-17T15:20:00+05:30"}]}})])
    out = run(gcal.calendar_freebusy(
        {"time_min": "2026-12-17T15:00", "time_max": "2026-12-17T16:00"},
        Ctx()))
    assert "from before the window to Thu 15:20" in out, out
    assert "Thu 15:00-Thu 15:20" not in out, out
    assert "busy" in out, out


def test_a_calendar_that_cannot_be_read_is_not_a_yes(rec):
    rec([_fb({"primary": {"busy": []},
              "c@example.com": {"errors": [{"reason": "notFound",
                                            "domain": "global"}]}})])
    out = run(gcal.calendar_freebusy(
        {"time_min": "2026-12-17T15:00", "time_max": "2026-12-17T16:00",
         "calendars": ["primary", "c@example.com"]}, Ctx()))
    assert "not everybody could be checked" in out, out
    assert "c@example.com: could not be read (notFound)" in out, out


def test_freebusy_needs_a_window():
    with pytest.raises(gcal.CalError) as e:
        run(gcal.calendar_freebusy({"time_min": "2026-12-17T15:00"}, Ctx()))
    assert "time_min and time_max" in str(e.value), str(e.value)


# ---- who gets emailed: the default, and the card that says it --------------

def test_a_write_does_not_email_the_guests_unless_asked(rec):
    """THE DEFAULT IS SILENCE (main 12-18). An invite that reaches other people
    because he did not think to say notify=none is the dangerous direction."""
    r = rec([ev(), ev()])          # the create, then the read-back
    run(gcal.calendar_manage(
        {"action": "create", "summary": "Dentist", "start": "2026-12-17T15:00",
         "end": "2026-12-17T16:00", "attendees": ["ana@x.com"]}, Ctx()))
    assert r.calls[0]["params"]["sendUpdates"] == "none", r.calls[0]


def test_asking_for_notify_all_sends_it(rec):
    r = rec([ev(), ev()])
    run(gcal.calendar_manage(
        {"action": "create", "summary": "Dentist", "start": "2026-12-17T15:00",
         "end": "2026-12-17T16:00", "attendees": ["ana@x.com"],
         "notify": "all"}, Ctx()))
    assert r.calls[0]["params"]["sendUpdates"] == "all", r.calls[0]


def test_a_typo_in_notify_is_silent_not_loud():
    """A typo must not be the difference between a quiet change and an email
    to every guest."""
    assert gcal._notify({}) == "none"
    assert gcal._notify({"notify": "nope"}) == "none"
    assert gcal._notify({"notify": "all"}) == "all"
    assert gcal._notify({"notify": "externalOnly"}) == "externalOnly"


def test_the_card_says_whether_the_guests_are_emailed():
    assert gcal.notify_words({}) == " (no email to the guests)"
    assert gcal.notify_words({"notify": "all"}) == ", and email the guests"
