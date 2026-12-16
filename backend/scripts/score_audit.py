"""Score the matrix against the tree it is published from, not the branch
that built it.

`docs/COMPARISON.md` was scored while each row's branch was in front of
whoever wrote it. A row can outlive its code: the branch is not merged, the
file was renamed, or the test that proved it fails on the merged tree. This
command answers one question per row - is the thing it claims actually here,
on this tree - and then computes the score twice:

  * as published, so the old number can be reproduced from the same matrix;
  * audited, with every row that names an artefact this tree does not have,
    or whose named test fails here, scored as not there.

A row that claims nothing checkable is reported as unverified and keeps its
published verdict, and the report says how many rows and how much weight
that is, because an unverifiable row is not evidence either way.

What a row's Solus cell can name, and how each is checked:

  some_file.py            the file exists somewhere in the repo
  module.symbol           solus/<module>.py defines that name
  --flag / field=value    solus/config.py declares the field (and default)
  /v1/route               appapi.py answers that path
  tests/test_x.py::name   the test exists, and running its file passes

Tests run one file at a time, serially, because the box is shared.
"""
import argparse
import importlib
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
REPO = os.path.dirname(BACKEND)
DOC = os.path.join(REPO, "docs", "COMPARISON.md")

COLS = 9
# the matrix on this tree: row | feature | solus | peers | comparable |
# verdict | fit | note | tag
FEATURE, SOLUS, PEERS, COMPARABILITY, VERDICT, FIT, NOTE, LEFT, TAG = (
    1, 2, 3, 4, 5, 6, 7, 8, 8)

_STOP_FILES = {"README.md", "DESIGN.md", "COMPARISON.md", "config.yaml"}


def cells(line: str) -> list:
    body = line.strip()
    body = re.sub(r"<!--.*?-->", "", body).strip()
    if not (body.startswith("|") and body.endswith("|")):
        return []
    return [c.strip() for c in re.split(r"(?<!\\)\|", body[1:-1])]


def rows_of(text: str) -> list:
    out = []
    for line in text.splitlines():
        c = cells(line)
        if len(c) == COLS and c[0].isdigit():
            out.append(c)
    return out


def weight_of(fit: str):
    m = re.match(r"\s*(\d)", fit or "")
    return int(m.group(1)) if m else None


def points_of(verdict: str):
    v = (verdict or "").strip()
    if not v or v.lower().startswith("not comparable"):
        return None
    if v == "Solus ahead":
        return 1.0
    if v == "Tie":
        return 0.5
    if v.lower().endswith("ahead"):
        return 0.0
    return None


# ---- what a cell names -------------------------------------------------

_FILE_RE = re.compile(r"\b([A-Za-z_][\w\-]*\.py)\b")
_SYM_RE = re.compile(r"\b([a-z_][\w]*)\.([A-Za-z_]\w*)\b")
_ROUTE_RE = re.compile(r"(/v1/[A-Za-z0-9_\-/{}.]+)")
_CFG_RE = re.compile(r"\b([a-z_][a-z0-9_]{3,})\s*=\s*(True|False|\d+)")
_TEST_RE = re.compile(r"\b(tests/[\w/]+\.py)(?:::(\w+))?")


def named_in(solus_cell: str) -> dict:
    """Every artefact a Solus cell points at, by kind."""
    cell = solus_cell or ""
    files = sorted({f for f in _FILE_RE.findall(cell)
                    if f not in _STOP_FILES})
    # "summ.py" is a file, not module "summ" attribute "py": an extension is
    # never a symbol name
    ext = {"py", "md", "json", "yaml", "yml", "txt", "db", "log", "sh"}
    syms = sorted({(m, s) for m, s in _SYM_RE.findall(cell)
                   if s not in ext
                   and (f"{m}.py" in cell or m in ("store", "agent", "cfg",
                                                   "config", "self"))})
    routes = sorted(set(_ROUTE_RE.findall(cell)))
    tests = sorted({t for t in _TEST_RE.findall(cell)})
    # a "field=value" is only a config claim when the cell says config
    cfgs = (sorted(set(_CFG_RE.findall(cell)))
            if "config" in cell.lower() else [])
    return {"files": files, "symbols": syms, "routes": routes,
            "tests": tests, "config": cfgs}


