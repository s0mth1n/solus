"""Relative-date arithmetic in code (original; dogfood C9: the model said
"next Monday" was a Tuesday). The front prompt gets the resolved dates
for the phrases in the owner's message, so the model copies them instead
of counting. Convention: "next <weekday>" and "<weekday>" / "this <weekday>"
are the first such day after today (today counts only for "this"/bare
when it is that weekday); "last <weekday>" is the most recent before today."""
import re
from datetime import date, datetime, timedelta

from . import quiet as _quiet


_ZONE = ""


def set_zone(tz: str) -> None:
    """The owner's zone, for the modules that hold no cfg of their own.

    Set once at boot from cfg.timezone. Every day key these modules build goes
    through it, so a module cannot quietly read the box's clock because
    threading a parameter was more work."""
    global _ZONE
    _ZONE = str(tz or "")


def zone() -> str:
    """The owner's zone as configured, or "" when the box has none set."""
    return _ZONE


class ZoneUnavailable(Exception):
    """The configured zone is set and this box cannot read it.

    A box with no zoneinfo database - Termux has no /usr/share/zoneinfo and no
    tzdata package for it, a minimal image has neither - resolves no zone name
    at all, so the config default (Asia/Calcutta) raised deep inside a turn and
    the owner was told "Something broke on my side. Try again?" about a box
    state that cannot change on a retry (main 12-20, #293). The exception
    carries the line he is told, so the reason is named where it is known.
    """

    def __init__(self, name, cause=None):
        self.name = str(name or "").strip()
        self.cause = cause
        super().__init__(self.sentence())

    def sentence(self) -> str:
        """One plain line for the owner: the cause, and the one fix."""
        if not database_present():
            return (f"This box has no time zone database, so I cannot read "
                    f"{self.name or 'the time zone in my config'}. Install "
                    f"it with pip install tzdata and restart me.")
        return (f"{self.name or 'The time zone in my config'} is not a zone "
                f"this box knows, so I cannot read times. Set timezone to a "
                f"zone name like Asia/Kolkata.")


def database_present() -> bool:
    """Does this box have any zone database at all?

    A name that cannot be found is either a bad name (the database is there
    and the name is not in it) or a box with no database (every name fails,
    UTC included). The two have different fixes, so they are told apart
    instead of being reported as one thing."""
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo("UTC")
        return True
    except Exception:      # noqa: BLE001 - absent IS the answer
        return False


def load(name):
    """The ZoneInfo for `name`; None when no zone is set.

    Empty means the box's own clock (config.example.yaml documents it). A
    name that cannot be read raises ZoneUnavailable rather than quietly
    moving his day: a wrong clock that looks right is worse than a refusal.
    """
    key = str(name or "").strip()
    if not key:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(key)
    except Exception as e:     # noqa: BLE001 - named and re-raised below
        raise ZoneUnavailable(key, e) from e


def owner_str(ts: float, fmt: str = "%H:%M") -> str:
    """A timestamp as he reads it: fmt_in in the zone set at boot.

    Every sentence that shows a time or a date goes through this or through
    agent._owner_str, which is the same thing with a cfg in hand. A bare
    time.strftime(..., time.localtime(ts)) is the box's clock, and on the live
    box that is UTC - so a 07:00 schedule was reported to him as 01:30."""
    return fmt_in(zone(), ts, fmt)


def fmt_in(tz: str, ts: float, fmt: str) -> str:
    """A timestamp formatted in his zone. One place that turns a zone name
    into a strftime, so no caller has to remember which clock it reads."""
    import time as _t
    z = load(tz)
    return datetime.fromtimestamp(
        _t.time() if ts is None else float(ts), z).strftime(fmt)


def hour_in(tz: str, ts: float | None = None) -> int:
    """The hour of the day in his zone. The date lives here, so the hour does
    too; quiet.py has the same helper for the three paths that needed it
    first, and the two are the same three lines."""
    import time as _t
    z = load(tz)
    return datetime.fromtimestamp(
        _t.time() if ts is None else float(ts), z).hour


def owner_day(ts: float | None = None) -> str:
    """His calendar day, from the zone set at boot."""
    return day_in(_ZONE, ts)


