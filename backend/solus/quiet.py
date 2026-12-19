"""Quiet hours: nothing wakes him at a bad hour unless it cannot wait.

Solus speaks on its own now - reminders, watch fires, worker results, the
heartbeat - so the first thing that would annoy him is a 3am ping about a
page that changed. A non-urgent message that would land in his quiet hours is
held and delivered once, batched, at the start of his day.

What is never held: a reminder he set for a specific time (he chose that
time), and anything urgent - a failure of something he is waiting on, or a
safety or money matter. An urgent message that goes out during quiet hours
says why it did not wait, so the interruption is explainable.

The window is his local hours from config (quiet_start/quiet_end), and his
own messages during them change nothing: he is awake and talking, so the
window is about messages Solus starts.
"""
from __future__ import annotations

import re
import time

# what makes a message urgent enough to break the quiet window. Kept narrow:
# a false urgent is a 3am ping, a false held is a wait until morning, and the
# second is the cheaper mistake.
_URGENT = re.compile(
    r"(?i)\b(fail(ed|ure)?|error|broke(n)?|down|could not|couldn't|"
    r"did not (run|finish)|expired|unauthori[sz]ed|suspicious|breach|"
    r"password|leak|charged|payment (failed|declined)|declined|"
    r"overdraft|refund|money|rupees? \d|₹\s?\d|urgent|emergency|"
    r"asap|right now|immediately|hospital|accident)\b")

# a kind of message that is urgent by where it came from, whatever the words
URGENT_KINDS = frozenset({"failure", "money", "safety"})

# kinds that are never held, because he asked for the exact time
# AN ANSWER IS NOT AN AUTONOMOUS LINE. Quiet hours exist so nothing arrives
# at 3am that he did not ask for; a result he asked for is the reply to his
# own message, and holding it until morning means he asked at midnight and
# heard nothing. "reminder" is here for the same reason - he set the time.
NEVER_HELD = frozenset({"reminder", "answer"})


def window(cfg) -> tuple[int, int] | None:
    """(start_hour, end_hour) in his local time, or None when off."""
    try:
        start = int(getattr(cfg, "quiet_start", 23))
        end = int(getattr(cfg, "quiet_end", 7))
    except Exception:
        return None
    if start == end or not (0 <= start <= 23 and 0 <= end <= 23):
        return None
    return start, end


def in_window(hour: int, win: tuple[int, int] | None) -> bool:
    """True when this local hour is inside the quiet window.

    A window that wraps past midnight (23 -> 7) is the normal case.
    """
    if win is None:
        return False
    start, end = win
    if start > end:
        return hour >= start or hour < end
    return start <= hour < end


def is_urgent(text: str, kind: str = "") -> bool:
    if (kind or "").lower() in URGENT_KINDS:
        return True
    return bool(_URGENT.search(text or ""))


def hold(text: str, kind: str, hour: int, win: tuple[int, int] | None) -> str:
    """'send' or 'hold' for a message Solus starts, and never anything else.

    One decision point, so a new autonomous path cannot invent its own rule.
    """
    if (kind or "").lower() in NEVER_HELD:
        return "send"
    if not in_window(hour, win):
        return "send"
    if is_urgent(text, kind):
        return "send"
    return "hold"


def over_cap(n: int, cap: int, text: str, kind: str = "") -> bool:
    """True when today's messages Solus started have reached his ceiling.

    A ceiling is his preference and never a default: cap 0 (which is what
    ships) means no ceiling at all. The two exemptions the window already
    has apply here too - something he asked for (an answer, a reminder he
    set for a time) and anything urgent - because a ceiling that swallows
    a payment failure is a worse day than a noisy one. Everything else is
    held for the brief rather than dropped, so the count has a floor of
    silence and no message is lost to it.
    """
    if cap <= 0:
        return False
    if (kind or "").lower() in NEVER_HELD:
        return False
    return not is_urgent(text, kind) and n >= cap


def why_now(text: str, kind: str) -> str:
    """The line an urgent message carries so the interruption is explained."""
    if (kind or "").lower() in URGENT_KINDS:
        what = {"failure": "something you were waiting on failed",
                "money": "it is about money",
                "safety": "it is a safety matter"}.get(kind.lower(),
                                                       "it could not wait")
    elif is_urgent(text):
        what = "it reads as something that could not wait"
    else:
        what = "it could not wait"
    return f"(Sent during your quiet hours because {what}.)"


def morning_line(held: list) -> str:
    """The one batched message he reads at the start of his day."""
    n = len(held)
    head = (f"Held while you were asleep ({n}):" if n > 1
            else "Held while you were asleep:")
    lines = [head]
    for i, item in enumerate(held, 1):
        text = " ".join(str(item.get("text") or "").split())
        if n > 1:
            lines.append(f"{i}. {text}")
        else:
            lines.append(text)
    return "\n".join(lines)


def hour_in(tz: str, ts: float | None = None) -> int:
    """The hour of the day in his zone, from a zone name.

    Three quiet-hour paths read time.localtime(now).tm_hour and so read the
    BOX's hour: on a UTC box his 23:00-07:00 window became 05:30-13:30 his
    time, which is silent through his working day and awake all night (main
    12-16). They have no app to ask, so the zone name is the argument."""
    from datetime import datetime
    zone = None
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(str(tz)) if tz else None
    except Exception:          # noqa: BLE001 - an unknown zone is the box's
        zone = None
    return int(datetime.fromtimestamp(
        time.time() if ts is None else float(ts), zone).hour)


class NoClock(RuntimeError):
    """A quiet path asked for the hour by something that has no clock."""


def local_hour(app, now: float | None = None) -> int:
    """His local hour, through the app's own clock (tests move it).

    A CALLER WITH NO CLOCK IS AN ERROR, NOT THE WALL CLOCK (main 12-17). This
    fell back to `time.localtime(now or time.time())`, which is the BOX's
    hour: a double with no _local_now read the real clock silently, so a test
    on that shape passed or failed by the time of day it ran at - the same
    defect the goals window had one level up, and the fallback is what hid it.
    The production path always has a clock (the app), so a missing one is a
    caller's mistake and says so. An explicit instant is a clock on its own:
    now=<epoch> needs no app, only a zone.
    """
    clock = getattr(app, "_local_now", None)
    if clock is None:
        if now is None:
            raise NoClock(
                "quiet.local_hour needs a clock: pass now=<epoch>, or an app "
                "with _local_now() - the wall clock is not a default")
        cfg = getattr(app, "cfg", None)
        return hour_in(getattr(cfg, "timezone", "") or "", now)
    return int(clock(now).hour)
