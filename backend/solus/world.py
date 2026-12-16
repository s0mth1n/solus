"""Small world facts the agent can answer without a model: the weather, a
conversion, and date arithmetic.

Three tools that used to be answered by the model out of its own head, where
they are wrong often enough to matter: "next Monday" landed on the wrong day
(docs/COMPARISON.md, row 10), and a conversion or a forecast invented by a
model is a number he cannot check. Everything here is computed or fetched by
code, and every function returns a line for him or an ``error:`` line, never
a guess.

Nothing in this module touches the network. The two fetchers take the bytes
they were given, so the parsing and the wording can be tested on a canned
payload with no socket open; tools.py owns the request.
"""

from __future__ import annotations

import datetime as _dt

# ---------- weather ----------

# Open-Meteo's WMO weather codes, in their own words. Grouped rather than
# spelled out one by one: a forecast line does not need to tell drizzle from
# freezing drizzle, and a table of 28 strings is a table with 28 chances to be
# wrong.
_WMO = {
    0: "clear",
    1: "mostly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain",
    66: "freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "heavy showers",
    85: "snow showers", 86: "heavy snow showers",
    95: "a thunderstorm", 96: "a thunderstorm with hail",
    99: "a thunderstorm with heavy hail",
}


def weather_words(code) -> str:
    """The code as words; an unknown code says so rather than guessing."""
    try:
        return _WMO.get(int(code), "an unlisted condition (%s)" % code)
    except (TypeError, ValueError):
        return "an unlisted condition (%s)" % (code,)


def weather_line(place: str, payload: dict, days: int = 1) -> str:
    """One line per day from an Open-Meteo forecast payload.

    The current block is used when it is there and the first daily row when it
    is not, so a payload with only ``daily`` still answers. A payload with
    neither is an error line, not an empty answer.
    """
    cur = payload.get("current") or {}
    daily = payload.get("daily") or {}
    dates = daily.get("time") or []
    if not cur and not dates:
        return ("error: the weather service answered without a forecast. "
                "Nothing was read from it.")
    bits = []
    if cur:
        now = []
        if cur.get("temperature_2m") is not None:
            now.append("%sC" % _num(cur["temperature_2m"]))
        if cur.get("apparent_temperature") is not None:
            now.append("feels %sC" % _num(cur["apparent_temperature"]))
        if cur.get("weather_code") is not None:
            now.append(weather_words(cur["weather_code"]))
        if cur.get("wind_speed_10m") is not None:
            now.append("wind %s km/h" % _num(cur["wind_speed_10m"]))
        if now:
            bits.append("now in %s: %s" % (place, ", ".join(now)))
    highs = daily.get("temperature_2m_max") or []
    lows = daily.get("temperature_2m_min") or []
    rains = daily.get("precipitation_probability_max") or []
    codes = daily.get("weather_code") or []
    want = max(1, min(int(days or 1), 7))
    for i, day in enumerate(dates[:want]):
        row = []
        hi = highs[i] if i < len(highs) else None
        lo = lows[i] if i < len(lows) else None
        if hi is not None and lo is not None:
            row.append("%s to %sC" % (_num(lo), _num(hi)))
        elif hi is not None:
            row.append("high %sC" % _num(hi))
        if i < len(codes):
            row.append(weather_words(codes[i]))
        if i < len(rains) and rains[i] is not None:
            row.append("rain %s%%" % _num(rains[i]))
        if not row:
            continue
        label = "today" if i == 0 else _day_label(day)
        bits.append("%s %s" % (label, ", ".join(row)))
    if not bits:
        return ("error: the weather service answered, but with no numbers I "
                "can read. Nothing was reported.")
    return "; ".join(bits) + "."


def place_line(results: list, asked: str) -> str:
    """The name to print for a geocoded place: the service's own label,
    with the region so two Springfields are not the same Springfield."""
    if not results:
        return ""
    top = results[0] or {}
    name = str(top.get("name") or asked).strip()
    region = str(top.get("admin1") or "").strip()
    country = str(top.get("country_code") or top.get("country") or "").strip()
    tail = ", ".join([p for p in (region, country) if p])
    return "%s (%s)" % (name, tail) if tail else name


