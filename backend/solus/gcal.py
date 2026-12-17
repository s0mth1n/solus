"""Google Calendar: what is on his calendar, and changing it.

Two tools: calendar_list (events in a window, or one event by id) and
calendar_manage (create, update, delete, respond to an invitation). Writes are
shown to him on an approval card first, in agent.py, because creating or
changing an event can email the other guests.

Ported from taylorwilsdon/google_workspace_mcp (MIT, Copyright (c) Taylor
Wilsdon), gcalendar/calendar_helpers.py and gcalendar/calendar_tools.py:
EventBoundary and its render, _build_time_boundary (each boundary carries its
OWN zone, so a flight departing in one zone and landing in another keeps both),
_correct_time_format_for_api, _format_event_time (including the tombstone
fallback for a cancelled instance), _format_event_detail_lines, _saved_event_times,
and the create/patch/delete/rsvp request bodies. pytz and the
google-api-python-client service objects are replaced by zoneinfo and httpx.
Where the source falls back to UTC for a bare time, this passes HIS zone
(config timezone), because a bare time in this chat is his wall clock.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone

from . import gauth

API = gauth.CALENDAR_API + "/calendars"

_RFC3339 = re.compile(
    r"\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d"
    r"(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_RESPONSES = ("accepted", "declined", "tentative")
_EVENT_TYPES = ("default", "birthday", "focusTime", "fromGmail", "outOfOffice",
                "workingLocation")


class CalError(ValueError):
    """A refusal that is safe to show the model."""


def _zone_name(ctx) -> str:
    return str(getattr(getattr(ctx, "cfg", None), "timezone", "") or "UTC")


def _zone(name: str):
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(name)
    except Exception:
        raise CalError(f"{name} is not a zone name this box knows. Use an "
                       "IANA name such as Asia/Calcutta or Europe/London.")


# ---------- boundaries (ported: EventBoundary, parse_event_boundary) ----------

@dataclass(frozen=True)
class Boundary:
    """One start or end of an event, in the zone the event was authored in.

    Google returns every dateTime normalized into ONE zone (the request's
    timeZone, else the calendar's) while leaving each boundary's own IANA
    timeZone untouched, so a flight authored as 17:50 Europe/Amsterdam comes
    back as 18:50+03:00 on an Asia/Calcutta calendar. Resolving the pair
    reports the wall clock that was actually authored; the instant is
    unchanged.
    """

    raw: str
    local_date: date
    moment: datetime | None = None
    timezone: str | None = None
    resolved: bool = False
    all_day: bool = False
    exclusive_end: bool = False

    def render(self) -> str:
        if self.moment is None or not self.resolved:
            return self.raw
        stamp = self.moment.strftime("%Y-%m-%dT%H:%M")
        off = self.moment.strftime("%z")
        if off:
            stamp += off[:3] + ":" + off[3:]
        evidence = [self.moment.strftime("%A %d %B")]
        if self.timezone:
            evidence.append(self.timezone)
        return f"{stamp} ({'; '.join(evidence)})"

    def iso(self) -> str:
        if self.moment is None or not self.resolved:
            return self.raw
        return self.moment.isoformat()


def _boundary(item: dict, field: str) -> Boundary | None:
    raw_boundary = item.get(field)
    if not isinstance(raw_boundary, dict):
        return None
    value = raw_boundary.get("dateTime", raw_boundary.get("date"))
    if not isinstance(value, str):
        return None
    if "dateTime" in raw_boundary:
        if _RFC3339.fullmatch(value) is None:
            return None
        try:
            moment = datetime.fromisoformat(
                f"{value[:-1]}+00:00" if value.endswith("Z") else value)
        except ValueError:
            return None
        if moment.tzinfo is None:
            return None
        name = raw_boundary.get("timeZone")
        name = name if isinstance(name, str) and name else None
        resolved = False
        if name:
            try:
                from zoneinfo import ZoneInfo
                moment = moment.astimezone(ZoneInfo(name))
                resolved = True
            except Exception:
                resolved = False
        return Boundary(raw=value, local_date=moment.date(), moment=moment,
                        timezone=name, resolved=resolved)
    if _DAY.fullmatch(value) is None:
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return Boundary(raw=value, local_date=day, all_day=True,
                    exclusive_end=(field == "end"))


def _format_time(item: dict, field: str) -> str:
    """One boundary as text. A cancelled instance of an expanded series can
    arrive as a tombstone with no start; its originalStartTime is the
    occurrence it excludes, so that is what is shown."""
    src = field
    if not isinstance(item.get(field), dict) and field == "start" \
            and item.get("status") == "cancelled":
        src = "originalStartTime"
    b = _boundary(item, src)
    if b is None:
        raw = item.get(src)
        if isinstance(raw, dict):
            v = raw.get("dateTime", raw.get("date"))
            return v if isinstance(v, str) else "Unavailable"
        return "Unavailable"
    return b.render()


# ---------- building a request boundary (ported: _build_time_boundary) ----------

def build_boundary(value: str, zone: str | None) -> dict:
    """The API's start/end object for one time string.

    A date with no time is an all-day event. A time with no zone is taken as
    wall clock in `zone` (his zone), which is what a bare "3pm Thursday"
    means in this chat.
    """
    v = str(value or "").strip().strip('"').strip("'")
    if not v or v.lower() in ("null", "none"):
        raise CalError("a start and an end are both needed.")
    if "T" not in v:
        if _DAY.fullmatch(v) is None:
            raise CalError(f"{v!r} is not a date. Use YYYY-MM-DD for an "
                           "all-day event.")
        try:
            date.fromisoformat(v)
        except ValueError:
            raise CalError(f"{v!r} is not a real date.") from None
        return {"date": v}
    try:
        parsed = datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", v))
    except ValueError:
        raise CalError(f"{v!r} is not a time. Use "
                       "2026-09-17T11:35 or 2026-09-17T11:35:00-07:00."
                       ) from None
    if zone is None:
        return {"dateTime": v}
    z = _zone(zone)
    if parsed.tzinfo is not None:
        v = parsed.astimezone(z).isoformat()
    return {"dateTime": v, "timeZone": zone}


def for_query(value: str | None, zone: str) -> str | None:
    """A window edge as RFC3339 with an offset (what events.list wants).

    Ported from _correct_time_format_for_api: a date-only value becomes local
    midnight, an offset-free time is read as wall clock in `zone`, and a value
    that already carries an offset is passed through unchanged.
    """
    if not value:
        return None
    v = str(value).strip().strip('"').strip("'").strip()
    if not v or v.lower() in ("null", "none"):
        return None
    z = _zone(zone)
    if len(v) == 10 and v.count("-") == 2:
        try:
            day = datetime.strptime(v, "%Y-%m-%d")
        except ValueError:
            return v
        return day.replace(tzinfo=z).isoformat()
    if len(v) >= 16 and v[10] == "T" \
            and not (v.upper().endswith("Z") or "+" in v[10:]
                     or "-" in v[10:]):
        try:
            naive = datetime.fromisoformat(v)
        except ValueError:
            return v
        return naive.replace(tzinfo=z).isoformat()
    return v


# ---------- rendering an event ----------

def _meeting_link(item: dict) -> str:
    conf = item.get("conferenceData") or {}
    for ep in (conf.get("entryPoints") or []):
        if isinstance(ep, dict) and ep.get("entryPointType") == "video":
            uri = str(ep.get("uri") or "")
            if uri:
                return uri
    return str(item.get("hangoutLink") or "")


def _attendees(item: dict) -> str:
    rows = []
    for a in (item.get("attendees") or []):
        if not isinstance(a, dict):
            continue
        bit = f"{a.get('email', '?')}: {a.get('responseStatus', 'unknown')}"
        if a.get("organizer"):
            bit += " (organizer)"
        if a.get("optional"):
            bit += " (optional)"
        note = " ".join(str(a.get("comment") or "").split())
        if note:
            bit += f" (note: {json.dumps(note, ensure_ascii=False)})"
        rows.append(bit)
    return "; ".join(rows) or "none"


def _detail_lines(item: dict, prefix: str = "  ") -> list:
    """The fields worth a line in a chat (ported: _format_event_detail_lines)."""
    out = []
    desc = str(item.get("description") or "").strip()
    if desc:
        one = " ".join(desc.split())
        out.append(f"{prefix}Description: {one[:400]}"
                   + (" ..." if len(one) > 400 else ""))
    if item.get("location"):
        out.append(f"{prefix}Location: {item['location']}")
    link = _meeting_link(item)
    if link:
        out.append(f"{prefix}Meeting: {link}")
    if item.get("attendees"):
        out.append(f"{prefix}Attendees: {_attendees(item)}")
    org = item.get("organizer") or {}
    if isinstance(org, dict) and org.get("email"):
        out.append(f"{prefix}Organizer: {org['email']}")
    if item.get("recurrence"):
        out.append(f"{prefix}Recurrence: {json.dumps(item['recurrence'])}")
    if item.get("recurringEventId"):
        out.append(f"{prefix}Part of series: {item['recurringEventId']}")
    if item.get("eventType") and item["eventType"] != "default":
        out.append(f"{prefix}Type: {item['eventType']}")
    if item.get("status") and item["status"] != "confirmed":
        out.append(f"{prefix}Status: {item['status']}")
    rem = item.get("reminders") or {}
    if rem and not rem.get("useDefault", True):
        over = ", ".join(f"{o.get('method')} {o.get('minutes')} min before"
                         for o in (rem.get("overrides") or [])
                         if isinstance(o, dict)) or "none"
        out.append(f"{prefix}Reminders: {over}")
    if item.get("visibility") and item["visibility"] != "default":
        out.append(f"{prefix}Visibility: {item['visibility']}")
    if item.get("transparency") and item["transparency"] != "opaque":
        out.append(f"{prefix}Transparency: {item['transparency']}")
    return out


def _saved_times(event: dict) -> str:
    """What Google actually stored, in each boundary's own zone."""
    lines = []
    s = _boundary(event, "start")
    e = _boundary(event, "end")
    lines.append(f"  saved start: {_format_time(event, 'start')}")
    lines.append(f"  saved end: {_format_time(event, 'end')}")
    if s and e and s.moment and e.moment:
        secs = round((e.moment.astimezone(timezone.utc)
                      - s.moment.astimezone(timezone.utc)).total_seconds())
        lines.append(f"  duration: {secs / 60:.15g} minutes")
    elif s and e and s.all_day and e.all_day:
        days = (e.local_date - s.local_date).days
        lines.append(f"  all-day span: {days} "
                     f"{'day' if days == 1 else 'days'} (end date exclusive)")
    return "\n".join(lines)


def _one_event(item: dict, detailed: bool) -> str:
    summary = item.get("summary") or "(no title)"
    start = _format_time(item, "start")
    end = _format_time(item, "end")
    eid = item.get("id") or "?"
    line = f'- "{summary}" (Starts: {start}, Ends: {end})'
    if item.get("status") == "cancelled":
        line += " [cancelled]"
    link = _meeting_link(item)
    if link and not detailed:
        line += f" Meeting: {link}"
    line += f" ID: {eid}"
    if not detailed:
        return line
    rows = [line] + _detail_lines(item)
    if item.get("htmlLink"):
        rows.append(f"  Link: {item['htmlLink']}")
    return "\n".join(rows)


# ---------- tools ----------

async def calendar_list(args, ctx, app=None) -> str:
    gauth.require()
    cal = str(args.get("calendar_id") or "primary").strip() or "primary"
    zone = str(args.get("timezone") or _zone_name(ctx))
    event_id = str(args.get("event_id") or "").strip()
    detailed = bool(args.get("detailed"))
    if event_id:
        ev = await gauth.call("GET", f"{API}/{_q(cal)}/events/{_q(event_id)}")
        from . import tools as _t
        return _t.wrap_untrusted(_one_event(ev, True),
                                 f"event {event_id}"[:120])
    try:
        limit = int(args.get("limit") or 10)
    except (TypeError, ValueError):
        limit = 10
    limit = max(1, min(limit, 50))
    tmin = for_query(args.get("time_min"), zone)
    tmax = for_query(args.get("time_max"), zone)
    if not tmin:
        tmin = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    params = {"singleEvents": "true", "orderBy": "startTime",
              "maxResults": limit, "timeMin": tmin}
    if tmax:
        params["timeMax"] = tmax
    if args.get("query"):
        params["q"] = str(args["query"])
    tok = str(args.get("page_token") or "").strip()
    if tok:
        params["pageToken"] = tok
    got = await gauth.call("GET", f"{API}/{_q(cal)}/events", params=params)
    items = [i for i in (got.get("items") or []) if isinstance(i, dict)]
    window = f"{tmin} to {tmax or 'open end'}"
    if not items:
        tail = ""
        if got.get("nextPageToken"):
            tail = ("\nNo events on this page, and more pages remain: pass "
                    f"page_token={got['nextPageToken']}")
        return f"no events on {cal} between {window}{tail}"
    head = (f"{len(items)} event{'' if len(items) == 1 else 's'} on {cal} "
            f"between {window}:")
    # AN EVENT'S TITLE, GUESTS AND PLACE ARE SET BY WHOEVER INVITED HIM
    # (12-17), so each record is wrapped. The calendar name and the window in
    # the header are ours and stay outside, and so does the page token; the
    # times ride inside with their record because they are on the same line
    # as a title someone else chose.
    from . import tools as _t
    body = _t.wrap_untrusted("\n".join(_one_event(i, detailed) for i in items),
                             f"events on {cal}"[:120])
    out = [head, body]
    if got.get("nextPageToken"):
        out.append(f"more: page_token={got['nextPageToken']} "
                   f"(keep time_min={tmin})")
    return "\n".join(out)


def _q(value: str) -> str:
    from urllib.parse import quote
    return quote(str(value), safe="@")


def _attendee_list(raw) -> list | None:
    """Attendees as the API wants them: email strings or {email: ...} objects."""
    if raw in (None, "", []):
        return None
    if isinstance(raw, str):
        raw = [a for a in re.split(r"[,\s]+", raw) if a]
    if not isinstance(raw, list):
        raise CalError("attendees must be a list of email addresses.")
    out = []
    for a in raw:
        if isinstance(a, str):
            if "@" not in a:
                raise CalError(f"{a!r} is not an email address; ask which "
                               "address to invite instead of guessing.")
            out.append({"email": a})
        elif isinstance(a, dict) and a.get("email"):
            out.append(a)
        else:
            raise CalError("each attendee must be an email address or an "
                           "object with an email field.")
    return out or None


async def _confirmed(cal: str, ev: dict, want: dict) -> str:
    """A calendar write is verified, not assumed.

    Google's response is what it accepted; one read back is what it holds. A
    field that came back different is named, so "the event moved" is never a
    claim about a write nobody checked.
    """
    eid = str(ev.get("id") or "")
    if not eid:
        return " Google returned no event id, so I cannot confirm it saved."
    try:
        got = await gauth.call("GET", f"{API}/{_q(cal)}/events/{_q(eid)}")
    except gauth.GoogleError as e:
        return (f" Google accepted it (id {eid}) but reading it back failed "
                f"({e.msg}); check the calendar before relying on it.")
    diffs = []

    def _when(v):
        v = v or {}
        return v.get("dateTime") or v.get("date") or ""

    for key in ("summary", "location", "description"):
        if key in want and (got.get(key) or "") != (want.get(key) or ""):
            diffs.append(f"{key} reads back as {got.get(key)!r}, not "
                         f"{want.get(key)!r}")
    for key in ("start", "end"):
        if key in want and _when(want[key]) and _when(got.get(key)) != _when(want[key]):
            diffs.append(f"{key} reads back as {_when(got.get(key))}, not "
                         f"{_when(want[key])}")
    if diffs:
        return " It reads back different: " + "; ".join(diffs) + "."
    return f" Verified: it reads back with these details (id {eid})."


async def _create(args, ctx, zone: str) -> str:
    summary = str(args.get("summary") or "").strip()
    if not summary:
        raise CalError("an event needs a summary (its title).")
    start = str(args.get("start") or "").strip()
    end = str(args.get("end") or "").strip()
    if not start or not end:
        raise CalError("an event needs both start and end (YYYY-MM-DD for an "
                       "all-day event, 2026-09-17T11:35 for a timed one).")
    tz = str(args.get("timezone") or zone)
    body: dict = {"summary": summary,
                  "start": build_boundary(start, tz),
                  "end": build_boundary(end, tz)}
    if args.get("description"):
        body["description"] = str(args["description"])
    if args.get("location"):
        body["location"] = str(args["location"])
    atts = _attendee_list(args.get("attendees"))
    if atts:
        body["attendees"] = atts
    if args.get("recurrence"):
        rec = args["recurrence"]
        if isinstance(rec, str):
            rec = [rec]
        body["recurrence"] = [str(r) for r in rec]
    params = {"sendUpdates": _notify(args)}
    if args.get("add_meet"):
        import uuid
        body["conferenceData"] = {"createRequest": {
            "requestId": str(uuid.uuid4()),
            "conferenceSolutionKey": {"type": "hangoutsMeet"}}}
        params["conferenceDataVersion"] = 1
    cal = str(args.get("calendar_id") or "primary")
    ev = await gauth.call("POST", f"{API}/{_q(cal)}/events", params=params,
                          json=body)
    out = [f'created "{ev.get("summary", summary)}" on {cal}.',
           _saved_times(ev)]
    link = _meeting_link(ev)
    if link:
        out.append(f"  meeting: {link}")
    if ev.get("htmlLink"):
        out.append(f"  link: {ev['htmlLink']}")
    out.append(f"  ID: {ev.get('id', '?')}")
    out.append(await _confirmed(cal, ev, body))
    return "\n".join(out)


async def _update(args, ctx, zone: str) -> str:
    eid = str(args.get("event_id") or "").strip()
    if not eid:
        raise CalError("update needs event_id (from calendar_list).")
    tz = str(args.get("timezone") or zone)
    body: dict = {}
    for field, key in (("summary", "summary"), ("description", "description"),
                       ("location", "location")):
        if args.get(field) is not None:
            body[key] = str(args[field])
    if args.get("start") is not None:
        body["start"] = build_boundary(str(args["start"]), tz)
    if args.get("end") is not None:
        body["end"] = build_boundary(str(args["end"]), tz)
    atts = _attendee_list(args.get("attendees"))
    if atts:
        body["attendees"] = atts
    if args.get("recurrence") is not None:
        rec = args["recurrence"]
        body["recurrence"] = [str(r) for r in (rec if isinstance(rec, list)
                                               else [rec])]
    if not body:
        raise CalError("nothing to change: give at least one of summary, "
                       "start, end, description, location, attendees, "
                       "recurrence.")
    cal = str(args.get("calendar_id") or "primary")
    ev = await gauth.call("PATCH", f"{API}/{_q(cal)}/events/{_q(eid)}",
                          params={"sendUpdates": _notify(args)}, json=body)
    out = [f'updated "{ev.get("summary", eid)}".', _saved_times(ev)]
    out.append(f"  ID: {ev.get('id', eid)}")
    out.append(await _confirmed(cal, ev, body))
    return "\n".join(out)


async def _delete(args, ctx, zone: str) -> str:
    eid = str(args.get("event_id") or "").strip()
    if not eid:
        raise CalError("delete needs event_id (from calendar_list).")
    cal = str(args.get("calendar_id") or "primary")
    ev = await gauth.call("GET", f"{API}/{_q(cal)}/events/{_q(eid)}")
    summary = ev.get("summary") or eid
    await gauth.call("DELETE", f"{API}/{_q(cal)}/events/{_q(eid)}",
                     params={"sendUpdates": _notify(args)},
                     expect=(200, 204))
    return (f'deleted "{summary}" (ID {eid}) from {cal}. It is gone from the '
            "calendar.")


async def _respond(args, ctx, zone: str) -> str:
    eid = str(args.get("event_id") or "").strip()
    response = str(args.get("response") or "").strip().lower()
    if not eid:
        raise CalError("respond needs event_id (from calendar_list).")
    if response not in _RESPONSES:
        raise CalError("response is accepted, declined or tentative.")
    cal = str(args.get("calendar_id") or "primary")
    ev = await gauth.call("GET", f"{API}/{_q(cal)}/events/{_q(eid)}")
    attendees = ev.get("attendees") or []
    if not attendees:
        raise CalError("this event has no guest list, so there is no "
                       "invitation to answer.")
    if (ev.get("organizer") or {}).get("self"):
        raise CalError("he is the organizer of this event, so there is no "
                       "invitation of his to answer.")
    idx = next((i for i, a in enumerate(attendees) if a.get("self")), None)
    if idx is None:
        raise CalError("his address is not on the guest list, so there is no "
                       "invitation to answer.")
    updated = [dict(a) for a in attendees]
    updated[idx]["responseStatus"] = response
    if args.get("comment"):
        updated[idx]["comment"] = str(args["comment"])
    got = await gauth.call("PATCH", f"{API}/{_q(cal)}/events/{_q(eid)}",
                           params={"sendUpdates": _notify(args)},
                           json={"attendees": updated})
    # THE TITLE IS THE ORGANISER'S (12-17): the same door as calendar_list,
    # on the reply path, where the sentence used to quote it bare.
    from . import tools as _t
    _title = str(got.get("summary") or "")
    _shown = (_t.wrap_untrusted(_title, "invitation title") if _title else "")
    return (f"answered the invitation: {response}. The organizer sees the "
            f"reply (event {eid})." + (f"\n{_shown}" if _shown else ""))


def _notify(args) -> str:
    n = str(args.get("notify") or "all").strip().lower()
    return n if n in ("all", "externalOnly", "none") else "all"


async def calendar_manage(args, ctx, app=None) -> str:
    gauth.require()
    action = str(args.get("action") or "").strip().lower()
    zone = str(args.get("timezone") or _zone_name(ctx))
    if action == "create":
        return await _create(args, ctx, zone)
    if action == "update":
        return await _update(args, ctx, zone)
    if action == "delete":
        return await _delete(args, ctx, zone)
    if action == "respond":
        return await _respond(args, ctx, zone)
    raise CalError("action is create, update, delete or respond.")


async def status() -> str:
    miss = gauth.missing()
    if miss:
        return gauth.setup_hint()
    try:
        got = await gauth.call("GET", f"{API}/primary")
    except gauth.GoogleError as e:
        return f"Google calendar is not working: {e.msg}"
    return f"calendar works for {got.get('id', 'the account')}."