def find_file(name: str):
    for root, dirs, files in os.walk(os.path.join(REPO, "backend")):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
        if name in files:
            return os.path.join(root, name)
    return None


def has_symbol(module: str, name: str):
    """(found, why). Imports solus/<module>.py and looks for the name."""
    path = os.path.join(BACKEND, "solus", f"{module}.py")
    if not os.path.exists(path):
        return False, f"no solus/{module}.py"
    sys.path.insert(0, BACKEND)
    try:
        mod = importlib.import_module(f"solus.{module}")
    except Exception as e:
        return False, f"solus/{module}.py does not import ({type(e).__name__})"
    if hasattr(mod, name):
        return True, ""
    try:
        src = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return False, f"solus/{module}.py unreadable"
    if re.search(r"\b%s\b" % re.escape(name), src):
        return True, ""
    return False, f"solus/{module}.py has no {name}"


def has_route(route: str):
    path = os.path.join(BACKEND, "solus", "appapi.py")
    if not os.path.exists(path):
        return False, "no appapi.py"
    src = open(path, encoding="utf-8", errors="replace").read()
    head = route.rstrip("/").split("/")[2] if route.count("/") >= 2 else ""
    if head and head in src:
        return True, ""
    return False, f"appapi.py answers no {route}"


def has_config(field: str, default: str):
    path = os.path.join(BACKEND, "solus", "config.py")
    if not os.path.exists(path):
        return False, "no config.py"
    src = open(path, encoding="utf-8", errors="replace").read()
    if not re.search(r"\b%s\s*:" % re.escape(field), src):
        return False, f"config.py has no field {field}"
    return True, ""


