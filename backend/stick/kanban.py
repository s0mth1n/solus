"""A board over the task rows: what is running, queued, finished, stopped.

The rows were already there - running, queued, done, failed, cancelled, each
with a created and a finished time - and there was no view of them as a board.
`/tasks` answers "what is running" and `/history` lists recent work; neither
shows the shape of the day, and a task that stopped at 17:02 and one that
finished at 18:20 read the same in a flat list.

This reads the rows and renders them. It never writes one: a board that
changed what it shows would be a second scheduler, which this is not.

The window matters as much as the columns. "Done" is not every task ever
finished - that list only grows and stops being a board - so a column is
bounded by the window the caller asks for, and the render says which window it
used rather than leaving the reader to guess.
"""
from __future__ import annotations

import time

from . import dates as _ds

# (status in the row, the column's name). 'stopped' is two statuses that mean
# the same thing to the person reading it: it did not finish.
COLUMNS = (
    ("running", "Running"),
    ("queued", "Queued"),
    ("done", "Done"),
    ("stopped", "Stopped"),
)
_STOPPED = ("failed", "cancelled")
DEFAULT_HOURS = 24
DEFAULT_LIMIT = 60


def _column_of(status: str) -> str:
    if status in _STOPPED:
        return "stopped"
    return status if status in ("running", "queued", "done") else "stopped"


def board(store, now: float | None = None, hours: int = DEFAULT_HOURS,
          limit: int = DEFAULT_LIMIT) -> dict:
    """Group the task rows into columns, bounded by `hours` for the finished
    ones. Running and queued rows are always shown: a task that has been
    running for two days is exactly what a board is for."""
    now = time.time() if now is None else now
    since = now - hours * 3600
    rows = store.db.execute(
        "SELECT id, title, status, created, finished FROM tasks "
        "ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    cols = {key: [] for key, _name in COLUMNS}
    for r in rows:
        key = _column_of(str(r["status"] or ""))
        finished = r["finished"] or 0.0
        if key in ("done", "stopped") and finished and finished < since:
            continue          # older than the window: not this board
        cols[key].append(dict(r))
    # a board reads in the order a person acts: the oldest running task first
    # (that is the stuck one), and the most recently finished at the top of
    # the columns that are a record rather than a queue
    cols["running"].sort(key=lambda r: r.get("created") or 0)
    cols["queued"].sort(key=lambda r: r.get("created") or 0)
    for key in ("done", "stopped"):
        cols[key].sort(key=lambda r: r.get("finished") or 0, reverse=True)
    # open todos are not work and do not share a column with it, but a board
    # that hid them would make the list invisible at the moment he looks at
    # what he has on (12-16). A promoted todo is not open, so it is a task on
    # this board and not a todo on it as well.
    try:
        todos = [dict(r) for r in store.todo_list()]
    except Exception:          # noqa: BLE001 - an old store has no table
        todos = []
    try:
        projects = store.project_list()
    except Exception:          # noqa: BLE001 - a store from before projects
        projects = []
    return {
        "now": now,
        "todos": todos,
        "projects": projects,
        "hours": hours,
        "columns": cols,
        "counts": {k: len(v) for k, v in cols.items()},
        "total": sum(len(v) for v in cols.values()),
    }


def _age(seconds: float) -> str:
    seconds = max(int(seconds), 0)
    if seconds < 90:
        return f"{seconds}s"
    if seconds < 90 * 60:
        return f"{seconds // 60}m"
    if seconds < 36 * 3600:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def render(view: dict, clock=None) -> str:
    """The board as chat text. `clock(ts)` formats a timestamp the way the
    caller's owner reads dates; the default is the box's local time."""
    now = float(view.get("now") or time.time())
    # his clock unless the caller hands one in: the default used to be the
    # box's, so a board rendered without a clock showed UTC (main 12-16)
    fmt = clock or (lambda ts: _ds.owner_str(ts, "%H:%M"))
    hours = view.get("hours") or DEFAULT_HOURS
    counts = view.get("counts") or {}
    todos = view.get("todos") or []
    head = "Board: " + ", ".join(
        [f"{counts.get(key, 0)} {name.lower()}"
         for key, name in COLUMNS if counts.get(key)]
        + ([f"{len(todos)} to do"] if todos else []))
    head = head if any(counts.values()) else "Board: nothing in it"
    lines = [head + f" (finished work: last {hours}h)"]
    for key, name in COLUMNS:
        rows = (view.get("columns") or {}).get(key) or []
        lines.append("")
        lines.append(f"{name} ({len(rows)})")
        if not rows:
            lines.append("  none")
            continue
        for r in rows:
            title = str(r.get("title") or "")[:44]
            if key in ("done", "stopped") and r.get("finished"):
                when = fmt(float(r["finished"]))
                if key == "stopped":
                    when = f"{r.get('status')} {when}"
            else:
                when = f"{_age(now - float(r.get('created') or now))} ago"
            lines.append(f"  {title} - {when}")
    lines.append("")
    lines.append(f"To do ({len(todos)})")
    if not todos:
        lines.append("  none")
    for t in todos:
        age = _age(now - float(t.get("created") or now))
        lines.append(f"  {str(t.get('text') or '')[:44]} - {age} ago")
    projects = view.get("projects") or []
    if projects:
        # a project is a name with what is under it, not a column: its work is
        # already in the columns above, and its open lines are in the list
        lines.append("")
        lines.append(f"Projects ({len(projects)})")
        for p in projects:
            bits = [f"{p.get('open', 0)} to do"]
            if p.get("tasks"):
                bits.append(f"{p['tasks']} task"
                            + ("s" if p["tasks"] != 1 else ""))
            lines.append(f"  {str(p.get('name') or '')[:30]} - "
                         + ", ".join(bits))
    return "\n".join(lines)
