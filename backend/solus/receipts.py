"""Why something happened, from the records rather than from the model.

"Why did you do that" is a question about the product's own conduct, so the
answer is a list of receipts: one line per record, in the order the turn
produced them, each naming where it came from. Nothing here is written by a
model at answer time. A plausible reason invented after the fact would be
worse than the honest thin answer, because he would trust it.

The records are the ones the turn already leaves:
  turn     - the ledger row: his message, when it opened, what stage it
             reached (store.turn_begin / turn_close)
  log      - the trace line for each step the turn took (the agent's log)
  audit    - what the store changed (store.audit_add)
  rule     - a standing rule created in the turn (constraints.created_at)
  memory   - a fact written for that message (memory.source_message_id)
  task     - a job started for that message (tasks.origin_msg)

The thin case is the common one and is said plainly: the turn and what it
changed, and nothing about why, because nothing records a reason.
"""
from __future__ import annotations

import json
import os
import time
from . import dates

# the trace events worth showing: the ones that say a path was taken or a
# store write happened, not the ones that say a step was considered
_SHOW = {
    "turn_path": "took the {path} route",
    "memory_prestep": "ran the local memory step ({kind})",
    "keep_pinned": "pinned a fact",
    "forget_from_text": "forgot a subject ({topic})",
    "rule_revoked": "revoked {n} rule(s)",
    "standing_rule_stored": "stored a standing rule",
    "offline_memory_step": "answered from the store with no model",
    "delegated": "started a job",
    "llm_turn": "asked the model ({provider})",
}


def _hhmmss(ts) -> str:
    """The clock time of a record, in HIS zone.

    This is message text he reads, not a log stamp (say() builds
    "- 12:03:04 something (from the ... record)" and "For "..." at 12:03:04:"),
    so it goes through the one display helper every other shown time uses
    (solus.dates.owner_str). It read time.localtime, which is the box's clock -
    the exact thing the owner-clock sweep exists to stop - and receipts.py was
    not on the structural test's allowlist, which is how it was found.
    """
    try:
        t = float(ts)
    except (TypeError, ValueError):
        return "--:--:--"
    try:
        # A RECEIPT CAN BE ABOUT LAST WEEK (main 12-17). The timestamps here are
        # the records' own times - the turn's ts, the log row's ts, a rule's
        # created_at - not the moment he asked, so a bare clock time on an old
        # record reads as today. That is a wrong time on his screen in a
        # quieter way than the zone bug, so a record from another day says which
        # day, and today's says nothing extra.
        if dates.owner_day(t) != dates.owner_day():
            return dates.owner_str(t, "%a %d %b, %H:%M:%S")
        return dates.owner_str(t, "%H:%M:%S")
    except (TypeError, ValueError, OSError):
        return "--:--:--"


def _turn_window(store, msg_id) -> dict | None:
    """The ledger row for this message and the window it covers."""
    try:
        row = store.db.execute(
            "SELECT id, msg_id, text, ts, stage FROM turns WHERE msg_id=? "
            "ORDER BY id DESC LIMIT 1", (int(msg_id),)).fetchone()
    except Exception:                      # noqa: BLE001 - no ledger, no why
        return None
    if not row:
        # NOT EVERY ACTION OPENS A TURN IN THE LEDGER (main 12-17): a rule
        # stated in chat is answered by the plain-command route, which writes
        # the chat row and no ledger row. The message itself is a record, so
        # the window falls back to it rather than answering "no record".
        try:
            row = store.db.execute(
                "SELECT rowid AS id, ts, content AS text, '' AS stage "
                "FROM messages WHERE rowid=? LIMIT 1",
                (int(msg_id),)).fetchone()
        except Exception:                  # noqa: BLE001
            row = None
        if not row:
            return None
        # the write this turn made can land a moment before the chat row is
        # written, so the window opens a few seconds early rather than
        # starting after the change it is meant to show
        row = {"id": row["id"], "text": row["text"],
               "ts": float(row["ts"] or 0) - 5.0, "stage": ""}
    try:
        nxt = store.db.execute(
            "SELECT min(ts) FROM turns WHERE ts > ?", (row["ts"],)
        ).fetchone()[0]
        nxt2 = store.db.execute(
            "SELECT min(ts) FROM messages WHERE ts > ? AND role='user'",
            (row["ts"],)).fetchone()[0]
        nxt = min([x for x in (nxt, nxt2) if x] or [None])
    except Exception:                      # noqa: BLE001
        nxt = None
    return {"id": int(row["id"]), "text": row["text"] or "",
            "ts": float(row["ts"] or 0), "stage": row["stage"] or "",
            "until": float(nxt) if nxt else float(row["ts"] or 0) + 120.0}


