"""The project's score, as a run of the audit produced it.

He asks how the project scores. A stored figure is a claim about a tree, and
the tree moves: a branch merges, a file is renamed, a test stops passing. So
the answer path runs `backend/scripts/score_audit.py` and reports what it
printed, with the two facts that make the number mean anything - how many rows
were scored out of how many the matrix carries, and how many of those name
nothing checkable.

Three states, and only three:

  fresh     a run happened, and the number, the rows and the unverifiable
            count are that run's output.
  stale     the run could not happen: the figure is the stored one, said with
            the date it was produced and said not to be fresh.
  mismatch  a run happened and the stored document disagrees with it. The
            disagreement is what gets reported, and the document is left
            alone, so the next reader sees the same mismatch instead of a
            number that quietly changed.

`guard` is the part that does not depend on the model cooperating. A reply
that states a score has to state one a run produced - in this turn, or in the
dated audit the document records. A figure that no run produced is replaced by
one that did, or refused, because a score is the kind of number that gets
quoted back at him a week later.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
REPO = os.path.dirname(BACKEND)

AUDIT_REL = os.path.join("backend", "scripts", "score_audit.py")
MATRIX_REL = os.path.join("docs", "COMPARISON.md")
TIMEOUT = 120


def _repo(repo=None) -> str:
    return os.path.abspath(repo or REPO)


def _num(x) -> str:
    """One decimal, the way the audit prints it: 43.0, 52.9."""
    try:
        return f"{float(x):.1f}"
    except (TypeError, ValueError):
        return str(x)


# ---------- the run ----------

GRACE = 10              # seconds the audit gets to unwind after SIGTERM
_LIVE: dict = {}        # repo -> the audit process running for it now


def _signal_group(p, sig) -> None:
    """Send sig to the audit's group (it leads one), or to it alone where
    there are no groups."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(p.pid, sig)
        elif sig == getattr(signal, "SIGKILL", None):
            p.kill()
        else:
            p.terminate()
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _end(p, grace: float = GRACE) -> None:
    """End an audit and its group: SIGTERM, so it can kill its own test run
    and unwind, then SIGKILL for whatever is still there after `grace`."""
    _signal_group(p, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while p.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    # the group, even when the leader is gone: what it left is still in it
    _signal_group(p, getattr(signal, "SIGKILL", signal.SIGTERM))


def run(repo=None, tests: bool = False, timeout: int = TIMEOUT) -> dict:
    """One run of the audit script, and what it printed.

    `tests` decides whether each row's own test is run. It is off by default
    because a chat answer cannot wait for a 40-second pass, and the answer
    says so rather than implying a check that did not happen.
    """
    root = _repo(repo)
    script = os.path.join(root, AUDIT_REL)
    if not os.path.exists(script):
        return {"ok": False, "error": "the audit script is not in this tree"}
    cmd = [sys.executable, script, "--json"]
    if not tests:
        cmd.append("--no-tests")
    # THE AUDIT AND EVERYTHING IT STARTED END WITH THE RUN (main 12-19).
    # subprocess.run's timeout SIGKILLs the one process it started. Even with
    # --no-tests the audit runs a pytest per row for its proofs, in a session
    # of its own, and a full pass outlasts the 120-second cap on a small box -
    # so a score ask that hit the cap left that pytest running for minutes
    # after the answer, and a run still going when the agent stopped was left
    # with nobody waiting on it. The audit now gets a group of its own; the
    # cap, stop() and the agent's exit end that group with SIGTERM (the audit
    # kills its own test run and unwinds on it), then SIGKILL after a grace.
    try:
        p = subprocess.Popen(cmd, cwd=os.path.join(root, "backend"),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, start_new_session=True)
    except OSError as exc:
        return {"ok": False, "error": f"the audit could not start ({exc})"}
    _LIVE[root] = p
    if getattr(threading.current_thread(), "stopped", False):
        _end(p)             # stop() came between the thread and the process
    try:
        try:
            stdout, stderr = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _end(p)
            try:
                p.communicate(timeout=GRACE)
            except (subprocess.TimeoutExpired, ValueError, OSError):
                pass
            return {"ok": False,
                    "error": f"the audit ran past {timeout:g} seconds"}
    finally:
        if _LIVE.get(root) is p:
            del _LIVE[root]
    if p.returncode != 0:
        lines = (stderr or stdout or "").strip().splitlines()
        return {"ok": False, "error": (lines[-1][:200] if lines else
                                       f"the audit exited {p.returncode}")}
    try:
        out = json.loads(stdout)
        a = out["audited"]
        scored = int(a["scored"])
        fresh = {"ok": True, "score": float(a["score"]), "scored": scored,
                 "rows": scored + len(a.get("skipped") or []),
                 "unverified": len(out.get("unverified") or []),
                 "weight": int(a["weight"]), "tests": bool(tests),
                 "at": time.strftime("%Y-%m-%d %H:%M")}
    except (ValueError, KeyError, TypeError):
        return {"ok": False, "error": "the audit printed no score"}
    return fresh


# ---------- the stored figure ----------

_SCORE_OUT = re.compile(r"(?i)\bscore:?\s*(\d{1,3}(?:\.\d)?)\s*out of 100")
_SCORED = re.compile(r"(\d{1,3}(?:\.\d)?)\s+over\s+(\d+)\s+scored rows", re.I)
# THE HEADLINE HAS TWO SHAPES (12-17): "122.5 over 105 scored rows" and
# "122.5 points of a possible 227, across 106 scored rows". Only the first
# was parsed, so on the current board `scored` came back None and a test
# comparing it to a number died on None > 0 - a reader that had stopped
# reading, reported as a broken figure.
_SCORED_NEW = re.compile(
    r"(\d{1,3}(?:\.\d)?)\s+points of a possible\s+([\d,]+)[^.]*?across\s+"
    r"(\d+)\s+scored rows", re.I)
_WEIGHT = re.compile(r"weight\s+(\d+)", re.I)
_DATE = re.compile(r"audited\s+(\d{4}-\d{2}-\d{2})", re.I)

_STORED_CACHE: dict = {}


def stored(repo=None) -> dict | None:
    """The figure the matrix itself carries, with the date it was produced.

    Read from the matrix rather than from a number typed into code: the
    document is what he reads, so it is what a mismatch has to be measured
    against.
    """
    path = os.path.join(_repo(repo), MATRIX_REL)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    hit = _STORED_CACHE.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return None
    out = None
    for line in text.splitlines():
        m = _SCORE_OUT.search(line)
        if not m:
            continue
        dec = _SCORED.search(line)
        dec2 = _SCORED_NEW.search(line)
        date = _DATE.search(line)
        weight = _WEIGHT.search(line)
        if dec:
            scored, wt = int(dec.group(2)), (int(weight.group(1))
                                             if weight else None)
        elif dec2:
            scored, wt = int(dec2.group(3)), int(dec2.group(2).replace(",", ""))
        else:
            scored, wt = None, (int(weight.group(1)) if weight else None)
        # THE STORED SCORE IS THE PERCENTAGE, NOT THE POINTS (12-17): this
        # took the first number in the headline, which is the points total
        # ("122.5 points of a possible 227"), so the stale reply told him the
        # project scored 122.5 out of 100 and the mismatch branch fired on
        # every run against the real board. `m` is the "score N out of 100"
        # capture and is always the percentage; points and weight are kept
        # beside it so a reader can check the division.
        points = None
        if dec2:
            points = float(dec2.group(1))
        elif dec:
            points = float(dec.group(1))
        out = {"score": float(m.group(1)),
               "points": points,
               "date": date.group(1) if date else "",
               "scored": scored,
               "weight": wt,
               "where": MATRIX_REL}
        break
    _STORED_CACHE[path] = (mtime, out)
    return out


# ---------- the answer ----------

def _fresh_text(fresh: dict) -> str:
    unv = (f"{fresh['unverified']} of the {fresh['scored']} name nothing "
           f"checkable, so they count and prove nothing")
    how = ("each row's own test was run" if fresh["tests"] else
           "the artefacts were resolved and the per-row tests were not re-run")
    return (f"{_num(fresh['score'])} out of 100, from a run of the audit just "
            f"now: {fresh['scored']} of the {fresh['rows']} rows in the matrix "
            f"carry a weight, weight {fresh['weight']}, {unv}; {how}.")


# ---------- the run that happens behind the answer ----------
#
# THE AUDIT DOES NOT SIT IN A REQUEST PATH (main 12-17). A full run takes over
# 119 seconds on the box this was measured on - the proof pass is about a
# second a row across 106 rows - and the cap was 120, so the answer was
# "the audit ran past 120 seconds" every time and the feature did not work.
# A request that waits for a two-minute job is a request that fails on a slow
# box and on a fast one at the wrong moment. So the answer is served from the
# last completed run, with its age said out loud, and a new run is started in
# the background; when it lands, the next answer is its numbers. A dated
# figure that says how old it is is useful. A run that never finishes is not.

LAST_TTL = 600          # a run this recent is the answer; older is a date
_BG: dict = {}          # repo -> the thread running the audit
_DONE: dict = {}        # repo -> {"fresh": result|None, "error": str,
                        #          "at": epoch} for the last finished run


def _age(secs: float) -> str:
    """How old the numbers are, in the words a person would use."""
    s = max(0, int(secs))
    if s < 90:
        return "just now"
    if s < 3600:
        return f"{max(1, s // 60)} minutes ago"
    if s < 86400:
        return f"{s // 3600} hours ago"
    return f"{s // 86400} days ago"


def last_run(repo=None):
    """The last completed run that worked, and its age, or None."""
    hit = _DONE.get(_repo(repo))
    if not hit or not hit.get("fresh"):
        return None
    out = dict(hit["fresh"])
    out["age"] = _age(time.time() - hit["at"])
    return out


def last_failure(repo=None):
    """Why the last finished run did not work, or None."""
    hit = _DONE.get(_repo(repo))
    return (hit or {}).get("error") or None


def start(repo=None, tests: bool = False, timeout: int = TIMEOUT) -> bool:
    """Start a run in the background unless one is already going, or the last
    one is recent enough to answer with. True when a run was started."""
    key = _repo(repo)
    hit = _DONE.get(key)
    if hit and hit.get("fresh") and time.time() - hit["at"] <= LAST_TTL:
        return False
    t = _BG.get(key)
    if t is not None and t.is_alive():
        return False

    def _work() -> None:
        try:
            r = run(repo, tests, timeout)
        except Exception as exc:               # noqa: BLE001 - a thread that
            r = {"ok": False,                     # dies silently would leave
                 "error": f"the audit could not run ({exc})"}   # no answer
        if getattr(threading.current_thread(), "stopped", False):
            return      # stopped on purpose: its exit is not the tree's score
        _DONE[key] = {"fresh": r if r.get("ok") else None,
                      "error": None if r.get("ok") else
                      (r.get("error") or "the audit printed no score"),
                      "at": time.time()}

    t = threading.Thread(target=_work, name="scoreline-audit", daemon=True)
    _BG[key] = t
    t.start()
    return True


def stop(repo=None, grace: float = GRACE) -> bool:
    """End the background audit for `repo` (every repo when None) and wait
    for it. A stopped run records nothing: the answer after it is the dated
    figure again, not "the audit did not run". True when one was running.

    The agent's exit calls this, and so does a test that let a real run
    start: a daemon thread dies with the interpreter, but the process it was
    waiting on does not."""
    keys = [_repo(repo)] if repo is not None else list(set(_BG) | set(_LIVE))
    stopped = False
    for key in keys:
        t = _BG.get(key)
        if t is not None and t.is_alive():
            t.stopped = True
        p = _LIVE.get(key)
        if p is None or p.poll() is not None:
            continue
        stopped = True
        _signal_group(p, signal.SIGTERM)
        if t is not None and t is not threading.current_thread():
            t.join(grace)
        else:
            deadline = time.monotonic() + grace
            while p.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
        _signal_group(p, getattr(signal, "SIGKILL", signal.SIGTERM))
        if t is not None and t is not threading.current_thread():
            t.join(5)
    return stopped


atexit.register(stop, None, 3)


def _aged_text(fresh: dict) -> str:
    """`_fresh_text`, with the age of the run in place of "just now"."""
    return _fresh_text(fresh).replace("just now", fresh.get("age") or "just now")


def answer(repo=None, tests: bool = False, timeout: int = TIMEOUT,
           wait: bool = False) -> dict:
    """The reply for "how does the project score", and what it rests on.

    It returns promptly, always: from the last completed run when there is a
    recent one, otherwise from the dated figure the matrix carries, and it
    starts a run in the background so the next answer is better. `wait` is for
    a caller that would rather block than be told the figure is being checked
    (nothing in the product uses it; a test may).
    """
    started = start(repo, tests, timeout)
    if wait:
        t = _BG.get(_repo(repo))
        if t is not None:
            # the run's own cap plus a little, so the join returns after the
            # result is written rather than a moment before it
            t.join(max(5, timeout + 5))
    fresh = last_run(repo)
    old = stored(repo)
    if fresh:
        if old and abs(fresh["score"] - old["score"]) >= 0.05:
            text = (f"The documents say {_num(old['score'])} out of 100"
                    + (f", audited {old['date']}" if old["date"] else "")
                    + f"; a run of the audit {fresh['age']} says "
                    f"{_num(fresh['score'])} over {fresh['scored']} of "
                    f"{fresh['rows']} rows, {fresh['unverified']} of them "
                    f"unverifiable. The stored figure is out of date and I "
                    f"have left it in place, so the difference stays visible "
                    f"instead of being quietly rewritten.")
            return {"state": "mismatch", "text": text, "fresh": fresh,
                    "stored": old}
        return {"state": "fresh", "text": _aged_text(fresh), "fresh": fresh,
                "stored": old}
    if old:
        failed = last_failure(repo)
        if failed:
            text = (f"The audit did not run ({failed}). The last figure is "
                    f"{_num(old['score'])} out of 100, from the audit dated "
                    f"{old['date'] or 'an unstated date'} in {old['where']}. "
                    f"That is not fresh: it describes the tree as it was on "
                    f"that date, not as it is now.")
            return {"state": "stale", "text": text, "fresh": None,
                    "stored": old}
        running = ("A run of the audit is going now and this is not it yet: "
                   if started else
                   "A run of the audit is still going and this is not it: ")
        text = (f"{running}the last figure is {_num(old['score'])} out of 100, "
                f"from the audit dated {old['date'] or 'an unstated date'} in "
                f"{old['where']}. That is the figure as the tree was on that "
                f"date, not as it is now, and the age is the point of saying "
                f"it.")
        return {"state": "stale", "text": text, "fresh": None, "stored": old}
    return {"state": "unknown", "fresh": None, "stored": None,
            "text": ("There is no score to give yet: no run has finished and "
                     "no document in the tree states a figure with a date. A "
                     "run of the audit has been started.")}


# ---------- the guard ----------
#
# A score is a number he will quote back a week later, so a reply - or a
# worker's report, which is where a stale figure would otherwise be repeated -
# does not get to state one that no run produced. The counts that travel with
# it are checked the same way, because "43 out of 100" with the wrong row
# count behind it is just as wrong as the wrong score.
#
# Nothing here invents a figure. When there is no run and no dated record, the
# answer is that the score could not be checked, not a number.

_FIGURE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)(\s*(?:/\s*100\b|out of 100\b))",
                     re.I)
