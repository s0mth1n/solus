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
from datetime import date, datetime, timedelta, timezone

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


#: how a change to a recurring event is scoped. "one" is this occurrence,
#: "following" is this and every later one, "all" is the whole series.
SCOPES = ("one", "following", "all")

_SCOPE_WORDS = {"one": "this occurrence",
                "following": "this and every later one",
                "all": "the whole series"}


def scope_words(scope: str) -> str:
    """How a scope reads on an approval card, from the same value the tool
    uses. Public because agent.py's card needs it and the card and the write
    must not drift apart."""
    return _SCOPE_WORDS.get(str(scope or "").lower(), "the whole series")


def _rrules(rules) -> list:
    return [str(r) for r in (rules or []) if str(r).strip()]


def _cut_rule(rule: str, until: str) -> str:
    """The same rule, ending just before `until`.

    UNTIL and COUNT cannot both bound a rule: COUNT counts occurrences and
    UNTIL bounds the date, and a rule that carries both is one Google reads as
    the shorter of the two. So COUNT is dropped here and the bound is the
    UNTIL, which is the thing the split needs.
    """
    parts = [p for p in str(rule).split(";") if p]
    if not parts or not parts[0].upper().startswith("RRULE:"):
        return rule
    # THE FIRST PART CARRIES FREQ (12-19): "RRULE:FREQ=WEEKLY" is one part,
    # not a prefix to throw away, and dropping it left a rule with no
    # frequency at all - which Google rejects, and which would have been a
    # series that silently failed to split.
    first = parts[0].split(":", 1)[1] if ":" in parts[0] else ""
    body = [first] if first else []
    body += [p for p in parts[1:]
             if not p.upper().startswith(("UNTIL=", "COUNT="))]
    body.append("UNTIL=" + until)
    return "RRULE:" + ";".join(body)


def _until_before(when: dict) -> str:
    """The UNTIL that ends a series just before this boundary.

    A timed boundary ends one second early; an all-day one ends on the day
    before, because UNTIL on a DATE rule is inclusive and a value one second
    before midnight would still include the occurrence being moved.
    """
    dt = _at(when.get("dateTime") or "")
    if dt is not None:
        if dt.tzinfo is None:
            # a bare time has no offset to convert from; it is taken as UTC
            # rather than silently treated as local to this process
            dt = dt.replace(tzinfo=timezone.utc)
        # IN UTC, ALWAYS: formatting a +05:30 value and appending a Z moves
        # the cut five and a half hours later than the occurrence it is
        # supposed to end before (12-19)
        dt = dt.astimezone(timezone.utc).replace(microsecond=0)
        return (dt - timedelta(seconds=1)).strftime("%Y%m%dT%H%M%SZ")
    day = str(when.get("date") or "")
    try:
        d = date.fromisoformat(day)
    except ValueError:
        return ""
    return (d - timedelta(days=1)).strftime("%Y%m%d")


def _tail_body(master: dict, changes: dict) -> dict:
    """A new series that starts where the old one was cut, carrying what the
    master carried. The fields a split cannot safely copy are named below
    rather than silently dropped."""
    keep = ("summary", "description", "location", "attendees", "reminders",
            "transparency", "visibility", "colorId", "guestsCanModify",
            "guestsCanInviteOthers", "guestsCanSeeOtherGuests",
            "extendedProperties", "conferenceData", "eventType")
    body = {k: master[k] for k in keep if k in master}
    body.update(changes)
    return body


async def _instance_id(cal: str, series_id: str, start: dict) -> str:
    """The instance id for one occurrence of a series, from the occurrence's
    start. Asked of Google rather than built from the series id: the id's
    suffix format is not a contract, and a wrong id is a change to nothing."""
    tmin = (start.get("dateTime") or (str(start.get("date") or "") + "T00:00:00"))
    tmax_dt = _at(tmin)
    tmax = ""
    if tmax_dt is not None:
        tmax = (tmax_dt + timedelta(days=1)).isoformat()
    params = {"singleEvents": "true", "showDeleted": "false",
              "maxResults": 50, "timeMin": tmin, "orderBy": "startTime"}
    if tmax:
        params["timeMax"] = tmax
    got = await gauth.call("GET", f"{API}/{_q(cal)}/events", params=params)
    for item in (got.get("items") or []):
        if str(item.get("recurringEventId") or "") != series_id:
            continue
        if _same_start(item.get("start") or {}, start):
            return str(item.get("id") or "")
    return ""


