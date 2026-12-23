"""Cron for schedules: croniter when the box has it, a small matcher when not.

A cron parser is a solved problem, so this module does not try to solve it
again: with croniter installed (requirements.txt) every expression croniter
understands is understood here too, including the aliases (@daily, @hourly)
and the forms the small matcher refuses (last day of the month, the second
Monday, the nearest weekday). croniter also handles daylight saving, which
the small matcher does not.

The small matcher stays as the fallback for a box that cannot install it
(Termux, an offline install): * , */n , a , a-b and comma lists, day-of-week
0-6 with Sunday=0 and 7 also Sunday, and the standard "either day field"
rule. Both are driven through the same two functions, so a caller never
knows which one answered, and the fallback is what the tests pin when they
take croniter away.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


_MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_DAYS = {d: i for i, d in enumerate(
    "sun mon tue wed thu fri sat".split())}


def _field(spec: str, lo: int, hi: int, names: dict | None = None) -> set:
    def _num(x: str) -> int:
        if names:
            v = names.get(x[:3].lower())     # MON-FRI, JAN-DEC, any case
            if v is not None:
                # the name has to be the whole token: reading "MON#2" as
                # plain Monday turned "the second Monday" into every Monday
                # and fired a reminder once a week (12-16)
                if x[3:].strip().lower() not in ("", "s"):
                    raise ValueError(f"cannot read {x!r} as a day or month")
                return v
        return int(x)
    out: set = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            step = int(s)
            if step < 1:
                raise ValueError("bad step")
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = (_num(x) for x in part.split("-", 1))
        else:
            a = b = _num(part)
        if a < lo or b > hi or a > b:
            raise ValueError(f"field value {a}-{b} outside {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return out


def parse_cron(expr: str) -> tuple:
    """Validate a 5-field expression; returns the field sets."""
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError("want exactly 5 fields")
    mins, hrs, dom, mon, dow = (_field(f, lo, hi, names)
                                for f, (lo, hi), names in zip(
                                    fields, _RANGES,
                                    (None, None, None, _MONTHS, _DAYS)))
    dow = {d % 7 for d in dow}            # 7 -> 0 (Sunday)
    return mins, hrs, dom, mon, dow


def _croniter():
    """croniter, or None on a box that does not have it."""
    try:
        from croniter import croniter
    except Exception:      # noqa: BLE001 - an absent dep is the fallback
        return None
    return croniter


def _zone(tz):
    """A tzinfo for a zone name, or the process local zone. croniter needs a
    real zone: handed a naive datetime it answers in UTC, which put a
    "7:30" reminder five and a half hours out on this box."""
    if tz:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            return tz if isinstance(tz, ZoneInfo) else ZoneInfo(str(tz))
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            pass
    return datetime.now().astimezone().tzinfo


#: "mm hh 31L * *": the 29th, 30th or 31st of every month, or the month's
#: last day when it is shorter (12-19). Neither croniter nor the small
#: matcher can say "the 30th, or the 28th in February" - croniter's L is only
#: "the last day" - so this one form is answered here, the same way on every
#: box. A plain "31" would skip seven months a year without a word.
_CLAMPED = re.compile(r"^(\d{1,2})\s+(\d{1,2})\s+(29|30|31)L\s+\*\s+\*$")


def clamped_day(expr: str):
    """(minute, hour, day) for a clamped month-end expression, else None."""
    m = _CLAMPED.match(str(expr or "").strip())
    if not m:
        return None
    mm, hh, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if mm > 59 or hh > 23:
        return None
    return mm, hh, day


def _clamped_next(mm: int, hh: int, day: int, after: float, tz) -> float:
    import calendar
    zone = _zone(tz)
    start = datetime.fromtimestamp(after, tz=zone)
    y, mo = start.year, start.month
    for _ in range(14):
        d = min(day, calendar.monthrange(y, mo)[1])
        cand = datetime(y, mo, d, hh, mm, tzinfo=zone).timestamp()
        if cand > after:
            return cand
        y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    raise ValueError("no fire time within a year")


def parse_cron_checked(expr: str) -> bool:
    """True when the expression is one this box can schedule. Uses croniter
    when it is there, so the aliases and the extended forms are accepted
    rather than refused as unreadable."""
    if clamped_day(expr):
        return True
    c = _croniter()
    if c is not None:
        return bool(c.is_valid(str(expr or "").strip()))
    try:
        parse_cron(expr)
        return True
    except (ValueError, KeyError, IndexError):
        return False


def cron_next(expr: str, after: float | None = None, tz=None) -> float:
    """Epoch of the next fire strictly after `after` (default now), in the
    given timezone (a zoneinfo name or ZoneInfo; default: process local).
    The walk skips by month, day and hour, so far dates (a Feb 29 job
    years away) resolve without a minute-by-minute scan; it gives up ten
    years out."""
    base0 = after if after is not None else time.time()
    cl = clamped_day(expr)
    if cl:
        return _clamped_next(*cl, base0, tz)
    c = _croniter()
    if c is not None:
        zone = _zone(tz)
        start = datetime.fromtimestamp(base0, tz=zone)
        return float(c(str(expr or "").strip(), start).get_next(float))
    mins, hrs, dom, mon, dow = parse_cron(expr)
    zone = None
    if tz:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            zone = tz if isinstance(tz, ZoneInfo) else ZoneInfo(str(tz))
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            zone = None     # unknown zone: fall back to process local
    base = after if after is not None else time.time()
    dt = datetime.fromtimestamp(base, tz=zone)
    dt = (dt + timedelta(minutes=1)).replace(second=0, microsecond=0)
    dom_any = dom == set(range(1, 32))
    dow_any = dow == set(range(7))
    limit = dt + timedelta(days=366 * 10)
    while dt <= limit:
        if dt.month not in mon:
            dt = (dt.replace(day=1, hour=0, minute=0)
                  + timedelta(days=32)).replace(day=1)
            continue
        cdow = (dt.weekday() + 1) % 7       # cron Sunday=0; weekday() Monday=0
        if dom_any and dow_any:
            day_ok = True
        elif dom_any:
            day_ok = cdow in dow
        elif dow_any:
            day_ok = dt.day in dom
        else:
            day_ok = dt.day in dom or cdow in dow
        if not day_ok:
            dt = (dt + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if dt.hour not in hrs:
            dt = (dt + timedelta(hours=1)).replace(minute=0)
            continue
        if dt.minute not in mins:
            dt += timedelta(minutes=1)
            continue
        return dt.timestamp()
    raise ValueError("no fire time within ten years")

def cadence_words(every_seconds, cron: str | None) -> str:
    """A repeat the way he would say it, for a reply that names both.

    A daily cron says "every day at 08:00" because that is what it is; any
    other expression is named as the expression, which is honest about what
    the store holds rather than guessing at a phrase it cannot know.
    """
    if cron:
        cl = clamped_day(cron)
        if cl:
            mm, hh, day = cl
            nth = {29: "29th", 30: "30th", 31: "31st"}[day]
            return (f"on the {nth} of every month at {hh:02d}:{mm:02d}, "
                    "or the last day in a shorter month")
        m = re.fullmatch(r"(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+\*",
                         str(cron).strip())
        if m:
            return f"every day at {int(m.group(2)):02d}:{int(m.group(1)):02d}"
        return f"on the cron {cron}"
    every = int(every_seconds or 0)
    if every and every % 86400 == 0:
        n = every // 86400
        return "every day" if n == 1 else f"every {n} days"
    if every and every % 3600 == 0:
        n = every // 3600
        return "every hour" if n == 1 else f"every {n} hours"
    n = max(1, every // 60)
    return "every minute" if n == 1 else f"every {n} minutes"
