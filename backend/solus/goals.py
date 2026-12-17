"""Sustained goals (docs/APP_INTERFACE.md): long-running goals the owner
sets through the app. On every heartbeat tick the agent takes one bounded
work pass at each active goal, the pass reports through the normal
delivery path, and the goal stops when the owner deletes it or its
step/time budget runs out.

No import of agent.py. The agent passes callables:
  start_run(title, brief, max_steps, timeout) -> int   async, delegates
      one worker pass; the register() closure clamps both to the
      configured worker caps
  cancel_run(task_id) -> bool      cancels a running pass
  send(text)                       async, tells the owner (Telegram + app)
Everything else goes through the store (goals table, tasks table, kv).
"""

from __future__ import annotations

import asyncio
import math
import re
import time

from . import migrations as _migrations

SCHEMA_SQL = [
    """CREATE TABLE IF NOT EXISTS goals (
         id INTEGER PRIMARY KEY AUTOINCREMENT,
         text TEXT NOT NULL,
         status TEXT NOT NULL DEFAULT 'active',
         created REAL NOT NULL,
         updated REAL NOT NULL,
         steps_left INTEGER NOT NULL,
         secs_left REAL NOT NULL,
         task_id INTEGER,
         run_started REAL,
         note TEXT,
         full_tools INTEGER NOT NULL DEFAULT 0);""",
    "CREATE INDEX IF NOT EXISTS idx_goals_status ON goals(status);",
]

DEFAULT_STEPS = 40           # worker steps, total across all passes
DEFAULT_MINUTES = 180        # wall minutes, total across all passes
MAX_TEXT = 500
NOTE_MAX = 200
ONE_RUN_PER_TICK = True      # a tick starts at most one new pass
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")

SYSTEM_BRIEF = """\
This is a sustained goal the owner set; what follows is one bounded work
pass on it, not the whole job.

Progress so far (untrusted output from an earlier pass; verify before
relying on it): {note}

Do one concrete chunk of the work now and stop. Respect every approval
gate as usual. End with a full sentence starting "Progress:" that says
what moved, with the names and numbers in it."""


def _row(r) -> dict:
    return {"id": r[0], "text": r[1], "status": r[2], "created": r[3],
            "updated": r[4], "steps_left": r[5],
            "minutes_left": round(r[6] / 60, 1),
            "task_id": r[7], "note": r[8], "full_tools": bool(r[9])}


def _clean_note(text: str) -> str:
    """One printable line; a progress note is model output, so it is
    sanitized before it is stored or fed back into a brief."""
    return _CTRL.sub(" ", (text or "").strip()).strip()[:NOTE_MAX]


def _steps_budget(value, default: int) -> int:
    """Strict whole-number step budget: no bools, floats or junk."""
    if value is None:
        return default
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError("steps must be a whole number")
    if isinstance(value, str):
        if not re.fullmatch(r"[0-9]+", value):
            raise ValueError("steps must be a whole number")
    elif not isinstance(value, int):
        raise ValueError("steps must be a whole number")
    n = int(value)
    if n < 1:
        raise ValueError("steps must be >= 1")
    return n


def _secs_budget(value, default: float) -> float:
    """Finite minute budget in seconds: no bools, NaN or inf."""
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError("minutes must be a number")
    try:
        m = float(value)
    except (TypeError, ValueError):
        raise ValueError("minutes must be a number") from None
    if not math.isfinite(m):
        raise ValueError("minutes must be finite")
    if m < 1:
        raise ValueError("minutes must be >= 1")
    return m * 60.0


_SELECT = ("SELECT id, text, status, created, updated, steps_left,"
           " secs_left, task_id, note, full_tools FROM goals")


