"""When every provider is down, answer what local state can answer.

He runs on free tiers, so an outage is normal, not exceptional. With no
model reachable this module answers the asks that never needed one - his
schedules, what is waiting on him, what it did today, a stored fact, the
time, a file it already has - and for an ask that really needs a model it
says so in one line, names what is unavailable and offers to pick it up
later. Nothing is queued silently: a deferred ask is recorded once, listed
once in the reply, and listed once again when a model is back.
"""
from __future__ import annotations

import json
import re
import time
from . import dates as _ds

DEFERRED_KV = "deferred_asks"


# the ports and names a model that runs on this box answers on. A loopback
# URL alone is not enough: every test's fake provider is loopback too.
_LOCAL_HINTS = ("11434", "1234", "8080", "8000", "llama", "ollama",
                "lmstudio", "lm-studio", "local")


def local_providers(cfg) -> list:
    """Providers that answer on this box (Ollama, llama.cpp and friends):
    used before any honest refusal."""
    out = []
    for p in cfg.providers:
        if not p.enabled or not (p.api_key() or p.keyless):
            continue
        url = (p.base_url or "").lower()
        host = url.split("//")[-1].split("/")[0].split(":")[0]
        if host not in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
            continue
        if any(h in url or h in (p.name + " " + p.model).lower()
               for h in _LOCAL_HINTS):
            out.append(p)
    return out


def every_provider_down(app) -> bool:
    """True when no usable provider is left this moment. A configured local
    model means the normal path still has somewhere to go, so this is
    False and the chain tries it."""
    cfg = app.cfg
    if local_providers(cfg):
        return False
    usable = [p for p in cfg.providers
              if p.enabled and (p.api_key() or p.keyless)]
    if not usable:
        return True
    now = time.time()
    down = getattr(app.llm, "_down_until", {}) or {}
    return all(down.get(p.name, 0) > now for p in usable)


def _clock(app) -> str:
    try:
        now = app._local_now()
        return now.strftime("%H:%M on %a %d %b")
    except Exception:      # noqa: BLE001
        return time.strftime("%H:%M")


def _schedules(app) -> str:
    rows = app.store.schedules()
    rem = app.store.reminders_due(time.time() + 7 * 86400) or []
    lines = []
    for r in rows[:5]:
        when = _ds.owner_str(r["next_due"], "%a %d %b %H:%M")
        lines.append(f"{r['text'][:60]} at {when}")
    for r in rem[:3]:
        when = _ds.owner_str(r["due"], "%a %d %b %H:%M")
        lines.append(f"{r['text'][:60]} at {when}")
    if not lines:
        return "Nothing is scheduled and no reminder is waiting."
    return "Coming up: " + "; ".join(lines) + "."


def _waiting(app) -> str:
    bits = []
    try:
        for c in app.store.commitments("open", 3):
            bits.append(str(c.get("text") or "")[:80])
    except Exception:      # noqa: BLE001
        pass
    try:
        for c in app.store.constraints()[:2]:
            bits.append("standing rule: " + str(c.get("text") or "")[:60])
    except Exception:      # noqa: BLE001
        pass
    pending = len(getattr(app, "pending_approvals", {}) or {})
    if pending:
        bits.append(f"{pending} approval card(s) waiting on you")
    if not bits:
        return "Nothing is waiting on you that I can see."
    return "Waiting on you: " + "; ".join(bits) + "."


def _today(app) -> str:
    try:
        from . import rollup
        return rollup.summary(app.store, 1)
    except Exception:      # noqa: BLE001
        return "I could not read today's activity."


def _files(app) -> str:
    try:
        rows = app.store.db.execute(
            "SELECT title, files FROM tasks WHERE files IS NOT NULL "
            "AND files != '[]' ORDER BY id DESC LIMIT 3").fetchall()
    except Exception:      # noqa: BLE001
        rows = []
    names = []
    for r in rows:
        try:
            for f in json.loads(r["files"] or "[]"):
                base = str(f).rsplit("/", 1)[-1]
                if base:
                    names.append(base)
        except (ValueError, TypeError):
            continue
    if not names:
        return "I have no files from recent work."
    return "Files I still have: " + ", ".join(names[:5]) + "."