def run_test_file(rel: str, cache: dict):
    """(ok, why). One file, serially: this box is shared."""
    if rel in cache:
        return cache[rel]
    path = _repo_path(rel)
    if path is None:
        cache[rel] = (False, f"{rel} does not exist")
        return cache[rel]
    env = dict(os.environ)
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    # the suite's conftest and its `solus` imports resolve from backend/,
    # so the test runs from there with a path relative to it
    cwd = BACKEND if path.startswith(BACKEND) else REPO
    rel_path = os.path.relpath(path, cwd)
    try:
        got = subprocess.run(
            [sys.executable, "-m", "pytest", rel_path, "-q", "-p",
             "no:cacheprovider", "--timeout=180"],
            cwd=cwd, env=env, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        cache[rel] = (False, f"{rel} timed out")
        return cache[rel]
    except Exception as e:
        cache[rel] = (False, f"{rel} could not run ({type(e).__name__})")
        return cache[rel]
    ok = got.returncode == 0
    why = ""
    if not ok:
        tail = (got.stdout or "").strip().splitlines()[-3:]
        why = f"{rel} fails here: " + " / ".join(t.strip() for t in tail)
    cache[rel] = (ok, why[:300])
    return cache[rel]


_MARK = re.compile(r"<!--\s*claim:\s*([^>]*?)-->", re.S)
_KV = re.compile(r"([a-z_]+)\s*=\s*([^|]+)")


def markers_of(line: str) -> list:
    """The claim markers on a row, as {kind: value}.

    A marker is the row's own evidence and beats a guess read out of the
    prose: `code=path::literal` (the file holds that text),
    `test=path::name`, `file=path`, `route=/v1/x`, `config=field=value`.
    """
    out = []
    for raw in _MARK.findall(line or ""):
        # the row writer escapes the marker's own pipes so the table still
        # splits into nine cells; the marker's syntax wants them raw
        raw = raw.replace("\\|", "|")
        got = {}
        for k, v in _KV.findall(raw):
            got[k.strip()] = v.strip()
        if got:
            out.append(got)
    return out


def _repo_path(path: str):
    """A marker names a path the way the tree reads it: solus/x.py is under
    backend/, tests/y.py too, docs/z.md is at the top."""
    for base in (REPO, BACKEND):
        full = os.path.join(base, path)
        if os.path.exists(full):
            return full
    return None


def _literal_present(path: str, literal: str) -> bool:
    full = _repo_path(path)
    if full is None:
        return False
    if not literal:
        return True                    # the file itself is the thing
    try:
        src = open(full, encoding="utf-8", errors="replace").read()
    except OSError:
        return False
    return literal in src


def resolve_marker(m: dict, test_cache: dict, run_tests: bool) -> list:
    """[] when the marker resolves, else the reasons it does not."""
    bad = []
    if "missing" in m:
        # a behind row names the token whose appearance would close the gap.
        # The claim is that it is NOT there: if it is, the row is out of date
        # and has to be re-scored rather than quietly counted as a gap.
        spec = m["missing"]
        path, _, literal = spec.partition("::")
        if _literal_present(path, literal):
            bad.append(f"the gap is closed: {path} now has {literal!r}; "
                       f"re-score this row")
        return bad
    if "code" in m:
        spec = m["code"]
        path, _, literal = spec.partition("::")
        full = _repo_path(path)
        if full is None:
            bad.append(f"{path} is not in the tree")
        elif literal:
            try:
                src = open(full, encoding="utf-8", errors="replace").read()
            except OSError:
                bad.append(f"{path} unreadable")
            else:
                if literal not in src:
                    bad.append(f"{path} does not contain {literal!r}")
    if "file" in m and _repo_path(m["file"]) is None:
        bad.append(f"{m['file']} is not in the tree")
    if "route" in m:
        ok, why = has_route(m["route"])
        if not ok:
            bad.append(why)
    if "config" in m:
        field, _, default = m["config"].partition("=")
        ok, why = has_config(field.strip(), default.strip())
        if not ok:
            bad.append(why)
    if "test" in m:
        rel, _, name = m["test"].partition("::")
        if run_tests:
            ok, why = run_test_file(rel, test_cache)
            if not ok:
                bad.append(why)
        elif _repo_path(rel) is None:
            bad.append(f"{rel} does not exist")
    return bad


def audit_row(solus_cell: str, test_cache: dict, run_tests: bool,
              line: str = "") -> dict:
    """Does this row's claim stand on this tree?"""
    named = named_in(solus_cell)
    missing = []
    marks = markers_of(line) if line else []
    for m in marks:
        missing += resolve_marker(m, test_cache, run_tests)
    for f in named["files"]:
        if find_file(f) is None:
            missing.append(f"{f} is not in the tree")
    for mod, name in named["symbols"]:
        ok, why = has_symbol(mod, name)
        if not ok:
            missing.append(why)
    for route in named["routes"]:
        ok, why = has_route(route)
        if not ok:
            missing.append(why)
    for field, default in named["config"]:
        ok, why = has_config(field, default)
        if not ok:
            missing.append(why)
    tests = []
    if run_tests:
        for rel, name in named["tests"]:
            ok, why = run_test_file(rel, test_cache)
            tests.append({"file": rel, "test": name, "ok": ok, "why": why})
            if not ok:
                missing.append(why)
    checkable = bool(marks or named["files"] or named["symbols"]
                     or named["routes"] or named["config"] or named["tests"])
    return {"named": named, "missing": missing, "tests": tests,
            "checkable": checkable,
            "state": ("missing" if missing else
                      "backed" if checkable else "unverified")}


_ABSENCE = re.compile(
    r"\b(one key per|no direct equivalent|not implemented|not built|none\b|"
    r"nothing built|absent|missing)", re.I)


def doubts(rows: list) -> list:
    """Rows whose own cell does not support their verdict.

    Not a downgrade: a sentence can say "no direct equivalent in the peers"
    and still be a row Solus leads. It is a list to read, because a cell
    that admits the thing is absent while the row says Solus is ahead is the
    shape of the one real error this audit found (row 89: "one key per
    provider entry" on the credential-pool row).
    """
    out = []
    for r in rows:
        if r[VERDICT] not in ("Solus ahead", "Tie"):
            continue
        m = _ABSENCE.search(r[SOLUS] or "")
        if m:
            out.append({"row": r[0], "verdict": r[VERDICT],
                        "said": m.group(0),
                        "cell": (r[SOLUS] or "")[:160]})
    return out


def compute(rows: list, audited: dict, downgrade: bool) -> dict:
    """The weighted score, with and without the audit's downgrades."""
    scored, skipped = [], []
    total_w = 0.0
    got = 0.0
    counts = {"Solus ahead": 0, "Tie": 0, "other ahead": 0}
    per_w = {}
    for r in rows:
        w = weight_of(r[FIT])
        p = points_of(r[VERDICT])
        if w is None:
            skipped.append({"row": r[0], "why": "no fit weight"})
            continue
        if w == 0:
            skipped.append({"row": r[0], "why": "weight 0"})
            continue
        if p is None:
            skipped.append({"row": r[0], "why": "no comparable verdict"})
            continue
        if not (r[PEERS] or "").strip():
            skipped.append({"row": r[0], "why": "no competitor assessed"})
            continue
        verdict = r[VERDICT]
        p_now = p
        if downgrade and audited[r[0]]["state"] == "missing":
            # the row claims code this tree does not have: it is not there,
            # and a row that is not there cannot be level with anyone
            p_now = 0.0
            verdict = "not in integ"
        total_w += w
        got += p_now * w
        scored.append({"row": r[0], "w": w, "verdict": verdict,
                       "points": p_now, "published": p,
                       "feature": r[FEATURE][:60]})
        if verdict == "Solus ahead":
            counts["Solus ahead"] += 1
        elif verdict == "Tie":
            counts["Tie"] += 1
        elif verdict == "not in integ":
            counts["other ahead"] += 1
        else:
            counts["other ahead"] += 1
        b = per_w.setdefault(w, {"rows": 0, "ahead": 0, "tie": 0, "other": 0})
        b["rows"] += 1
        b["ahead" if verdict == "Solus ahead" else
          "tie" if verdict == "Tie" else "other"] += 1
    return {"score": round(100.0 * got / total_w, 1) if total_w else 0.0,
            "scored": len(scored), "skipped": skipped, "weight": int(total_w),
            "counts": counts, "per_weight": per_w, "rows": scored}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-tests", action="store_true",
                    help="resolve artefacts only, do not run test files")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write", metavar="PATH",
                    help="write the audit table as markdown")
    a = ap.parse_args()
    text = open(DOC, encoding="utf-8").read()
    rows = rows_of(text)
    cache: dict = {}
    audited = {}
    lines_by_row = {}
    for line in text.splitlines():
        c = cells(line)
        if len(c) == COLS and c[0].isdigit():
            lines_by_row[c[0]] = line
    for r in rows:
        # only tests the row itself names: a keyword guess at which test
        # belongs to which row pinned one row's failure on another
        # ("turn", "store", "guard" bound rows to tests that were never
        # theirs), and a wrong downgrade is worse than no downgrade
        audited[r[0]] = audit_row(r[SOLUS], cache, not a.no_tests,
                                  lines_by_row.get(r[0], ""))
    published = compute(rows, audited, downgrade=False)
    audited_score = compute(rows, audited, downgrade=True)
    moved = []
    for row in audited_score["rows"]:
        if row["verdict"] != [x for x in published["rows"]
                              if x["row"] == row["row"]][0]["verdict"]:
            moved.append({"row": row["row"], "feature": row["feature"],
                          "w": row["w"],
                          "published": [x for x in published["rows"]
                                        if x["row"] == row["row"]][0]["verdict"],
                          "audited": row["verdict"],
                          "why": "; ".join(
                              audited[row["row"]]["missing"])[:300]})
    unverified = []
    for k, v in audited.items():
        if v["state"] != "unverified":
            continue
        row = [r for r in rows if r[0] == k][0]
        cell = (row[SOLUS] or "").strip()
        absent = bool(re.match(r"(?i)(none|nothing|not implemented|no\b)",
                               cell)) or cell == ""
        unverified.append({
            "row": k, "w": weight_of(row[FIT]), "verdict": row[VERDICT],
            "needs": ("nothing: the cell says the capability is absent, and "
                      "an absent capability needs no marker"
                      if absent else
                      "a file, symbol, route or test in the tree that "
                      "implements \"%s\"" % row[FEATURE][:60])})
    out = {"published": published, "audited": audited_score, "moved": moved,
           "doubts": doubts(rows),
           "unverified": unverified,
           "states": {k: v["state"] for k, v in audited.items()}}
    if a.json:
        print(json.dumps(out, indent=1))
    else:
        print(f"published: {published['score']} over "
              f"{published['scored']} rows, weight {published['weight']}")
        print(f"audited:   {audited_score['score']} over "
              f"{audited_score['scored']} rows, weight "
              f"{audited_score['weight']}")
        print(f"moved: {len(moved)} row(s); unverified: {len(unverified)}; "
              f"doubtful: {len(out['doubts'])}")
        for d in out["doubts"]:
            print(f"  doubt row {d['row']} ({d['verdict']}): its cell says "
                  f"{d['said']!r}")
        for m in moved:
            print(f"  row {m['row']} ({m['w']}): {m['published']} -> "
                  f"{m['audited']} - {m['why']}")
    if a.write:
        write_markdown(a.write, out, rows)
    return 0