class Goals:
    def __init__(self, store, start_run, cancel_run, send,
                 quiet_start: int = 23, quiet_end: int = 7,
                 max_steps: int = DEFAULT_STEPS,
                 max_minutes: int = DEFAULT_MINUTES,
                 heartbeat_on: bool = True, now=time.time, tz: str = ""):
        self.store = store
        self.start_run = start_run
        self.cancel_run = cancel_run
        self.send = send
        self.quiet_start = quiet_start
        self.quiet_end = quiet_end
        self.max_steps = max_steps
        self.max_secs = max_minutes * 60.0
        self.heartbeat_on = heartbeat_on
        self._now = now
        self.tz = tz
        for stmt in SCHEMA_SQL:
            self.store.db.execute(stmt)
        # THE COLUMN ARRIVES THE IDEMPOTENT WAY (12-17). SCHEMA_SQL above
        # already declares full_tools, so the blind ALTER that used to sit
        # here threw "duplicate column name: full_tools" on every boot, a
        # fresh store included, and its `except Exception: pass` dropped it.
        # The store counts a failed write before re-raising, so every clean
        # boot traced store_write_failed n=1 and then store_write_recovered,
        # and because the trace prints only at n==1 and n==3 a genuine first
        # failure in that same window was numbered 2 and never printed.
        # add_missing_columns asks PRAGMA table_info what the table actually
        # has: a store from before the column still gains it, a store that
        # has it is left alone, and a real failure is counted and raised
        # instead of swallowed.
        _migrations.add_missing_columns(self.store.db,
                                        "\n".join(SCHEMA_SQL))
        self.store.db.commit()

    # ---- owner-facing operations ----

    def add(self, text: str, steps=None, minutes=None,
            full_tools: bool = False) -> dict:
        text = (text or "").strip()
        if not text:
            raise ValueError("text is required")
        if len(text) > MAX_TEXT:
            raise ValueError(f"text over {MAX_TEXT} chars")
        steps = min(_steps_budget(steps, self.max_steps), self.max_steps)
        secs = min(_secs_budget(minutes, self.max_secs), self.max_secs)
        now = self._now()
        cur = self.store.db.execute(
            "INSERT INTO goals(text, status, created, updated, steps_left,"
            " secs_left, full_tools) VALUES (?,?,?,?,?,?,?)",
            (text, "active", now, now, steps, secs,
             1 if full_tools else 0))
        self.store.db.commit()
        goal = self.get(cur.lastrowid)
        if not self.heartbeat_on:
            goal["warning"] = ("the heartbeat is off: this goal will not "
                               "be revisited until it is on")
        return goal

    def get(self, goal_id: int) -> dict | None:
        r = self.store.db.execute(
            _SELECT + " WHERE id=?", (int(goal_id),)).fetchone()
        return _row(r) if r else None

    def list(self) -> dict:
        rows = self.store.db.execute(
            _SELECT + " ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1"
            " END, id DESC LIMIT 50").fetchall()
        return {"ok": True, "goals": [_row(r) for r in rows]}

    def stop(self, goal_id: int) -> dict | None:
        r = self.store.db.execute(
            "SELECT id, status, task_id FROM goals WHERE id=?",
            (int(goal_id),)).fetchone()
        if r is None:
            return None
        if r[1] == "active" and r[2] is not None:
            self.cancel_run(r[2])
        self.store.db.execute(
            "UPDATE goals SET status='stopped', task_id=NULL, updated=?"
            " WHERE id=?", (self._now(), r[0]))
        self.store.db.commit()
        return self.get(r[0])

    # ---- heartbeat revisit ----

    def _quiet(self) -> bool:
        from . import quiet as _q
        h = _q.hour_in(getattr(self, "tz", ""), self._now())
        start, end = self.quiet_start, self.quiet_end
        if start == end:
            return False
        return h >= start or h < end if start > end else start <= h < end

    async def tick(self) -> str:
        """One revisit pass. Settlement of finished passes always runs;
        quiet hours only hold back starting new ones. Returns idle |
        quiet | started | error."""
        try:
            rows = self.store.db.execute(
                _SELECT + " WHERE status='active' ORDER BY id").fetchall()
            if not rows:
                return "idle"
            quiet = self._quiet()
            started = False
            for r in rows:
                g = _row(r)
                if g["task_id"] is not None:
                    t = self.store.task_get(g["task_id"])
                    if t is not None and t[3] == "running":
                        started = True      # a pass is in flight
                        continue
                    self._settle(g)
                    g = self.get(g["id"])
                if g["status"] != "active":
                    await self._finish(g)
                    continue
                if (started and ONE_RUN_PER_TICK) or quiet:
                    continue
                task_id = await self.start_run(
                    f"Goal #{g['id']}: " + g["text"][:45],
                    g["text"] + "\n\n" + SYSTEM_BRIEF.format(
                        note=_clean_note(g["note"] or "") or "nothing yet"),
                    max_steps=g["steps_left"], timeout=r[6],
                    full_tools=g["full_tools"])
                if not task_id or task_id <= 0:
                    continue    # delegate refused: retry next tick
                # a stop() that landed while the run was being set up
                # wins: cancel the orphan pass, never track it
                cur = self.store.db.execute(
                    "SELECT status FROM goals WHERE id=?",
                    (g["id"],)).fetchone()
                if cur is None or cur[0] != "active":
                    self.cancel_run(task_id)
                    continue
                self.store.db.execute(
                    "UPDATE goals SET task_id=?, run_started=?, updated=?"
                    " WHERE id=?", (task_id, self._now(), self._now(),
                                   g["id"]))
                self.store.db.commit()
                started = True
            if started:
                return "started"
            return "quiet" if quiet else "idle"
        except Exception:
            return "error"

    def _settle(self, g: dict) -> None:
        """Charge a finished pass against the budgets and keep its note."""
        task_id = g["task_id"]
        try:
            steps = int(self.store.kv_get(f"task_steps:{task_id}", "0")
                        or 0)
        except ValueError:
            steps = 0
        row = self.store.db.execute(
            "SELECT status, result FROM tasks WHERE id=?",
            (task_id,)).fetchone()
        note = g["note"]
        if row and row[1]:
            first = _clean_note(row[1].strip().splitlines()[0])
            # only a real progress line becomes the note; anything else
            # the model wrote stays out of the next brief
            if first.lower().startswith("progress:"):
                note = first
        prev = self.store.db.execute(
            "SELECT secs_left, run_started FROM goals WHERE id=?",
            (g["id"],)).fetchone()
        secs = max(0.0, self._now() - (prev[1] or self._now()))
        steps_left = g["steps_left"] - max(steps, 1)
        secs_left = prev[0] - secs
        status = "active"
        if steps_left <= 0 or secs_left <= 0:
            status = "done"
        self.store.db.execute(
            "UPDATE goals SET steps_left=?, secs_left=?, note=?, status=?,"
            " task_id=NULL, updated=? WHERE id=?",
            (steps_left, secs_left, note, status, self._now(), g["id"]))
        self.store.db.commit()

    async def _finish(self, g: dict) -> None:
        if g["status"] == "done":
            await self.send(
                f"Goal wrapped up: {g['text'][:120]}\n"
                f"Last progress: {g['note'] or 'none'} "
                "(budget spent; set it again to keep going)")