_ROWS_CLAIM = re.compile(r"(?<![\d.])(\d{1,4})\s+(?:of|out of)\s+(\d{1,4})\s+rows",
                         re.I)
_WEIGHT_CLAIM = re.compile(r"(?i)\bweight\s+(\d{1,4})\b")
_UNVER_CLAIM = re.compile(r"(?i)(?<![\d.])(\d{1,4})\s+(?:of them\s+)?(?:are\s+)?"
                          r"unverifiable")
# the counts only count as score counts when the text is talking about the
# score: "3 of 5 rows have prices" is a spreadsheet, not the matrix
# The word that makes a figure a score. Without one, a number that looks
# like a score is not treated as one: "page 12 of 100" is a page number, and
# rewriting it would be the guard damaging a text it was meant to protect.
# The counts are only touched when a score figure is in the same text: they
# are the counts that travel with a score, not every count in the message.
_SCORE_WORDS = re.compile(r"(?i)\b(score|scores|scored|scoring|audit|audited|"
                          r"matrix|comparison|unverifiable)\b")

_FRESH: dict = {}


def _key(store) -> str | None:
    if store is None:
        return None
    d = (getattr(store, "path", None) or getattr(store, "dir", None)
         or getattr(store, "data_dir", None))
    if not d:
        d = getattr(getattr(store, "cfg", None), "data_dir", None)
    return os.path.abspath(str(d)) if d else None


