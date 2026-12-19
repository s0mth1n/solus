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

A PASS IS NOT ENOUGH, AND THIS IS THE PART TAKEN FROM A PEER. n8n-io/nod
gates its capability evals on evals/gate.json: an entry per scenario holding
a fingerprint of the scenario and the proof it was scored on, and a scenario
that is edited (or whose fixture is) drops out of the gate until it is proven
again (docs/src/content/docs/contribute/evals.mdx, "What the verdict means":
"Editing it, or a fake app or site file it runs, removes it until it's proven
again"). Solus had the same hole in a smaller form: a check that passes today
says nothing about whether it still measures the same thing as when it was
written, and nothing about which tree it was true on. So a check that passes
here is only PASS when its source still fingerprints to what the gate
recorded. Short of that it is one of two different things, and the report
names them apart: UNPROVEN when the gate holds no proof for it at all, and
STALE when the gate holds a proof and the check has changed since - with the
recorded fingerprint, the one it has now, and the line that moved. A stale
proof is not a pass any more than a missing one is; neither is counted as
one. `--prove` records the fingerprint and the commit after a green run.

A SKIP IS A DISPOSITION, NOT A PASS. Where the register claims something the
harness cannot see, or a peer does it better and we have not ported it, the
gate carries the id with a reason. It is reported as SKIP with that reason and
never counted as a pass, the same way UNCOVERED is not.
"""
import argparse
import asyncio
import re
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
    "C6-extract": "a card number the model extracts is refused too",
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


GATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "parity_gate.json")


def register_order(k: str):
    """Register order: the letter, then the number, then any suffix.

    A suffixed id sits beside its base id ("C6-extract" after "C6") rather
    than breaking the sort, which is what an id with no digits after the
    letter used to do."""
    m = re.match(r"([A-Za-z]+)(\d+)(.*)", k)
    return (m.group(1), int(m.group(2)), m.group(3)) if m else (k, 0, "")


def fingerprint(fn) -> str:
    """The scenario's own source, hashed. An edit to the check, or to the
    fixture it builds, changes this, which is what makes a recorded proof
    stop applying (n8n-io/nod, evals/gate.json)."""
    import hashlib
    import inspect
    src = inspect.getsource(fn)
    return hashlib.sha256(src.encode("utf-8")).hexdigest()[:12]


def source(fn) -> str:
    """The scenario's own source text, kept with the proof.

    A fingerprint alone can say that a check changed and nothing about how,
    so a moved anchor and a vanished one read the same: both are a hash that
    no longer matches. The gate keeps the text it hashed, which is what lets
    a mismatch be reported as STALE - the claim was proved, the check moved
    under it - with the line that moved named on both sides (main 12-18)."""
    import inspect
    try:
        return inspect.getsource(fn)
    except (OSError, TypeError):       # noqa: BLE001 - a source-less check
        return ""


def first_difference(expected: str, found: str) -> tuple:
    """The first line that is not the same on both sides, trimmed for a
    report: (expected line, found line). Empty strings when nothing differs."""
    a, b = (expected or "").splitlines(), (found or "").splitlines()
    for i in range(max(len(a), len(b))):
        la = a[i] if i < len(a) else ""
        lb = b[i] if i < len(b) else ""
        if la.strip() != lb.strip():
            return la.strip()[:140], lb.strip()[:140]
    return "", ""


def load_gate(path: str = "") -> dict:
    """The gate: {id: {"fingerprint", "proof"}} or {id: {"skip": reason}}.
    A missing gate is not an error - it means nothing has been proved."""
    try:
        with open(path or GATE_PATH, encoding="utf-8") as fh:
            got = json.load(fh)
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def run(only: str = "", timeout: float = 90.0, checks=None, gate=None) -> list:
    """Run every check that exists; report the rest as UNCOVERED."""
    from .parity_checks import CHECKS
    checks = CHECKS if checks is None else checks
    gate = load_gate() if gate is None else gate
    out = []
    for rid in sorted(REGISTER, key=register_order):
        what = REGISTER[rid]
        if only and only not in rid:
            continue
        entry = gate.get(rid) or {}
        if entry.get("skip"):
            # a disposition, never a pass: the reason is the whole value
            out.append({"id": rid, "what": what, "status": "SKIP",
                        "detail": str(entry["skip"]), "seconds": 0.0})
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
        # a pass is only a pass on the tree it was proved on, and against
        # the scenario it was proved with. UNPROVEN is only the absence of a
        # proof; a proof the check no longer matches is STALE (row 134)
        if status == "PASS":
            want = str(entry.get("fingerprint") or "")
            got = fingerprint(fn)
            proof = str(entry.get("proof") or "")
            if not want and not proof:
                status = "UNPROVEN"
                detail = "no proof recorded; run --prove"
            elif want != got:
                # STALE, NOT UNPROVEN (main 12-18). A fingerprint that no
                # longer matches means the check moved under a proof that was
                # recorded, which is a different fact from "never proved" -
                # and reading it as unproven sends the reader looking for a
                # check that vanished when the anchor only moved. The gate
                # keeps the source it hashed, so it names the line on both
                # sides rather than only the two hashes.
                status = "STALE"
                recorded = str(entry.get("source") or "")
                detail = (f"the check changed since it was proved: "
                          f"{want or '(no fingerprint recorded)'} -> {got}")
                if not want:
                    # A PROOF WITH NO FINGERPRINT IS STILL A PROOF (row 134):
                    # calling it "no proof recorded" would be false, and
                    # nothing in it ties the proof to the check that runs now
                    detail += (f"; the proof ({proof[:60]}) carries no "
                               f"fingerprint to match")
                if recorded:
                    exp_line, got_line = first_difference(recorded, source(fn))
                    if exp_line or got_line:
                        detail += (f"; expected {exp_line!r}, "
                                   f"found {got_line!r}")
                else:
                    detail += ("; no recorded source to compare against "
                               "(proved before the gate kept one)")
        out.append({"id": rid, "what": what, "status": status,
                    "detail": detail[:400],
                    "seconds": round(time.time() - t0, 2)})
    return out


def prove(results: list, checks: dict, path: str = "") -> int:
    """Record a proof for every check that passed, keeping skips as they are.

    The proof is the fingerprint plus the tree it was green on, so a reader
    can tell a claim proved today from one proved three weeks ago."""
    gate = load_gate(path)
    try:
        import subprocess
        rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             cwd=os.path.dirname(_ROOT),
                             capture_output=True, text=True).stdout.strip()
    except Exception:      # noqa: BLE001 - a proof without a rev is still one
        rev = ""
    for r in results:
        if r["status"] not in ("PASS", "UNPROVEN", "STALE"):
            continue
        fn = checks.get(r["id"])
        if fn is None:
            continue
        gate[r["id"]] = {"fingerprint": fingerprint(fn),
                         "source": source(fn)[:4000],
                         "proof": f"{rev or 'unknown'}: PASS"}
    with open(path or GATE_PATH, "w", encoding="utf-8") as fh:
        json.dump(dict(sorted(gate.items())), fh, indent=1)
        fh.write("\n")
    return sum(1 for r in results
               if r["status"] in ("PASS", "UNPROVEN", "STALE"))


def report(results: list) -> str:
    lines = []
    for r in results:
        lines.append(f"{r['status']:<10} {r['id']:<4} {r['what']}"
                     + (f"  {r['detail']}" if r["detail"] else ""))
    n = {k: sum(1 for r in results if r["status"] == k)
         for k in ("PASS", "FAIL", "SKIP", "STALE", "UNPROVEN",
                   "UNCOVERED")}
    lines.append("")
    lines.append(f"{n['PASS']} of {len(results)} PARITY checks pass, "
                 f"{n['FAIL']} fail, {n['SKIP']} skip, "
                 f"{n['STALE']} stale, "
                 f"{n['UNPROVEN']} unproven, "
                 f"{n['UNCOVERED']} have no check yet")
    if n["STALE"]:
        lines.append("")
        lines.append("STALE - these were proved, and the check changed since: "
                     "the claim did not vanish, the anchor moved (--prove "
                     "after a green run re-records it):")
        for r in results:
            if r["status"] == "STALE":
                lines.append(f"  ~ {r['id']}: {r['detail']}")
    if n["UNPROVEN"]:
        lines.append("")
        lines.append("UNPROVEN - these pass, and the gate holds no proof for "
                     "them at all (--prove after a green run records one):")
        for r in results:
            if r["status"] == "UNPROVEN":
                lines.append(f"  ? {r['id']}: {r['detail']}")
    if n["SKIP"]:
        lines.append("")
        lines.append("SKIPPED - known, with the reason, and not counted as a "
                     "pass:")
        for r in results:
            if r["status"] == "SKIP":
                lines.append(f"  - {r['id']}: {r['detail']}")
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
    ap.add_argument("--prove", action="store_true",
                    help="record a proof for every check that passed")
    a = ap.parse_args(argv)
    from .parity_checks import CHECKS
    if a.list:
        for rid in sorted(REGISTER, key=register_order):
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
    # a failing check simply gets no proof: one red id must not stop the
    # checks that are green from recording the tree they were green on
    if a.prove and any(r["status"] in ("PASS", "UNPROVEN", "STALE")
                       for r in res):
        n = prove(res, CHECKS)
        print(f"proved {n} check(s) in "
              f"{os.path.relpath(GATE_PATH, _ROOT)}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"results": res, "ok": not bad}, fh, indent=2)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
