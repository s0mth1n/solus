"""Which facts go stale, how long they hold, and how the answer says so.

A price he mentioned in June is not wrong, it is old, and an answer that
offers it as current is the kind of quiet mistake he cannot see. So a fact
that decays is marked with when he said it, in his own terms ("you told me
in June"), and once it is past its natural life the answer says what would
refresh it instead of pretending it still holds.

Three rules this module keeps:

- The classification is stated here, once, in a table he can read
  (`table_text`), not guessed per answer. A fact either matches a decaying
  class or it does not.
- A fact that does not decay is never aged: his name, where he was born, that
  he has a sister. Identity does not get old, and putting a date on it would
  teach him to distrust the dates that matter.
- Nothing is deleted or retired. The store keeps the row exactly as it was;
  only the words of the answer change.

The lives are the bands stick/lookup.py already uses for values copied off
the web (a price is intraday, a version is yearly), brought to what he told
us in chat: his own words hold longer than a page he read, and the note says
which one it is.
"""
from __future__ import annotations

import re
import time

# class, what it covers, how many days it holds, what refreshes it
CLASSES = [
    {"code": "price", "covers": "prices, costs, fares, rent, fees, rates",
     "words": ("price", "prices", "cost", "costs", "rate", "rates", "fare",
               "fares", "rent", "fee", "fees", "salary", "charge", "charges",
               "worth", "expensive", "cheap"),
     "days": 30,
     "refresh": "check the current price"},
    {"code": "schedule", "covers": "flight times, appointments, meetings, "
                                   "class times, slots",
     "words": ("flight", "flights", "train", "bus", "appointment",
               "appointments", "meeting", "meetings", "schedule", "class",
               "classes", "slot", "slots", "lands", "departs", "leaves"),
     "days": 14,
     "refresh": "confirm the time with whoever owns it"},
    {"code": "version", "covers": "versions, builds, releases, model ids",
     "words": ("version", "versions", "build", "builds", "release",
               "releases", "upgrade", "updated", "model"),
     "days": 90,
     "refresh": "check what the current version is"},
    {"code": "availability", "covers": "opening hours, stock, seats, "
                                       "whether a place is open",
     "words": ("opens", "closes", "hours", "open", "closed", "stock",
               "available", "availability", "seats", "vacancy"),
     "days": 60,
     "refresh": "check whether it is still open"},
    {"code": "count", "covers": "how many of something he has",
     "words": ("how many", "left", "remaining", "balance", "total"),
     "days": 45,
     "refresh": "count it again"},
]

# Identity does not decay. These win over any word above: "my sister's
# birthday is in June" carries a date word and is not a schedule.
NEVER_AGED = {
    "covers": "his name, where he was born, his family, his birthday, his "
              "allergies, what he is called",
    "words": ("my name", "name is", "born", "birthday", "birth", "sister",
              "brother", "mother", "mom", "father", "dad", "wife",
              "husband", "son", "daughter", "allergic", "allergy",
              "hometown", "grew up", "native", "nickname", "called"),
}

_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")


def _hay(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9 ]", " ", str(text or "").lower()) + " "


def _has(hay: str, words) -> bool:
    for w in words:
        if " " in w:
            if w in hay:
                return True
        elif f" {w} " in hay:
            return True
    return False


def classify(text: str):
    """The decaying class a fact belongs to, or None when it does not decay.

    Identity first: a fact about who he is never gets an age, whatever else
    it mentions."""
    hay = _hay(text)
    if _has(hay, NEVER_AGED["words"]):
        return None
    for c in CLASSES:
        if _has(hay, c["words"]):
            return c
    return None


def told_phrase(ts: float, now: float, who: str = "you told me") -> str:
    """'you told me in June', with the year once it is not this one."""
    if not ts:
        return f"{who}, with no date on it"
    when = time.localtime(ts)
    month = _MONTHS[max(0, min(11, when.tm_mon - 1))]
    if time.localtime(now).tm_year != when.tm_year:
        return f"{who} in {month} {when.tm_year}"
    return f"{who} in {month}"


def age_of(ts: float, now: float) -> float:
    return max(0.0, now - float(ts or now)) / 86400.0


def note(text: str, ts: float, now: float, who: str = "you told me") -> str:
    """The parenthetical an answer carries for this fact, or ''.

    Fresh: when he said it. Past its life: when he said it, that it has gone
    stale, and what would refresh it."""
    c = classify(text)
    if not c:
        return ""
    days = age_of(ts, now)
    said = told_phrase(ts, now, who)
    if days <= c["days"]:
        return f"{said}"
    return (f"{said}, and a {c['code']} like this goes stale after "
            f"{c['days']} days, so {c['refresh']}")


def describe(text: str, ts: float, now: float,
             who: str = "you told me") -> dict:
    """The same reading, for the why: class, age and whether it is stale."""
    c = classify(text)
    if not c:
        return {"decays": False}
    days = age_of(ts, now)
    return {"decays": True, "class": c["code"], "covers": c["covers"],
            "days_old": int(days), "holds_days": c["days"],
            "stale": days > c["days"], "refresh": c["refresh"],
            "said": told_phrase(ts, now, who)}


def table_text() -> str:
    """The classification, as he reads it. One table, not a guess."""
    out = ["What I age, and how long it holds (stated here, not guessed "
           "per answer):"]
    for c in CLASSES:
        out.append(f"- {c['code']}: {c['covers']} - holds {c['days']} days, "
                   f"then I say so and suggest: {c['refresh']}")
    out.append(f"- never aged: {NEVER_AGED['covers']}")
    out.append("Ageing never deletes or retires a fact: it changes what the "
               "answer says, not what is stored.")
    return "\n".join(out)