def _same_start(got: dict, want: dict) -> bool:
    """Do these two boundaries name the same moment?

    The strings are not comparable: a boundary this code builds is
    "2026-12-24T09:30" with the zone beside it, and the same boundary from
    Google is "2026-12-24T09:30:00+05:30". Comparing the text found nothing
    and the occurrence was reported missing (12-19).
    """
    a = got.get("dateTime") or got.get("date") or ""
    b = want.get("dateTime") or want.get("date") or ""
    if not a or not b:
        return False
    da, db = _at(a), _at(b)
    if da is not None and db is not None:
        if da.tzinfo is None or db.tzinfo is None:
            return a[:16] == b[:16]
        return da == db
    return a[:10] == b[:10]


def _kept_end(old_start: dict, old_end: dict, new_start: dict) -> dict:
    """The end that keeps the event's length when only a new start is named.

    A move is a new start and the same length. Patching the start alone left
    the old end where it was, so a move later in the day left a start after
    the end, which the API refuses as an empty time range, and a move earlier
    in the day made the event longer without saying so (12-20).
    """
    old_d = str(old_start.get("date") or "")
    old_e = str(old_end.get("date") or "")
    new_d = str(new_start.get("date") or "")
    old_sdt = _at(str(old_start.get("dateTime") or ""))
    old_edt = _at(str(old_end.get("dateTime") or ""))
    new_sdt = _at(str(new_start.get("dateTime") or ""))
    if old_d and old_e and new_d and old_sdt is None and new_sdt is None:
        try:
            days = (date.fromisoformat(old_e) - date.fromisoformat(old_d)).days
            first = date.fromisoformat(new_d)
        except ValueError:
            raise CalError("the event's dates could not be read, so there is "
                           "no length to keep: give end as well.")
        return {"date": (first + timedelta(days=days)).isoformat()}
    if old_sdt is not None and old_edt is not None and new_sdt is not None:
        try:
            length = old_edt - old_sdt
        except TypeError:
            raise CalError("the event's own ends are in two shapes, so there "
                           "is no length to keep: give end as well.")
        if length <= timedelta(0):
            raise CalError("the event's own end is not after its start, so "
                           "there is no length to keep: give end as well.")
        end = new_sdt + length
        zone_name = str(new_start.get("timeZone") or "")
        if end.tzinfo is None and zone_name:
            end = end.replace(tzinfo=_zone(zone_name))
        out = dict(new_start)
        out["dateTime"] = (end.isoformat(timespec="seconds")
                           if end.tzinfo is not None
                           else end.strftime("%Y-%m-%dT%H:%M:%S"))
        return out
    raise CalError("this moves a timed event onto a whole day, or a whole "
                   "day onto a time, so there is no length to keep: give "
                   "end as well.")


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
    params = {"sendUpdates": _notify(args)}

    # WHICH PART OF A SERIES IS BEING CHANGED, ASKED RATHER THAN ASSUMED
    # (12-19). This used to PATCH whatever id it was handed: an instance id
    # changed one occurrence and a series id rewrote every occurrence,
    # including the ones already past, and nothing said which had happened.
    cur = await gauth.call("GET", f"{API}/{_q(cal)}/events/{_q(eid)}")
    # A MOVE KEEPS ITS LENGTH (12-20). Only a start was ever patched, so the
    # old end stayed put: a move later in the day became an empty range the
    # API refuses, and a move earlier made the event longer with no word said.
    # An end the ask names is a resize and is left exactly as given.
    if "start" in body and "end" not in body:
        body["end"] = _kept_end(cur.get("start") or {},
                                 cur.get("end") or {}, body["start"])
    series_id = str(cur.get("recurringEventId") or "")
    rules = _rrules(cur.get("recurrence"))
    recurring = bool(series_id or rules)
    scope = str(args.get("scope") or "").strip().lower()
    if recurring and scope not in SCOPES:
        raise CalError(
            "this is a recurring event, so say which part changes: scope=one "
            "(this occurrence only), scope=following (this one and every "
            "later one), or scope=all (the whole series). Without it one of "
            "the three happens anyway and nobody is told which.")
    if scope not in SCOPES:
        scope = "all"

    if scope == "all":
        ev = await gauth.call("PATCH", f"{API}/{_q(cal)}/events/{_q(eid)}",
                              params=params, json=body)
        out = [f'updated "{ev.get("summary", eid)}"'
               + (" (the whole series)" if recurring else "") + ".",
               _saved_times(ev)]
        out.append(f"  ID: {ev.get('id', eid)}")
        out.append(await _confirmed(cal, ev, body))
        return "\n".join(out)

    if scope == "one":
        target = eid
        if not series_id:
            # a series id: find the occurrence the change means, by its start
            start = body.get("start") or cur.get("start") or {}
            target = await _instance_id(cal, eid, start)
            if not target:
                raise CalError(
                    "could not find that occurrence in the series, so nothing "
                    "was changed. Read the day with calendar_list and pass the "
                    "occurrence's own id, or give start as the occurrence's "
                    "exact day or time.")
        ev = await gauth.call("PATCH", f"{API}/{_q(cal)}/events/{_q(target)}",
                              params=params, json=body)
        out = [f'updated this one occurrence of "{ev.get("summary", eid)}" '
               f"(ID {target}); the rest of the series is unchanged.",
               _saved_times(ev)]
        out.append(await _confirmed(cal, ev, body))
        return "\n".join(out)

    # scope == "following": there is no such call in the Calendar API, so the
    # series is split - the old one is cut to end just before this occurrence,
    # and a new series starts at it with the change. Ported shape from
    # taylorwilsdon/google_workspace_mcp (this_and_following) and
    # nspady/google-calendar-mcp.
    master_id = series_id or eid
    master = cur if master_id == eid else await gauth.call(
        "GET", f"{API}/{_q(cal)}/events/{_q(master_id)}")
    rules = _rrules(master.get("recurrence"))
    if not rules:
        raise CalError("that event is not a series, so there is nothing to "
                       "split. Change it with scope=all.")
    occ = (cur.get("originalStartTime") or {}) if series_id else {}
    if not (occ.get("dateTime") or occ.get("date")):
        occ = body.get("start") or {}
    if not (occ.get("dateTime") or occ.get("date")):
        raise CalError("editing this and every later one needs to know where "
                       "the change starts: pass start as the day or time of "
                       "the first occurrence that should change.")
    until = _until_before(occ)
    if not until:
        raise CalError("the occurrence's start could not be read as a date "
                       "or a time, so nothing was changed.")
    cut = [_cut_rule(r, until) for r in rules]
    await gauth.call("PATCH", f"{API}/{_q(cal)}/events/{_q(master_id)}",
                     params=params, json={"recurrence": cut})
    tail = _tail_body(master, body)
    tail["start"] = body.get("start") or occ
    if body.get("end"):
        tail["end"] = body["end"]
    elif cur.get("end"):
        tail["end"] = cur["end"]
    tail["recurrence"] = rules
    new = await gauth.call("POST", f"{API}/{_q(cal)}/events", params=params,
                           json=tail)
    # A SENTENCE MAY NOT CLAIM MORE THAN THE RECORD HOLDS (#282). This said
    # "Both are on the calendar" while printing the new id as
    # `new.get("id", "?")`: with no id back from the POST the sentence
    # asserted two events existed and named one of them "?". A POST that did
    # not raise is decent evidence, and it is not a read-back - the same
    # reason gmail.mail_send verifies before it says sent and gdrive.upload
    # refuses to claim without a file id. So: the id when there is one, then
    # the read-back; and when there is none, the sentence says the change is
    # unconfirmed instead of counting events it has not seen.
    new_id = str(new.get("id") or "")
    said = (f'changed "{master.get("summary") or master_id}" from '
            f'{occ.get("dateTime") or occ.get("date")} onwards. The earlier '
            f"occurrences keep the old series (ID {master_id}, now ending "
            f"{until}); ")
    if not new_id:
        return (said + "the new series was sent, but Google returned no id "
                "for it, so I cannot say it is on the calendar. Read that day "
                "before relying on it.")
    return (said + f"the new series is ID {new_id}."
            + await _confirmed(cal, new, tail))


