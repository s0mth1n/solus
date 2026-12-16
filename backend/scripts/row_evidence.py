"""One row, one command: what it claims, where that lives, what tests it, and
whether that test can fail.

The claims lane re-scores rows by reading code, which is slow and which got a
branch head wrong once. This is the checkable half of that: for a row id it
prints the mechanism the row names, the file and line where that mechanism is
on the current tree, the test the row names, and - by breaking the row's own
code literal in a throwaway copy and re-running that test - whether the test
reds when the mechanism is removed. It does not judge the verdict.

    cd backend && python3 scripts/row_evidence.py 48 62 63 --no-prove
    cd backend && python3 scripts/row_evidence.py 48        # with the proof

Everything it measures comes from the same machinery the audit uses
(scripts/score_audit.py): the markers on the row, the literal lookup, the
mutation in a copy, and the test run. This adds the per-row view, not a second
opinion.
"""
from __future__ import annotations

import argparse
import glob
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import score_audit as A          # noqa: E402


def row_line(text: str, rid: str) -> str:
    """The table row for this id, wherever its claim marker sits.

    THE ID IS A TOKEN, NOT A PREFIX (gate, 12-17): searching for "row_7" found
    "row_70" first and printed row 70's evidence for row 7, which is the kind
    of wrong answer that makes a whole board untrustworthy. A digit may not
    follow the id.
    """
    want = re.compile(r"\brow_%s\b(?!\d)" % re.escape(str(rid)))
    for line in text.splitlines():
        if want.search(line):
            return line
    for line in text.splitlines():
        c = A.cells(line)
        if len(c) == A.COLS and c[0].strip() == str(rid):
            return line
    return ""


_DEF = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s")


def where(path: str, literal: str) -> list:
    """Every place a code literal appears at HEAD, the definition first.

    THE FIRST MATCH IS NOT THE MECHANISM (gate, 12-17): row 78 names
    `docanswer.py::answer` and the first line containing "answer" is a
    docstring sentence at line 4, while `def answer` is at 146. A bare word
    resolves to prose, so a definition line wins, and the rest are printed
    too rather than hidden behind the one that happened to come first.
    """
    full = A._repo_path(path)
    if not full or not os.path.exists(full):
        return ["MISSING FILE %s" % path]
    try:
        lines = open(full, encoding="utf-8", errors="replace").read().splitlines()
    except OSError as e:
        return ["UNREADABLE %s (%s)" % (path, e)]
    rel = os.path.relpath(full, A.REPO)
    hits = [(n, ln) for n, ln in enumerate(lines, 1) if literal in ln]
    if not hits:
        return ["LITERAL NOT FOUND in %s" % path]
    defs = [h for h in hits if _DEF.match(h[1])]
    ordered = (defs + [h for h in hits if h not in defs])
    out = []
    for n, ln in ordered[:3]:
        tag = "  (definition)" if (n, ln) in defs else ""
        out.append("%s:%d%s" % (rel, n, tag))
    if len(hits) > 3:
        out.append("(%d more matches)" % (len(hits) - 3))
    return out


def test_state(spec: str) -> str:
    rel = spec.partition("::")[0]
    full = A._repo_path(rel)
    if not full or not os.path.exists(full):
        return "MISSING TEST %s" % rel
    return spec