_TIME_Q = re.compile(r"(?i)\b(what('s| is)? the time|what time is it|"
                     r"time (is it|now))\b")
_SCHED_Q = re.compile(r"(?i)\b(schedule[sd]?|reminders?|coming up|"
                      r"what('s| is) on|what do i have)\b")
_WAIT_Q = re.compile(r"(?i)\b(waiting on me|waiting|owe|pending|approvals?)\b")
_TODAY_Q = re.compile(r"(?i)\b(what did you do|what have you done|"
                      r"today go|done today|worked on)\b")
_FILE_Q = re.compile(r"(?i)\b(send me|where is|the file|that file|pdf|"
                     r"document i asked)\b")
_FACT_Q = re.compile(r"(?i)(^(what('s| is)|who('s| is)|do you remember|"
                     r"did i tell you)\b|what do you (remember|know))")


def answer(app, text: str):
    """(handled, reply). handled=False means this ask needs a model."""
    t = (text or "").strip()
    if _TIME_Q.search(t):
        return True, f"It is {_clock(app)}."
    if _TODAY_Q.search(t):
        return True, _today(app)
    if _SCHED_Q.search(t):
        return True, _schedules(app)
    if _WAIT_Q.search(t):
        return True, _waiting(app)
    if _FILE_Q.search(t):
        return True, _files(app)
    if _FACT_Q.search(t):
        hits = []
        try:
            hits = app.store.recall(t)[:2]
        except Exception:      # noqa: BLE001
            hits = []
        if hits:
            return True, "From what I hold: " + "; ".join(
                str(h)[:120] for h in hits) + "."
    return False, ""


def deferred(store) -> list:
    try:
        rows = json.loads(store.kv_get(DEFERRED_KV, "[]"))
        return [str(x) for x in rows if isinstance(x, str)]
    except (ValueError, TypeError):
        return []


def defer(store, text: str) -> list:
    """Record an ask once (deduped, newest last, capped) and return the
    list as it stands."""
    rows = deferred(store)
    norm = " ".join((text or "").split())[:160]
    if norm and norm not in rows:
        rows.append(norm)
        rows = rows[-10:]
        store.kv_set(DEFERRED_KV, json.dumps(rows))
    return rows


def take_deferred(store) -> list:
    rows = deferred(store)
    if rows:
        store.kv_set(DEFERRED_KV, "[]")
    return rows


def refusal(app, text: str) -> str:
    """One line: what is unavailable, what it means, and the offer.

    The ask is written to pending_work as well as to the KV list: the KV list
    is what the next turn reads to say it was held, and pending_work is what
    the heartbeat claims and actually runs (COMPARISON copy candidates:
    Palui's run queue with wake_at and a recover-on-start). Held and never
    re-run is the failure both exist to prevent.
    """
    rows = defer(app.store, text)
    try:
        app.store.pending_work_add(text, why="no model reachable")
    except Exception:                      # noqa: BLE001 - never blocks a line
        pass
    names = []
    for p in app.cfg.providers:
        if p.enabled:
            names.append(p.name)
    what = (", ".join(names[:3]) if names else "no provider")
    verb = "is" if len(names) == 1 else "are"
    line = (f"No model is reachable right now ({what} {verb} down or "
            "rate-limited), so I cannot answer this one.")
    if len(rows) > 1:
        line += (" I am holding it, with " + str(len(rows) - 1)
                 + " earlier ask(s), and will say so when a model is back.")
    else:
        line += (" I am holding it and will say so when a model is back.")
    return line


def returned_line(store) -> str:
    """The one line for the turn after a model is back, or ''."""
    rows = take_deferred(store)
    if not rows:
        return ""
    listed = "; ".join(r[:80] for r in rows[:3])
    return ("A model is back. While it was down I could not answer: "
            + listed + ("." if len(rows) <= 3 else "; and more."))