def day_in(tz: str, ts: float | None = None) -> str:
    """The calendar day in his zone, as YYYY-MM-DD.

    A day key built with time.localtime is the BOX's day: on a UTC box the
    daily fire cap reset at 05:30 his time, so a job could fire twice in one of
    his days or be paused early in the next (main 12-16). The hour helper is in
    quiet.py because three paths there needed it first; this is the date.
    """
    import time as _t
    ts = _t.time() if ts is None else float(ts)
    # AN UNPARSEABLE ZONE IS A CONFIG ERROR, NOT A REASON TO GUESS (main
    # 12-16): an empty zone means the box is all there is, and that is
    # documented; a zone that was SET and cannot be read would silently
    # move his day, so it refuses rather than guessing. The refusal names
    # the cause now, and the missing database is told apart from a bad name
    # (main 12-20, #293).
    zone = load(tz)
    return datetime.fromtimestamp(ts, zone).strftime("%Y-%m-%d")


def date_in(tz: str, ts: float | None = None) -> date:
    """The calendar day in his zone, as a date, for the callers that compare
    days instead of printing them.

    day_in is the same decision with a string at the end. A caller that needs
    a date used to reach for `datetime.now(usage.TZ).date()` instead, and that
    is a SECOND holder of the owner's zone: usage.configure runs inside the
    app's boot, so every writer that never booted the app (an import, a
    script, a tool that builds its own Store) had usage.TZ as None and got the
    BOX's day - at 01:00 his time a fact saying "yesterday" was pinned to the
    day before his (store._remember, main 12-20)."""
    import time as _t
    ts = _t.time() if ts is None else float(ts)
    # the same refusal day_in makes: a zone that was SET and cannot be
    # read is a config error, and guessing would move his day
    zone = load(tz)
    return datetime.fromtimestamp(ts, zone).date()


def owner_date(ts: float | None = None) -> date:
    """His calendar day as a date, from the zone set at boot."""
    return date_in(_ZONE, ts)


_WD = ["monday", "tuesday", "wednesday", "thursday", "friday",
       "saturday", "sunday"]
_MON = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}
_MON.update({k[:3]: v for k, v in list(_MON.items())})
_MON["sept"] = 9
_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4,
        "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
        "twelve": 12, "fourteen": 14}

# Hinglish day and clock words: his language, as the ASR writes it. The
# ASR produces Devanagari, so the words are read through the same
# transliterator the voice turn uses (translit.to_latin) and matched in
# Latin - one vocabulary in two scripts, not a second table to keep in
# step with the first. The spellings below are both how he types them
# and what the transliterator actually emits for the Devanagari forms.
_HI_DAY = {"aaj": 0, "aj": 0, "kal": 1, "parso": 2, "parason": 2}
# "kal" and "parso" count both ways in Hindi. Read forward: a reminder is
# made about a day that has not happened yet, and the reply names the
# date it took, so a past reading is visible and he can correct it.
_HI_PART = {"subah": "morning", "dopahar": "afternoon",
            "sham": "evening", "shaam": "evening",
            "rat": "night", "raat": "night"}
# clock numbers, only ever read in front of "baje" - "car" and "do" and
# "sat" are English words too, and "<number> baje" is the only place
# Hindi puts them.
_HI_NUM = {"ek": 1, "do": 2, "tin": 3, "teen": 3, "car": 4, "char": 4,
           "chaar": 4, "pac": 5, "panc": 5, "panch": 5, "paanch": 5, "chhah": 6,
           "chhe": 6, "chhey": 6, "sat": 7, "saat": 7, "aath": 8,
           "nau": 9, "das": 10, "gyarah": 11, "barah": 12}
# the hour a part of day stands for, when he names the part and not the
# clock (owner ruling 12-11: a part of day uses a sensible hour, says
# which, and lets him correct it)
_HI_PART_H = {"morning": 9, "afternoon": 14, "evening": 18, "night": 21}
_DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def in_latin(text: str) -> str:
    """His message in the Latin letters the vocabulary below is written
    in. Devanagari is transliterated by the library the voice turn
    already uses, so the words are read the same way whichever script
    reached us; anything else is only lowercased."""
    t = text or ""
    if _DEVANAGARI.search(t):
        try:
            from . import translit
            t = translit.to_latin(t)
        except Exception:
            pass
    # the transliterator marks the chandrabindu on a nasalised vowel
    # (\u092a\u093e\u0901\u091a -> "pa~c"); the mark is not a letter
    return t.replace("~", "").lower()