def one(rid: str, text: str, prove: bool, cache: dict) -> dict:
    line = row_line(text, rid)
    if not line:
        return {"row": rid, "problem": "no row with this id in the doc"}
    c = A.cells(line)
    marks = A.markers_of(line)
    code = []
    tests = []
    for m in marks:
        for spec in m.get("code", []):
            path, _, literal = spec.partition("::")
            code.append((path, literal))
        tests.extend(m.get("test", []))
    out = {"row": rid,
           "feature": c[1].strip() if len(c) > 1 else "",
           "mechanism": (c[2].strip() if len(c) > 2 else ""),
           "code": [(p, lit, where(p, lit)) for p, lit in code],
           "tests": [test_state(t) for t in tests],
           "proof": None}
    if not code:
        out["problem"] = "no code= marker: the row names no mechanism to find"
    elif not tests:
        out["problem"] = "no test= marker: nothing in the repo ties it to a test"
    else:
        bad = [w for _p, _l, ws in out["code"] for w in ws
               if w.startswith(("MISSING", "UNREADABLE", "LITERAL NOT FOUND"))]
        if bad:
            out["problem"] = "; ".join(bad)
        missing_t = [t for t in out["tests"] if t.startswith("MISSING TEST")]
        if missing_t:
            out["problem"] = "; ".join(missing_t)
    if prove and not out.get("problem"):
        out["proof"] = A.prove_row(marks, cache)
    return out


def show(rec: dict) -> None:
    print("=" * 72)
    print("ROW %s  %s" % (rec["row"], rec.get("feature", "")))
    if rec.get("mechanism"):
        m = " ".join(rec["mechanism"].split())
        print("  mechanism: " + (m[:400] + ("..." if len(m) > 400 else "")))
    for path, literal, at in rec.get("code", []):
        print("  code:      %s::%s" % (path, literal))
        for one_at in at:
            print("             at %s" % one_at)
    for t in rec.get("tests", []):
        print("  test:      %s" % t)
    p = rec.get("proof")
    if p:
        print("  proof:     %s - %s" % (p.get("result"), p.get("detail")))
        for b in p.get("broken") or []:
            print("             broke %s" % b)
        if p.get("result") == "vacuous":
            print("             THIS TEST CANNOT FAIL on the row's own code, "
                  "so it is not evidence for the row")
        elif p.get("result") == "ambiguous":
            print("             THE LITERAL IS NOT UNIQUE in its file, so a "
                  "red cannot be traced to the line the row means")
        elif p.get("result") == "red-baseline":
            print("             the named test already fails here, so it "
                  "proves nothing about this row")
    if rec.get("problem"):
        print("  PROBLEM:   " + rec["problem"])


def sweep_stale(older_than_s: float = 3600.0) -> int:
    """Remove proof copies a killed run left behind.

    The copy is removed in a finally, and a finally does not run on SIGKILL:
    a run killed at 8s left a 28 MB tree in /tmp (gate, 12-17). Only copies
    older than an hour are removed, so a run happening right now is safe.
    """
    gone = 0
    now = time.time()
    for path in glob.glob(os.path.join(tempfile.gettempdir(), "solus-proof-*")):
        try:
            if now - os.path.getmtime(path) < older_than_s:
                continue
            import shutil
            shutil.rmtree(path, ignore_errors=True)
            gone += 1
        except OSError:
            continue
    return gone


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("rows", nargs="+")
    ap.add_argument("--no-prove", action="store_true",
                    help="do not break the code to check the test can fail")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    swept = sweep_stale()
    if swept and not a.json:
        print("(removed %d stale proof cop%s from %s)"
              % (swept, "y" if swept == 1 else "ies", tempfile.gettempdir()))
    text = open(A.DOC, encoding="utf-8").read()
    cache: dict = {}
    recs = []
    try:
        for rid in a.rows:
            rec = one(rid, text, not a.no_prove, cache)
            recs.append(rec)
            if not a.json:
                show(rec)
    finally:
        A.drop_proof_root()
    if a.json:
        import json
        print(json.dumps(recs, indent=2))
    # the summary the report is read from: which rows cannot be checked
    bad = [r["row"] for r in recs if r.get("problem")]
    vac = [r["row"] for r in recs if (r.get("proof") or {}).get("result")
           == "vacuous"]
    amb = [r["row"] for r in recs if (r.get("proof") or {}).get("result")
           == "ambiguous"]
    if not a.json:
        print("=" * 72)
        print("no file, no test or a broken marker: %s" % (", ".join(bad) or "none"))
        print("a test that cannot red: %s" % (", ".join(vac) or "none"))
        print("a literal that is not unique in its file: %s" % (", ".join(amb) or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
