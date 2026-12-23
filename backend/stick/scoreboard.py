"""The figure he keeps asking for, computed from the board in front of it.

He asked "what is the percentage" four times in one night, and every answer was
an audit run by hand. This is the answer as a surface: the published figure
computed from docs/COMPARISON.md at the moment it is asked, the audited figure
from the last audit artifact on the box, and the rows that moved since that
audit was taken.

THREE RULES, and they are the whole point:

  * the number is never a constant. The published figure is arithmetic over
    the board as it is on disk right now - weight times verdict, 100 x points
    over weight. Change a verdict in the file and the number changes.
  * an audited figure that was taken against a different board is not printed
    as current. It is named with the board it was taken from, and the rows that
    moved are listed.
  * if the board cannot be read, the reply says so and holds no number at all,
    not even one in a sentence explaining why. A stale 52 read as tonight's
    number is worse than no number.

The audit proves each row by running its named test file, which is minutes and
cannot run inside a turn, so when the artifact is missing or stale this starts
one and answers with when to ask again. One audit at a time: the lock is a
file beside the artifact holding the pid and when it was taken, and a lock
whose pid is gone, or that is older than LOCK_STALE_S, is not a lock.
"""
from __future__ import annotations

import json
import os
import pickle
import re
import subprocess
import sys
import time

COLS = 9
FEATURE, STICK, PEERS, COMPARABILITY, VERDICT, FIT, NOTE, LEFT, TAG = (
    1, 2, 3, 4, 5, 6, 7, 8, 8)

BOARD = os.path.join("docs", "COMPARISON.md")
ARTIFACT = "score-audit.pickle"
# a lock older than this is a wedged audit, not a running one: 45 minutes is
# the longest a full pass has taken on this box with the proofs on
LOCK_STALE_S = 45 * 60


def _cells(line: str) -> list:
    body = re.sub(r"<!--.*?-->", "", line.strip()).strip()
    if not (body.startswith("|") and body.endswith("|")):
        return []
    return [c.strip() for c in re.split(r"(?<!\\)\|", body[1:-1])]


def rows_of(text: str) -> list:
    """The board's rows: a line of nine cells whose first cell is its number."""
    out = []
    for line in str(text or "").splitlines():
        c = _cells(line)
        if len(c) == COLS and c[0].isdigit():
            out.append(c)
    return out


def weight_of(fit: str):
    m = re.match(r"\s*(\d)", fit or "")
    return int(m.group(1)) if m else None


def points_of(verdict: str):
    """What a verdict is worth, on the same scale the audit uses."""
    v = (verdict or "").strip()
    if not v or v.lower().startswith("not comparable"):
        return None
    if v == "Stick ahead":
        return 1.0
    if v == "Tie":
        return 0.5
    if v.lower().endswith("ahead"):
        return 0.0
    raise ValueError(f"unrecognised verdict {verdict!r}")


def figure(text: str) -> dict:
    """The published figure, from the board text. Raises on a board it cannot
    read, because a figure computed from half a board is not a figure."""
    rows = rows_of(text)
    if not rows:
        raise ValueError("no rows could be read from the board")
    points = weight = 0.0
    per_row = {}
    bad = []
    for c in rows:
        w = weight_of(c[FIT])
        try:
            p = points_of(c[VERDICT])
        except ValueError:
            bad.append(c[0])
            continue
        if w is None or p is None or w == 0:
            continue
        points += w * p
        weight += w
        per_row[c[0]] = {"weight": w, "verdict": c[VERDICT], "points": w * p}
    if not weight:
        raise ValueError("no row on the board carries a weight this can score")
    # TWO POPULATIONS, SAID IN THE FIGURE ITSELF (gate 3, 12-17): `count` is
    # every row on the board, `scored` is the rows that actually pay into the
    # figure - weight above zero, a comparable verdict, and a competitor
    # assessed. Printing one and calling it the other made 130 and 105 look
    # like a disagreement when they are two true numbers about two sets.
    return {"percent": round(100.0 * points / weight, 1),
            "points": round(points, 2), "weight": int(weight),
            "rows": per_row, "unreadable": bad,
            "count": len(rows), "scored": len(per_row)}