def _num(value) -> str:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    return ("%d" % f) if abs(f - round(f)) < 0.05 else ("%.1f" % f)


def _day_label(day: str) -> str:
    try:
        d = _dt.date.fromisoformat(str(day)[:10])
    except ValueError:
        return str(day)
    return d.strftime("%A")


# ---------- conversion ----------

# One base unit per family. Temperature is not here on purpose: it needs an
# offset, not a factor, so it is handled separately rather than pretending a
# multiplier is enough.
_UNITS = {
    "length": {"base": "m", "m": 1.0, "km": 1000.0, "cm": 0.01,
               "mm": 0.001, "mi": 1609.344, "mile": 1609.344,
               "miles": 1609.344, "yd": 0.9144, "ft": 0.3048,
               "foot": 0.3048, "feet": 0.3048, "in": 0.0254,
               "inch": 0.0254, "inches": 0.0254},
    "mass": {"base": "kg", "kg": 1.0, "g": 0.001, "mg": 1e-06,
             "lb": 0.45359237, "lbs": 0.45359237, "pound": 0.45359237,
             "pounds": 0.45359237, "oz": 0.028349523125,
             "ounce": 0.028349523125, "tonne": 1000.0, "t": 1000.0},
    "volume": {"base": "l", "l": 1.0, "litre": 1.0, "liter": 1.0,
               "ml": 0.001, "gal": 3.785411784, "gallon": 3.785411784,
               "qt": 0.946352946, "pint": 0.473176473, "cup": 0.2365882365,
               "tbsp": 0.0147867648, "tsp": 0.00492892159},
    "speed": {"base": "mps", "mps": 1.0, "kmh": 0.277777778,
              "kph": 0.277777778, "mph": 0.44704, "knot": 0.514444444,
              "knots": 0.514444444},
    "data": {"base": "byte", "byte": 1.0, "kb": 1000.0, "mb": 1e06,
             "gb": 1e09, "tb": 1e12, "kib": 1024.0, "mib": 1048576.0,
             "gib": 1073741824.0, "tib": 1099511627776.0},
    "time": {"base": "s", "s": 1.0, "sec": 1.0, "second": 1.0,
             "min": 60.0, "minute": 60.0, "h": 3600.0, "hr": 3600.0,
             "hour": 3600.0, "day": 86400.0, "week": 604800.0},
}

_TEMP_ALIASES = {"c": "c", "celsius": "c", "centigrade": "c",
                 "f": "f", "fahrenheit": "f",
                 "k": "k", "kelvin": "k"}


def known_units() -> str:
    """The list a refusal quotes, so an unknown unit is answered with the
    ones that would have worked."""
    fams = ", ".join(sorted(_UNITS))
    return ("length, mass, volume, speed, data and time units "
            "(m, km, mi, ft, in, kg, lb, oz, l, ml, gal, km/h, mph, "
            "MB, GB, s, min, h, day ...), C/F/K, and currency codes")


def convert(value, frm: str, to: str) -> str:
    """``1.5 km`` in miles, ``30 C`` in F, or ``20 usd`` in inr.

    Currency is not converted here: it needs a rate, and a rate this function
    invented would be the same guess the tool exists to avoid. The caller
    fetches it and calls :func:`convert_with_rate`.
    """
    a = str(frm or "").strip().lower().rstrip(".")
    b = str(to or "").strip().lower().rstrip(".")
    if not a or not b:
        return "error: give me the unit to convert from and to."
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "error: %r is not a number." % (value,)
    if a in _TEMP_ALIASES and b in _TEMP_ALIASES:
        return _temp(v, _TEMP_ALIASES[a], _TEMP_ALIASES[b])
    for family, table in _UNITS.items():
        if a in table and b in table:
            out = v * table[a] / table[b]
            return "%s %s is %s %s" % (_fmt(v), a, _fmt(out), b)
    if a in _TEMP_ALIASES or b in _TEMP_ALIASES:
        return ("error: temperature converts only to another temperature "
                "unit (C, F or K).")
    return ("error: I do not know %s to %s. I can do %s."
            % (a, b, known_units()))


