"""Coming back after the box was down, said in one line.

A restart used to say what it cut off and nothing about the gap itself: how
long it was away, or what came due while it was. For a short outage that is
a sentence; for a long one the honest thing is a summary rather than a
replay, and anything that will not be answered has to be named (main
12-16).
"""
from __future__ import annotations

#: past this, the line summarises in counts instead of naming each thing
LONG_OUTAGE_S = 6 * 3600
#: more than this many messages and it counts them instead of listing them
MANY_MESSAGES = 4
#: a missed slot younger than this is run late instead of given up on
CATCHUP_WINDOW_S = 24 * 3600
#: a downtime longer than this is not a downtime: it is a unit mistake or a
#: wrong stamp, and the gap is reported as unknown instead (#297)
MAX_GAP_S = 10 * 365 * 24 * 3600


def valid_pulse(last_pulse, now: float | None = None) -> float | None:
    """The last pulse as an epoch second, or None when the record cannot say.

    Kept separate from `gap_since` on purpose (#297 review): the clean-shutdown
    marker is an epoch timestamp and the downtime is an elapsed count, and
    comparing one against the other is how an old marker from a previous boot
    came to look current. Callers that compare timestamps take this; callers
    that only need a duration take the gap.
    """
    import math
    import time as _t
    try:
        v = float(last_pulse)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    now = _t.time() if now is None else float(now)
    if v <= 1e9 or v > now + 60:
        return None
    return v


def gap_reason(last_pulse, now: float | None = None) -> str:
    """Why a gap is unknown: "" when it is known, else "unreadable",
    "implausible" or "future".

    A STAMP THAT IS READABLE BUT NOT BELIEVABLE IS NOT AN UNREADABLE ONE
    (#297 review, 12-21): a twelve-year-old pulse parses perfectly, and telling
    him "the record carries no readable time" about it is a false statement
    about the record - the same fault this row exists to close.

    AND A STAMP AHEAD OF NOW IS NOT AN OLD ONE (#297 review, second pass): a
    box whose clock jumped forward leaves a pulse that parses, is in the right
    epoch and is not old at all. Calling that "too old to trust" is the same
    small falsehood pointing the other way, so it gets its own reason and its
    own words.
    """
    import math
    import time as _t
    now = _t.time() if now is None else float(now)
    try:
        v = float(last_pulse)
    except (TypeError, ValueError):
        return "unreadable"
    if not math.isfinite(v):
        return "unreadable"
    if v <= 1e9:
        # a positive value below 2001 is a unit mistake, not a moment this
        # box was alive; zero or negative is not a stamp at all
        return "implausible" if v > 0 else "unreadable"
    if v > now + 60:
        return "future"
    if now - v > MAX_GAP_S:
        return "implausible"
    return ""


def gap_since(last_pulse, now: float | None = None) -> float | None:
    """How long the box was away, or None when the record cannot say (#297).

    ONE VALIDATED VALUE, FOUR CONSUMERS. The subtraction used to happen in
    four places - the restart line, the boot trace, the interrupted-work
    notice and the no-interruption branch - and each trusted whatever the
    record held. `alive_ts="1000"` parses perfectly and means 1970, so the
    line told him "I was down for 20807 days 19 hours": arithmetic that is
    correct on a value that is not a time.

    None means unknown, and no consumer may invent a figure from it. A value
    that does not parse, is not finite, is not an epoch (past 1e9, i.e. 2001)
    or sits in the future is not a moment this box was alive.
    """
    import time as _t
    now = _t.time() if now is None else float(now)
    v = valid_pulse(last_pulse, now=now)
    if v is None:
        return None
    gap = now - v
    if gap < 0:
        return None
    # A PLAUSIBILITY BOUND (#297 review): a gap longer than ten years is not a
    # downtime, it is a unit mistake or a wrong stamp - and returning it would
    # send the boot down the long-outage branch and suppress the short line
    # rather than print an absurd figure.
    if gap > MAX_GAP_S:
        return None
    return gap


#: how often the alive pulse is written (Stick._alive_loop sleeps this long)
PULSE_S = 20.0


def downtime(prev_exit: str, last_pulse, clean_ts=None,
             now: float | None = None, period: float = PULSE_S):
    """How long the box was down, as (least, most) seconds, or None (#297).

    One record, two readers: the boot line and the boot trace both take this.
    After a clean stop the stop wrote its own time, so the gap is exact: both
    ends are now minus that time. After a kill nothing wrote the moment of
    death; the last pulse is the last time it was certainly alive, and the
    next pulse would have come `period` later, so it died somewhere in that
    window and the downtime is a range. Measuring from the pulse alone said
    68 seconds for a 40-second outage. The shape is Hermes' lifecycle ledger
    (gateway/lifecycle_ledger.py, MIT): an exit time on a clean stop, the last
    heartbeat and its period after a kill."""
    import time as _t
    now = _t.time() if now is None else float(now)
    if prev_exit == "clean" and clean_ts is not None:
        try:
            c = float(clean_ts)
        except (TypeError, ValueError):
            c = None
        if c is not None and 1e9 < c <= now + 60:
            gap = max(0.0, now - c)
            if gap <= MAX_GAP_S:
                return gap, gap
    gap = gap_since(last_pulse, now=now)
    if gap is None:
        return None
    if prev_exit == "killed":
        return max(0.0, gap - float(period)), gap
    return gap, gap