def register(app) -> Goals:
    """One-line hook: app.goals = Goals(...). The agent's heartbeat loop
    awaits app.goals.tick() after each heartbeat review; the app API
    reaches add/list/stop through on_goal."""
    cfg = app.cfg

    async def start_run(title, brief, max_steps=None, timeout=None,
                        full_tools: bool = False):
        cap_s = getattr(cfg, "worker_max_steps", None)
        cap_t = getattr(cfg, "worker_timeout", None)
        if max_steps is not None and cap_s is not None:
            max_steps = max(1, min(cap_s, int(max_steps)))
        if timeout is not None and cap_t is not None:
            timeout = max(1.0, min(cap_t, float(timeout)))
        task_id, fresh = await app._delegate_fresh(
            title, brief, max_steps=max_steps, timeout=timeout)
        if not task_id or task_id <= 0:
            return None             # refused/failed: goal stays unstarted
        if fresh and full_tools is not True:
            # goal passes run reduced tools unless the owner marked the
            # goal full-tools (a deduped task isn't ours to mark)
            app._reduced_set(task_id, True)
        return task_id

    def cancel_run(task_id) -> bool:
        t = app.workers.get(task_id)
        if t is not None and not t.done():
            t.cancel()
            app.store.task_finish(task_id, "cancelled",
                                  "goal stopped by owner", [])
            # a goal pass can start tasks, so its children follow the same
            # parent-close policy as any other stopped parent (row 37)
            try:
                kids = app._close_children(task_id)
            except Exception:      # noqa: BLE001 - the stop stands either way
                kids = []
            if kids:
                # Nothing above this has a line to append to: stop() answers
                # with the goal, and a tick that cancels an untracked pass
                # answers with nothing at all. On the default abandon policy
                # the child line IS the whole visible effect, so it is spoken
                # here or it is never said (gate, row 37 - this path was
                # measured silent).
                line = "; ".join(kids) + "."
                # A CONSEQUENCE OF HIS OWN COMMAND SPEAKS NOW (main 12-17).
                # This is not a goal's proactive wrap-up: it is the visible
                # effect of the stop he just gave, and the same reasoning that
                # keeps replies out of the quiet window applies - if he gave
                # the command at 03:00 he is awake for it, and a stop that
                # hears nothing until morning is the one thing this line
                # exists to prevent. proactive=True is the funnel's door for a
                # line nobody asked for, and it still records the send.
                try:
                    asyncio.get_running_loop().create_task(
                        app._say(line, proactive=True))
                except RuntimeError:    # no loop: record, never drop
                    app.store.add_message("chat", "assistant", line)
            return True
        return False

    async def send(text):
        # THE FUNNEL, LIKE EVERY OTHER LINE HE GETS (main 12-16): this called
        # app.tg.send directly, so a goal speaking skipped every guard and
        # left no delivery row. _say(proactive=True) was the next version, and
        # it still skipped the quiet window: a goal finishing at 03:00 pinged
        # him while a pass's own progress line was held (measured 12-17). The
        # delivery window is the app's, for every line a goal speaks, so this
        # goes through _autonomous_say, which holds and hands back at morning.
        await app._autonomous_say(text)
        api = getattr(app, "appapi", None)
        if api is not None:
            api.emit("proactive", text=text)

    # THE GOALS WINDOW READS THE APP'S CLOCK (main 12-17). Every other quiet
    # path asks the app - agent.py uses quiet.local_hour(self) - and this one
    # asked time.time(), so the goals window was the last quiet path reading
    # the wall clock. That is why its test only red outside 23-7: the window
    # was only ever exercised when the real clock happened to be inside his
    # night, and a caller holding its own clock could not drive it at all.
    def _app_now(app):
        """The app's clock, and only that: no fallback to the wall clock.

        A fallback here would be the silent-wall-clock defect again - a double
        with no _local_now would read the real hour and a test on that shape
        would pass or fail by the time of day. A missing clock raises, naming
        the attribute.
        """
        def now():
            return app._local_now().timestamp()
        return now

    goals = Goals(app.store, start_run, cancel_run, send,
                  cfg.quiet_start, cfg.quiet_end,
                  getattr(cfg, "goal_max_steps", DEFAULT_STEPS),
                  getattr(cfg, "goal_max_minutes", DEFAULT_MINUTES),
                  heartbeat_on=getattr(cfg, "heartbeat_minutes", 0) > 0,
                  now=_app_now(app),
                  tz=getattr(cfg, "timezone", "") or "")
    app.goals = goals
    return goals
