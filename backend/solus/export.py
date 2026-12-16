"""Everything it holds about him, in a file he can read.

A memory he cannot inspect is a memory he has to trust blindly. This writes
one markdown file: every fact with when he said it, where it came from and
whether it has been superseded; notes, commitments, constraints, people,
reminders and schedules in their own sections; and a closing section that
says what is not in it.

Two rules:

- Nothing secret leaves the store. A value that looks like a credential (a
  key, a token, a password, a card number, a long random string) is replaced
  with a marker naming what it was, so the line still says a credential was
  there and never what it was.
- A retired fact is shown as retired, with the date it stopped being true,
  under its own heading - never as current, and never mixed in with the
  live facts.
"""
from __future__ import annotations

import os
import re
import time

from . import redact

# what a credential looks like, before it reaches the file
_CRED = re.compile(
    r"(?i)\b(?:sk-[a-z0-9_-]{8,}|gh[pousr]_[a-z0-9]{10,}|xox[baprs]-[a-z0-9-]{8,}"
    r"|akia[0-9a-z]{12,}|aiza[0-9a-z_-]{20,}|nvapi-[a-z0-9_-]{8,}"
    r"|gsk_[a-z0-9]{8,}|[a-z0-9+/]{40,}={0,2})\b")
_CRED_WORD = re.compile(
    r"(?i)\b(password|passcode|passwd|pin|api[ _-]?key|token|secret|cvv|"
    r"card number|account number|routing number|ssn)\b")
_NUMBERY = re.compile(r"\b(?:\d[ -]?){12,19}\b")


def _day(ts) -> str:
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        return "no date"
    if ts <= 0:
        return "no date"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def redactions(text: str) -> tuple:
    """-> (safe text, [what was redacted, ...]). The marker names the kind,
    never the value."""
    found = []

    def _mark(m, kind):
        found.append(kind)
        return f"[redacted {kind}]"

    out = _CRED.sub(lambda m: _mark(m, "credential"), str(text or ""))
    out = _NUMBERY.sub(lambda m: _mark(m, "long number"), out)
    # a word like "password" only matters when something follows it
    def _word(m):
        tail = out[m.end():m.end() + 60]
        if re.search(r"[:=]\s*\S", tail):
            found.append("credential")
            return m.group(0) + " [redacted]"
        return m.group(0)
    out = _CRED_WORD.sub(_word, out)
    return out, found


def _rows(st, sql: str, args=()) -> list:
    try:
        return st.db.execute(sql, args).fetchall()
    except Exception:                                  # noqa: BLE001
        return []


def _cell(r, name, i):
    try:
        return r[name]
    except Exception:                                  # noqa: BLE001
        try:
            return r[i]
        except Exception:                              # noqa: BLE001
            return None


