"""L: heartbeat. A quiet periodic self-review driven by a HEARTBEAT.md
checklist in the data dir.

Rules, cheapest first, so an idle agent costs nothing:
  1. quiet hours: no tick
  2. HEARTBEAT.md missing or only comments/blank: no model call
  3. the model answers SILENT (or HEARTBEAT_OK), or repeats the last
     message: nothing is sent
Only a new, non-empty message goes to the owner, as a "proactive" message.

No import of agent.py. The agent passes callables:
  chat(messages) -> str     async, returns the reply text (light model)
  send(text)                async, delivers to the owner (Telegram + app)
"""

from __future__ import annotations

import os
import re
import time
from . import dates as _ds

FILE_NAME = "HEARTBEAT.md"
SILENT = ("SILENT", "HEARTBEAT_OK")
MAX_FILE = 4000          # chars of checklist given to the model
MAX_REPLY = 600          # a proactive message stays short
KV_LAST = "last_heartbeat"
KV_AT = "heartbeat_last_run"

DEFAULT_CHECKLIST = """# Heartbeat checklist
<!-- Solus reads this on every heartbeat tick. Lines below are checks the
owner wants watched. Delete the bullets to silence the heartbeat. -->
- A task has been running far longer than usual, or failed with no report.
- Something was promised to the owner and is not done.
- A reminder is due soon and may be missed.
"""

SYSTEM = (
    "You are Solus doing a quiet heartbeat review for your owner. Use the "
    "checklist and the current state. If something needs his attention, "
    "reply with ONE short message to him, first person, plain text, no "
    "ids. If nothing does, reply with exactly: SILENT")


def schema() -> list:
    return []


def tools() -> list:
    return []


def checklist_path(data_dir: str) -> str:
    return os.path.join(data_dir, FILE_NAME)


def ensure_file(data_dir: str) -> str:
    """Create HEARTBEAT.md with the starter checklist if absent."""
    path = checklist_path(data_dir)
    if not os.path.exists(path):
        os.makedirs(data_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(DEFAULT_CHECKLIST)
    return path


def read_checklist(data_dir: str) -> str:
    """Active checklist text, or '' when there is nothing to check."""
    try:
        with open(checklist_path(data_dir), "r", encoding="utf-8",
                  errors="replace") as f:
            raw = f.read(MAX_FILE * 4)
    except OSError:
        return ""
    raw = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
    lines = [ln.rstrip() for ln in raw.splitlines()]
    body = [ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    if not body:
        return ""
    return "\n".join(lines).strip()[:MAX_FILE]


def in_quiet_hours(hour: int, start: int, end: int) -> bool:
    """Local hour in [start, end), wrapping midnight when start > end."""
    if start == end:
        return False
    return hour >= start or hour < end if start > end else start <= hour < end


def build_state(store, now: float) -> str:
    lines = []
    for t in store.tasks(5):
        line = f"{t['status']}: {t['title']}"
        if t["status"] == "running":
            line += f" ({int((now - t['created']) / 60)}m so far)"
        lines.append(line)
    for r in store.reminders_upcoming(3):
        lines.append("reminder due "
                     + _ds.owner_str(r["due"], "%a %H:%M")
                     + f": {r['text']}")
    # A WRITE THAT FAILED IS SAID OUT LOUD (COMPARISON row 17): his words are
    # still in the intake, so the nudge can retry them instead of the loss
    # being discovered by a wrong answer days later
    # THE NUMBER IS THE COUNT, NOT THE PAGE (12-16): three rows are fetched
    # to quote one of them, and the page's own length said "3 write(s)
    # failed" for twelve, so the count comes from its own query
    try:
        failed = store.intake_rows("failed", 3)
        pending = store.intake_rows("pending", 3)
        n_failed = store.intake_count("failed")
        n_pending = store.intake_count("pending")
    except Exception:                                  # noqa: BLE001
        failed, pending, n_failed, n_pending = [], [], 0, 0
    if failed:
        lines.append(f"memory: {n_failed} write(s) failed and are waiting "
                     f"- {failed[0]['text'][:60]!r}")
    elif pending:
        lines.append(f"memory: {n_pending} turn(s) waiting to be written")
    return "\n".join(lines) if lines else "No tasks or reminders."


def parse_reply(text) -> str:
    """The message to send, or '' for silence."""
    t = (text or "").strip()
    if not t:
        return ""
    if t.strip(" .!*`\"'").upper() in SILENT:
        return ""
    if t.upper().startswith(SILENT) and len(t) < 40:
        return ""
    return t[:MAX_REPLY]


class Heartbeat:
    def __init__(self, store, data_dir: str, chat, send,
                 quiet_start: int = 23, quiet_end: int = 7,
                 minutes: int = 30, now=time.time, tz: str = ""):
        self.store = store
        self.data_dir = data_dir
        self.chat = chat
        self.send = send
        self.quiet_start = quiet_start
        self.quiet_end = quiet_end
        self.minutes = minutes
        self._now = now
        self.tz = tz
        self.last_result = ""

    async def tick(self) -> str:
        """One review. Returns why it ended: quiet | no_checklist | silent |
        duplicate | sent | error."""
        now = self._now()
        from . import quiet as _q
        if in_quiet_hours(_q.hour_in(getattr(self, "tz", ""), now),
                          self.quiet_start, self.quiet_end):
            return self._done("quiet")
        checklist = read_checklist(self.data_dir)
        if not checklist:
            return self._done("no_checklist")
        try:
            msgs = [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content":
                 f"Checklist:\n{checklist}\n\nCurrent state:\n"
                 f"{build_state(self.store, now)}"},
            ]
            text = parse_reply(await self.chat(msgs))
            self.store.kv_set(KV_AT, str(now))
            if not text:
                return self._done("silent")
            if text == self.store.kv_get(KV_LAST, ""):
                return self._done("duplicate")
            self.store.kv_set(KV_LAST, text)
            await self.send(text)
            return self._done("sent")
        except Exception:
            return self._done("error")

    def _done(self, why: str) -> str:
        self.last_result = why
        return why

    def due(self) -> bool:
        """True when `minutes` have passed since the last review."""
        if self.minutes <= 0:
            return False
        last = float(self.store.kv_get(KV_AT, "0") or 0)
        return self._now() - last >= self.minutes * 60


def register(app) -> Heartbeat:
    """One-line hook: app.heartbeat = Heartbeat(...). The agent's loop calls
    `await app.heartbeat.tick()` every cfg.heartbeat_minutes."""
    cfg = app.cfg

    async def chat(msgs):
        m = await app.llm.chat(msgs, max_tokens=200, light=True, task="heartbeat",
                               background=True)
        return m.get("content") or ""

    async def send(text):
        # THROUGH THE FUNNEL (main 12-16): the check-in is a line he reads,
        # so it takes the guards every other line takes and leaves the row
        # every other line leaves. It went out of tg.send directly, which is
        # why a heartbeat could reach him and nothing in the store could say
        # what it was.
        await app._say(text, proactive=True)
        api = getattr(app, "appapi", None)
        if api is not None:
            api.emit("proactive", text=text)

    hb = Heartbeat(app.store, cfg.data_dir, chat, send,
                   cfg.quiet_start, cfg.quiet_end, cfg.heartbeat_minutes,
                   tz=getattr(cfg, "timezone", "") or "")
    app.heartbeat = hb
    return hb
