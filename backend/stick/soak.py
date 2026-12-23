"""Drive Stick on fakes and measure what grows.

Stick is meant to live on a small VPS for months. Nothing measured whether it
grows: every test starts a fresh app and checks one behaviour, so a dict that
is never pruned, a task never reaped or a table with no retention would only
show up on the owner's box after weeks.

This module is the engine: it boots nothing itself, it drives turns through an
app the caller built (the fake Telegram and the mock model from
tests/test_core.py), and samples the things that can grow. scripts/soak.py is
the command line around it, and a test runs a short soak and fails when the
task list or the open file descriptors grow.
"""
import asyncio
import os
import sqlite3

# The turns rotate through the paths that allocate something: a plain answer,
# a reminder, a memory, a tool call, a delegated task, and a plain answer that
# must not become a voice note. Each text is chosen so the front's scripted
# callable can tell which kind it is.
TEXTS = (
    "hello, how are you",
    "remind me to stretch in ten minutes",
    "remember that I like filter coffee",
    "look up the price of a pixel 10",
    "compare two note apps and tell me which is better",
    "tell me a short fact about the sea",
)

# A table per kind of row the product writes. Not every table: the point is a
# steady signal, and a soak that counts everything reports noise from the
# tables a fake never touches.
COUNTED = ("messages", "tasks", "schedules", "reminders", "facts",
           "kv", "people", "events")


def kind_of(text: str) -> str:
    t = (text or "").lower()
    if "remind me" in t:
        return "reminder"
    if t.startswith("remember"):
        return "remember"
    if "look up" in t:
        return "tool"
    if "compare" in t:
        return "task"
    return "chat"


def front_step(body) -> dict:
    """What the model answers, chosen from the message it is answering.

    A content-callable script, not a list: a soak runs thousands of turns and
    a list would be spent after the first six.
    """
    text = ""
    for m in body.get("messages") or ():
        if m.get("role") == "user":
            text = str(m.get("content") or "")
    kind = kind_of(text)
    if kind == "reminder":
        return {"tool_calls": [("set_reminder",
                                {"text": "stretch", "minutes": 10})]}
    if kind == "remember":
        return {"tool_calls": [("remember",
                                {"text": "he likes filter coffee"})]}
    if kind == "tool":
        return {"tool_calls": [("web_search", {"query": "pixel 10 price"})]}
    if kind == "task":
        return {"tool_calls": [("delegate_task",
                                {"title": "compare note apps",
                                 "brief": "compare two note apps"})]}
    return {"content": "All fine here."}


def worker_step(body) -> dict:
    return {"content": "Done: the cheaper one is the second."}


def _rss_mb() -> float:
    try:
        with open("/proc/self/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        pass
    return 0.0


def _fds() -> int:
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return -1


def _db_kb(path: str) -> float:
    try:
        return round(os.path.getsize(path) / 1024.0, 1)
    except OSError:
        return 0.0


def _rows(db_path: str) -> dict:
    out = {}
    try:
        con = sqlite3.connect(db_path)
        try:
            names = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")]
            for name in names:
                if name not in COUNTED:
                    continue
                try:
                    out[name] = con.execute(
                        'SELECT count(*) FROM "%s"' % name).fetchone()[0]
                except sqlite3.Error:
                    pass
        finally:
            con.close()
    except sqlite3.Error:
        pass
    return out


def sample(app, turn: int) -> dict:
    """One reading of the things that can grow."""
    data_dir = str(getattr(app.cfg, "data_dir", "") or "")
    db = os.path.join(data_dir, "stick.db")
    return {"turn": turn,
            "rss_mb": round(_rss_mb(), 1),
            "fds": _fds(),
            "tasks": len(asyncio.all_tasks()),
            "db_kb": _db_kb(db),
            "rows": _rows(db)}


async def drive(app, turns: int = 2000, every: int = 200,
                settle: float = 0.0, server=None) -> dict:
    """Run `turns` turns through `app`, sampling every `every` turns.

    A turn that raises is counted and the soak carries on: one broken path is
    a finding, not a reason to lose the other 1,999 turns.

    `server` is the mock model, and it is cleared after every turn when given.
    It keeps the body of every request it answers, and a body carries the
    whole conversation, so the harness alone grows without bound: measured
    here, 200 turns left 393 bodies and 64 MB of parsed JSON reachable, which
    is larger than anything the product did. Dropping it each turn is what
    makes the numbers a measurement of Stick rather than of the fixture.
    """
    samples, errors = [], 0
    for i in range(1, turns + 1):
        text = TEXTS[(i - 1) % len(TEXTS)]
        try:
            await asyncio.wait_for(
                app.handle({"text": text, "message_id": i}), 60)
        except Exception:      # noqa: BLE001 - counted, never fatal
            errors += 1
        if server is not None:
            try:
                server.requests.clear()
            except AttributeError:
                pass
        if settle:
            await asyncio.sleep(settle)
        else:
            await asyncio.sleep(0)
        if every and i % every == 0:
            samples.append(sample(app, i))
    return {"turns": turns, "errors": errors, "samples": samples}


def report(result: dict) -> str:
    """The soak's report: one line per sample, then what changed."""
    lines = ["turn  rss_mb  fds  tasks  db_kb"]
    for s in result["samples"]:
        lines.append("%4d  %6.1f  %3d  %5d  %6.1f"
                     % (s["turn"], s["rss_mb"], s["fds"], s["tasks"],
                        s["db_kb"]))
    rows = {}
    for s in result["samples"]:
        for name, n in s["rows"].items():
            rows.setdefault(name, []).append((s["turn"], n))
    if rows:
        lines.append("")
        lines.append("rows")
        for name in sorted(rows):
            first, last = rows[name][0], rows[name][-1]
            lines.append("  %-12s %7d -> %-7d %+d"
                         % (name, first[1], last[1], last[1] - first[1]))
    lines.append("")
    lines.append("turns %d, turns that raised %d" % (result["turns"],
                                                     result["errors"]))
    return "\n".join(lines)
