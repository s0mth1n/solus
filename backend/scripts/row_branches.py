#!/usr/bin/env python3
"""Which gap rows already have a branch.

`docs/GAP-LIST.md` is generated from the `missing=` markers in
`docs/COMPARISON.md`, and it has no idea that a row may already be built on a
branch nobody has merged. Four times in one day a lane spent an hour on work
that was already done: the list said open, the branch said otherwise.

This reads origin and answers the other half of the question: for every row,
which branches claim it, at which head, and how it was recognised.

    python3 backend/scripts/row_branches.py                 # a table
    python3 backend/scripts/row_branches.py --json          # for a program
    python3 backend/scripts/row_branches.py --write docs/GAP-BRANCHES.md
    python3 backend/scripts/row_branches.py --fetch         # update the refs first

A branch claims a row in two ways, and the output says which:

- **by symbol**: the row's marker names a file and a symbol, the branch changes
  that file against `origin/main`, and the branch's version of the file has the
  symbol that `origin/main` does not. That is the strongest signal: the thing
  the row says is missing is there.
- **by message**: a commit on the branch names the row ("row 52", or "52 " at
  the start of a subject). Weaker, and said as weaker: a commit can mention a
  row it does not close.

Where two branches claim one row, both are listed. That is the point: a person
picking the next row needs to see that the work exists twice, not once.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DOC = os.path.join(ROOT, "docs", "COMPARISON.md")
MAIN = "origin/main"


def _git(*args: str, timeout: float = 120.0) -> str:
    p = subprocess.run(["git", "-C", ROOT] + list(args), capture_output=True,
                       text=True, timeout=timeout)
    return p.stdout if p.returncode == 0 else ""


def _repo_path(path: str) -> str:
    """A marker names the path the way the tree reads it: solus/x.py and
    tests/y.py live under backend/, docs/z.md is at the top."""
    path = (path or "").strip()
    if not path:
        return ""
    if path.startswith(("solus/", "tests/", "scripts/")):
        return "backend/" + path
    return path


def _rows() -> list:
    """Every behind row with a missing= marker: (row, feature, path, symbol)."""
    if not os.path.exists(DOC):
        return []
    out = []
    for line in open(DOC, encoding="utf-8").read().splitlines():
        if "missing=" not in line or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 2 or not cells[0].isdigit():
            continue
        marker = re.search(r"missing=([^|\s>]+)", line)
        if not marker:
            continue
        target = marker.group(1)
        path, _, symbol = target.partition("::")
        symbol = symbol.strip('"').strip("'")
        out.append({"row": cells[0], "feature": cells[1][:60],
                    "path": _repo_path(path), "symbol": symbol})
    return out


def _branches(fetch: bool) -> list:
    """Origin's branches, as refs that can be read without a checkout."""
    if fetch:
        _git("fetch", "--quiet", "--prune", "origin")
    refs = _git("for-each-ref", "--format=%(refname:short)",
                "refs/remotes/origin").splitlines()
    return [r for r in refs if r and r != "origin" and r != "origin/HEAD"]


def _changed(ref: str) -> set:
    """Files this branch changes against main."""
    out = _git("diff", "--name-only", f"{MAIN}...{ref}")
    return set(out.split())


def _has(ref: str, path: str, symbol: str) -> bool:
    """Is the symbol in this branch's copy of the file, and not in main's?"""
    here = _git("show", f"{ref}:{path}")
    if not here or symbol not in here:
        return False
    there = _git("show", f"{MAIN}:{path}")
    return symbol not in there


def claims(rows: list, refs: list) -> dict:
    """{row: [{branch, head, how, path}]}, strongest claim first."""
    out: dict = {}
    for ref in refs:
        try:
            changed = _changed(ref)
        except subprocess.TimeoutExpired:
            continue
        head = _git("rev-parse", "--short", ref).strip()
        subjects = _git("log", "--format=%s", f"{MAIN}..{ref}").splitlines()
        for r in rows:
            how = ""
            if r["path"] and r["path"] in changed and r["symbol"] \
                    and _has(ref, r["path"], r["symbol"]):
                how = "symbol"
            else:
                pat = re.compile(rf"(?i)(^|\W)row\s*{r['row']}(\W|$)"
                                 rf"|^\s*{r['row']}\s+\S")
                if any(pat.search(s or "") for s in subjects):
                    how = "message"
            if not how:
                continue
            out.setdefault(r["row"], []).append({
                "branch": ref.replace("origin/", "", 1), "head": head,
                "how": how, "path": r["path"]})
    # A branch cut off another one carries everything the older one has, so
    # every branch in a chain "contains" the same symbol. The branch that
    # matters is the furthest along: an older tip is marked inherited rather
    # than dropped, because seeing the chain is useful too.
    for row, got in out.items():
        heads = {c["branch"]: _git("rev-parse", c["branch"]).strip()
                 for c in got}
        for c in got:
            older = [o for o in got if o is not c
                     and _is_ancestor(heads[o["branch"]], heads[c["branch"]])]
            c["inherited"] = bool(older)
        got.sort(key=lambda c: (c["how"] != "symbol", c["inherited"],
                                c["branch"]))
    return out


def _is_ancestor(a: str, b: str) -> bool:
    if not a or not b or a == b:
        return False
    p = subprocess.run(["git", "-C", ROOT, "merge-base", "--is-ancestor",
                        a, b], capture_output=True, timeout=60)
    return p.returncode == 0


def render(rows: list, found: dict) -> str:
    lines = ["# Which gap rows already have a branch", "",
             "Written by `backend/scripts/row_branches.py` against origin. A row "
             "here is built somewhere and not merged: read the branch before "
             "writing the row again.", ""]
    if not found:
        lines.append("No branch claims a gap row right now.")
        return "\n".join(lines) + "\n"
    lines += ["| Row | On a branch | Head | How |", "|---|---|---|---|"]
    for r in rows:
        got = found.get(r["row"])
        if not got:
            continue
        for c in got:
            how = c["how"] + (" (inherited)" if c.get("inherited") else "")
            lines.append(f"| {r['row']} {r['feature'][:40]} | `{c['branch']}` "
                         f"| `{c['head']}` | {how} |")
    doubles = {k: [c for c in v if not c.get("inherited")]
               for k, v in found.items()}
    doubles = {k: v for k, v in doubles.items() if len(v) > 1}
    if doubles:
        lines += ["", "## Rows claimed twice", "",
                  "More than one branch claims these. Read them, pick one, and drop "
                  "the rest rather than merging two.", ""]
        for row, got in sorted(doubles.items(), key=lambda kv: int(kv[0])):
            lines.append("- row " + row + ": " + ", ".join(
                f"`{c['branch']}` ({c['head']}, {c['how']})" for c in got))
    lines += ["", f"{len(found)} of {len(rows)} rows are on a branch.", ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write", metavar="PATH", default="")
    ap.add_argument("--fetch", action="store_true",
                    help="fetch and prune origin first")
    a = ap.parse_args(argv)
    rows = _rows()
    if not rows:
        print("no gap rows found: docs/COMPARISON.md is not here", file=sys.stderr)
        return 2
    refs = _branches(a.fetch)
    if not refs:
        print("no origin refs: run with --fetch, or this clone has no origin",
              file=sys.stderr)
        return 2
    found = claims(rows, refs)
    if a.json:
        print(json.dumps({"rows": rows, "claimed": found}, indent=1))
        return 0
    text = render(rows, found)
    if a.write:
        with open(a.write, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"{len(found)} of {len(rows)} rows claimed, written to {a.write}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