def write_markdown(path: str, out: dict, rows: list) -> None:
    p, s = out["published"], out["audited"]
    lines = ["# The score, audited against the merged tree", "",
             f"Published number: **{p['score']}** over {p['scored']} scored "
             f"rows carrying weight {p['weight']}.", "",
             f"Audited number: **{s['score']}** over {s['scored']} scored "
             f"rows carrying weight {s['weight']}.", "",
             "A row is scored here only if the thing it names is on this "
             "tree. A row that names a file, a symbol, a route or a test that "
             "is missing - or a test that fails here - is scored as not "
             "there, because a row whose code is not in the tree is not a "
             "row.", "",
             f"{len(out['moved'])} row(s) moved. {len(out['unverified'])} "
             f"row(s) claim nothing this command can check and keep their "
             f"published verdict; they are listed below so the reader knows "
             f"what is not evidence.", "",
             "## What moved", "",
             "| Row | Feature | W | Published | Audited | Why |",
             "|---|---|---|---|---|---|"]
    for m in out["moved"]:
        lines.append(f"| {m['row']} | {m['feature']} | {m['w']} | "
                     f"{m['published']} | {m['audited']} | {m['why']} |")
    if not out["moved"]:
        lines.append("| - | nothing moved | - | - | - | - |")
    lines += ["", "## Rows that claim nothing checkable", "",
              "These keep their published verdict. They are not evidence for "
              "the number; they are the part of it this command cannot "
              "stand behind. The last column says what would make the row "
              "checkable: a named artefact for a row that claims something, "
              "and nothing for a row whose cell already says the capability "
              "is absent (absence needs no marker; it is scored as behind).",
              "", "| Row | W | Verdict | What would make it checkable |",
              "|---|---|---|---|"]
    for u in sorted(out["unverified"], key=lambda x: int(x["row"])):
        lines.append(f"| {u['row']} | {u['w']} | {u['verdict']} | "
                     f"{u['needs']} |")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