def build(st, now: float | None = None) -> dict:
    """-> {"text", "counts", "redacted"} - the file, ready to write."""
    now = time.time() if now is None else now
    counts = {}
    redacted = []
    lines = ["# What I hold about you",
             "",
             f"Written {_day(now)}. Everything below is what is in my store "
             "right now; nothing is summarised or inferred for this file.",
             ""]

    # -- facts, live and retired
    rows = _rows(st, "SELECT id, kind, status, text, ts, source, trust, "
                     "source_message_id, superseded_by, valid_to FROM memory "
                     "ORDER BY ts DESC, id DESC")
    # a note he asked me to keep is a note, not a fact about him
    _notes_in_memory = [r for r in rows
                        if str(_cell(r, "kind", 1) or "") == "note"
                        and not _cell(r, "superseded_by", 8)]
    rows = [r for r in rows if str(_cell(r, "kind", 1) or "") != "note"]
    live = [r for r in rows if not _cell(r, "superseded_by", 8)]
    retired = [r for r in rows if _cell(r, "superseded_by", 8)]
    counts["facts"] = len(live)
    counts["retired"] = len(retired)
    lines += [f"## Facts ({len(live)} live)", ""]
    if not live:
        lines += ["- none", ""]
    for r in live:
        text, red = redactions(_cell(r, "text", 3))
        redacted += red
        src = _cell(r, "source", 5) or "no recorded source"
        msg = _cell(r, "source_message_id", 7)
        where = f"from {src}" + (f", message #{msg}" if msg else "")
        status = _cell(r, "status", 2) or "confirmed"
        lines.append(f"- {text} - you told me {_day(_cell(r, 'ts', 4))} "
                     f"({where}; {status}; {_cell(r, 'kind', 1)})")
    lines.append("")
    lines += [f"## Retired facts ({len(retired)}) - no longer current", ""]
    if not retired:
        lines += ["- none", ""]
    for r in retired:
        text, red = redactions(_cell(r, "text", 3))
        redacted += red
        lines.append(f"- [retired] {text} - said {_day(_cell(r, 'ts', 4))}, "
                     f"retired {_day(_cell(r, 'valid_to', 9))}")
    lines.append("")

    # -- notes
    notes = _rows(st, "SELECT day, text, ts FROM daily_notes "
                      "ORDER BY ts DESC")
    counts["notes"] = len(notes) + len(_notes_in_memory)
    lines += [f"## Notes ({counts['notes']})", ""]
    if not notes:
        lines += ["- none", ""]
    for r in notes:
        text, red = redactions(_cell(r, "text", 1))
        redacted += red
        lines.append(f"- {_cell(r, 'day', 0) or _day(_cell(r, 'ts', 2))}: "
                     f"{text}")
    for r in _notes_in_memory:
        text, red = redactions(_cell(r, "text", 3))
        redacted += red
        lines.append(f"- {_day(_cell(r, 'ts', 4))}: {text} "
                     f"(from {_cell(r, 'source', 5) or 'chat'})")
    lines.append("")

    # -- commitments
    commits = _rows(st, "SELECT text, due, status, created_at, origin "
                        "FROM commitments ORDER BY created_at DESC")
    counts["commitments"] = len(commits)
    lines += [f"## Commitments ({len(commits)})", ""]
    if not commits:
        lines += ["- none", ""]
    for r in commits:
        text, red = redactions(_cell(r, "text", 0))
        redacted += red
        due = _cell(r, "due", 1)
        lines.append(f"- {text} - {_cell(r, 'status', 2)}"
                     + (f", due {_day(due)}" if due else "")
                     + f" (from {_cell(r, 'origin', 4) or 'chat'})")
    lines.append("")

    # -- constraints
    cons = _rows(st, "SELECT text, origin, created_at, active FROM "
                     "constraints ORDER BY created_at DESC")
    counts["constraints"] = len(cons)
    lines += [f"## Rules you set ({len(cons)})", ""]
    if not cons:
        lines += ["- none", ""]
    for r in cons:
        text, red = redactions(_cell(r, "text", 0))
        redacted += red
        lines.append(f"- {text} - {'active' if _cell(r, 'active', 3) else 'off'}"
                     f" (set {_day(_cell(r, 'created_at', 2))})")
    lines.append("")

    # -- people
    people = _rows(st, "SELECT name, relation, notes, trust, source, "
                       "created, updated FROM people ORDER BY name")
    counts["people"] = len(people)
    lines += [f"## People ({len(people)})", ""]
    if not people:
        lines += ["- none", ""]
    for r in people:
        name, _r1 = redactions(_cell(r, "name", 0))
        note, red = redactions(_cell(r, "notes", 2))
        redacted += red
        rel = _cell(r, "relation", 1)
        lines.append(f"- {name}" + (f" ({rel})" if rel else "")
                     + (f": {note}" if note else "")
                     + f" - {_cell(r, 'source', 4) or 'chat'}, "
                       f"first seen {_day(_cell(r, 'created', 5))}")
    lines.append("")

    # -- reminders
    rems = _rows(st, "SELECT due, text, fired FROM reminders ORDER BY due")
    counts["reminders"] = len(rems)
    lines += [f"## Reminders ({len(rems)})", ""]
    if not rems:
        lines += ["- none", ""]
    for r in rems:
        text, red = redactions(_cell(r, "text", 1))
        redacted += red
        lines.append(f"- {_day(_cell(r, 'due', 0))}: {text}"
                     + (" (already fired)" if _cell(r, "fired", 2) else ""))
    lines.append("")

    # -- schedules
    scheds = _rows(st, "SELECT text, every_seconds, next_due, active, cron "
                       "FROM schedules ORDER BY next_due")
    counts["schedules"] = len(scheds)
    lines += [f"## Scheduled work ({len(scheds)})", ""]
    if not scheds:
        lines += ["- none", ""]
    for r in scheds:
        text, red = redactions(_cell(r, "text", 0))
        redacted += red
        every = _cell(r, "every_seconds", 1)
        cron = _cell(r, "cron", 4)
        when = (f"every {round(every / 3600, 1)}h" if every
                else (f"cron {cron}" if cron else "one-shot"))
        lines.append(f"- {text} - {when}, next {_day(_cell(r, 'next_due', 2))}"
                     + ("" if _cell(r, "active", 3) else " (off)"))
    lines.append("")

    counts["redacted"] = len(redacted)
    lines += ["## What is not in this file", "",
              "- your chat history and the message text a fact came from "
              "(only the fact and the message id are here)",
              "- the key store, tokens and passwords: never exported, and "
              "anything that looked like one above is marked [redacted]",
              "- files, pages and search results: they are not mine to copy"]
    if redacted:
        kinds = sorted(set(redacted))
        lines += ["", f"Redacted in this export: {len(redacted)} "
                      f"({', '.join(kinds)}). The line says a value was "
                      f"there; the value is not in this file."]
    text = "\n".join(lines) + "\n"
    return {"text": redact.redact(text), "counts": counts,
            "redacted": len(redacted)}


def write(st, now: float | None = None, name: str = "") -> dict:
    """Build it and put it on disk. -> {"path", "counts", "redacted"}."""
    built = build(st, now=now)
    out_dir = os.path.join(getattr(st, "data_dir", ".") or ".",
                           "exports")
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(
        time.time() if now is None else now))
    path = os.path.join(out_dir, name or f"memory-{stamp}.md")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(built["text"])
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return {"path": path, "counts": built["counts"],
            "redacted": built["redacted"]}


def summary(res: dict) -> str:
    """The chat line: what is in the file and how many entries, no wall."""
    c = res.get("counts") or {}
    parts = [f"{c.get('facts', 0)} facts",
             f"{c.get('retired', 0)} retired",
             f"{c.get('notes', 0)} notes",
             f"{c.get('commitments', 0)} commitments",
             f"{c.get('constraints', 0)} rules",
             f"{c.get('people', 0)} people",
             f"{c.get('reminders', 0)} reminders",
             f"{c.get('schedules', 0)} scheduled"]
    line = ("everything I hold about you is in a file: "
            + ", ".join(parts) + ".")
    if res.get("redacted"):
        line += (f" {res['redacted']} value(s) were redacted as "
                 f"credentials, and the file says so where they were.")
    line += f"\n{res.get('path', '')}"
    return line