def _log_lines(log_path: str, start: float, until: float) -> list:
    if not log_path or not os.path.isfile(log_path):
        return []
    out = []
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                ts = float(row.get("ts") or 0)
                if not (start <= ts <= until):
                    continue
                event = str(row.get("event") or "")
                if event not in _SHOW:
                    continue
                fields = {k: v for k, v in row.items()
                          if k not in ("ts", "event") and
                          isinstance(v, (str, int, float))}
                try:
                    what = _SHOW[event].format(**fields)
                except (KeyError, IndexError, ValueError):
                    what = event.replace("_", " ")
                out.append({"ts": ts, "what": what, "source": "log"})
    except OSError:
        return []
    return out


def for_message(store, log_path: str, msg_id) -> dict:
    """Every record about the turn that answered one message."""
    win = _turn_window(store, msg_id)
    if not win:
        return {"ask": "", "at": 0.0, "lines": [], "found": False}
    lines = _log_lines(log_path, win["ts"], win["until"])
    try:
        for r in store.db.execute(
                "SELECT ts, actor, action, detail FROM audit "
                "WHERE ts >= ? AND ts <= ? ORDER BY id", (win["ts"],
                                                          win["until"])):
            lines.append({"ts": float(r["ts"]), "source": "audit",
                          "what": f"{r['action']} ({r['actor']})"
                                  + (f": {r['detail']}" if r["detail"] else "")})
    except Exception:                      # noqa: BLE001
        pass
    try:
        for r in store.db.execute(
                "SELECT created_at, text FROM constraints "
                "WHERE created_at >= ? AND created_at <= ?",
                (win["ts"], win["until"])):
            lines.append({"ts": float(r["created_at"]), "source": "rule",
                          "what": "a rule was put in force: " + str(r["text"])})
    except Exception:                      # noqa: BLE001
        pass
    try:
        for r in store.db.execute(
                "SELECT ts, kind, text FROM memory WHERE source_message_id=?",
                (int(msg_id),)):
            lines.append({"ts": float(r["ts"]), "source": "memory",
                          "what": f"a {r['kind']} was written: {r['text']}"})
    except Exception:                      # noqa: BLE001
        pass
    try:
        for r in store.db.execute(
                "SELECT id, title FROM tasks WHERE origin_msg=?",
                (int(msg_id),)):
            lines.append({"ts": win["ts"], "source": "task",
                          "what": f"job #{r['id']} was started: {r['title']}"})
    except Exception:                      # noqa: BLE001
        pass
    lines.sort(key=lambda x: x["ts"])
    return {"ask": win["text"], "at": win["ts"], "lines": lines,
            "found": True}


THIN = ("I have the turn and what it changed, and nothing about why: I did "
        "not record a reason for this one.")


_CHANGE_SOURCES = ("audit", "rule", "memory", "task")


def say(store, log_path: str, msg_id) -> str:
    """The answer: receipts, in order, each naming its record."""
    got = for_message(store, log_path, msg_id)
    if not got["found"]:
        return ("I have no record of a turn for that message, so there is "
                "nothing to explain from.")
    lines = got["lines"]
    changes = [x for x in lines if x["source"] in _CHANGE_SOURCES]
    body = [f"- {_hhmmss(x['ts'])} {x['what']} (from the "
            f"{x['source']} record)" for x in lines[:12]]
    if not changes:
        # THE COMMON CASE, SAID PLAINLY: the turn is on record, nothing in the
        # store changed, and no reason was ever written down. No sentence here
        # is a guess about why.
        head = (f"For \"{_clip(got['ask'])}\" at {_hhmmss(got['at'])}: "
                + THIN)
        if not body:
            return head
        return "\n".join([head, "What the turn did, from the log record:"]
                         + body)
    head = (f"Why, from the records - {len(lines)} of them, oldest first, "
            f"for \"{_clip(got['ask'])}\" at {_hhmmss(got['at'])}:")
    tail = ("That is what the records hold. None of it is a reason I wrote "
            "down: a reason comes from what he said, and the message above is "
            "the record of it.")
    return "\n".join([head] + body + [tail])


def _clip(text: str, n: int = 70) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n].rstrip() + "..."


def previous_message(store, before_msg_id) -> int:
    """The message the last turn answered, before this one."""
    before = int(before_msg_id or 0)
    try:
        row = store.db.execute(
            "SELECT msg_id FROM turns WHERE msg_id IS NOT NULL AND msg_id < ? "
            "ORDER BY id DESC LIMIT 1", (before,)).fetchone()
        if row and row["msg_id"] is not None:
            return int(row["msg_id"])
    except Exception:                      # noqa: BLE001
        pass
    # a plain-command answer opens no ledger row, so the chat rows are the
    # record of what was answered last
    try:
        row = store.db.execute(
            "SELECT rowid AS rid FROM messages WHERE rowid < ? "
            "AND role='user' ORDER BY rowid DESC LIMIT 1", (before,)).fetchone()
    except Exception:                      # noqa: BLE001
        return 0
    return int(row["rid"]) if row else 0