def clock(text: str):
    """(hour, minute) for a Hinglish clock in the text, or None.

    "kal shaam paanch baje" -> 17:00: the part of day says which half of
    the day the number means. "teen baje" with no part of day is the
    afternoon (hours 1-4 are only said of the afternoon in practice); a
    bare part of day is the hour _HI_PART_H gives it."""
    t = in_latin(text)
    part = None
    for w, name in _HI_PART.items():
        if re.search(r"\b" + w + r"\b", t):
            part = name
            break
    m = re.search(r"\b([a-z]+|\d{1,2})\s*baje\b", t)
    if not m:
        return (_HI_PART_H[part], 0) if part else None
    w = m.group(1)
    hour = int(w) if w.isdigit() else _HI_NUM.get(w)
    if hour is None or not 1 <= hour <= 12:
        return None
    if part:
        if part == "morning":
            hour = hour % 12          # "subah nau baje" is 9, not 21
        elif part == "night" and hour <= 4:
            hour = hour % 12          # "raat do baje" is 2am, not 14
        elif hour < 12:
            hour += 12                # "dopahar teen baje" is 15
    elif hour <= 4:
        hour += 12
    return (hour % 24, 0)


def when(text: str, today: date):
    """(day, hour, minute) for a Hinglish day and clock phrase, or None.

    hour and minute are None when he named a day and no clock: a bare
    day is a question the caller asks, not an hour we invent."""
    t = in_latin(text)
    day = None
    for w, k in _HI_DAY.items():
        if re.search(r"\b" + w + r"\b", t):
            day = today + timedelta(days=k)
            break
    c = clock(t)
    if day is None and c is None:
        return None
    if c is None:
        return (day, None, None)
    return (day or today, c[0], c[1])


def fmt(d: date) -> str:
    return d.strftime("%A %Y-%m-%d")


def _n(s: str) -> int:
    return int(s) if s.isdigit() else _NUM.get(s, 0)


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    import calendar
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def weekday_on_or_after(today: date, wd: int, strict: bool) -> date:
    delta = (wd - today.weekday()) % 7
    if strict and delta == 0:
        delta = 7
    return today + timedelta(days=delta)


def _md(today: date, day: int, mon: int, year: int | None):
    try:
        if year:
            return date(year, mon, day)
        d = date(today.year, mon, day)
        return d if d >= today else date(today.year + 1, mon, day)
    except ValueError:
        return None


def resolve(text: str, today: date) -> list:
    """[(phrase, date)] for the dates the text names, in order."""
    t = in_latin(text)
    out, seen = [], set()

    def add(phrase, d):
        if d and phrase not in seen:
            seen.add(phrase)
            out.append((phrase, d))
    for m in re.finditer(r"\b(day after tomorrow|tomorrow|tmrw|today|"
                         r"tonight|yesterday)\b", t):
        w = m.group(1)
        k = {"day after tomorrow": 2, "tomorrow": 1, "tmrw": 1,
             "yesterday": -1}.get(w, 0)
        add(w, today + timedelta(days=k))
    for m in re.finditer(r"\b(" + "|".join(_HI_DAY) + r")\b", t):
        add(m.group(1), today + timedelta(days=_HI_DAY[m.group(1)]))
    wd_re = "|".join(_WD)
    for m in re.finditer(rf"\b(next|this|last|coming|on)?\s*({wd_re})\b", t):
        mod, name = m.group(1) or "", m.group(2)
        wd = _WD.index(name)
        if mod == "last":
            d = today - timedelta(days=((today.weekday() - wd) % 7) or 7)
        elif mod in ("next", "coming"):
            d = weekday_on_or_after(today, wd, True)
        else:
            d = weekday_on_or_after(today, wd, False)
        add((mod + " " + name).strip(), d)
    for m in re.finditer(r"\bin\s+(\d+|a|an|one|two|three|four|five|six|"
                         r"seven|eight|nine|ten|twelve|fourteen)\s+"
                         r"(day|week|month)s?\b", t):
        n = _n(m.group(1))
        u = m.group(2)
        d = add_months(today, n) if u == "month" else \
            today + timedelta(days=n * (7 if u == "week" else 1))
        add(m.group(0), d)
    for m in re.finditer(r"\b(\d+|a|an|one|two|three|four|five|six|seven|"
                         r"eight|nine|ten|twelve|fourteen)\s+"
                         r"(day|week|month)s?\s+(ago|from now|later)\b", t):
        n = _n(m.group(1)) * (-1 if m.group(3) == "ago" else 1)
        u = m.group(2)
        d = add_months(today, n) if u == "month" else \
            today + timedelta(days=n * (7 if u == "week" else 1))
        add(m.group(0), d)
    if re.search(r"\bnext week\b", t):
        add("next week (Monday)", weekday_on_or_after(today, 0, True))
    if re.search(r"\bnext month\b", t):
        add("next month", add_months(today, 1))
    # "IN MARCH" IS A DATE (12-19): a month with no day was not resolved at
    # all, so "we're going to goa in march" stored his words with nothing
    # pinned and a question about March could not find it by date. The first
    # of that month is the only day the phrase names; it rolls to next year
    # when the month has passed, which is what _md already does.
    _mons2 = "|".join(sorted(_MON, key=len, reverse=True))
    for m in re.finditer(rf"\bin\s+({_mons2})\b", t):
        add(m.group(0), _md(today, 1, _MON[m.group(1)], None))
    mons = "|".join(sorted(_MON, key=len, reverse=True))
    for m in re.finditer(
            rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({mons})\b"
            rf"(?:,?\s+(\d{{4}}))?", t):
        add(m.group(0), _md(today, int(m.group(1)), _MON[m.group(2)],
                            int(m.group(3)) if m.group(3) else None))
    for m in re.finditer(
            rf"\b({mons})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?",
            t):
        add(m.group(0), _md(today, int(m.group(2)), _MON[m.group(1)],
                            int(m.group(3)) if m.group(3) else None))
    return out