def convert_with_rate(value, frm: str, to: str, rate: float,
                      as_of: str = "") -> str:
    """Currency with a rate the caller fetched. ``rate`` is how many ``to``
    one ``frm`` buys."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "error: %r is not a number." % (value,)
    try:
        r = float(rate)
    except (TypeError, ValueError):
        return "error: no usable exchange rate came back. Nothing converted."
    out = v * r
    line = "%s %s is %s %s" % (_fmt(v), str(frm).upper(), _fmt(out),
                               str(to).upper())
    if as_of:
        line += " at the rate published %s" % as_of
    return line


def is_currency(unit: str) -> bool:
    u = str(unit or "").strip()
    return len(u) == 3 and u.isalpha() and u.upper() not in {
        "SEC", "MIN", "DAY", "MIB", "GIB", "KIB", "TIB", "MB"}


def _temp(v: float, a: str, b: str) -> str:
    kelvin = {"c": v + 273.15, "f": (v - 32) * 5 / 9 + 273.15,
              "k": v}[a]
    out = {"c": kelvin - 273.15, "f": (kelvin - 273.15) * 9 / 5 + 32,
           "k": kelvin}[b]
    return "%s %s is %s %s" % (_fmt(v), a.upper(), _fmt(out), b.upper())


def _fmt(x: float) -> str:
    if abs(x - round(x)) < 1e-9:
        return "%d" % round(x)
    if abs(x) >= 1000:
        return "%.1f" % x
    return ("%.4f" % x).rstrip("0").rstrip(".")


# ---------- dates ----------

def date_math(op: str, date: str = "", date2: str = "",
              days: int = 0, today: _dt.date | None = None) -> str:
    """Weekday of a date, days between two dates, or a date shifted by days.

    Dates are read as calendar dates in his own zone, so "between" never
    depends on what time it is now. An unparseable date is an error line with
    the shape that works, not a silent today.
    """
    today = today or _dt.date.today()
    op = str(op or "").strip().lower()
    if op in ("", "weekday", "day"):
        if not date:
            return "error: which date? Give one as 2027-02-03."
        d, err = _parse(date)
        if err:
            return err
        rel = (d - today).days
        when = ("today" if rel == 0 else "tomorrow" if rel == 1
                else "yesterday" if rel == -1
                else "in %d days" % rel if rel > 0
                else "%d days ago" % -rel)
        return "%s is a %s (%s)." % (d.isoformat(), d.strftime("%A"), when)
    if op in ("between", "diff", "days_between"):
        a, err = _parse(date)
        if err:
            return err
        b, err = _parse(date2)
        if err:
            return err
        n = (b - a).days
        if n == 0:
            return "%s and %s are the same day." % (a.isoformat(),
                                                    b.isoformat())
        return "%s to %s is %d day%s." % (a.isoformat(), b.isoformat(),
                                          abs(n), "" if abs(n) == 1 else "s")
    if op in ("add", "shift", "plus", "minus"):
        d, err = _parse(date)
        if err:
            return err
        try:
            n = int(days)
        except (TypeError, ValueError):
            return "error: add needs a whole number of days."
        out = d + _dt.timedelta(days=n)
        return "%s plus %d days is %s, a %s." % (
            d.isoformat(), n, out.isoformat(), out.strftime("%A"))
    return ("error: I know three date operations: weekday, between and add. "
            "%r is not one of them." % (op,))


def _parse(text: str):
    s = str(text or "").strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d",
                "%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y"):
        try:
            return _dt.datetime.strptime(s, fmt).date(), ""
        except ValueError:
            continue
    return None, ("error: %r is not a date I can read. Give it as "
                  "2027-02-03, or 3 February 2027." % (text,))
