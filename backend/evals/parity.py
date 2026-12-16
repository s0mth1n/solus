"""The PARITY register, run as conversations, with a count that cannot lie.

    cd backend && python3 -m evals.parity

docs/COMPARISON.md carries 31 PARITY ids - one line each saying what parity
means for that row - and until now nothing ran them as a set. This runs the
ones that have a check, prints a pass count over the WHOLE register, and
names the ids that have no check yet. An uncovered id is reported as
UNCOVERED, never as a pass: a count that can only go up is not worth
printing.

A check is a conversation through the same Door the behaviour suite uses
(evals/parity_checks.py). A failing check is a real finding - it means the
register's claim is not true on this tree - so it is printed loudly and the
run exits non-zero.
"""
import argparse
import asyncio
import json
import os
import sys
import time
import traceback

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Every id in docs/COMPARISON.md, with the one line the register makes for it.
REGISTER = {
    "A1": "a burst of messages is one turn",
    "A3": "an album of photos is every frame",
    "A4": "a file he sends is read, not guessed",
    "A5": "a long job reports progress and a result",
    "B3": "semantic recall finds a paraphrase",
    "C1": "a split thought is stitched into one turn",
    "C3": "recall works in the same turn the fact is stored",
    "C5": "'maybe' is tentative, not a confirmed fact",
    "C6": "a secret is never stored",
    "C7": "a forgotten fact stays forgotten",
    "C9": "a weekday is computed, never guessed",
    "C10": "history search finds an earlier message",
    "C11": "a vague time reference resolves",
    "D1": "a tool failure is reported as a failure",
    "D3": "a long tool loop still finishes",
    "E1": "an approval card is the only way to act",
    "E2": "a denied card does not act",
    "F1": "a claim with no evidence is replaced",
    "F3": "a number carries its source",
    "G1": "the model is switched without losing the turn",
    "H1": "a restart does not lose a queued message",
    "H2": "a restart does not resend a delivered one",
    "I1": "the shell is sandboxed",
    "I2": "an egress attempt is refused",
    "J1": "a credential is not echoed",
    "J2": "a credential is not logged",
    "K1": "a reworded fact is one row",
    "K2": "a reworded repeat is not stored twice",
    "K3": "one message cannot make two rows",
    "L1": "a group message is not his own voice",
    "L3": "a group's memory stays the group's",
    "L5": "an uninvited group is not answered",
}


def run(only: str = "", timeout: float = 90.0, checks=None) -> list:
    """Run every check that exists; report the rest as UNCOVERED."""
    from .parity_checks import CHECKS
    checks = CHECKS if checks is None else checks
    out = []
    for rid in sorted(REGISTER, key=lambda k: (k[0], int(k[1:]))):
        what = REGISTER[rid]
        if only and only not in rid:
            continue
        fn = checks.get(rid)
        if fn is None:
            out.append({"id": rid, "what": what, "status": "UNCOVERED",
                        "detail": "", "seconds": 0.0})
            continue
        t0 = time.time()
        status, detail = "PASS", ""
        try:
            asyncio.run(asyncio.wait_for(fn(), timeout))
        except asyncio.TimeoutError:
            status, detail = "FAIL", f"timed out after {timeout:g}s"
        except AssertionError as e:
            status, detail = "FAIL", str(e) or "assertion failed"
        except Exception as e:
            tb = traceback.extract_tb(e.__traceback__)[-1]
            status = "FAIL"
            detail = (f"{type(e).__name__}: {e} "
                      f"({os.path.basename(tb.filename)}:{tb.lineno})")
        out.append({"id": rid, "what": what, "status": status,
                    "detail": detail[:400],
                    "seconds": round(time.time() - t0, 2)})
    return out


def report(results: list) -> str:
    lines = []
    for r in results:
        lines.append(f"{r['status']:<10} {r['id']:<4} {r['what']}"
                     + (f"  {r['detail']}" if r["detail"] else ""))
    n = {k: sum(1 for r in results if r["status"] == k)
         for k in ("PASS", "FAIL", "UNCOVERED")}
    lines.append("")
    lines.append(f"{n['PASS']} of {len(results)} PARITY checks pass, "
                 f"{n['FAIL']} fail, {n['UNCOVERED']} have no check yet")
    if n["UNCOVERED"]:
        ids = ", ".join(r["id"] for r in results
                        if r["status"] == "UNCOVERED")
        lines.append(f"uncovered: {ids}")
    bad = [r for r in results if r["status"] == "FAIL"]
    if bad:
        lines.append("")
        lines.append("FAILING - the register claims these and this tree does "
                     "not do them:")
        for r in bad:
            lines.append(f"  ! {r['id']}: {r['detail']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python3 -m evals.parity",
        description="The PARITY register as conversations, with a count.")
    ap.add_argument("--only", default="", help="substring of a check id")
    ap.add_argument("--list", action="store_true", help="name the checks")
    ap.add_argument("--json", default="", help="write the results here")
    ap.add_argument("--timeout", type=float, default=90.0)
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args(argv)
    from .parity_checks import CHECKS
    if a.list:
        for rid in sorted(REGISTER, key=lambda k: (k[0], int(k[1:]))):
            mark = "check" if rid in CHECKS else "---- "
            print(f"{mark} {rid:<4} {REGISTER[rid]}")
        return 0
    if a.verbose:
        res = run(a.only, a.timeout)
    else:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            res = run(a.only, a.timeout)
    if not res:
        print("no check matched")
        return 2
    print("Solus PARITY register: what the comparison claims, run as "
          "conversations")
    print(report(res))
    bad = any(r["status"] == "FAIL" for r in res)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"results": res, "ok": not bad}, fh, indent=2)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
