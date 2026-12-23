"""Behaviour suite: real conversations through the front door.

    cd backend && python3 -m evals.behaviour

One line per behaviour, the pass/fail of what he was actually told, and a
short summary that fits in a report. It is not the unit suite and it is not
a model eval: each behaviour is one or two owner messages driven through
`app.handle`, a scripted model behind them, and an assertion on the
messages that reached him.

WHY IT EXISTS. This box lies about the unit suite: a pile of tests fail here
for reasons that have nothing to do with the change (no bubblewrap sandbox,
no chromium, a package installed in dist-packages). A red run therefore says
nothing, and the honest move - eyeballing which failures look familiar - is
the thing that lets a regression through. So a failure is judged against
`behaviour_baseline.json`: a behaviour that fails and is listed there is
reported as PRE-EXISTING and is never counted as a regression; a behaviour
that fails and is not listed is a NEW failure, printed loudly, with a
non-zero exit. A listed behaviour that starts passing is reported FIXED so
the list cannot rot into a wall of stale excuses.

No browser, no bubblewrap: every behaviour is a conversation.
"""
import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
import traceback

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

BASELINE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "behaviour_baseline.json")


class Door:
    """One conversation with the app, driven the way he drives it.

    `script` is the model: a dict of lane -> replies, exactly what
    test_core.make_app takes. Everything else is the real app - the real
    front loop, the real toolset gate, the real guards, the real send.
    """

    def __init__(self, script=None):
        from test_core import make_app
        self.tmp = tempfile.mkdtemp(prefix="solus-behaviour-")
        self.app, self.srv = make_app(self.tmp, script or {"front": [],
                                                          "worker": []})
        self._mid = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.close()
        return False

    def close(self):
        try:
            self.srv.stop()
        except Exception:
            pass

    async def say(self, text, mid=None):
        """One owner message, through the front door."""
        self._mid = mid or (self._mid + 1)
        await self.app.handle({"text": text, "message_id": self._mid})
        return self._mid

    async def burst(self, texts, gap=0.05):
        """Deliver messages the way the transport does: through _route.

        Door.say() awaits handle(), and handle() is where the burst fold
        lives - so two say() calls can never overlap and the fold is never
        reached. The transport calls _route(), which spawns handle() and
        returns, so the second message lands while the first turn is still
        deciding what to do with it. That difference is the whole of A1 and
        C1: measured on say(), one burst cost two turns; on _route(), one.
        """
        for t in texts:
            self._mid = self._mid + 1
            await self.app._route({"text": t, "message_id": self._mid})
            if gap:
                await asyncio.sleep(gap)

    def count_turns(self):
        """How many front turns the app ran. A folded burst is one."""
        seen = {"n": 0}
        orig = self.app._turn

        async def counted(item):
            seen["n"] += 1
            return await orig(item)

        self.app._turn = counted
        return seen

    # what he was told / shown, in order
    def texts(self):
        return [b for k, b in self.app.tg.sent if k == "text"]

    def last(self):
        got = self.texts()
        assert got, "nothing reached him"
        return got[-1]

    def reactions(self):
        return list(getattr(self.app.tg, "reacts", []))

    def rows(self, sql, args=()):
        return self.app.store.db.execute(sql, args).fetchall()

    async def wait(self, pred, what, timeout=3.0):
        """Wait for something the app does after the turn returns (a
        reaction is fire-and-forget, and the turn does not block on it)."""
        end = time.time() + timeout
        while time.time() < end:
            got = pred()
            if got:
                return got
            await asyncio.sleep(0.02)
        raise AssertionError(f"timed out waiting for {what}")


def load_baseline(path=BASELINE_PATH) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            got = json.load(fh)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def run_all(only: str = "", timeout: float = 60.0, cases=None,
            baseline=None) -> list:
    """Run every behaviour, judging each failure against the baseline."""
    from .behaviours import CASES
    baseline = load_baseline() if baseline is None else baseline
    out = []
    for fn in (cases if cases is not None else CASES):
        name = fn.__name__
        if name.startswith("b_"):
            name = name[2:]
        if only and only not in name:
            continue
        t0 = time.time()
        status, detail = "PASS", ""
        try:
            asyncio.run(asyncio.wait_for(fn(), timeout))
        except asyncio.TimeoutError:
            status, detail = "FAIL", f"timed out after {timeout:g}s"
        except AssertionError as e:
            status, detail = "FAIL", str(e) or "assertion failed"
        except Exception as e:                   # a crash is a failure too
            tb = traceback.extract_tb(e.__traceback__)[-1]
            status = "FAIL"
            detail = (f"{type(e).__name__}: {e} "
                      f"({os.path.basename(tb.filename)}:{tb.lineno})")
        known = baseline.get(name)
        if status == "FAIL" and known:
            # the same failure on the base tree: reported, never a
            # regression, and the reason travels with it
            status, detail = "PRE-EXISTING", f"{known}: {detail}"
        elif status == "PASS" and known:
            status, detail = "FIXED", ("passes now - remove it from "
                                       "behaviour_baseline.json")
        out.append({"behaviour": name,
                    "what": (fn.__doc__ or "").strip().split("\n")[0],
                    "status": status, "detail": detail[:400],
                    "seconds": round(time.time() - t0, 2)})
    return out


def report(results: list) -> str:
    lines = []
    w = max([len(r["behaviour"]) for r in results] + [9])
    for r in results:
        lines.append(f"{r['status']:<12} {r['behaviour']:<{w}} "
                     f"{r['seconds']:>5.2f}s"
                     + (f"  {r['detail']}" if r["detail"] else ""))
    n = {k: sum(1 for r in results if r["status"] == k)
         for k in ("PASS", "FAIL", "PRE-EXISTING", "FIXED")}
    lines.append("")
    lines.append(f"{n['PASS']} passed, {n['FAIL']} new failure(s), "
                 f"{n['PRE-EXISTING']} pre-existing, {n['FIXED']} fixed, "
                 f"{len(results)} behaviours")
    new = [r for r in results if r["status"] == "FAIL"]
    if new:
        lines.append("")
        lines.append("NEW FAILURES - these are not in the baseline, so this "
                     "change broke them:")
        for r in new:
            lines.append(f"  ! {r['behaviour']}: {r['detail']}")
    fixed = [r for r in results if r["status"] == "FIXED"]
    if fixed:
        lines.append("")
        for r in fixed:
            lines.append(f"  fixed: {r['behaviour']} - remove it from the "
                         "baseline")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python3 -m evals.behaviour",
        description="Real conversations through the front door, pass/fail.")
    ap.add_argument("--only", default="", help="substring of a behaviour name")
    ap.add_argument("--list", action="store_true", help="name the behaviours")
    ap.add_argument("--json", default="", help="write the results here")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--verbose", action="store_true",
                    help="also show the app's trace lines")
    a = ap.parse_args(argv)
    from .behaviours import CASES
    if a.list:
        for fn in CASES:
            print(f"{fn.__name__[2:]:<40} {(fn.__doc__ or '').strip()}")
        return 0
    if a.verbose:
        res = run_all(a.only, a.timeout)
    else:
        # the app writes a trace line per step to stdout; the report is what
        # a person pastes, so the traces are swallowed unless asked for
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            res = run_all(a.only, a.timeout)
    if not res:
        print("no behaviour matched")
        return 2
    print(f"Stick behaviour suite: {len(res)} conversations through the "
          "front door")
    print(report(res))
    bad = any(r["status"] == "FAIL" for r in res)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"results": res, "ok": not bad}, fh, indent=2)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