def repo_root(data_dir: str | None = None) -> str | None:
    """Where the board lives, or None when this install has no repo.

    An installed box may not carry the docs at all, and that is a reason to
    say the figure is unavailable rather than to guess a path."""
    env = str(os.environ.get("STICK_REPO_ROOT") or "").strip()
    if env and os.path.isfile(os.path.join(env, BOARD)):
        return env
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for cand in (os.path.dirname(here), here):
        if os.path.isfile(os.path.join(cand, BOARD)):
            return cand
    return None


class _Safe(pickle.Unpickler):
    """Our own artifact, and nothing but data comes back out of it."""

    def find_class(self, module, name):
        if module == "builtins" and name in ("dict", "list", "set", "str",
                                             "int", "float", "bool", "tuple"):
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"refusing {module}.{name}")


def read_artifact(data_dir: str) -> dict | None:
    path = os.path.join(data_dir, ARTIFACT)
    try:
        with open(path, "rb") as fh:
            got = _Safe(fh).load()
    except (OSError, pickle.UnpicklingError, EOFError, AttributeError,
            ValueError):
        return None
    return got if isinstance(got, dict) else None


def _lock_path(data_dir: str) -> str:
    return os.path.join(data_dir, "score-audit.lock")


def _running_at(lock_path: str) -> int | None:
    """The pid holding `lock_path`, or None: dead pids and locks past
    LOCK_STALE_S are not locks."""
    try:
        with open(lock_path, encoding="utf-8") as fh:
            held = json.load(fh)
        pid = int(held.get("pid") or 0)
        started = float(held.get("started") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if not pid:
        return None
    if started and time.time() - started > LOCK_STALE_S:
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return pid


def take_write_lock(target: str, pid: int | None = None) -> tuple[bool, str]:
    """A lock beside a file the audit writes, so two writers cannot interleave.

    #211: `--write` and `--gaps` write files and took no lock at all, so a
    board write could run beside an audit or beside another board write. The
    lock is a sidecar (`<target>.lock`) holding the pid and when it was taken;
    a dead or expired one is not a lock.
    """
    pid = os.getpid() if pid is None else pid
    lock = target + ".lock"
    held = _running_at(lock)
    if held and held != pid:
        return False, f"another writer holds {os.path.basename(lock)} (pid {held})"
    try:
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        with open(lock, "w", encoding="utf-8") as fh:
            json.dump({"pid": pid, "started": time.time()}, fh)
    except OSError as e:
        return False, f"the lock could not be written ({e.strerror or e})"
    return True, ""


def release_write_lock(target: str, pid: int | None = None) -> None:
    """Drop the sidecar lock, unless another writer has taken it since."""
    pid = os.getpid() if pid is None else pid
    lock = target + ".lock"
    held = _running_at(lock)
    if held is not None and held != pid:
        return
    try:
        os.remove(lock)
    except OSError:
        pass


def running(data_dir: str) -> int | None:
    """The pid of the audit in flight, or None. A lock whose process is gone
    is not a lock, and neither is one older than LOCK_STALE_S: a killed or
    wedged audit must not block the next one for ever."""
    try:
        with open(_lock_path(data_dir), encoding="utf-8") as fh:
            held = json.load(fh)
        pid = int(held.get("pid") or 0)
        started = float(held.get("started") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if not pid:
        return None
    if started and time.time() - started > LOCK_STALE_S:
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return pid


def take_lock(data_dir: str, pid: int | None = None) -> tuple[bool, str]:
    """Take the audit lock, before the audit writes anything.

    Returns (True, "") when this run holds it, or (False, sentence) when
    another audit is in flight: the caller says the sentence and writes
    nothing. A lock already carrying this pid is this run's own reservation
    (the app writes it for the child it spawned), not a conflict.
    """
    pid = os.getpid() if pid is None else pid
    held = running(data_dir)
    if held and held != pid:
        return False, f"an audit is already running (pid {held})"
    try:
        os.makedirs(data_dir, exist_ok=True)
        with open(_lock_path(data_dir), "w", encoding="utf-8") as fh:
            json.dump({"pid": pid, "started": time.time()}, fh)
    except OSError as e:
        return False, f"the lock could not be written ({e.strerror or e})"
    return True, ""


def release_lock(data_dir: str, pid: int | None = None) -> None:
    """Drop the lock, unless another run has taken it since."""
    pid = os.getpid() if pid is None else pid
    held = running(data_dir)
    if held is not None and held != pid:
        return
    try:
        os.remove(_lock_path(data_dir))
    except OSError:
        pass


def start(data_dir: str, root: str) -> str:
    """Start one audit. Returns "started", "already" or a reason it could not."""
    pid = running(data_dir)
    if pid:
        return "already"
    script = os.path.join(root, "backend", "scripts", "score_audit.py")
    if not os.path.isfile(script):
        return f"no audit script at {script}"
    target = os.path.join(data_dir, ARTIFACT)
    tmp = target + ".new"
    try:
        proc = subprocess.Popen(               # noqa: S603 - our own script
            [sys.executable, script, "--resolve", tmp],
            cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
    except OSError as e:
        return f"the audit could not start ({e.strerror or e})"
    with open(_lock_path(data_dir), "w", encoding="utf-8") as fh:
        json.dump({"pid": proc.pid, "started": time.time(),
                   "artifact": tmp}, fh)
    return "started"


def _moved(board: dict, audited: dict) -> list:
    """Rows that differ between the board now and the audited board."""
    out = []
    for row in audited:
        if row not in board:
            out.append(f"#{row} has left the board")
    for row, got in sorted(board.items(), key=lambda kv: int(kv[0])):
        was = audited.get(row)
        if was is None:
            out.append(f"#{row} is new on the board")
            continue
        state = str((was or {}).get("state") or "")
        if state == "missing":
            out.append(f"#{row} was audited as not here")
    return out


def answer(store, data_dir: str, root: str | None = None,
           now: float | None = None) -> str:
    """What /score says. Never a number it cannot stand behind."""
    root = root or repo_root(data_dir)
    if not root:
        return ("The figure is unavailable: this box has no copy of the board "
                "(docs/COMPARISON.md), so there is nothing to compute it from.")
    path = os.path.join(root, BOARD)
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as e:
        return (f"The figure is unavailable: {BOARD} could not be read "
                f"({e.strerror or e}).")
    try:
        board = figure(text)
    except ValueError as e:
        return f"The figure is unavailable: {e}."
    line = (f"On the board now: {board['percent']} "
            f"({board['points']} points over {board['weight']} weight, "
            f"{board['count']} rows, {board['scored']} of them scored).")
    if board["unreadable"]:
        line += (" Rows this could not score: "
                 + ", ".join("#" + r for r in board["unreadable"]) + ".")
    art = read_artifact(data_dir)
    if art is None:
        how = start(data_dir, root)
        if how == "started":
            return (line + "\nNo audit has been run here, so there is no "
                    "audited figure. I have started one against this board; "
                    "ask again in about ten minutes.")
        if how == "already":
            return (line + "\nNo audit has been run here yet, and one is "
                    "running now. Ask again in a few minutes.")
        return (line + f"\nThe audited figure is unavailable: {how}.")
    head = str(art.get("head") or "")[:12]
    audited_rows = art.get("audited") or {}
    moved = _moved(board["rows"], audited_rows)
    if not moved:
        return (line + f"\nAudited at {head}: {board['percent']} - the board "
                "has not moved since, so that is the audited figure too.")
    how = start(data_dir, root)
    tail = (f"\nThe audited figure is NOT this number: it was taken at {head} "
            f"against a board that has moved since ({len(moved)} row(s)).")
    tail += "\n" + "\n".join("  " + m for m in moved[:8])
    if how == "started":
        tail += (f"\nI have started a fresh audit against this board; ask "
                 f"again in about ten minutes.")
    elif how == "already":
        tail += "\nAn audit is already running; ask again in a few minutes."
    else:
        tail += f"\nNo fresh audit could be started: {how}."
    return line + tail