def note(store, fresh) -> None:
    """Record that a run happened, for the guard in the same run."""
    k = _key(store)
    if k and fresh:
        _FRESH[k] = dict(fresh)


def fresh_run(store):
    k = _key(store)
    return _FRESH.get(k) if k else None


def _has_claim(text: str) -> bool:
    """A score figure with the word that makes it one. The counts ride along
    with a figure; on their own they are somebody else's count."""
    return bool(_SCORE_WORDS.search(text) and _FIGURE.search(text))


def guard(text: str, fresh=None, old=None) -> str:
    """Correct a text that states a score, or counts behind one, that no run
    produced. A figure a run did produce - this turn's, or the dated record -
    is left as it is."""
    if not text or not _has_claim(text):
        return text
    fresh_ok = fresh if (fresh and fresh.get("ok")) else None
    dated = old if (old and old.get("date") and old.get("score") is not None) \
        else None
    if not fresh_ok and not dated:
        return _refuse(text)

    changed = []

    def _fig(m):
        want = fresh_ok["score"] if fresh_ok else dated["score"]
        if abs(float(m.group(1)) - float(want)) < 0.05:
            return m.group(0)
        changed.append("figure")
        return f"{_num(want)}{m.group(2)}"

    out = _FIGURE.sub(_fig, text)

    if True:                     # the counts: the text is score text already
        def _rows(m):
            # the matrix has over a hundred rows; "3 of 5 rows" is a
            # spreadsheet, and a count that small is never this one
            if int(m.group(2)) < 20:
                return m.group(0)
            if fresh_ok:
                new = f"{fresh_ok['scored']} of {fresh_ok['rows']} rows"
            elif dated.get("scored") is not None:
                new = f"{dated['scored']} rows"
            else:
                new = "a row count I cannot check"
            if new != m.group(0):
                changed.append("rows")
            return new

        def _weight(m):
            if fresh_ok:
                new = f"weight {fresh_ok['weight']}"
            elif dated.get("weight") is not None:
                new = f"weight {dated['weight']}"
            else:
                new = "a weight I cannot check"
            if new != m.group(0):
                changed.append("weight")
            return new

        def _unver(m):
            if fresh_ok:
                new = f"{fresh_ok['unverified']} unverifiable"
                if new != m.group(0):
                    changed.append("unverifiable")
                return new
            # the stored record carries the score, the rows scored and the
            # weight - never the row total or how many name nothing checkable
            changed.append("unverifiable")
            return "an unverifiable count the stored audit does not record"

        out = _ROWS_CLAIM.sub(_rows, out)
        out = _WEIGHT_CLAIM.sub(_weight, out)
        out = _UNVER_CLAIM.sub(_unver, out)

    if fresh_ok:
        if changed:
            out = out.rstrip() + (f" Those are the numbers from a run of the "
                                  f"audit at {fresh_ok['at']}.")
        return out
    if dated["date"] in out and not changed:
        return out
    if changed:
        note = (f" The number I gave first was not from a run; "
                f"{_num(dated['score'])} out of 100 is from the audit dated "
                f"{dated['date']}, and it has not been re-run, so it is not "
                f"fresh.")
    else:
        note = (f" That is the figure from the audit dated {dated['date']}; it "
                f"has not been re-run since, so it is not fresh.")
    if any(c in changed for c in ("rows", "weight", "unverifiable")):
        note += (" The stored audit records the score, the rows scored and the "
                 "weight; it does not record the row total or the unverifiable "
                 "count.")
    return out.rstrip() + note


_SENT = re.compile(r"(?<=[.!?])\s+")


def _refuse(text: str) -> str:
    """Nothing to stand on: the sentences carrying the claim go, and the
    answer says why. A number is not invented to fill the hole."""
    kept = [x for x in _SENT.split(text) if x.strip() and not _has_claim(x)]
    line = ("The score could not be checked: the audit has not run and no "
            "dated figure exists to quote, so there is no score to give.")
    out = " ".join(x.strip() for x in kept).strip()
    return f"{out} {line}" if out else line


def guard_reply(reply: str, store=None, repo=None) -> str:
    """`guard`, with the run and the document found for itself."""
    if not reply or not _has_claim(reply):
        return reply
    return guard(reply, fresh_run(store), stored(repo))


def guard_report(text: str, store=None, repo=None) -> str:
    """A worker's report before it reaches him.

    A delegated task cannot see the front's run, so a figure it repeats is
    usually the stored one, and a figure it works out for itself is one nobody
    produced. Either way it is corrected here rather than delivered as fact.
    """
    return guard_reply(text, store, repo)