async def _delete(args, ctx, zone: str) -> str:
    eid = str(args.get("event_id") or "").strip()
    if not eid:
        raise CalError("delete needs event_id (from calendar_list).")
    cal = str(args.get("calendar_id") or "primary")
    ev = await gauth.call("GET", f"{API}/{_q(cal)}/events/{_q(eid)}")
    summary = ev.get("summary") or eid
    # DELETING "THIS AND EVERY LATER ONE" IS A CUT, NOT A DELETE (12-19):
    # the series ends just before this occurrence and nothing else is
    # touched. A plain DELETE on a series id removes every occurrence, past
    # ones included, which is the thing nobody means.
    scope = str(args.get("scope") or "").strip().lower()
    rules = _rrules(ev.get("recurrence"))
    series_id = str(ev.get("recurringEventId") or "")
    if (rules or series_id) and scope not in SCOPES:
        raise CalError(
            "this is a recurring event, so say what to delete: scope=one "
            "(this occurrence only), scope=following (this one and every "
            "later one), or scope=all (the whole series).")
    if scope == "following":
        master_id = series_id or eid
        master = ev if master_id == eid else await gauth.call(
            "GET", f"{API}/{_q(cal)}/events/{_q(master_id)}")
        occ = (ev.get("originalStartTime") or {}) if series_id else {}
        if not (occ.get("dateTime") or occ.get("date")):
            occ = build_boundary(str(args.get("start") or ""),
                                 str(args.get("timezone") or zone)) \
                if args.get("start") else {}
        until = _until_before(occ) if occ else ""
        if not until:
            raise CalError("deleting this and every later one needs start, "
                           "the day or time of the first one to go.")
        cut = [_cut_rule(r, until) for r in _rrules(master.get("recurrence"))]
        await gauth.call("PATCH", f"{API}/{_q(cal)}/events/{_q(master_id)}",
                         params={"sendUpdates": _notify(args)},
                         json={"recurrence": cut})
        return (f'"{summary}" now ends before {occ.get("dateTime") or occ.get("date")}: '
                f"this and every later occurrence are gone (ID {master_id}, "
                f"now ending {until}). The earlier ones are untouched.")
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
    """Who gets emailed about this write. Default NONE (main 12-18).

    An invite that reaches other people because he did not think to say
    notify=none is the dangerous direction, and his whole safety story is that
    consequential things ask. So silence is the default and notify=all is the
    explicit ask. An unrecognised value falls to none for the same reason: a
    typo must not be the difference between a quiet change and an email to
    every guest.
    """
    n = str(args.get("notify") or "none").strip().lower()
    # THE VALUE IS LOWERCASED BEFORE THE COMPARISON, so externalOnly has to be
    # matched in lower case too: the old code compared the lowered value
    # against the camel-case spelling and never accepted it at all (12-18).
    if n == "all":
        return "all"
    if n == "externalonly":
        return "externalOnly"
    return "none"


