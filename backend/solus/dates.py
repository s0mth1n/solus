"""Relative-date arithmetic in code (original; dogfood C9: the model said
"next Monday" was a Tuesday). The front prompt gets the resolved dates
for the phrases in the owner's message, so the model copies them instead
of counting. Convention: "next <weekday>" and "<weekday>" / "this <weekday>"
are the first such day after today (today counts only for "this"/bare
when it is that weekday); "last <weekday>" is the most recent before today."""
import re
from datetime import date, timedelta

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
    t = (text or "").lower()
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
    lines = []
    for phrase, d in rs[:6]:
        gap = (d - today).days
        rel = "today" if gap == 0 else (
            f"in {gap} days" if gap > 0 else f"{-gap} days ago")
        lines.append(f'- "{phrase.strip()}" = {fmt(d)} ({rel})')
    return ("\nDates in his message, worked out in code from today "
            f"({fmt(today)}); use these exactly, do not recount:\n"
            + "\n".join(lines) + "\n")


_RELATIVE = re.compile(
    r"\b(day after tomorrow|tomorrow|tmrw|yesterday|tonight|"
    r"(?:next|this|last|coming)\s+(?:monday|tuesday|wednesday|thursday|"
    r"friday|saturday|sunday|week|month)|in\s+(?:\d+|a|an|one|two|three|"
    r"four|five|six|seven|ten|twelve|fourteen)\s+(?:day|week|month)s?|"
    r"(?:\d+|a|an|one|two|three|four|five|six|seven|ten)\s+"
    r"(?:day|week|month)s?\s+(?:ago|from now))\b", re.I)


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