def down_words(least: float, most: float) -> str:
    """The downtime in his words: exact when the stop was clean, a range
    after a kill ("under a minute (between 30 and 50 seconds)")."""
    lo, hi = int(max(0, least)), int(max(0, most))
    # a range only where it changes the figure: twenty seconds of doubt on a
    # two-hour outage is noise, and "between 2 hours 9 minutes and 2 hours
    # 10 minutes" reads as a precision nobody has
    if lo == hi or (hi - lo) * 10 < hi:
        return phrase(hi)
    if hi < 60:
        return f"under a minute (between {lo} and {hi} seconds)"
    if hi < 90:
        return f"between {lo} and {hi} seconds"
    pl, ph = phrase(lo), phrase(hi)
    return ph if pl == ph else f"between {pl} and {ph}"


def phrase(seconds: float) -> str:
    """How long, the way he would say it."""
    s = int(max(0, seconds))
    if s < 90:
        return f"{s} seconds"
    if s < 3600:
        return f"{s // 60} minutes"
    h, m = s // 3600, (s % 3600) // 60
    if h < 24:
        return f"{h} hours" + (f" {m} minutes" if m else "")
    d, h = h // 24, h % 24
    return f"{d} days" + (f" {h} hours" if h else "")


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def boot_line(down_s: float, messages: list[str] | None = None,
              schedules: list[str] | None = None,
              tasks: list[str] | None = None,
              cause: str = "", down: str = "") -> str:
    """One line for coming back: how long, and what was missed.

    Short outages name what was missed; a long one counts it. Everything
    that will not be answered is named or counted - nothing from the gap is
    dropped quietly (main 12-16)."""
    messages = list(messages or [])
    schedules = list(schedules or [])
    tasks = list(tasks or [])
    if float(down_s or 0) > 0:
        # `down` is the record's own words (down_words): a range after a
        # kill, exact after a clean stop; without it the figure is the gap
        head = f"I was down for {down or phrase(down_s)}."
    else:
        # NO FIGURE WITHOUT A READABLE TIME (#297): a zero gap here means the
        # record could not say when the last run ended, which is not the same
        # thing as "no time at all".
        head = "I was away, and the record carries no readable time to say how long."
    # THE CAUSE DOES NOT CHANGE WITH THE GAP (#297): a kill after 20 seconds
    # and a kill after 21 minutes are the same event, and the line for the
    # long one used to report only the gap - so the same SIGKILL was
    # explained as "I could not find out why" when the box came back quickly
    # and as a plain downtime report when it came back late. Whatever the
    # record says goes on the front of either line.
    if str(cause or "").strip():
        head = str(cause).strip() + " " + head
    long = float(down_s) >= LONG_OUTAGE_S
    parts = []
    if messages:
        if long or len(messages) > MANY_MESSAGES:
            parts.append(_count(len(messages), "message arrived",
                                "messages arrived")
                         + " while I was away; I am answering them in "
                           "order now")
        else:
            named = "; ".join(f'"{m[:60]}"' for m in messages[:3])
            parts.append(_count(len(messages), "message arrived",
                                "messages arrived") + f" ({named}); I am "
                         "answering them in order now")
    if schedules:
        if long or len(schedules) > MANY_MESSAGES:
            parts.append(_count(len(schedules), "schedule came due",
                                "schedules came due")
                         + " while I was away")
        else:
            parts.append(_count(len(schedules), "schedule came due",
                                "schedules came due") + " ("
                         + "; ".join(s[:60] for s in schedules[:3]) + ")")
    if tasks:
        if long or len(tasks) > MANY_MESSAGES:
            parts.append(_count(len(tasks), "task was cut off",
                                "tasks were cut off"))
        else:
            parts.append(_count(len(tasks), "task was cut off",
                                "tasks were cut off") + " ("
                         + "; ".join(f'"{t[:50]}"' for t in tasks[:3])
                         + ")")
    if not parts:
        return head + " Nothing came in while I was away."
    return head + " " + "; ".join(parts) + "."


def late_line(what: str, when: str) -> str:
    """A schedule that came due while it was down, run now."""
    return (f"The {when} run of \"{what[:60]}\" was due while I was down; "
            "I am running it now, late.")


def held_line(what: str, when: str, until: str) -> str:
    """A job held out of quiet hours, said once the window has ended (#286).

    THE SENTENCE IS WHAT SEPARATES A HELD JOB FROM A DROPPED ONE. The owner
    decided on 12-21 that a fire at a time we chose is held rather than run,
    and that the hold is said - not at the hold, because quiet hours are for
    not waking him, but once they end. So it is written as owed, and it says
    what happened to the run rather than promising one."""
    return (f"The {when} run of \"{what[:60]}\" fell in your quiet hours, "
            f"so I held it until {until}.")


def held_down_line(what: str, when: str, until: str) -> str:
    """The same hold, on a slot that came due while the box was down."""
    return (f"The {when} run of \"{what[:60]}\" was due while I was down "
            f"and fell in your quiet hours, so I held it until {until}.")


def missed_line(what: str, when: str, nxt: str, n: int = 1) -> str:
    """A schedule too old to run: named, so nothing is dropped quietly.

    `n` is how many of its slots went by. One is the slot just named; more
    than one is said out loud, because "missed 08:00" on an hourly job that
    was down two days hides forty-seven more runs he did not get (main
    12-17)."""
    head = (f"The {when} run of \"{what[:60]}\" was missed while I was "
            f"down and is too old to run now; ")
    if n and n > 1:
        return (head + f"{n} of its runs went by, so I am picking up at "
                f"{nxt}.")
    return head + f"next at {nxt}."
