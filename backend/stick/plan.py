"""Multi-step plan tracking and repeat detection for tool loops.

Plan: an ordered list of steps with a status each, so a long turn knows
where it is and what is left. RepeatGuard: flags a tool call repeated with
identical arguments; browser reads are keyed with a page epoch that any
browser mutation bumps, so the same read after a page change is a new
call, not a repeat (same rule as the fix/batch1 loop fix).
"""

from __future__ import annotations

BROWSER_READS = ("browser_state", "browser_links", "browser_screenshot",
                 "browser_tabs", "browser_downloads")


PHONE_READS = {"phone_tree", "phone_screenshot", "phone_ping",
               "phone_read_list"}


class RepeatGuard:
    """One instance per turn/run. check() returns True when the exact
    name+args call already ran against the current page state."""

    def __init__(self):
        self.seen: dict[str, int] = {}
        self.page_epoch = 0

    def key(self, name: str, args: str) -> str:
        k = f"{name}:{args}"
        if name.startswith("browser_") or name.startswith("phone_"):
            k += f"@{self.page_epoch}"
        return k

    def check(self, name: str, args: str) -> bool:
        k = self.key(name, args)
        self.seen[k] = self.seen.get(k, 0) + 1
        return self.seen[k] > 1

    def page_action(self, name: str, ok: bool) -> None:
        """Call after a browser tool returns. A successful mutation bumps
        the page epoch, so reads after a page change are new information;
        a FAILED action changed nothing and must not bump it, so identical
        failing calls are still caught as repeats (reviewer B3)."""
        if ok and name.startswith("browser_") and name not in BROWSER_READS:
            self.page_epoch += 1
        elif ok and name.startswith("phone_") and name not in PHONE_READS:
            self.page_epoch += 1      # a tap or a typed word changes the screen


class Plan:
    """One multi-step plan: goal + ordered steps, each pending/done/
    failed/skipped. Pure data with small helpers; the agent renders it
    into the prompt and ticks it as work finishes."""

    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"
    STATUSES = (PENDING, DONE, FAILED, SKIPPED)

    def __init__(self, goal: str, steps: list[str]):
        self.goal = goal
        self.steps = [{"title": str(t), "status": self.PENDING}
                      for t in steps]

    @property
    def current(self) -> int:
        """Index of the first pending step; len(steps) when none is left."""
        for i, s in enumerate(self.steps):
            if s["status"] == self.PENDING:
                return i
        return len(self.steps)

    def mark(self, i: int, status: str) -> None:
        if status not in self.STATUSES:
            raise ValueError(f"bad step status {status!r}")
        if not 0 <= i < len(self.steps):
            raise IndexError(i)
        self.steps[i]["status"] = status

    def advance(self, status: str = DONE) -> int:
        """Mark the current step and return the new current index."""
        cur = self.current
        if cur < len(self.steps):
            self.mark(cur, status)
        return self.current

    def done(self) -> bool:
        return self.current == len(self.steps)

    def render(self) -> str:
        """Compact prompt rendering: one line per step."""
        marks = {self.PENDING: "[ ]", self.DONE: "[x]",
                 self.FAILED: "[!]", self.SKIPPED: "[-]"}
        lines = [f"Plan: {self.goal}"]
        for i, s in enumerate(self.steps):
            lines.append(f"{i + 1}. {marks[s['status']]} {s['title']}")
        return "\n".join(lines)