def notify_words(args) -> str:
    """What the approval card has to say about the guests.

    ONE PLACE DECIDES BOTH (main 12-18): the card and the request read the
    same value through the same function, so a card that says nothing about
    the guests while the default emails them cannot come back. A card that
    stays silent about it would be the lie, not the default.
    """
    n = _notify(args)
    if n == "all":
        return ", and email the guests"
    if n == "externalOnly":
        return ", and email the guests outside his organisation"
    return " (no email to the guests)"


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


FREEBUSY_API = gauth.CALENDAR_API + "/freeBusy"


def _at(value: str) -> datetime | None:
    """One RFC3339 instant from Google, as an aware datetime."""
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _clock(dt: datetime | None, zone: str) -> str:
    if dt is None:
        return "?"
    try:
        return dt.astimezone(_zone(zone)).strftime("%a %H:%M")
    except Exception:           # noqa: BLE001 - a zone that will not load
        return dt.strftime("%a %H:%M")


def _minutes(a: datetime | None, b: datetime | None) -> int:
    if a is None or b is None:
        return 0
    return max(0, int((b - a).total_seconds() // 60))


def _span(mins: int) -> str:
    if mins < 60:
        return f"{mins}m"
    h, m = divmod(mins, 60)
    return f"{h}h" + (f" {m}m" if m else "")


def _open_gaps(blocks, lo: datetime, hi: datetime, need: int) -> list:
    """The stretches of at least `need` minutes that no block covers.

    Blocks are clipped to the window and merged before the gaps are read off,
    because two calendars busy in overlapping stretches are busy for the whole
    of both, and a gap taken against the unmerged list would sit inside a
    meeting that somebody is in.
    """
    merged: list[tuple[datetime, datetime]] = []
    for bs, be in sorted(blocks):
        s, e = max(bs, lo), min(be, hi)
        if e <= s:
            continue
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    out, cursor = [], lo
    for s, e in merged:
        if s - cursor >= timedelta(minutes=need):
            out.append((cursor, s))
        cursor = max(cursor, e)
    if hi - cursor >= timedelta(minutes=need):
        out.append((cursor, hi))
    return out


async def calendar_freebusy(args, ctx, app=None) -> str:
    """Who is busy when, for one or more calendars, in a window.

    A read, so it is not carded. It answers the question a person actually
    asks - "is everyone free at three" - without listing every event and
    reasoning over them, which is what the agent had to do before there was a
    tool for it.

    The API clips a busy block that straddles either edge of the window to the
    window, so a meeting that started before it and runs into it still counts
    as busy, and the line says so rather than showing a start time inside the
    window that never happened.
    """
    gauth.require()
    zone = str(args.get("timezone") or _zone_name(ctx))
    tmin = for_query(args.get("time_min"), zone)
    tmax = for_query(args.get("time_max"), zone)
    if not tmin or not tmax:
        raise CalError("free/busy needs a window: give time_min and time_max, "
                       "as 2026-12-17 or 2026-12-17T15:00.")
    # A LENGTH THAT IS NOT A LENGTH IS REFUSED BEFORE GOOGLE IS CALLED (12-20):
    # a bad duration is a bad ask, and spending a round trip on it is the kind
    # of refusal that reads as the calendar's fault.
    want = args.get("duration")
    need: int | None = None
    if want not in (None, ""):
        try:
            need = int(want)
        except (TypeError, ValueError):
            raise CalError("duration is a number of minutes, such as 30.")
        if need < 1:
            raise CalError("duration must be at least one minute.")
    raw = args.get("calendars") or args.get("calendar_id") or []
    if isinstance(raw, str):
        raw = [p for p in re.split(r"[,;\s]+", raw) if p]
    ids = []
    for item in (raw if isinstance(raw, (list, tuple)) else []):
        name = str(item or "").strip()
        if name and name not in ids:
            ids.append(name)
    if not ids:
        ids = ["primary"]
    if len(ids) > 25:
        raise CalError("free/busy takes up to 25 calendars at once.")
    body = {"timeMin": tmin, "timeMax": tmax, "timeZone": zone,
            "items": [{"id": i} for i in ids]}
    got = await gauth.call("POST", FREEBUSY_API, json=body)
    cals = got.get("calendars") or {}
    lo, hi = _at(tmin), _at(tmax)
    window_mins = _minutes(lo, hi)

    lines, busy_names, blind = [], [], []
    every_block: list = []
    for cid in ids:
        got_cal = cals.get(cid) or {}
        errs = got_cal.get("errors") or []
        if errs:
            why = "; ".join(str(e.get("reason") or e.get("domain") or e)
                            for e in errs if isinstance(e, dict))[:120]
            blind.append(cid)
            lines.append(f"{cid}: could not be read ({why or 'no reason'})")
            continue
        blocks = []
        for b in (got_cal.get("busy") or []):
            if not isinstance(b, dict):
                continue
            bs, be = _at(b.get("start")), _at(b.get("end"))
            if bs is None or be is None:
                continue
            clipped_start = lo is not None and bs < lo
            clipped_end = hi is not None and be > hi
            blocks.append((bs, be, clipped_start, clipped_end))
        blocks.sort(key=lambda t: t[0])
        every_block.extend((bs, be) for bs, be, _cs, _ce in blocks)
        if not blocks:
            lines.append(f"{cid}: free for the whole window "
                         f"({_span(window_mins)})")
            continue
        busy_names.append(cid)
        parts = []
        for bs, be, cs, ce in blocks:
            bit = f"{_clock(bs, zone)}-{_clock(be, zone)}"
            if cs:
                bit = "from before the window to " + _clock(be, zone)
            if ce:
                bit += " (runs past the window)"
            parts.append(bit)
        taken = sum(_minutes(bs, be) for bs, be, _c, _e in blocks)
        share = f"{_span(taken)} of {_span(window_mins)}" if window_mins \
            else _span(taken)
        lines.append(f"{cid}: {len(blocks)} busy block"
                     f"{'' if len(blocks) == 1 else 's'}, {share}: "
                     + ", ".join(parts))

    # A SLOT IS WHAT HE ASKS FOR, AND NOTHING USED TO WORK IT OUT (12-20):
    # the busy blocks are the raw answer, and subtracting them was arithmetic
    # the model had to do over text it is told to treat as untrusted. With a
    # length named, the gaps are read here, across every calendar that could
    # be read, and a calendar that could not be read means the gaps are not a
    # yes rather than a quiet omission.
    want = args.get("duration")
    if need is not None:
        if lo is None or hi is None or hi <= lo:
            raise CalError("the window could not be read as two instants, so "
                           "there is nothing to look for a gap in.")
        gaps = _open_gaps(every_block, lo, hi, need)
        if gaps:
            said = (f"free for {_span(need)} or more: "
                    + ", ".join(f"{_clock(a, zone)}-{_clock(b, zone)}"
                                for a, b in gaps))
        else:
            longest = max((b - a for a, b in
                           _open_gaps(every_block, lo, hi, 1)),
                          default=timedelta(0))
            mins = int(longest.total_seconds() // 60)
            said = (f"no gap of {_span(need)} in the window: "
                    + (f"the longest is {_span(mins)}" if mins
                       else "it is booked the whole time"))
        if blind:
            said = ("not a yes: " + ", ".join(blind)
                    + " could not be read. " + said)
        lines.append(said)

    if len(ids) > 1:
        if blind:
            verdict = ("not everybody could be checked, so this is not a yes: "
                       + ", ".join(blind) + " could not be read")
        elif busy_names:
            verdict = "not everybody is free: " + ", ".join(busy_names)
        else:
            verdict = f"everybody is free in the window ({_span(window_mins)})"
        lines.insert(0, verdict)
    # A CALENDAR NAME AND A MEETING'S TIMES ARE NOT OURS (12-17): an id can be
    # a colleague's address and the block times say when they are in a room.
    from . import tools as _t
    return _t.wrap_untrusted("\n".join(lines),
                             "free/busy " + ", ".join(ids)[:100])


async def status() -> str:
    miss = gauth.missing()
    if miss:
        return gauth.setup_refusal()
    try:
        got = await gauth.call("GET", f"{API}/primary")
    except gauth.GoogleError as e:
        return f"Google calendar is not working: {e.msg}"
    return f"calendar works for {got.get('id', 'the account')}."
