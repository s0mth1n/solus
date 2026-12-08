"""Tiny 5-field cron matcher (minute hour day-of-month month day-of-week).

Supports * , */n , a , a-b and comma lists. Day-of-week is 0-6 with
Sunday=0 (7 is also Sunday). When both day-of-month and day-of-week are
restricted, a day matches when either does (the standard cron rule).
No external deps, so it runs fine under Termux.
"""

from __future__ import annotations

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


def cron_next(expr: str, after: float | None = None, tz=None) -> float:
    """Epoch of the next fire strictly after `after` (default now), in the
    given timezone (a zoneinfo name or ZoneInfo; default: process local).
    The walk skips by month, day and hour, so far dates (a Feb 29 job
    years away) resolve without a minute-by-minute scan; it gives up ten
    years out."""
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
