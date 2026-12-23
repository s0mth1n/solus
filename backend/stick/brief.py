"""The daily brief: one short message, built from rows, that he can turn off.

Not a news digest and not a line of encouragement - the things he has to act
on, each traceable to a row that exists:

  carrying   a task still running, or an approval waiting on him
  today      a schedule or a reminder due before midnight, his local time
  held       anything still in the quiet-hours queue
  failed     a task that failed and needs a decision

An empty section is left out, never padded. When every section is empty the
brief is not sent at all: an empty brief is worse than silence.

Time: brief_hour/brief_minute in config, his local clock, and a brief that
would land inside his quiet hours waits for them to end instead. `/brief off`
and `/brief on` are the switch; `/brief 7:30` moves it.
"""
from __future__ import annotations

import time

CAP = 900           # characters: a heavy day is trimmed, never a wall
DEFAULT_HOUR = 8


def _get(row, key, default=None):
    """A column from a sqlite Row or a dict: the store returns both."""
    try:
        if isinstance(row, dict):
            return row.get(key, default)
        return row[key] if key in row.keys() else default
    except Exception:
        return default


def _local(app, ts=None):
    try:
        return app._local_now(ts)
    except Exception:
        return time.localtime(ts or time.time())


def when(cfg) -> tuple[int, int]:
    """The brief's (hour, minute) from config, defaulting to 08:00."""
    try:
        hour = int(getattr(cfg, "brief_hour", DEFAULT_HOUR))
        minute = int(getattr(cfg, "brief_minute", 0))
    except Exception:
        return DEFAULT_HOUR, 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return DEFAULT_HOUR, 0
    return hour, minute


def in_quiet_window(cfg, hour: int) -> bool:
    from . import quiet as _quiet
    return _quiet.in_window(hour, _quiet.window(cfg))


def _card_is_done(app, pend: dict) -> bool:
    """True when this card asks about an action that has already happened."""
    try:
        named = app._schedule_named_in(
            str((pend.get("card") or {}).get("text") or
                pend.get("summary") or ""))
        if not named:
            return False
        return app._job_already_exists(*named) is not None
    except Exception:              # noqa: BLE001 - unknown is not "done"
        return False


def _open_cards(app) -> list:
    """The cards that are still a live decision: unanswered, and about
    something that has not already happened."""
    out = []
    for tid, pend in (getattr(app, "pending_approvals", {}) or {}).items():
        if pend.get("answered") or pend.get("granted"):
            continue
        if _card_is_done(app, pend):
            continue
        out.append((tid, pend))
    return out


def sections(app, now: float | None = None) -> dict:
    """Every line the brief can carry, grouped, each one a real row."""
    store = getattr(app, "store", None)
    out = {"carrying": [], "today": [], "due": [], "people": [],
           "held": [], "failed": [], "waiting": []}
    if store is None:
        return out
    try:
        for t in store.running_tasks() or []:
            out["carrying"].append(
                f"Running: {str(_get(t, 'title') or 'task')[:60]}")
    except Exception:
        pass
    try:
        waiting = len(_open_cards(app))
        if waiting:
            out["carrying"].append(
                f"{waiting} approval{'' if waiting == 1 else 's'} waiting on "
                "you")
    except Exception:
        pass
    try:
        lt = _local(app, now)
        end = lt.replace(hour=23, minute=59, second=59, microsecond=0)
        for s in store.schedules() or []:
            due = float(_get(s, "next_due") or 0)
            if not due:
                continue
            d = _local(app, due)
            if d.date() == lt.date():
                when_txt = d.strftime("%H:%M")
                out["today"].append(
                    f"Due {when_txt}: {str(_get(s, 'text') or 'job')[:60]}")
        for r in store.reminders_due(end.timestamp()) or []:
            d = _local(app, float(_get(r, "due") or 0))
            if d.date() == lt.date():
                out["today"].append(
                    f"Reminder {d.strftime('%H:%M')}: "
                    f"{str(_get(r, 'text') or '')[:60]}")
    except Exception:
        pass
    try:
        from . import people as _ppl
        for d in _ppl.due(store)[:4]:
            out["due"].append(_ppl.due_line(d))
        for t in _ppl.open_threads(store)[:6]:
            out["people"].append(
                f"{str(t.get('person') or 'someone')[:40]}: "
                f"{str(t.get('text') or '')[:60]}")
    except Exception:
        pass
    try:
        import json as _json
        flushed = _json.loads(store.kv_get("quiet_flush", "null") or "null")
        if isinstance(flushed, dict) and flushed.get("n") \
                and flushed.get("date") == _local(app, now).strftime("%Y-%m-%d"):
            out["held"].append(
                f"{flushed['n']} held message"
                f"{'' if flushed['n'] == 1 else 's'} went out at "
                f"{flushed.get('at') or 'dawn'}")
    except Exception:
        pass
    try:
        for h in store.held_all() or []:
            out["held"].append(
                f"Held: {str(_get(h, 'text') or '')[:70]}")
    except Exception:
        pass
    try:
        for tid, pend in _open_cards(app):
            key = f"approval_mentioned:{tid}"
            if store.kv_get(key):
                continue            # mentioned once, never repeated
            store.kv_set(key, "1")
            out["waiting"].append(
                f"{str(pend.get('summary') or 'a card')[:60]} - approve or "
                "deny")
    except Exception:
        pass
    try:
        for t in store.tasks(20) or []:
            if str(_get(t, "status") or "") not in ("failed", "error"):
                continue
            out["failed"].append(
                f"Failed: {str(_get(t, 'title') or 'task')[:60]} - say retry or "
                "drop")
    except Exception:
        pass
    return out


HEADS = (("carrying", "Carrying"), ("today", "Today"),
         ("due", "Come back to"), ("people", "Owed to people"),
         ("held", "Held overnight"),
         ("waiting", "Waiting on you"), ("failed", "Needs a decision"))


def render(groups: dict, cap: int = CAP) -> str:
    """One message, sections in a fixed order, trimmed at the cap."""
    lines = []
    for key, head in HEADS:
        items = groups.get(key) or []
        if not items:
            continue            # an empty section is left out, not padded
        lines.append(head + ":")
        lines.extend(f"- {i}" for i in items)
    if not lines:
        return ""
    text = "\n".join(lines)
    if len(text) <= cap:
        return text
    kept, used = [], 0
    for line in lines:
        if used + len(line) + 1 > cap - 40:
            break
        kept.append(line)
        used += len(line) + 1
    left = len(lines) - len(kept)
    kept.append(f"...and {left} more line{'' if left == 1 else 's'}.")
    return "\n".join(kept)


def build(app, now: float | None = None) -> str:
    """The brief for right now, or "" when there is nothing to say."""
    try:
        return render(sections(app, now))
    except Exception:
        return ""