def hint(text: str, today: date) -> str:
    """The prompt block for a message, or ""."""
    rs = resolve(text, today)
    if not rs:
        return ""
    c = clock(text)
    lines = []
    for phrase, d in rs[:6]:
        gap = (d - today).days
        rel = "today" if gap == 0 else (
            f"in {gap} days" if gap > 0 else f"{-gap} days ago")
        # the clock a Hinglish day word came with ("kal shaam paanch
        # baje"): the model copies the hour instead of recounting it
        at = f" {c[0]:02d}:{c[1]:02d}" if c and phrase.strip() in _HI_DAY else ""
        lines.append(f'- "{phrase.strip()}" = {fmt(d)}{at} ({rel})')
    return ("\nDates in his message, worked out in code from today "
            f"({fmt(today)}); use these exactly, do not recount:\n"
            + "\n".join(lines) + "\n")


_RELATIVE = re.compile(
    r"\b(day after tomorrow|tomorrow|tmrw|yesterday|tonight|"
    r"(?:next|this|last|coming)\s+(?:monday|tuesday|wednesday|thursday|"
    r"friday|saturday|sunday|week|month)|in\s+(?:\d+|a|an|one|two|three|"
    r"four|five|six|seven|ten|twelve|fourteen)\s+(?:day|week|month)s?|"
    r"(?:\d+|a|an|one|two|three|four|five|six|seven|ten)\s+"
    r"(?:day|week|month)s?\s+(?:ago|from now)|in\s+(?:january|february|"
    r"march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec))\b", re.I)


def annotate(text: str, today: date) -> str:
    """A stored fact keeps a relative phrase as the owner said it, plus
    the absolute date worked out when it was told: "dentist next monday"
    becomes "dentist next monday (resolved: next monday = Monday 2026-12-14)". Without this the
    phrase is re-read against a different today at recall time (dogfood
    C9). Text with no relative phrase, or already annotated, is returned
    unchanged."""
    if not text or "(resolved: " in text or not _RELATIVE.search(text):
        return text
    notes = []
    for phrase, d in resolve(text, today):
        if _RELATIVE.fullmatch(phrase.strip()) or _RELATIVE.search(phrase):
            notes.append(f"{phrase.strip()} = {fmt(d)}")
    if not notes:
        return text
    return f"{text.rstrip()} (resolved: {'; '.join(notes[:3])})"


def dur(seconds) -> str:
    """A duration in the shortest unit that still carries what is left.

    Integer division with no remainder is how "0h ago" and "every 0min"
    happen: 1800 seconds divided by 3600 is 0, and the zero is printed as
    if it were the answer. Every unit here is reached only when the value
    is at least one of it, and the unit shrinks to fit: 45s, 30min, 2h, 3d.
    Never returns a zero count.
    """
    try:
        s = float(seconds)
    except (TypeError, ValueError):
        return "0s"
    s = max(0.0, s)
    if s < 60:
        return f"{max(1, int(round(s)))}s"
    if s < 3600:
        return f"{int(s // 60)}min"
    if s < 86400:
        return f"{int(s // 3600)}h"
    return f"{int(s // 86400)}d"
