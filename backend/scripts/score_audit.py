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
import atexit
import importlib
import json
import os
import pickle
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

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

#: scripts/stamps.py, loaded on first use (see _stamps below).
_STAMPS = None


def cells(line: str) -> list:
    body = line.strip()
    body = re.sub(r"<!--.*?-->", "", body).strip()
    if not (body.startswith("|") and body.endswith("|")):
        return []
    return [c.strip() for c in re.split(r"(?<!\\)\|", body[1:-1])]


_MATRIX_HEAD = "#"


def rows_of(text: str) -> list:
    """The matrix's rows, and a refusal for a row that cannot be read.

    A ROW WITH THE WRONG NUMBER OF CELLS IS NOT A ROW (12-19). This used to
    keep only the lines whose cell count was exactly COLS, so a row with a
    stray pipe - or one whose claim marker had lost its opener and become a
    cell - left the matrix without a word. Row 57 left with eight cells and
    row 144 with ten, and a row that leaves takes its weight out of the
    denominator while the score moves for a reason nobody can see. Same class
    as a verdict points_of cannot read: the run stops and names the row.
    """
    out = []
    in_matrix = False
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip().startswith("|"):
            in_matrix = False
            continue
        c = cells(line)
        if not c:
            continue
        if c[0] == _MATRIX_HEAD and "Verdict" in c:
            # the matrix is several tables, one per category; every one of
            # them opens with this header, and no other table in the doc does
            in_matrix = True
            continue
        if not (in_matrix and c[0].isdigit()):
            continue
        if len(c) != COLS:
            raise ValueError(
                f"line {n}, row {c[0]}: {len(c)} cells where the matrix has "
                f"{COLS} - a row that cannot be read must not leave the "
                f"matrix quietly")
        out.append(c)
    return out


def edit_row(text: str, row_id, new_cells: list) -> str:
    """Replace one row's cells, carrying its claim comment through.

    `cells` strips HTML comments, so rebuilding a row from `rows_of` output
    silently deletes the row's `<!--claim: ... -->` marker and the marker guard
    reds only afterwards. Every lane that edits a row needs the comment back,
    so this is the one path to use: it re-attaches the comment and refuses if
    the row's marker count would drop anyway.
    """
    row_id = str(row_id)
    if len(new_cells) != COLS:
        raise ValueError(f"row {row_id}: {len(new_cells)} cells, the table has {COLS}")
    lines = text.split("\n")
    for i, line in enumerate(lines):
        got = cells(line)
        if len(got) != COLS or got[0] != row_id:
            continue
        # EVERY marker, not the first one: a row may carry two (row 34 says
        # the resume never replays a call and that a checkpoint was validated),
        # and carrying only the first silently dropped the second - which the
        # guard then caught and refused the edit, so the row could not be
        # edited by the one tool meant to edit it.
        claims = [mm.group(0) for mm in _MARK.finditer(line)]
        escaped = [str(c).replace("|", "\\|") for c in new_cells]
        if claims:
            escaped[-1] = escaped[-1] + " " + " ".join(claims)
        new_line = "| " + " | ".join(escaped) + " |"
        lost = [k for k in markers_of(line) if k not in markers_of(new_line)]
        if lost:
            raise ValueError(f"row {row_id}: this edit would drop a marker: {lost[0]}")
        lines[i] = new_line
        return "\n".join(lines)
    raise ValueError(f"row {row_id}: no row with {COLS} cells and that id")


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
    if v.lower() == "open":
        # AN OPEN DECISION IS NOT A SCORED VERDICT (12-17): row 133 records
        # work whose remainder is a product decision, so it carries weight 0
        # and no points. Without this it would raise and stop the run, and
        # calling it a Tie would claim we are level on something we are not.
        return None
    # anything else is a verdict this script cannot read. Returning None
    # here dropped the row out of the average without a word: row 125's cell
    # read "Level: Bryti has both channels..." after a merge, and a weight-3
    # row left the denominator while the score moved for a reason nobody
    # could see. A row that cannot be scored stops the run.
    raise ValueError(f"unrecognised verdict {verdict!r}")


# ---- what a cell names -------------------------------------------------

_FILE_RE = re.compile(r"\b([A-Za-z_][\w\-]*\.py)\b")
_SYM_RE = re.compile(r"\b([a-z_][\w]*)\.([A-Za-z_]\w*)\b")
_ROUTE_RE = re.compile(r"(/v1/[A-Za-z0-9_\-/{}.]+)")
_CFG_RE = re.compile(r"\b([a-z_][a-z0-9_]{3,})\s*=\s*(True|False|\d+)")
_TEST_RE = re.compile(r"\b(tests/[\w/]+\.py)(?:::(\w+))?")


_PEERS = ("hermes", "nanobot", "openclaw", "zeroclaw", "nullclaw", "nanoclaw",
          "goose", "picoclaw", "ironclaw", "astrbot", "agent zero", "moltis",
          "moltbot", "iva", "bryti", "humux", "rook", "khoj", "lettabot", "mika")


def _peer_path(f: str) -> bool:
    """A path that belongs to a peer's tree, not ours (12-18).

    A file token with a directory prefix whose first segment is not a
    directory of this repo is the peer's file: hermes_cli/mcp_security.py and
    gateway/platforms/base.py are both real files in Hermes and neither is in
    this tree. Reading them as our claims moved two rows to "not in integ" on
    a misreading - the same defect as a peer's filename written into a Solus
    cell, from the other side."""
    if "/" not in f:
        return False
    head = f.split("/", 1)[0]
    return (not os.path.isdir(os.path.join(REPO, head))
            and not os.path.isdir(os.path.join(REPO, "backend", head)))


_BASENAMES = None


def _ours(f: str) -> bool:
    """Whether a file token names a file of this tree, by path or by basename.

    A bare name does not resolve through _repo_path, and most cells name files
    that way: phone.py and threatscan.py are backend/solus files written without
    their folder. A token whose basename is in this tree is ours, so a sentence
    that mentions a peer beside it cannot make it theirs.
    """
    if _repo_path(f) is not None:
        return True
    global _BASENAMES
    if _BASENAMES is None:
        names = set()
        skip = {".git", "node_modules", "__pycache__", ".venv", "venv",
                ".mypy_cache", ".pytest_cache", "dist", "build"}
        for base, dirs, files in os.walk(REPO):
            dirs[:] = [d for d in dirs if d not in skip]
            names.update(files)
        _BASENAMES = names
    return os.path.basename(f) in _BASENAMES


def _peer_sentence(cell: str, f: str) -> bool:
    """The sentence naming this token also names a peer, so it is their file.

    base.py is bare: no prefix separates it from a file of ours, and the
    sentence it sits in says "Hermes gateway/platforms/base.py". A bare name
    whose sentence names a peer is not a claim about this tree - unless the
    file is ours: threatscan.py exists under backend/solus, so a sentence that
    mentions Hermes beside it does not make it theirs."""
    if _ours(f):
        return False
    for part in (cell or "").split(". "):
        if f in part and any(p in part.lower() for p in _PEERS):
            return True
    return False


def named_in(solus_cell: str) -> dict:
    """Every artefact a Solus cell points at, by kind.

    A token inside a peer's sentence is not a claim about this tree: see
    _peer_path and _peer_sentence. This is the reading fix for 12-18.
    """
    cell = solus_cell or ""
    files = sorted({f for f in _FILE_RE.findall(cell)
                    if f not in _STOP_FILES
                    and not _peer_path(f) and not _peer_sentence(cell, f)})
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


_TEST_CACHE_FILE = ""


def _save_test_cache(key, value) -> None:
    if not _TEST_CACHE_FILE:
        return
    try:
        with open(_TEST_CACHE_FILE, encoding="utf-8") as fh:
            blob = json.load(fh)
    except Exception:
        blob = {}
    if blob.get("head") != _git_head():
        blob = {"head": _git_head(), "rows": {}}
    blob.setdefault("rows", {})[str(key)] = [bool(value[0]), value[1]]
    try:
        with open(_TEST_CACHE_FILE, "w", encoding="utf-8") as fh:
            json.dump(blob, fh)
    except Exception:
        pass


def _counts_of(stdout: str) -> dict:
    """How many tests passed, failed, skipped or errored in one run.

    A SKIPPED TEST IS NOT A RED (main 12-17, and this document already says
    so). Row 63 was called proven on a box where ten of its fifteen tests
    skipped, because the red was seen somewhere else and the cell carried no
    conditions; on a box without the mcp SDK the same mutation leaves the file
    green. So the counts travel with the verdict and a row with skips cannot
    be called proven on any box.
    """
    out = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}
    for line in (stdout or "").strip().splitlines()[-4:]:
        for word, key in (("passed", "passed"), ("failed", "failed"),
                          ("skipped", "skipped"), ("error", "errors"),
                          ("errors", "errors")):
            m = re.search(r"(\d+) " + word + r"\b", line)
            if m:
                out[key] = max(out[key], int(m.group(1)))
    return out


# A PYTEST THAT REFUSES ITS OWN INVOCATION IS NOT A RED (12-17): the
# venv on this box had no pytest-timeout, so the prover's --timeout=180
# made pytest exit 4 with an empty stdout, and prove_row reported
# "red-baseline ... fails here: " with an empty reason for every row it
# looked at. A prover that reads a broken invocation as a red is the
# same defect as a guard that calls a fine file broken.
CANNOT_RUN = "could not run:"


def _kill_group(proc) -> None:
    """Kill a test run and everything it started.

    The group, not the pid: pytest's own children (a worker, a shell, a sleep)
    are in the group it opened, and killing only the parent is what left them
    behind.
    """
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except Exception:                # noqa: BLE001
            pass


# THE TEST RUN GOES WITH THE AUDIT (12-19). Each test file runs in a session
# of its own (below), so a signal to the audit's group does not reach it: an
# audit ended by the chat answer's cap or the agent's exit left its pytest
# running for minutes. SIGTERM now kills the test run in flight and unwinds
# the audit through its finally blocks; only SIGKILL skips that, and the one
# caller that sends it (scoreline) sends SIGTERM first and waits.
# A SIGTERM that lands while a test run is being started is held until that
# run is on the list: raised inside Popen, the exit would leave the new pytest
# running with nothing left to kill it (a suite run caught exactly that).
_RUNNING: set = set()
_TERM = {"spawning": False, "signum": 0}


def _on_term(signum, frame):
    _TERM["signum"] = signum
    for proc in list(_RUNNING):
        _kill_group(proc)
    if not _TERM["spawning"]:
        raise SystemExit(128 + signum)


def _spawn_test_run(*args, **kwargs):
    """Popen, with the new run on _RUNNING before a SIGTERM can act."""
    _TERM["spawning"] = True
    try:
        proc = subprocess.Popen(*args, **kwargs)
        _RUNNING.add(proc)
    finally:
        _TERM["spawning"] = False
    if _TERM["signum"]:
        _on_term(_TERM["signum"], None)
    return proc


def run_test_file(rel: str, cache: dict, root: str | None = None,
                  disk: bool = True, counts: dict | None = None):
    """(ok, why). One file, serially: this box is shared.

    `root` runs it against a copy of the tree instead of the working tree.
    `disk` lets the run read and write the shared --test-cache. A proof passes
    False for the run against broken code: the disk cache is keyed by commit
    and file, not by what the file now says, so a cached green from the
    baseline would answer for the mutation and every row would come back
    vacuous.
    """
    key = rel if not root or root == REPO else (root, rel)
    if key in cache:
        return cache[key]
    if _TEST_CACHE_FILE and disk:
        # a test file's result belongs to the tree it ran against, so the
        # cache is keyed by commit as well: a pass that times out can be
        # re-run and pick up where it stopped, which is the difference
        # between a board any lane can regenerate and one that needs a
        # fifteen-minute window nobody has.
        try:
            with open(_TEST_CACHE_FILE, encoding="utf-8") as fh:
                blob = json.load(fh)
        except Exception:
            blob = {}
        if blob.get("head") == _git_head() and str(key) in blob.get("rows", {}):
            got = blob["rows"][str(key)]
            cache[key] = (bool(got[0]), got[1])
            return cache[key]
    path = _repo_path(rel, root)
    if path is None:
        cache[key] = (False, f"{rel} does not exist")
        if disk:
            _save_test_cache(key, cache[key])
        return cache[key]
    env = dict(os.environ)
    if not root or root == REPO:
        # the working tree is left exactly as it was found; the throwaway
        # copy may keep its bytecode, and without it every proof run pays to
        # recompile the package, which is most of a proof's cost
        env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    # the suite's conftest and its `solus` imports resolve from backend/,
    # so the test runs from there with a path relative to it
    base = root or REPO
    backend = os.path.join(base, "backend")
    cwd = backend if path.startswith(backend) else base
    rel_path = os.path.relpath(path, cwd)
    # a test file can take minutes and the pass says nothing until a window
    # ends, which reads as a stall; one flushed line per file makes it observable
    print(f"running {rel_path}", flush=True)
    try:
        # ITS OWN PROCESS GROUP, AND THE GROUP IS WHAT GETS KILLED (12-19).
        # subprocess.run's timeout kills the pytest process it started and
        # leaves everything pytest started - a worker, a sleep - holding the
        # box. A suite run was found with a score_audit --resolve, the pytest
        # it started and a sleep 31337 still alive after it exited, and none of
        # them was the process the timeout knew about.
        proc = _spawn_test_run(
            [sys.executable, "-m", "pytest", rel_path, "-q", "-p",
             "no:cacheprovider", "--timeout=180"],
            cwd=cwd, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, start_new_session=True)
        try:
            out, _ = proc.communicate(timeout=600)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            try:
                proc.communicate(timeout=30)
            except Exception:            # noqa: BLE001
                pass
            cache[key] = (False, f"{rel} timed out")
            return cache[key]
        finally:
            _RUNNING.discard(proc)
        got = subprocess.CompletedProcess(proc.args, proc.returncode, out, "")
    except Exception as e:
        cache[key] = (False, f"{rel} could not run ({type(e).__name__})")
        return cache[key]
    if counts is not None:
        counts.update(_counts_of(got.stdout))
    ok = got.returncode == 0
    why = ""
    # A COLLECTION ERROR IS NOT A FAILING TEST (gate 6, 12-17): pytest exits 2
    # when the file cannot be imported or collected, and no test ran at all.
    # The prover counted any red as the mutation being caught, so two rows
    # were "proven" by an ImportError with zero tests executed. Exit 2 (and 5,
    # no tests collected) is reported as its own thing and never as proof.
    broken_collect = got.returncode in (2, 5)
    if not ok:
        tail = (got.stdout or "").strip().splitlines()[-3:]
        why = f"{rel} fails here: " + " / ".join(t.strip() for t in tail)
        if broken_collect:
            why = (f"{rel} did not collect (exit {got.returncode}), so no "
                   f"test ran: ") + " / ".join(t.strip() for t in tail)
        elif got.returncode == 4:
            # exit 4 is pytest refusing the command line: no test ran, so
            # this is not evidence about the code either way
            why = (f"{rel} {CANNOT_RUN} pytest rejected its own invocation "
                   f"(exit 4), so no test ran: ") + " / ".join(
                       t.strip() for t in tail)
    cache[key] = (ok, why[:300])
    if disk:
        _save_test_cache(key, cache[key])
    return cache[key]


# NO MARKER MAY BE DROPPED BY A CHARACTER CLASS (gate 3, 12-17): the
# body used to stop at the first ">", so a marker naming a Python
# signature with a return annotation - code=solus/agent.py::def f() -> str
# - parsed as no marker at all and the row reported "names no mechanism".
_MARK = re.compile(r"<!--\s*claim:\s*([^\n]*?)-->", re.S)
_KV = re.compile(r"([a-z_]+)\s*=\s*([^|]+)")


def markers_of(line: str) -> list:
    """The claim markers on a row, as {kind: [values]}.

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
            # a row may name several artefacts of the same kind (three code
            # markers, two test files); keeping only the last one checked the
            # last one and silently dropped the rest
            got.setdefault(k.strip(), []).append(v.strip())
        if got:
            out.append(got)
    return out


def _repo_path(path: str, root: str | None = None):
    """A marker names a path the way the tree reads it: solus/x.py is under
    backend/, tests/y.py too, docs/z.md is at the top.

    `root` resolves the same path inside another copy of the tree, which is
    where a mutation is made.
    """
    if root and root != REPO:
        for base in (root, os.path.join(root, "backend")):
            full = os.path.join(base, path)
            if os.path.exists(full):
                return full
        return None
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


# A MOVED ANCHOR IS NOT A VANISHED THING (row 135, 12-19): row 2's marker held
# `async def compact_midturn(self, msgs: list, win: int) -> list:`, the patch
# grew a keyword-only tail, and the audit said the file "does not contain" it
# while the function stood a few thousand lines down. "Signature changed" and
# "gone" mean opposite things about the product, so a literal check that
# misses looks for the symbol the literal starts with before it says MISSING.
# A changed anchor still fails: the marker no longer names what is in the file.
_DEF_HEAD = re.compile(r"\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\b")
_CLASS_HEAD = re.compile(r"\s*class\s+([A-Za-z_]\w*)\b")
# a statement a marker can anchor on: a dotted name called, assigned or
# annotated - `self._flush(x)`, `CAP = 3`, `workers: int = 4`. A name followed
# by anything else (`cmd == "/x"`, prose, SQL) has no symbol to fall back on.
_SYM_HEAD = re.compile(r"\s*([A-Za-z_][\w.]*\w)\s*(\(|:|=(?!=))")
_NOT_A_SYMBOL = {"return", "await", "if", "elif", "else", "for", "while",
                 "with", "raise", "assert", "import", "from", "yield", "not",
                 "and", "or", "lambda", "try", "except", "finally", "del",
                 "pass", "global", "nonlocal", "self", "match", "case", "def",
                 "class", "async"}


def anchor_head(literal: str):
    """(kind, symbol, pattern) for the symbol a literal is anchored to, or None.

    `def name(` and `class Name` anchor on the name, whatever follows it (and
    `async` or not); a call, assignment or annotation anchors on the dotted
    name it opens with, and only where that name starts a statement the same
    way - `os.environ.get` in the middle of a line is not the thing a marker
    points at. Anything else (a sentence, a bare word) has no symbol apart
    from itself, so a miss on it is simply MISSING.
    """
    m = _DEF_HEAD.match(literal)
    if m:
        name = m.group(1)
        return ("def", f"def {name}(", re.compile(
            r"(?m)^[ \t]*(?:async\s+)?def\s+" + re.escape(name) + r"\s*\("))
    m = _CLASS_HEAD.match(literal)
    if m:
        name = m.group(1)
        return ("class", f"class {name}", re.compile(
            r"(?m)^[ \t]*class\s+" + re.escape(name) + r"\b"))
    m = _SYM_HEAD.match(literal)
    if m and len(m.group(1)) >= 3 and m.group(1) not in _NOT_A_SYMBOL:
        sym, op = m.group(1), m.group(2)
        tail = r"\s*\(" if op == "(" else r"\s*[:=](?!=)"
        return ("symbol", sym, re.compile(
            r"(?m)^[ \t]*" + re.escape(sym) + tail))
    return None


def text_anchored(literal: str) -> bool:
    """Whether a literal carries text past its symbol: a parameter list, a
    value, a whole statement. Those break on a parameter being added or a
    default moving while the symbol stands - the class row 135 measured."""
    got = anchor_head(literal)
    if got is None:
        return False
    kind, sym, _pat = got
    lit = literal.strip()
    if kind == "def":
        return not re.fullmatch(r"(?:async\s+)?def\s+\w+\s*\(?", lit)
    if kind == "class":
        return not re.fullmatch(r"class\s+\w+", lit)
    return True


def _found_statement(src: str, i: int, kind: str) -> str:
    """The text that now stands where an anchor's symbol is: a def or class
    up to the colon that ends its header, anything else to the end of line."""
    lines = src[i:].split("\n")
    take = [lines[0]]
    if kind in ("def", "class"):
        for ln in lines[1:15]:
            if take[-1].split("#")[0].rstrip().endswith(":"):
                break
            take.append(ln)
    got = re.sub(r"\s+", " ", " ".join(take)).strip()
    got = got.replace("( ", "(").replace(" )", ")").replace(" ,", ",")
    return got if len(got) <= 160 else got[:157] + "..."


def anchor_found(src: str, literal: str):
    """(found, places) when the literal's symbol is in the source with other
    text after it, or None when the symbol is gone too. `found` is the place
    whose text shares the longest opening with the literal."""
    got = anchor_head(literal)
    if got is None:
        return None
    kind, _sym, pat = got
    hits = [m.start() for m in pat.finditer(src)]
    if not hits:
        return None
    want = re.sub(r"\s+", " ", literal.strip())

    def shared(i):
        s = _found_statement(src, i, kind)
        n = 0
        while n < min(len(s), len(want)) and s[n] == want[n]:
            n += 1
        return n
    best = max(hits, key=shared)
    return _found_statement(src, best, kind), len(hits)


def anchor_report(path: str, src: str, literal: str) -> str:
    """Why a literal check failed, as CHANGED (the symbol stands with another
    tail: say what was expected and what is there) or MISSING (it is gone)."""
    got = anchor_found(src, literal)
    if got is not None:
        found, places = got
        more = (f" ({places} places carry {anchor_head(literal)[1]!r}; the "
                "closest is shown)" if places > 1 else "")
        return (f"{path}: anchor CHANGED - expected {literal!r}, found "
                f"{found!r}{more}; the symbol is still there, so re-point "
                "the marker rather than call the thing gone")
    head = anchor_head(literal)
    either = f", and no {head[1]!r} either" if head else ""
    return f"{path}: anchor MISSING - does not contain {literal!r}{either}"


def anchor_counts(text: str) -> tuple:
    """(text-anchored literals, all code/stub/frozen literals, rows holding a
    text-anchored one) over the board's markers: how much of the column is
    anchored to text rather than to a symbol (row 135's companion count)."""
    n = total = 0
    rows_hit = set()
    for line in text.splitlines():
        c = cells(line)
        if len(c) != COLS or not c[0].isdigit():
            continue
        for m in markers_of(line):
            for spec in m.get("code", []) + m.get("stub", []) + m.get("frozen", []):
                _path, _, literal = spec.partition("::")
                if not literal:
                    continue
                total += 1
                if text_anchored(literal):
                    n += 1
                    rows_hit.add(c[0])
    return n, total, sorted(rows_hit, key=int)


def resolve_marker(m: dict, test_cache: dict,
                   run_tests: bool) -> tuple:
    """(reasons the claim fails, reasons the row is out of date).

    A `missing=` marker asserts an absence. When the token it names is in the
    tree the row is not wrong about the code, it is out of date: the gap
    closed and the row needs a re-score. Counting that as "missing" made the
    audit call a closed gap a gap, which understated the score and filled the
    gap list with work that was already done.
    """
    bad, closed, inherited = [], [], []
    if "missing" in m:
        # a behind row names the token whose appearance would close the gap.
        # The claim is that it is NOT there: if it is, the row is out of date
        # and has to be re-scored rather than quietly counted as a gap.
        for spec in m["missing"]:
            path, _, literal = spec.partition("::")
            if _literal_present(path, literal):
                closed.append(f"{path} now has {literal!r}")
        return bad, closed, inherited
    # stub= and frozen= name the same file-and-literal shape as code=; the
    # difference is how the prover breaks it, not what the tree must contain.
    for spec in (m.get("code", []) + m.get("stub", []) + m.get("frozen", [])):
        path, _, literal = spec.partition("::")
        full = _repo_path(path)
        if full is None:
            bad.append(f"{path} is not in the tree (token absent, not capability absent: a rename reads the same way)")
        elif literal:
            try:
                src = open(full, encoding="utf-8", errors="replace").read()
            except OSError:
                bad.append(f"{path} unreadable")
            else:
                if literal not in src:
                    bad.append(anchor_report(path, src, literal))
    for f in m.get("file", []):
        if _repo_path(f) is None:
            bad.append(f"{f} is not in the tree (token absent, not capability absent)")
    for route in m.get("route", []):
        ok, why = has_route(route)
        if not ok:
            bad.append(why)
    for spec in m.get("config", []):
        field, _, default = spec.partition("=")
        ok, why = has_config(field.strip(), default.strip())
        if not ok:
            bad.append(why)
    for spec in m.get("test", []):
        rel, _, name = spec.partition("::")
        if run_tests:
            ok, why = run_test_file(rel, test_cache)
            if not ok:
                also_main = red_on_main(rel, test_cache)
                if also_main:
                    inherited.append(
                        f"{rel} is red on main too: {also_main[:200]}")
                else:
                    bad.append(why)
        elif _repo_path(rel) is None:
            bad.append(f"{rel} does not exist")
    return bad, closed, inherited


_PROOF_ROOT = None


def proof_root() -> str:
    """A throwaway copy of the tree that mutations are made in.

    The working tree is never written: a mutation is a write, and a write
    that is interrupted half way leaves source code that was never reviewed
    in the tree. Copied once per run, without .git or bytecode, so a proof
    costs a copy rather than the repo.
    """
    global _PROOF_ROOT
    if _PROOF_ROOT is None:
        dst = tempfile.mkdtemp(prefix="solus-proof-")
        shutil.copytree(REPO, os.path.join(dst, "tree"),
                        ignore=shutil.ignore_patterns(
                            ".git", "node_modules", ".pytest_cache",
                            "*.egg-info"))
        _PROOF_ROOT = os.path.join(dst, "tree")
    return _PROOF_ROOT



_MAIN_WT = None


def main_worktree() -> str:
    """A detached worktree of the tree main is on, or "".

    A red on clean main is not evidence against a row. Measured 12-17:
    tests/test_core.py carried five failures on main itself and the audit
    silently moved rows 23 and 43 - two points - on a tree that caused none
    of them, and the table read as diligence rather than as a wrong number.
    """
    global _MAIN_WT
    if _MAIN_WT is not None:
        return _MAIN_WT
    sha = (_git(REPO, "rev-parse", "--verify", "origin/main").strip()
           or _git(REPO, "rev-parse", "--verify", "main").strip())
    if not sha:
        _MAIN_WT = ""
        return ""
    path = os.path.join(tempfile.gettempdir(),
                        "score-audit-main-" + sha[:10])
    if not os.path.isdir(os.path.join(path, "backend")):
        _git(REPO, "worktree", "add", "--detach", path, sha, timeout=300)
    _MAIN_WT = path if os.path.isdir(os.path.join(path, "backend")) else ""
    return _MAIN_WT


def red_on_main(rel: str, cache: dict) -> str:
    """("" or why) when the same file is red on clean main as well.

    File-level, like the rest of this resolver: it can say the file is red
    in both trees, not that the same test in it failed in both.
    """
    wt = main_worktree()
    if not wt:
        return ""
    ok, why = run_test_file(rel, cache, root=wt)
    if ok or "does not exist" in why:
        return ""
    return why


def drop_proof_root() -> None:
    """Remove the copy. Best effort: a leftover temp dir is not a failure."""
    global _PROOF_ROOT
    if _PROOF_ROOT:
        shutil.rmtree(os.path.dirname(_PROOF_ROOT), ignore_errors=True)
        _PROOF_ROOT = None


def _inside_copy(path: str, root: str) -> bool:
    """Is this path inside the throwaway copy, and nowhere else?"""
    full = os.path.abspath(path)
    base = os.path.abspath(root or "")
    return bool(base) and full.startswith(base + os.sep)


def tree_dirty() -> list:
    """The paths git reports as changed in the working tree.

    Used as a before/after check around a run: a run that changes the tree
    has mutated source, and says so rather than leaving it for the next
    commit to sweep up.
    """
    try:
        got = subprocess.run(["git", "-C", REPO, "status", "--porcelain"],
                             capture_output=True, text=True, timeout=60)
    except Exception:                      # noqa: BLE001 - no git, no check
        return []
    if got.returncode != 0:
        return []
    return [line[3:].strip() for line in got.stdout.splitlines()
            if line.strip()]


_MUT = "AUDITMUT"


def _mutate(literal: str) -> str:
    """The literal with one name inside it broken.

    A rename rather than a deletion, so the file still parses: the test has
    to fail on behaviour the row claims, not on a syntax error that stopped
    the module before any of it ran.
    """
    q = literal[:1]
    if len(literal) > 1 and q in "\"'" and literal.endswith(q):
        return literal[:-1] + _MUT + q
    cut = literal.find("(")
    if cut > 0:
        j = cut
        while j > 0 and (literal[j - 1].isalnum() or literal[j - 1] == "_"):
            j -= 1
        if j < cut:
            return literal[:cut] + _MUT + literal[cut:]
    return literal + _MUT


def _freeze(literal: str) -> str | None:
    """The literal with its VALUE replaced by a sentinel of the same shape.

    A rename breaks a name; it cannot break a value. So a constant, an
    initialiser or a default argument that is load-bearing by value proves
    vacuous under `_mutate` while a freeze reds its test - `verify_step = 0`
    is the case that found this (12-17). Returns None when the literal has no
    value this can change, so the caller can say so rather than pretend.
    """
    m = re.match(r"^(.*?=\s*)(.+)$", literal)
    if not m:
        return None
    lhs, rhs = m.group(1), m.group(2).strip()
    tail = ""
    cut = rhs.find("  #")
    if cut < 0:
        cut = rhs.find(" #")
    if cut > 0:
        tail, rhs = rhs[cut:], rhs[:cut].rstrip()
    if rhs in ("True", "False"):
        new = "False" if rhs == "True" else "True"
    elif re.fullmatch(r"-?\d+", rhs):
        new = "1" if rhs == "0" else "0"
    elif re.fullmatch(r"-?\d*\.\d+", rhs):
        new = "0.0" if float(rhs) else "1.0"
    elif len(rhs) > 1 and rhs[0] in "\"'" and rhs[-1] == rhs[0]:
        new = rhs[0] * 2
    elif rhs.startswith("["):
        new = "[]"
    elif rhs.startswith("{"):
        new = "{}"
    elif rhs.startswith("("):
        new = "()"
    else:
        return None
    return lhs + new + tail


def _stub(source: str, literal: str) -> str | None:
    """The named function with its BODY replaced by a raise.

    A rename or a freeze changes a name or a value; neither changes what a
    function DOES, so a test that only needs the module to import reds for the
    wrong reason - gate 7 found four of five "proven" claims were NameError or
    ImportError at collection rather than a behaviour change (12-17). A stub
    keeps the signature and makes the function lie, which is the only mutation
    that tests behaviour.

    A SIGNATURE IS NOT A LINE (12-18): the raise used to be written on the line
    after the def, and for a signature that spans lines that line is a
    continuation of the signature, so the module stopped parsing and every named
    test failed at collection. The row was reported uncollectable rather than
    red and the board read lower than the truth; row 18's _rank_recall is that
    shape. The span now comes from _statement_span and the raise goes in at body
    indent, through the same statement-aware path _neuter uses.
    """
    i = source.find(literal)
    if i < 0:
        return None
    start, end = _statement_span(source, i)
    if not re.match(r"(async\s+def|def)\s", source[start:end].strip()):
        return None
    got, _why = _neuter(source, literal)
    return got


def _statement_span(source: str, i: int):
    """(start, end) of the whole statement around position i.

    A line is not a statement. A signature can span four lines and an
    initialiser can span six, so a mutation that rewrites one line leaves the
    rest of the statement behind and the module stops parsing - which is how
    nine rows came back uncollectable on 12-17. This walks back to the start of
    a continued statement and forward to its end by bracket balance.
    """
    # the statement starts on the literal's own line: a marker names the line
    # it means, and walking backwards from there swallowed a whole file when
    # the line above happened to end in a comma
    start = source.rfind("\n", 0, i) + 1
    depth, j, quote = 0, start, ""
    while j < len(source):
        c = source[j]
        if quote:
            if c == "\\":
                j += 2
                continue
            if c == quote:
                quote = ""
            j += 1
            continue
        if c in "\"'":
            quote = c
            j += 1
            continue
        if c == "#":
            nl = source.find("\n", j)
            j = len(source) if nl < 0 else nl
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "\n" and depth <= 0:
            return start, j
        j += 1
    return start, len(source)


def _construct(statement: str) -> str:
    """What kind of thing this statement is, in words a reader can act on."""
    body = statement.strip()
    if re.match(r"(async\s+def|def)\s", body):
        return ("a function definition" if body.count("\n") == 0 else
                "a function definition whose signature spans lines")
    if re.match(r"class\s", body):
        return "a class definition"
    if re.match(r"from\s+\S+\s+import|import\s", body):
        return "an import"
    if re.match(r"(while|if|elif)\s", body):
        return "a loop or branch header"
    if re.match(r"[A-Za-z_]\w*(\s*:\s*[^=]+)?\s*=", body):
        return ("an assignment" if body.count("\n") == 0 else
                "an assignment whose value spans lines")
    if re.match(r"(return|raise|await|yield)\s", body):
        return "a statement inside a function body"
    return "a statement this cannot rewrite whole"


def _neuter(source: str, literal: str):
    """(mutated source, None) or (None, why it cannot be done whole).

    Break what the statement DOES without breaking the module's import, and
    work on the whole statement rather than the line: a def keeps its signature
    however many lines it spans and loses only its body, an import becomes a
    name bound to None, an assignment is frozen to None, a while/if/elif keeps
    its statement with a False condition, and a quoted sentence is replaced by
    another one.

    The second element names the construct that beat the mutation, so a row
    that cannot be proved says what stopped it instead of the word
    "uncollectable".
    """
    i = source.find(literal)
    if i < 0:
        return None, "the literal is not in the file any more"
    start, end = _statement_span(source, i)
    stmt = source[start:end]
    body = stmt.strip()
    indent = stmt[:len(stmt) - len(stmt.lstrip())]

    if re.match(r"(async\s+def|def)\s+\w+", body):
        colon = stmt.find(":")
        while colon >= 0 and stmt[:colon].count("(") != stmt[:colon].count(")"):
            colon = stmt.find(":", colon + 1)
        if colon < 0:
            return None, _construct(stmt) + " with no body to replace"
        head = source[start:start + colon + 1] + "\n"
        rest = source[start + colon + 1:].split("\n")
        keep = 0
        for ln in rest:
            if not ln.strip():
                keep += 1
                continue
            if len(ln) - len(ln.lstrip()) <= len(indent):
                break
            keep += 1
        tail = "\n".join(rest[keep:])
        pad = " " * (len(indent) + 4)
        return (source[:start] + head + pad + 'raise AssertionError("mutated")'
                "\n" + tail), None

    if re.match(r"from\s+\S+\s+import\s", body):
        names = body.split("import", 1)[1].strip().strip("()")
        names = [n.strip().split(" as ")[-1].strip() for n in names.split(",")
                 if n.strip()]
        if not names or not all(re.fullmatch(r"\w+", n) for n in names):
            return None, _construct(stmt) + " whose imported names are not plain"
        return (source[:start] + indent + "\n".join(f"{n} = None" for n in names)
                + source[end:]), None

    if re.match(r"import\s", body):
        m = re.match(r"import\s+(\w+)(?:\s+as\s+(\w+))?\s*$", body)
        if not m:
            return None, "an import this cannot rebind"
        return (source[:start] + indent + f"{m.group(2) or m.group(1)} = None"
                + source[end:]), None

    m = re.match(r"([A-Za-z_]\w*)(\s*:\s*[^=]+)?\s*=", body)
    if m and not re.match(r"(while|if|elif)\s", body):
        return (source[:start] + indent + f"{m.group(1)} = None"
                + source[end:]), None

    m = re.match(r"(while|if|elif)\s", body)
    if m:
        return (source[:start] + indent + f"{m.group(1)} False:"
                + source[end:]), None

    if re.search(r"[\"'][^\"']{4,}[\"']", literal) or re.match(r"[\"']", body):
        return source[:i] + '"mutated"' + source[i + len(literal):], None

    return None, _construct(stmt)


def _skip_cell(reds: list, skips: int, passed: int):
    """(verdict, detail) for a row whose tests did not all run, or None.

    The rule this exists for: a skipped test is not a red, and it is not a
    green either, so a row that had skips cannot be called proven on this box
    however its other tests behaved. Row 63 was called proven on a box where
    ten of its fifteen tests skipped; on a box without the mcp SDK the same
    mutation leaves the file green, which means the word "proven" was a claim
    with its conditions stripped off.
    """
    if not skips:
        return None
    detail = (f"{skips} of the tests this row names skipped on this box "
              f"({passed} passed, {skips} skipped), so a green here is not "
              "evidence and a red here may be a test that never ran")
    if reds:
        detail += ("; breaking " + repr(reds[0][0]) + " in " + reds[0][1]
                   + " did turn " + reds[0][2] + " red")
    return "skipped", detail


def prove_row(marks: list, test_cache: dict) -> dict | None:
    """Can the tests a row names fail on the code that row names?

    A named test proves nothing until it has been seen to fail. So: run it
    green, break one literal the row names in place, run it again, and put
    the file back. A test that stays green with the row's own code broken is
    not evidence for the row, whatever the marker calls it.

    The literal is restored from the text held in memory, in a finally, so a
    failing or interrupted run still leaves the tree as it found it.

    MUTATE, COMPILE, THEN RUN - in that order. A mutation that leaves the
    module unable to parse or import has not broken the behaviour, it has
    broken the file, and a test that fails on it proves nothing. Two bugs of
    exactly that shape shipped in this prover on 12-17 (a backwards walk that
    swallowed a whole file when the line above ended in a comma, and a rewrite
    that dropped everything before the statement), and both were caught by
    compiling the mutated source rather than by reading the diff.
    """
    tests = [t for m in marks for t in m.get("test", [])]
    if not tests:
        return None
    known = {"code", "frozen", "stub", "test", "file", "config", "row",
             "missing", "route", "unverified", "count"}
    unknown = sorted({k for m in marks for k in m} - known)
    if unknown:
        return {"tests": tests, "literals": [], "result": "unproven",
                "detail": ("the row uses a marker kind this prover does not "
                           "read: " + ", ".join(unknown) + ". The accepted "
                           "words are code=, frozen=, stub=, test=, file=, "
                           "config=, row=, missing=, route=, count= and "
                           "unverified=; "
                           "the value mode is frozen=, not freeze=.")}
    lits = []
    for m in marks:
        for spec in m.get("code", []):
            path, _, literal = spec.partition("::")
            if literal and _repo_path(path):
                lits.append((path, literal, "rename"))
        # FROZEN= IS A SECOND MUTATION MODE (12-17): a rename cannot break a
        # value, so constants and initialisers need a freeze and a marker that
        # says which one the row means.
        for spec in m.get("frozen", []):
            path, _, literal = spec.partition("::")
            if literal and _repo_path(path):
                lits.append((path, literal, "freeze"))
        # STUB= IS THE BEHAVIOURAL MODE (12-17): a rename proves the test
        # touches the symbol; a stub proves the test depends on what it does.
        for spec in m.get("stub", []):
            path, _, literal = spec.partition("::")
            if literal and _repo_path(path):
                lits.append((path, literal, "stub"))
    rec = {"tests": tests,
           "literals": [f"{p}::{l}" for p, l, _mode in lits],
           "result": "unproven", "detail": ""}
    if not lits:
        rec["detail"] = ("the row names no code literal, so there is "
                         "nothing to break")
        return rec
    root = proof_root()
    base_counts = {}
    for t in tests:
        rel = t.partition("::")[0]
        _c = {}
        ok, why = run_test_file(rel, test_cache, root, counts=_c)
        base_counts[rel] = _c
        if not ok:
            if CANNOT_RUN in (why or ""):
                # nothing was measured, so there is no verdict to give
                rec.update(result="could-not-run", detail=why)
                return rec
            rec.update(result="red-baseline", detail=why)
            return rec
    reds = []
    unmutable = []
    uncollectable = []
    broke = []
    ambiguous = []
    for path, literal, mode in lits:
        full = _repo_path(path, root)
        try:
            orig = open(full, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        if literal not in orig:
            continue
        hits = orig.count(literal)
        at_line = orig[:orig.index(literal)].count("\n") + 1
        at_text = orig.splitlines()[at_line - 1].strip()[:100]
        broke.append(f"{path}:{at_line}: {at_text}")
        if hits > 1:
            # A LITERAL MUST BE UNIQUE IN ITS FILE (gate, 12-17): the
            # mutation breaks the first textual occurrence, which need not be
            # the line the row means. `_front_tool` is inside both
            # `base_front_tools` and `_front_tool_inner`, so a red on it says
            # nothing about the front tool. Two different lines answering the
            # same question is how a tool agrees with itself while measuring
            # the wrong one.
            ambiguous.append(
                f"{literal!r} appears {hits} times in {path}; the first is "
                f"line {at_line}: {at_text}")
            continue
        if not _inside_copy(full, root):
            # the copy is the only thing between a mutation and the working
            # tree; a path that resolves outside it is a bug, and a bug here
            # ships mutated source
            raise RuntimeError(f"refusing to mutate {full}: outside the "
                               f"proof copy {root}")
        if mode == "stub":
            swapped, why = _neuter(orig, literal)
            if swapped is None:
                unmutable.append(f"{literal!r}: {why}")
                continue
            broken = swapped
        elif mode == "freeze":
            swapped = _freeze(literal)
            if swapped is None:
                ambiguous.append(f"{literal!r} has no value this can freeze, "
                                 f"so a frozen= marker cannot prove it")
                continue
            broken = orig.replace(literal, swapped, 1)
        else:
            broken = orig.replace(literal, _mutate(literal), 1)
        got = []
        # the file lives in the copy, so an interrupted run leaves the
        # working tree untouched; the original goes back either way, so the
        # next literal starts from clean code
        try:
            with open(full, "w", encoding="utf-8") as f:
                f.write(broken)
            for t in tests:
                rel = t.partition("::")[0]
                # a fresh cache and no disk cache: the baseline run above
                # cached the green result for this same file, and the cache
                # is keyed by root and file, not by what the file now says
                _c = {}
                ok, why = run_test_file(rel, {}, root, disk=False, counts=_c)
                got.append((rel, ok, why, _c))
        finally:
            with open(full, "w", encoding="utf-8") as f:
                f.write(orig)
        for rel, ok, why, _c in got:
            if not ok and CANNOT_RUN in (why or ""):
                uncollectable.append(f"{rel} {CANNOT_RUN} {why}")
                continue
            if not ok and "did not collect" in (why or ""):
                # the mutation broke the file rather than the behaviour
                uncollectable.append(f"{literal!r} made {rel} uncollectable")
                continue
            if not ok:
                # every literal is tried, not just the first: a row that
                # names two tests needs both shown, and stopping at the
                # first red would leave the second file unproven
                reds.append((literal, path, rel))
    rec["broken"] = broke
    if unmutable and not reds:
        rec["result"] = "uncollectable"
        rec["detail"] = ("; ".join(unmutable[:3]) + " - the mutation cannot be "
                         "made without breaking the module's import, so this "
                         "proves nothing either way")
        return rec
    if uncollectable:
        rec["result"] = "uncollectable"
        rec["detail"] = ("; ".join(uncollectable[:3])
                         + " - a file that does not import is not a test that "
                           "failed, so this proves nothing")
        return rec
    if ambiguous:
        rec["result"] = "ambiguous"
        rec["detail"] = ("; ".join(ambiguous[:3])
                         + " - a literal that is not unique in its file "
                           "cannot prove which line a red came from")
        return rec
    # A ROW WITH SKIPS CANNOT BE PROVEN ON THE BOX THAT SAW THEM (main 12-17).
    # The count goes in the cell so a reader knows what the red was worth.
    # one run's worth, not the sum of both: the baseline and the broken run
    # execute the same tests, so adding them would double every count
    skips = max([c.get("skipped", 0) for c in base_counts.values()]
                + [c.get("skipped", 0) for _rel, _ok, _why, c in got] + [0])
    passed = max([c.get("passed", 0) for c in base_counts.values()]
                 + [c.get("passed", 0) for _rel, _ok, _why, c in got] + [0])
    cell = _skip_cell(reds, skips, passed)
    if cell:
        rec["result"], rec["detail"] = cell
        return rec
    if reds:
        rec["result"] = "proven"
        rec["detail"] = "; ".join(f"breaking {lit!r} in {pp} turned {rr} red"
                                  for lit, pp, rr in reds[:3])
        return rec
    rec["result"] = "vacuous"
    rec["detail"] = ("breaking every literal this row names left "
                     + ", ".join(t.partition("::")[0] for t in tests)
                     + " green")
    return rec


def audit_row(solus_cell: str, test_cache: dict, run_tests: bool,
              line: str = "") -> dict:
    """Does this row's claim stand on this tree?

    A cell that says something is pending at a gate, on a branch or not in
    main is describing work that is not here yet, and naming a file in that
    sentence is not a claim the tree has to satisfy. Without this, a row that
    honestly records a pending half reads as a missing capability and moves
    for a reason that is not a change in what we can do. Only the sentences
    that say so are dropped; every other sentence is still checked.
    """
    _PENDING = ("pending", "at a gate", "gate queue", "on a branch",
                "not counted", "not in main", "being built", "in the gate")
    claim_text = " ".join(
        part for part in solus_cell.split(". ")
        if not any(word in part.lower() for word in _PENDING))
    named = named_in(claim_text)
    missing = []
    inherited = []
    marks = markers_of(line) if line else []
    closed = []
    for m in marks:
        got_bad, got_closed, got_inherited = resolve_marker(
            m, test_cache, run_tests)
        missing += got_bad
        closed += got_closed
        inherited += got_inherited
    for f in named["files"]:
        if find_file(f) is None:
            missing.append(f"{f} is not in the tree (token absent, not capability absent)")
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
            also_main = "" if ok else red_on_main(rel, test_cache)
            tests.append({"file": rel, "test": name, "ok": ok, "why": why,
                          "red_on_main": bool(also_main)})
            if not ok and also_main:
                # not this tree's red: the row is unproven, not missing, and
                # moving it would charge this tree for somebody else's failure
                inherited.append(f"{rel} is red on main too: {also_main[:200]}")
            elif not ok:
                missing.append(why)
    checkable = bool(marks or named["files"] or named["symbols"]
                     or named["routes"] or named["config"] or named["tests"])
    # PRESENT IS NOT PROVEN (12-17): a marker that only says "this file, route
    # or config field exists" is true and checkable and weaker than evidence
    # that behaviour depends on the code. Calling both "backed" let existence
    # count as proof in the same word, so the two get their own names.
    behavioural = any(m.get(k) for m in marks
                      for k in ("code", "stub", "frozen", "test"))
    if missing:
        state = "missing"
    elif closed:
        state = "out-of-date"
    elif behavioural:
        state = "backed"
    elif checkable:
        state = "present"
    else:
        state = "unverified"
    return {"named": named, "missing": missing, "tests": tests,
            "checkable": checkable, "closed": closed, "state": state,
            "inherited": inherited}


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


#: The rows a product decision took off the board ("0 not relevant. ...").
#: They are not gaps and not completions: he decided not to do the thing, so
#: counting them either way answers a question nobody asked.
_NOT_RELEVANT = "0 not relevant"


def head(short: bool = True, repo: str | None = None) -> str:
    """The commit this tree is at, read from the tree.

    A NUMBER THAT NAMES THE WRONG HEAD IS THE SAME DEFECT AS A NUMBER THAT
    MEASURES THE WRONG THING (main 12-19). The completion sentence carried a
    sha written by hand, so it went stale the first time anything landed after
    it while the figures stayed right - which is the quieter version of a wrong
    figure, and the harder one to notice. The head comes from git in this tree
    now, so the sentence is generated rather than typed.

    It is still only a stamp: the generator refuses to write one that names a
    commit this tree does not have (12-20, see write_completion).
    """
    import subprocess
    out = subprocess.run(["git", "-C", repo or REPO, "rev-parse",
                          "--short" if short else "HEAD", "HEAD"],
                         capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else ""


def marker_counts(rows: list, raw: dict | None = None) -> dict:
    """Markers on the table, and how many sit on rows that carry weight."""
    out = {"markers": 0, "rows": 0, "on_scored": 0, "on_unscored": 0}
    for r in rows:
        ms = markers_of((raw or {}).get(r[0], ""))
        if not ms:
            continue
        out["markers"] += len(ms)
        out["rows"] += 1
        if (weight_of(r[FIT]) or 0) > 0:
            out["on_scored"] += len(ms)
        else:
            out["on_unscored"] += len(ms)
    return out


def marker_sentence(rows: list, raw: dict | None = None) -> str:
    """The clause that counts markers, written from the table.

    THE SAME DEFECT AS THE COMPLETION HEAD (main 12-19): this clause was typed
    once and lanes have been adding markers ever since, so it read 157 across
    135 with 106 on scored rows while the file held 158 with 127. A count that
    a person types is a count that stops being true quietly.
    """
    c = marker_counts(rows, raw)
    return ("there are %d claim markers across %d rows, of which %d sit on "
            "scored rows and %d on rows that carry no weight"
            % (c["markers"], c["rows"], c["on_scored"], c["on_unscored"]))


def completion_sentence(rows: list, raw: dict | None = None,
                        at: str | None = None) -> str:
    """The board's completion line, with the head it was computed at.

    Written here rather than in the document so the sha cannot be typed: the
    line names the commit whose table the figures describe, and
    test_the_completion_sentence_names_the_head_it_was_computed_at recomputes
    the figures at that commit and refuses the line if the table has moved
    since.
    """
    c = completion(rows, raw)
    at = at or head()
    return (
        "- **%d of the %d rows Solus is supposed to do are built with a test "
        "named on the row** (completion count at `%s`, generated by "
        "scripts/score_audit.py --completion from the table at that commit): "
        "%d more are built with no test named, %d carry no evidence at all, "
        "and %s of the %d say the thing is not built. The %d rows whose Fit "
        "cell reads \"0 not relevant\" are product decisions and sit outside "
        "this count; %d of those do say the thing is not built. THIS IS THE "
        "COUNT THAT ANSWERS \"how much is complete\", and it is not the "
        "weighted score above: a row that gains a test moves this number while "
        "its verdict, and so the score, stay exactly where they were. A row is "
        "counted as pinned in the board's own sense - it names code and a test "
        "that reds when that code breaks - not in the sweep's: only breaking "
        "the literal proves it."
    ) % (c["built_pinned"], c["considered"], at, c["built_unpinned"],
         c["no_evidence"],
         # THE NOT-BUILT COUNT WAS TYPED AS "none" (12-19): rows 141-143 carry
         # missing= and the sentence still said none of them was unbuilt
         (str(c["not_built"]) if c["not_built"] else "none"),
         c["considered"], c["set_aside"], c["set_aside_not_built"])


def completion(rows: list, raw: dict | None = None) -> dict:
    """How much of what Solus is supposed to do is built, and pinned.

    THE SCORE IS NOT A COMPLETION COUNT (main 12-19). The weighted figure
    moves only when a verdict moves, so a row that went from nothing to built
    and tested while it stayed level with a peer moved the number by zero -
    and "how much is complete" is the question a person actually asks. This
    counts rows instead: of the rows Solus is supposed to do, how many name
    both the code and a test on their claim marker, how many name the code
    with no test, how many say the thing is not built, and how many carry no
    evidence at all.

    A ROW IS "PROVEN" HERE IN THE BOARD'S OWN SENSE - it names a test that
    reds when its code breaks - not in the sweep's: a marker is coverage, and
    only breaking the literal proves it. The name says pinned, and the count
    moves the day a row gains a test, whatever its verdict does.
    """
    out = {"considered": 0, "built_pinned": 0, "built_unpinned": 0,
           "not_built": 0, "no_evidence": 0, "set_aside": 0,
           "set_aside_not_built": 0}
    for r in rows:
        fit = (r[FIT] or "").strip().lower()
        line = (raw or {}).get(r[0], "")
        marks = markers_of(line)
        if fit.startswith(_NOT_RELEVANT):
            out["set_aside"] += 1
            if any("missing" in m for m in marks):
                out["set_aside_not_built"] += 1
            continue
        out["considered"] += 1
        if any("missing" in m for m in marks):
            out["not_built"] += 1
        elif any((m.get("code") or m.get("stub")) and m.get("test")
                 for m in marks):
            out["built_pinned"] += 1
        elif any(m.get("code") or m.get("stub") or m.get("test")
                 for m in marks):
            out["built_unpinned"] += 1
        else:
            out["no_evidence"] += 1
    return out


def compute(rows: list, audited: dict, downgrade: bool) -> dict:
    """The weighted score, with and without the audit's downgrades."""
    scored, skipped = [], []
    total_w = 0.0
    got = 0.0
    counts = {"Solus ahead": 0, "Tie": 0, "other ahead": 0}
    per_w = {}
    errors = []
    for r in rows:
        w = weight_of(r[FIT])
        try:
            p = points_of(r[VERDICT])
        except ValueError as e:
            errors.append({"row": r[0], "verdict": r[VERDICT], "why": str(e)})
            continue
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
            "scored": len(scored), "skipped": skipped, "errors": errors,
            "weight": int(total_w),
            "counts": counts, "per_weight": per_w, "rows": scored}


# ---- the gap list -----------------------------------------------------
#
# One record per behind row: what is missing, what would close it, the files
# it would touch, how it would be proved, and its size. The lane comes from
# the row's own tag column, so the list is handed to the right agent without
# a second read. `split` says a row is several changes; `pairs` says one
# change closes two rows.
GAP_INFO = {
 # THE FIVE ABSENCE ROWS HAD NO RECORD (main 12-19). A row whose marker is
 # missing= says the thing is not built, and the gap list still owes it the
 # same record every other behind row carries: what the work would touch and
 # what would prove it done. The proof for an absence row is the check that
 # the marker already makes - the text that would appear if it were built is
 # not there - plus the sentence he would get the day it is.
 # ROWS 141-143, FROM THE 12-19 PEER CURRENCY CHECK: what Hermes 1.0 and
 # nanobot 0.5 shipped after the board's reads, each absent here.
 "141": {"size": "S", "files": ["solus/update.py"],
         "proof": "an update that waits: the row closes when update.run holds "
                  "the upgrade while a task or turn is running and a test shows "
                  "a running task is not cut off; until then the marker fails "
                  "the day wait_for_quiet appears",
         "split": "", "pairs": ""},
 "142": {"size": "M", "files": ["solus/agent.py"],
         "proof": "idle compaction against a cache TTL: the row closes when an "
                  "idle chat is compacted before the provider's cache expires, "
                  "with a test on a fake clock",
         "split": "", "pairs": ""},
 "143": {"size": "M", "files": ["solus/agent.py", "solus/store.py"],
         "proof": "/undo and /rewind: the row closes when /rewind N archives "
                  "the exchanges after N and the next turn no longer sees them, "
                  "with a test that drives the command",
         "split": "", "pairs": ""},
 "144": {"size": "M", "files": ["solus/tools.py", "solus/store.py"],
         "proof": "a saved approval: the row closes when an approval card can "
                  "save 'always allow' for one tool, a later call to it skips "
                  "the card, and a send, payment, delete or device tool refuses "
                  "to be saved, each with a test",
         "split": "", "pairs": ""},
 "64": {"size": "M", "files": ["solus/appapi.py"],
        "proof": "an MCP server: the row closes when solus/appapi.py defines "
                 "mcp_server and a test lists one tool over the protocol; "
                 "until then the marker fails the day that name appears",
        "split": "", "pairs": ""},
 "75": {"size": "M", "files": ["solus/tools.py"],
        "proof": "a plugin system would register third-party code: the row "
                 "closes when solus/tools.py has a register_plugin and a test "
                 "loads a plugin from outside the tree; until then the marker "
                 "fails the day that name appears",
        "split": "", "pairs": ""},
 "79": {"size": "M", "files": ["solus/appapi.py"],
        "proof": "A2A/ACP routes in the API: the row closes when /a2a exists "
                 "and a test drives one exchange; until then the marker fails "
                 "the day the route appears",
        "split": "", "pairs": ""},
 "81": {"size": "M", "files": ["solus/tools.py"],
        "proof": "smart-home tools: the row closes when a home_assistant tool "
                 "is registered and a test calls it against a fake device; "
                 "until then the marker fails the day that name appears",
        "split": "", "pairs": ""},
 "110": {"size": "M", "files": ["solus/appapi.py"],
        "proof": "a web dashboard: the row closes when /dashboard serves a "
                 "page and a test loads it; the row is a design choice today, "
                 "and the marker fails the day the route appears",
        "split": "", "pairs": ""},
 "126": {"size": "M", "files": ["solus/agent.py"],
        "proof": "an opt-in userbot: the row closes when userbot exists and a "
                 "test drives one send from the owner's own account; until "
                 "then the marker fails the day that name appears",
        "split": "", "pairs": ""},
 "2":  {"size": "M", "files": ["solus/compact.py", "solus/agent.py"],
        "proof": "a worker loop that hits the context cap summarises mid-turn "
                 "and still finishes; test asserts the run completes",
        "split": "", "pairs": ""},
 "15": {"size": "M", "files": ["solus/store.py"],
        "proof": "two reworded facts ('expires 22nd dec' / 'expires on 22nd "
                 "december') resolve to one row; a store test",
        "split": "", "pairs": ""},
 "89": {"size": "M", "files": ["solus/providerenv.py", "solus/llm.py",
                               "solus/config.py"],
        "proof": "two keys for one provider, a 429 on the first, the next "
                 "call uses the second; a test with a fake provider",
        "split": "", "pairs": ""},
 "62": {"size": "L", "files": ["solus/tools.py"],
        "proof": "each added tool has its own test; the row moves when the "
                 "named tools exist",
        "split": "several tools: image generation, a few Google writes and "
                 "messaging-app tools. Closing one of them does not close the "
                 "row - split it before working on it", "pairs": ""},
 "92": {"size": "L", "files": ["solus/whatsapp.py", "solus/agent.py",
                               "solus/config.py"],
        "proof": "a signature-verified webhook test, a media message and a "
                 "reply-to round trip",
        "split": "webhook, media and reply-to are one adapter, not three rows",
        "pairs": "125 - the same adapter puts both channels in one agent, so "
                 "one change moves two rows"},
 "125": {"size": "L", "files": ["solus/whatsapp.py", "solus/agent.py"],
        "proof": "the same adapter test as 92, plus a message on each channel "
                 "reaching the same conversation",
        "split": "", "pairs": "92 - same adapter; do not schedule this twice"},
 "17": {"size": "M", "files": ["solus/agent.py", "solus/store.py"],
        "proof": "the message \"mom's flight lands 6pm sunday\" is remembered "
                 "and recalled; a chat test",
        "split": "", "pairs": ""},
 "18": {"size": "M", "files": ["solus/store.py"],
        "proof": "recall returns a fused ranking; a test with two lanes and a "
                 "known best answer",
        "split": "", "pairs": ""},
 "52": {"size": "S", "files": ["solus/redact.py"],
        "proof": "new patterns caught in a redaction test, none of the old "
                 "ones lost",
        "split": "", "pairs": ""},
 "58": {"size": "S", "files": ["solus/deny.py", "solus/shellrun.py"],
        "proof": "a shell command touching ~/.ssh or data/*.db is refused; a "
                 "deny test",
        "split": "", "pairs": ""},
 "72": {"size": "M", "files": ["solus/tools.py", "solus/llm.py"],
        "proof": "an image_generate tool returning a real file on a free "
                 "provider; a tool test",
        "split": "", "pairs": ""},
 "95": {"size": "M", "files": ["solus/delivery.py", "solus/agent.py"],
        "proof": "a send that fails is retried on the same row and a "
                 "confirmed one is not sent twice",
        "split": "", "pairs": ""},
 "107": {"size": "M", "files": ["backend/evals/", "backend/scripts/"],
         "proof": "the PARITY checks run as scenarios and print a pass count",
         "split": "", "pairs": ""},
 "8":  {"size": "S", "files": ["solus/agent.py", "solus/appapi.py"],
        "proof": "each added command answered in chat; a command test",
        "split": "five commands: /branch, /retry, /usage, /compress, /goal. "
                 "Each is small; they are five pieces of work, not one",
        "pairs": ""},
 "11": {"size": "S", "files": ["solus/llm.py"],
        "proof": "cache_control fields sent where the provider prices them; a "
                 "request-shape test",
        "split": "", "pairs": ""},
 "60": {"size": "L", "files": ["solus/providerenv.py", "deploy/"],
        "proof": "a key that never enters the agent process; a test asserting "
                 "the env has no key",
        "split": "", "pairs": ""},
 "63": {"size": "M", "files": ["solus/mcp.py"],
        "proof": "an OAuth MCP server connects; an elicitation request is "
                 "handled; an mcp test",
        "split": "", "pairs": ""},
 "68": {"size": "M", "files": ["solus/store.py", "solus/tools.py"],
        "proof": "a skill run writes a usage row and the row is readable; a "
                 "store test",
        "split": "", "pairs": ""},
 "77": {"size": "M", "files": ["solus/appapi.py", "solus/agent.py"],
        "proof": "a board view over the task rows; an app API test",
        "split": "", "pairs": ""},
 "78": {"size": "M", "files": ["solus/index.py", "solus/search.py"],
        "proof": "a query finds a passage in a chunked file and cites the "
                 "page; an index test",
        "split": "", "pairs": ""},
 "87": {"size": "L", "files": ["solus/llm.py"],
        "proof": "one native adapter (Anthropic or Gemini) answers a turn; a "
                 "provider test",
        "split": "", "pairs": ""},
 "101": {"size": "S", "files": ["solus/agent.py", "deploy/"],
         "proof": "an /update behind an approval card that pulls and "
                  "restarts; a card test",
         "split": "", "pairs": ""},
 "102": {"size": "S", "files": ["solus/agent.py"],
         "proof": "a trace exported over OTLP; a config-gated test",
         "split": "", "pairs": ""},
 "108": {"size": "S", "files": ["solus/agent.py", "solus/prompts.py"],
         "proof": "a reply in his language to a message in that language; a "
                  "prompt test",
         "split": "", "pairs": ""},
 "112": {"size": "M", "files": ["solus/store.py", "solus/agent.py"],
         "proof": "a person fact with a last-contact date surfaced when it is "
                  "due; a store test",
         "split": "", "pairs": ""},
}

def _clip(text: str, n: int) -> str:
    """Trim to n characters on a word boundary - a row name cut mid-word
    reads as a typo."""
    if len(text) <= n:
        return text
    return text[:n].rsplit(" ", 1)[0] + "..."


# Rows whose remaining half needs something only he can give. The list says
# so instead of carrying work nobody can start: row 62's read side is done and
# its write side (Docs, Drive, Sheets) needs a Google consent he has not given.
BLOCKED_INFO = {
 "62": ("the write half (a Doc, a Drive file, a Sheet) needs one Google "
        "grant: the token is documents.readonly and drive.readonly. The "
        "consent path and docs_create are built on solus/gap-branches "
        "(41d3ea1), so the remaining step is his click, not code: the tool "
        "refuses with the consent link instead of 403ing, and the pasted "
        "code is traded for a refresh token at ingest. A Sheet and a Drive "
        "write are still unbuilt. The read half is done, and "
        "origin/solus/tool-breadth adds weather, directions and fx."),
}


_SIZE_ORDER = {"S": 0, "M": 1, "L": 2}
_POINTS_PER_WEIGHT = 0.5


# ---- branches that name a row ----------------------------------------
#
# A list that only reads the tree repeats work. Row 89 was done on a branch
# that never merged, and an agent did it a second time today. So the list asks
# git as well, in two tiers, because one of them is a fact and the other is a
# lead:
#
#   exact      a commit subject, or a branch name, names the row's number
#   candidate  a branch name or a commit subject shares two distinctive words
#              with the row's feature: a lead, not a verdict
#
# A row that is done and unmerged is the integration queue, not new work, and
# the queue names what each branch is stacked on so it reads in landing order.

_MAIN_REFS = {"main", "master", "integ", "origin/main", "origin/master",
              "origin/integ", "origin/HEAD"}
_STOP_WORDS = {"and", "the", "with", "from", "for", "per", "row", "rows",
               "a", "an", "of", "in", "to", "on", "by", "not", "one", "two",
               "its", "code", "work", "count", "make", "made", "any", "all",
               "our", "his", "her", "that", "this", "into", "over", "then"}


def _git(repo, *args, timeout=60):
    try:
        p = subprocess.run(["git"] + list(args), cwd=repo,
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return p.stdout if p.returncode == 0 else ""


def _is_ancestor(repo, a, b) -> bool:
    try:
        p = subprocess.run(["git", "merge-base", "--is-ancestor", a, b],
                           cwd=repo, capture_output=True, text=True,
                           timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0


def _words(text: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower())
            if len(w) >= 3 and w not in _STOP_WORDS}


def _refs(repo) -> list:
    out = []
    for line in _git(repo, "for-each-ref", "--format=%(refname:short)",
                     "refs/heads", "refs/remotes").splitlines():
        name = line.strip()
        if not name or name in _MAIN_REFS or name.endswith("/HEAD"):
            continue
        out.append(name)
    return out


def _subjects(repo) -> dict:
    out = {}
    for line in _git(repo, "log", "--all", "--format=%H%x1f%s").splitlines():
        sha, _, subj = line.partition("\x1f")
        if sha:
            out[sha] = subj
    return out


def _refs_with(repo, sha) -> list:
    got = _git(repo, "for-each-ref", "--contains", sha,
               "--format=%(refname:short)").split()
    return [r for r in got if r not in _MAIN_REFS and not r.endswith("/HEAD")]


def _heads(repo) -> dict:
    """sha -> the refs pointing at it."""
    out: dict = {}
    for line in _git(repo, "for-each-ref",
                     "--format=%(objectname) %(refname:short)").splitlines():
        sha, _, name = line.partition(" ")
        if sha and name:
            out.setdefault(sha, []).append(name.strip())
    return out


def _stacked_on(repo, branch, refs=None, heads=None) -> str:
    """The branch this one was cut from: the first commit up its first-parent
    chain that another ref points at, so the queue reads in landing order.

    One `rev-list` per branch rather than an ancestry test against every ref:
    the loop version took a minute over this repo's branches."""
    heads = heads if heads is not None else _heads(repo)
    chain = _git(repo, "rev-list", "--first-parent", branch).split()
    for sha in chain[1:]:
        for name in heads.get(sha, []):
            if name != branch and name not in _MAIN_REFS \
                    and not name.endswith("/HEAD"):
                return name
    return ""


def _marker_relpath(file_part: str, repo: str) -> str:
    """`solus/x.py` is `backend/solus/x.py` in git; `docs/y.md` is as it is."""
    name = file_part.lstrip("/")
    for prefix in ("backend/", ""):
        if os.path.exists(os.path.join(repo, prefix + name)):
            return prefix + name
    return "backend/" + name


def branch_map(gaps: list, repo=None) -> dict:
    """row -> {'branches': [...], 'stacked': {branch: base}}.

    The rule is the audit's own, applied to a branch instead of to this tree:
    the row's `missing=` token is present in that branch's version of the file
    the token names. That is a fact rather than a guess about a branch name,
    so a row moves to the merge queue only when the work is really there.

    A branch name or commit subject that names the row's number counts too,
    because a row can be done in a way its marker does not capture.
    """
    repo = repo or REPO
    refs = _refs(repo)
    if not refs:
        return {}
    subjects = _subjects(repo)
    ref_words = {r: _words(r) for r in refs}
    ref_freq: dict = {}
    for name in refs:
        for w in _words(name):
            ref_freq[w] = ref_freq.get(w, 0) + 1
    freq: dict = {}
    for subj in subjects.values():
        for w in _words(subj):
            freq[w] = freq.get(w, 0) + 1
    trees: dict = {}
    out = {}
    for g in gaps:
        rid = str(g["row"])
        num = re.compile(r"(?i)\brows?\s*#?%s\b(?!\d)" % re.escape(rid))
        found = set()
        for sha, subj in subjects.items():
            if num.search(subj):
                found.update(_refs_with(repo, sha))
        found.update(r for r in refs if num.search(r))
        token = str(g.get("missing") or "")
        file_part, _, literal = token.partition("::")
        if file_part:
            # a marker names the path the way the tree reads it; in git the
            # same file is under backend/
            rel = _marker_relpath(file_part, repo)
            if literal:
                got = _git(repo, "grep", "-l", "--fixed-strings", literal,
                           *refs, "--", rel)
                for line in got.splitlines():
                    ref = line.split(":", 1)[0]
                    if ref in refs:
                        found.add(ref)
            else:
                # the marker names a whole file - a module the row says does
                # not exist. A branch that has the file is a branch that
                # built it, and the row is a merge rather than new work.
                for r in refs:
                    if rel in _tree_files(repo, r, trees):
                        found.add(r)
        found.discard("")
        # a lead, not a verdict: a branch whose name or commits share two
        # words with the row's feature that are rare across the branches.
        # Row 89 was done a second time because nothing pointed at the
        # branch that had it; this is that pointer, and it stays a lead
        # because a shared word is not the work.
        feat = _words(g.get("feature", ""))
        score = {}
        if feat:
            for r in refs:
                n = len(_rare(_words(r), ref_words) & feat)
                if n >= 2:
                    score[r] = max(score.get(r, 0), n)
            for sha, subj in subjects.items():
                n = len(_rare(_words(subj), ref_words) & feat)
                if n < 2:
                    continue
                for r in _refs_with(repo, sha):
                    score[r] = max(score.get(r, 0), n)
        named = []
        if feat:
            for sha, subj in subjects.items():
                if _named_by(subj, g.get("feature", ""), freq):
                    for r in _refs_with(repo, sha)[:1]:
                        named.append((r, subj))
            # a branch name is more distinctive than a commit subject:
            # origin/solus/reword-dedupe names row 15 where its commits do not
            for r in refs:
                if _named_by(r, g.get("feature", ""), ref_freq):
                    head = _git(repo, "log", "-1", "--format=%s", r).strip()
                    named.append((r, head or r))
        for r in found:
            score.pop(r, None)
        # two leads at most, the closest names first: a list where every row
        # carries a branch name is a list nobody reads
        leads = {r for r, _ in sorted(score.items(),
                                      key=lambda kv: (-kv[1], kv[0]))[:2]}
        if found or leads:
            branches = sorted(found)
            heads = _heads(repo)
            seen, named_uniq = set(), []
            for br, subj in named:
                if br in found or br in seen:
                    continue
                seen.add(br)
                named_uniq.append({"branch": br, "subject": subj[:120]})
            out[rid] = {"exact": bool(found), "branches": branches,
                        "leads": sorted(leads), "named": named_uniq[:2],
                        "stacked": {b: _stacked_on(repo, b, refs, heads)
                                    for b in branches}}
    return out


def _tree_files(repo, ref, cache: dict) -> set:
    """Every path in one ref's tree, read once per run: a marker that names
    a file is answered by the branch having that file."""
    if ref in cache:
        return cache[ref]
    got = _git(repo, "ls-tree", "-r", "--name-only", ref)
    cache[ref] = set(got.splitlines())
    return cache[ref]


def _same_word(x: str, y: str) -> bool:
    """One word, two spellings: `fitting`/`fit`, `midturn`/`turn`. A prefix or
    a suffix, never a substring - `read` is not `breadth`, and that one
    mistake made a commit about error lines look like row 62."""
    if x == y:
        return True
    short = min(len(x), len(y))
    if short >= 3 and (x.startswith(y) or y.startswith(x)):
        return True                  # fit / fitting
    if short >= 4 and (x.endswith(y) or y.endswith(x)):
        return True                  # turn / midturn
    return False


def _overlap(a: set, b: set) -> int:
    """How many words two sets share, counting a stem: `fitting` and `fit`
    are the same word here, and `midturn` carries `turn`. The branches that
    do this work are named by their subject ("midturn-fit: ..."), not by the
    marker's token, so an exact match finds nothing."""
    n = 0
    for x in a:
        for y in b:
            if _same_word(x, y):
                n += 1
                break
    return n


def _named_by(subject: str, feature: str, freq: dict | None = None) -> bool:
    """A subject names the row when it shares two words and at least one of
    them is a real one: `tool` alone made "stop lines read as English and
    name their tool" look like row 62, and it is not."""
    a, b = _words(subject), _words(feature)
    shared = []
    for y in b:                      # one match per word of the feature, or
        for x in a:                  # "toolset" and "toolsets" count twice
            if _same_word(x, y):
                shared.append(x if len(x) >= len(y) else y)
                break
    if freq:
        # a word half the commit subjects carry says nothing: "recall" and
        # "prompt cache" made row 18 and row 11 look named by commits about
        # something else
        shared = [w for w in shared if freq.get(w, 0) <= 5]
    return len(shared) >= 2 and any(len(w) >= 6 for w in shared)


def _rare(words: set, ref_words: dict, limit: int = 4) -> set:
    """The words that mean something: one that half the branches carry says
    nothing about which branch does this row."""
    out = set()
    for w in words:
        if sum(1 for ws in ref_words.values() if w in ws) <= limit:
            out.add(w)
    return out


def row_mentions(gaps: list, repo=None) -> dict:
    """row -> the line in the file the gap names that says it is that row.

    The tree sometimes says the work is there and the marker says it is not:
    `solus/redact.py` carries "wider set (comparison row 52)" while the gap
    list was still advertising row 52 as work. A file that names the row is
    not proof - but it is the cheapest reason to look before starting, and
    the list has to say so or an agent starts from zero.
    """
    repo = repo or REPO
    out = {}
    for g in gaps:
        token = str(g.get("missing") or "")
        file_part = token.partition("::")[0].lstrip("/")
        if not file_part:
            continue
        full = None
        for base in (repo, os.path.join(repo, "backend")):
            cand = os.path.join(base, file_part)
            if os.path.isfile(cand):
                full = cand
                break
        if not full:
            continue
        try:
            text = open(full, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        rx = re.compile(r"(?i)\brows?\s*#?-?%s\b(?!\d)"
                        % re.escape(str(g["row"])))
        for line in text.splitlines():
            if rx.search(line):
                out[str(g["row"])] = line.strip()[:140]
                break
    return out


def gap_rows(rows: list, raw: dict | None = None, repo=None,
             branches: bool = True) -> list:
    """Every behind row that carries a missing= marker, with its record.

    The marker lives in the row's HTML comment, which `cells()` strips, so
    the raw line is what carries it.
    """
    out = []
    for r in rows:
        line = (raw or {}).get(r[0], "")
        marks = [m for m in markers_of(line) if "missing" in m]
        if not marks:
            continue
        info = GAP_INFO.get(r[0], {})
        w = weight_of(r[FIT]) or 0
        out.append({
            "row": r[0], "feature": r[FEATURE], "weight": w,
            "lane": (r[8] or "").split("<!--")[0].strip() or "D",
            "missing": marks[0]["missing"][0],
            "size": info.get("size", "M"),
            "files": info.get("files", []),
            "proof": info.get("proof", ""),
            "split": info.get("split", ""),
            "pairs": info.get("pairs", ""),
            "points": round(100.0 * _POINTS_PER_WEIGHT * w / 227.0, 2),
        })
    for g in out:
        g["blocked"] = BLOCKED_INFO.get(str(g["row"]), "")
    says = row_mentions(out, repo)
    for g in out:
        g["says"] = says.get(str(g["row"]), "")
    if branches:
        found = branch_map(out, repo)
        for g in out:
            hit = found.get(str(g["row"]), {})
            g["done_on"] = hit.get("branches") or []
            g["stacked"] = hit.get("stacked") or {}
            g["leads"] = hit.get("leads") or []
            g["named"] = hit.get("named") or []
    else:
        for g in out:
            g["done_on"], g["stacked"], g["leads"] = [], {}, []
            g["named"] = []
    # the cheapest thing that moves the most weight comes first
    out.sort(key=lambda g: (-g["weight"], _SIZE_ORDER.get(g["size"], 1),
                            int(g["row"])))
    return out


def open_gaps(gaps: list) -> list:
    """The rows that are still work: a row a branch already does is a merge."""
    return [g for g in gaps
            if not g.get("done_on") and not g.get("named")
            and not g.get("blocked")]


def named_on_a_branch(gaps: list) -> list:
    """Done by the branch's own words, with the marker still absent."""
    return sorted([g for g in gaps if g.get("named")
                   and not g.get("done_on")],
                  key=lambda g: (-g["weight"], int(g["row"])))


def merge_queue(gaps: list) -> list:
    """Done and unmerged, deepest stack first, so it reads in landing order."""
    done = [g for g in gaps if g.get("done_on")]
    return sorted(done, key=lambda g: (len((g.get("stacked") or {})
                                          .get(g["done_on"][0], "").split("/")),
                                       -g["weight"], int(g["row"])))


def write_gap_list(path: str, rows: list, raw: dict | None = None,
                   repo=None) -> int:
    gaps = gap_rows(rows, raw, repo=repo)
    open_ = open_gaps(gaps)
    queue = merge_queue(gaps)
    named = named_on_a_branch(gaps)
    lines = ["# The gap list, ranked",
             "",
             "Generated from the `missing=` markers in `docs/COMPARISON.md` by "
             "`backend/scripts/score_audit.py --gaps`. One line per behind row: "
             "what is missing, what would close it, the files it would touch, "
             "how it would be proved, and the lane it belongs to.",
             "",
             "Ranked by the weight closing it moves (a weight-3 row at a tie is "
             "worth 1.5 points), then by the size of the change, so the cheap "
             "wins come first. `points` is what the score gains if the row "
             "reaches a tie.",
             "",
             "A row a branch already does is not in this table: it is in the "
             "merge queue at the bottom, because it is a merge rather than new "
             "work. A row whose branch is only a guess by its name carries a "
             "`check first` note, and stays a gap until someone looks.",
             "",
             "| # | Row | W | Lane | Size | +points | What is missing | "
             "Files | How it is proved |",
             "|---|---|---|---|---|---|---|---|---|"]
    for i, g in enumerate(open_, start=1):
        files = ", ".join("`%s`" % f for f in g["files"]) or "not named yet"
        proof = g["proof"]
        if g.get("leads"):
            proof += " **check first:** `%s`" % "`, `".join(g["leads"][:2])
        if g.get("says"):
            proof += " **the file says:** %s" % g["says"]
        lines.append(
            "| %d | %s %s | %d | %s | %s | +%s | `%s` | %s | %s |" % (
                i, g["row"], _clip(g["feature"], 44), g["weight"], g["lane"],
                g["size"], g["points"], g["missing"], files, proof))
    lines += ["", "## Rows that split, and rows that pair", ""]
    for g in open_:
        if g["split"]:
            lines.append("- **Row %s splits**: %s." % (g["row"], g["split"]))
        if g["pairs"]:
            lines.append("- **Row %s pairs**: %s." % (g["row"], g["pairs"]))
    if queue:
        lines += ["", "## Done, not merged: the integration queue", "",
                  "These rows carry a `missing=` marker and a branch already "
                  "does the work. They are not new work; they are merges, "
                  "listed with what each branch is stacked on, so they land "
                  "in order.", "",
                  "| Row | W | Branch | Stacked on | What it closes |",
                  "|---|---|---|---|---|"]
        for g in queue:
            branch = g["done_on"][0]
            base = (g.get("stacked") or {}).get(branch) or "main"
            more = (" (also: `%s`)" % "`, `".join(g["done_on"][1:])
                    if len(g["done_on"]) > 1 else "")
            lines.append("| %s %s | %d | `%s`%s | `%s` | `%s` |" % (
                g["row"], _clip(g["feature"], 40), g["weight"], branch, more,
                base, g["missing"]))
    blocked = [g for g in gaps if g.get("blocked")]
    if blocked:
        lines += ["", "## Blocked on something only he can give", "",
                  "These rows cannot be finished by an agent, whatever the "
                  "branch. The list says what is missing so nobody starts "
                  "them again.", "",
                  "| Row | W | Blocked on |", "|---|---|---|"]
        for g in blocked:
            lines.append("| %s %s | %d | %s |" % (
                g["row"], _clip(g["feature"], 36), g["weight"],
                g["blocked"].replace("|", "\\|")))
    if named:
        lines += ["", "## Named on a branch, marker not found", "",
                  "A commit on these branches says it does this row, and the "
                  "row's `missing=` token is still absent from the branch's "
                  "tree. That is a lead with a quotation, not a merge: read "
                  "the branch before starting from zero.", "",
                  "| Row | W | Branch | What the commit says |",
                  "|---|---|---|---|"]
        for g in named:
            n = g["named"][0]
            lines.append("| %s %s | %d | `%s` | %s |" % (
                g["row"], _clip(g["feature"], 36), g["weight"], n["branch"],
                n["subject"].replace("|", "\\|")))
    small = sum(1 for g in open_ if g["size"] == "S")
    med = sum(1 for g in open_ if g["size"] == "M")
    big = sum(1 for g in open_ if g["size"] == "L")
    total = round(sum(g["points"] for g in open_), 1)
    moved = round(sum(g["points"] for g in queue), 1)
    lines += ["", "%d open gaps: %d small, %d medium, %d large. Closing all of "
                  "them would move the score by +%s points." % (
                      len(open_), small, med, big, total)]
    if queue:
        lines += ["%d row(s) are done on a branch and not merged, worth +%s "
                  "points once merged: that is the integration queue above, "
                  "not work to start." % (len(queue), moved)]
    lines.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return len(open_)


def write_completion(repo: str = REPO, doc: str = DOC) -> tuple:
    """Rewrite the completion sentence at the head this tree is at.

    TWO REFUSALS, both of them the difference between a stamp and a guess
    (12-20). The sentence names the commit whose table the figures describe,
    and it named `c22426aad`, which this repository does not have - the tree
    it was computed at was replaced by the rebuild. Neither a person nor the
    check could do anything with that.

    So the generator writes only when both halves of the claim are true:

      * the table it counts is the table at HEAD, so the figures and the
        commit named beside them are the same tree. Counting a working tree
        that differs from HEAD stamps a commit whose table does not have
        these figures yet, which is how the line went wrong in the first
        place; the answer is to commit the table and run this at the head
        that will merge, not to write the sentence early.
      * the commit it names is one this tree contains and descends from, so
        "recompute at that commit" can be done by the next reader.

    Returns (exit code, the sentence written or the reason it was not).
    """
    import subprocess
    text = open(doc, encoding="utf-8").read()
    head_sha = head(repo=repo)
    why = _stamps().backable(head_sha, repo)
    if why:
        return 2, ("refusing to write the completion sentence: " + why)
    rel = os.path.relpath(doc, repo)
    got = subprocess.run(["git", "-C", repo, "show", f"{head_sha}:{rel}"],
                         capture_output=True, text=True)
    if got.returncode != 0:
        return 2, (f"refusing to write the completion sentence: there is no "
                   f"{rel} at {head_sha}, so there is no committed table for "
                   f"the figures to describe")
    if got.stdout != text:
        return 2, (f"refusing to write the completion sentence: the table in "
                   f"the working tree is not the table at {head_sha}. Commit "
                   f"the table first, then run this at the head that will "
                   f"merge, so the commit it names is the one whose table the "
                   f"figures describe")
    rows_c = rows_of(text)
    raw_c = {}
    for line in text.splitlines():
        c = cells(line)
        if len(c) == COLS and c[0].isdigit():
            raw_c[c[0]] = line
    want = completion_sentence(rows_c, raw_c, at=head_sha)
    bad = _stamps().problems(want, repo)
    if bad:
        return 2, ("refusing to write the completion sentence: "
                   + bad[0]["detail"])
    lines = text.split("\n")
    hit = [i for i, ln in enumerate(lines)
           if "rows Solus is supposed to do are built with a test" in ln]
    if len(hit) != 1:
        return 2, (f"the completion sentence is in {len(hit)} places, "
                   "expected one")
    lines[hit[0]] = want
    body = "\n".join(lines)
    body2, n = re.subn(
        r"there are \d+ claim markers across \d+ rows, of which \d+ sit "
        r"on scored rows and \d+ on rows that carry no weight",
        marker_sentence(rows_c, raw_c), body, count=1)
    if n != 1:
        return 2, "the marker clause is missing or changed shape"
    open(doc, "w", encoding="utf-8").write(body2)
    return 0, want


def main() -> int:
    signal.signal(signal.SIGTERM, _on_term)
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-tests", action="store_true",
                    help="resolve artefacts only, do not run test files")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write", metavar="PATH",
                    help="write the audit table as markdown")
    ap.add_argument("--gaps", metavar="PATH",
                    help="write the ranked gap list as markdown")
    ap.add_argument("--resolve", metavar="PATH", default="",
                    help="resolve every row and save the result here, then "
                         "stop: the resolve pass and the write pass each fit "
                         "inside one command window, the whole pass does not")
    ap.add_argument("--from-resolve", metavar="PATH", default="",
                    help="read a --resolve file instead of resolving again, "
                         "so writing costs seconds rather than minutes")
    ap.add_argument("--test-cache", metavar="PATH", default="",
                    help="remember each test file's result for this commit, so "
                         "a pass that runs out of window resumes instead of "
                         "starting over")
    ap.add_argument("--proofs-file", default="",
                    help="checkpoint each row's proof here, so a pass longer "
                         "than one command window can finish over several")
    ap.add_argument("--no-prove", action="store_true",
                    help="do not break each claimed row's code to check that "
                         "its named test can fail")
    ap.add_argument("--completion", action="store_true",
                    help="rewrite the board's completion sentence with the "
                         "figures from the table and the head this tree is "
                         "at, then stop. Run it AFTER committing a table "
                         "change, in its own commit: the head it writes is "
                         "the commit whose table the figures describe, so a "
                         "run before the commit names a table that does not "
                         "have them yet and the guard reds")
    ap.add_argument("--anchors", action="store_true",
                    help="count the code=, stub= and frozen= literals that "
                         "carry text past their symbol (a parameter list or "
                         "a whole statement), so break on a signature change "
                         "while the symbol stands, then stop")
    a = ap.parse_args()
    if a.anchors:
        n, total, rows_hit = anchor_counts(open(DOC, encoding="utf-8").read())
        print(f"{n} of {total} code/stub/frozen literals carry text past "
              f"their symbol, on {len(rows_hit)} rows")
        return 0
    if a.completion:
        # THE HEAD IN THAT SENTENCE IS GENERATED, NOT TYPED (main 12-19): the
        # line named a sha a person wrote, so it went stale the first time
        # anything landed after it while the figures stayed right. It is
        # written only when the table is the committed table and the commit it
        # names is one this tree has (12-20).
        rc, said = write_completion()
        print(said, file=sys.stderr if rc else sys.stdout)
        return rc
    lock_dir = ""
    if a.resolve:
        # THE AUDIT TAKES THE LOCK BEFORE IT WRITES (main 12-19): the app
        # reserved the lock for the child it spawned, but a pass run straight
        # from the shell took nothing, so two of them wrote the same artifact
        # over each other. The reservation the app writes carries this
        # process's own pid, so a child started that way proceeds.
        sys.path.insert(0, BACKEND)
        from solus import scoreboard as _scoreboard
        lock_dir = os.path.dirname(os.path.abspath(a.resolve))
        held, why = _scoreboard.take_lock(lock_dir)
        if not held:
            print(f"not writing the artifact: {why}", file=sys.stderr)
            return 1
        atexit.register(_scoreboard.release_lock, lock_dir)
    # EVERY MODE THAT WRITES TAKES A LOCK (#211): --resolve locks the audit
    # artifact above, and --write/--gaps write files of their own - the board
    # and the gap list - which two writers could interleave. Taken here,
    # before any work, so a refused write costs nothing.
    write_targets = [t for t in (a.write, a.gaps) if t]
    if write_targets:
        sys.path.insert(0, BACKEND)
        from solus import scoreboard as _scoreboard2
        _taken = []
        for _t in write_targets:
            _ok, _why = _scoreboard2.take_write_lock(_t)
            if not _ok:
                for _done in _taken:
                    _scoreboard2.release_write_lock(_done)
                print(f"not writing {_t}: {_why}", file=sys.stderr)
                return 1
            _taken.append(_t)
            atexit.register(_scoreboard2.release_write_lock, _t)
    dirty_before = tree_dirty()
    text = open(DOC, encoding="utf-8").read()
    global _TEST_CACHE_FILE
    _TEST_CACHE_FILE = a.test_cache
    try:
        rows = rows_of(text)
    except ValueError as e:
        print(f"refusing to score: {e}")
        return 2
    cache: dict = {}
    audited = {}
    lines_by_row = {}
    for line in text.splitlines():
        c = cells(line)
        if len(c) == COLS and c[0].isdigit():
            lines_by_row[c[0]] = line
    saved_resolve = {}
    if a.from_resolve:
        with open(a.from_resolve, "rb") as fh:
            saved_resolve = pickle.load(fh)
        if saved_resolve.get("head") and saved_resolve["head"] != _git_head():
            print("refusing a resolve made at another commit: it resolved "
                  f"{saved_resolve['head']}, the tree is {_git_head()}")
            return 4
    for r in rows if not saved_resolve else []:
        # only tests the row itself names: a keyword guess at which test
        # belongs to which row pinned one row's failure on another
        # ("turn", "store", "guard" bound rows to tests that were never
        # theirs), and a wrong downgrade is worse than no downgrade
        audited[r[0]] = audit_row(r[SOLUS], cache, not a.no_tests,
                                  lines_by_row.get(r[0], ""))
    if saved_resolve:
        audited = saved_resolve["audited"]
    proofs, claimed, named = {}, 0, 0
    # a proof pass costs about two hundred seconds, which is longer than one
    # command window on this box, so the results are checkpointed to disk and
    # a run picks up where the last one stopped. The tree is named in the file
    # and a changed tree throws the cache away: a proof belongs to the code it
    # broke.
    saved = {}
    head = _git_head()
    if a.proofs_file and os.path.exists(a.proofs_file):
        try:
            blob = json.load(open(a.proofs_file, encoding="utf-8"))
            if blob.get("head") == head:
                saved = blob.get("rows") or {}
        except Exception:
            saved = {}
    for r in rows:
        line = lines_by_row.get(r[0], "")
        marks = markers_of(line) if line else []
        if marks:
            claimed += 1
        if any(m.get("test") for m in marks):
            named += 1
        if not a.no_prove and not a.resolve:
            # --resolve stops before proving: the resolve phase and the proof
            # phase are two windows, not one
            if r[0] in saved:
                proofs[r[0]] = saved[r[0]]
                continue
            t0 = time.time()
            got = prove_row(marks, cache)
            if got:
                got["seconds"] = round(time.time() - t0, 1)
                proofs[r[0]] = got
                if a.proofs_file:
                    saved[r[0]] = got
                    with open(a.proofs_file, "w", encoding="utf-8") as fh:
                        json.dump({"head": head, "rows": saved}, fh)
    if a.proofs_file and not a.no_prove:
        missing = [r[0] for r in rows
                   if any(m.get("test") for m in markers_of(
                       lines_by_row.get(r[0], ""))) and r[0] not in proofs]
        if missing:
            print(f"proof pass incomplete: {len(missing)} rows still to "
                  f"prove ({', '.join(missing[:8])}). Run again; the ones "
                  "already done are checkpointed in " + a.proofs_file)
            return 3
    if a.resolve:
        with open(a.resolve, "wb") as fh:
            pickle.dump({"head": _git_head(), "audited": audited,
                         "proofs": proofs, "claimed": claimed,
                         "named": named}, fh)
        if lock_dir:
            _scoreboard.release_lock(lock_dir)
            lock_dir = ""
        print(f"resolved {len(audited)} rows at {_git_head()} into {a.resolve}"
              f"; write it with --from-resolve {a.resolve} --write PATH")
        return 0
    published = compute(rows, audited, downgrade=False)
    if published.get("errors"):
        for e in published["errors"]:
            print(f"row {e['row']}: {e['why']} - its verdict cell reads "
                  f"{e['verdict']!r}")
        print("refusing to score: a verdict this script cannot read would "
              "drop the row out of the average silently")
        return 2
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
    inherited_rows = []
    for k, v in audited.items():
        if not v.get("inherited"):
            continue
        row = [r for r in rows if r[0] == k][0]
        inherited_rows.append({"row": k, "w": weight_of(row[FIT]),
                               "why": "; ".join(v["inherited"])[:300]})
    inherited_rows.sort(key=lambda x: int(x["row"]))
    closed_rows = []
    for k, v in audited.items():
        if v["state"] != "out-of-date":
            continue
        row = [r for r in rows if r[0] == k][0]
        closed_rows.append({"row": k, "w": weight_of(row[FIT]),
                            "feature": row[FEATURE][:58],
                            "why": "; ".join(v["closed"])[:200]})
    closed_rows.sort(key=lambda x: int(x["row"]))
    out = {"published": published, "audited": audited_score, "moved": moved,
           "closed": closed_rows, "inherited": inherited_rows,
           "proofs": proofs, "claimed": claimed, "named": named,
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
        for k in sorted(proofs, key=int):
            v = proofs[k]
            print(f"  proof row {k}: {v['result']} in {v['seconds']}s")
        for m in moved:
            print(f"  row {m['row']} ({m['w']}): {m['published']} -> "
                  f"{m['audited']} - {m['why']}")
        for r in inherited_rows:
            print(f"  row {r['row']} ({r['w']}) kept its verdict: "
                  f"{r['why']}")
    drop_proof_root()
    new_dirty = [f for f in tree_dirty() if f not in dirty_before]
    if new_dirty:
        print("FAILED: this run changed the working tree, which a proof must "
              "never do: " + ", ".join(new_dirty))
        return 3
    if a.write:
        problems = write_markdown(a.write, out, rows, lines_by_row)
        if problems:
            print("refused to write " + a.write + ": its arithmetic does not "
                  "close")
            for pr in problems:
                print("  - " + pr)
            return 2
        print("wrote " + a.write)
    if a.gaps:
        n = write_gap_list(a.gaps, rows, lines_by_row)
        print(f"gap list: {n} gaps written to {a.gaps}")
    return 0


def _behind_with_markers(rows: list, lines_by_row: dict, out: dict) -> list:
    """The behind rows whose own line carries a missing= marker, in order.

    Read from the marker, not from a list typed into a document: the doc is
    the tool's output, so a row that gains or loses its marker changes the
    doc on the next run and nowhere else.
    """
    scored = {r["row"]: r for r in out["published"]["rows"]}
    closed = {c["row"] for c in out.get("closed") or []}
    behind = []
    for r in rows:
        got = scored.get(r[0])
        if not got or got["verdict"] in ("Tie", "Solus ahead"):
            continue
        if r[0] in closed:
            continue
        line = lines_by_row.get(r[0], "")
        m = re.search(r"missing=([^|]*?)\s*(?:\||-->)", line)
        if not m:
            continue
        behind.append({"row": r[0], "w": got["w"], "token": m.group(1).strip(),
                       "feature": r[FEATURE][:58]})
    return behind


def _numbers(out: dict, behind: list) -> dict:
    """Every figure the document prints, computed once."""
    p = out["published"]
    got = sum(x["points"] * x["w"] for x in p["rows"])
    wb = sum(b["w"] for b in behind)
    # the closing figure is built from the number the document prints, not
    # from the unrounded score, so the two lines of arithmetic agree as read
    hyp = round(p["score"] + 0.5 * wb / p["weight"] * 100.0, 1) \
        if p["weight"] else 0.0
    proofs = out.get("proofs") or {}
    by = {"proven": 0, "vacuous": 0, "unproven": 0, "red-baseline": 0,
          "skipped": 0}
    for v in proofs.values():
        by[v["result"]] = by.get(v["result"], 0) + 1
    return {"score": p["score"], "scored": p["scored"], "weight": p["weight"],
            "ahead": p["counts"]["Solus ahead"], "tie": p["counts"]["Tie"],
            "other": p["counts"]["other ahead"], "got": round(got, 3),
            "behind": len(behind), "behind_w": wb, "hyp": hyp,
            "delta": round(hyp - p["score"], 1),
            "claimed": out.get("claimed", 0), "named": out.get("named", 0),
            "proven": by["proven"], "vacuous": by["vacuous"],
            "unproven": by["unproven"], "red_base": by["red-baseline"],
            "uncollectable": by.get("uncollectable", 0),
            "skipped": by.get("skipped", 0),
            "proof_seconds": round(sum(v.get("seconds", 0)
                                       for v in proofs.values()), 1)}


def _git_head() -> str:
    """The commit these figures were computed at, or "" if git cannot say.

    A reader can tell a stale appendix from a wrong one only if the appendix
    names the tree it describes: recompute at this commit and the numbers
    must match, and if they do not, the file was written somewhere else.
    """
    try:
        import subprocess
        got = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO,
                             capture_output=True, text=True, timeout=10)
        return got.stdout.strip() if got.returncode == 0 else ""
    except Exception:
        return ""


def _mode_sentence(out: dict) -> str:
    """What kind of figure this run produced, said in one sentence a skimmer
    cannot miss. The two modes answer different questions, and a document that
    does not say which one it is was read as an audit when it was a resolve."""
    if out.get("proofs"):
        return ("**Every row below was proved or found wanting on this run.** "
                "The figures are an audit of the commit above: each row's "
                "claim was resolved against the tree and each named test was "
                "run, and the audited number is the one that counts only what "
                "the tree backs.")
    return ("**This file states no current score.** This run resolved markers "
            "and states only; the proof pass did not run, and a resolve-only "
            "pass is not an audit, so no number here is a statement about "
            "what the tree backs.")


def _audited_line(out: dict, head: str = "") -> str:
    """The audited figure, whenever it differs from the published one.

    A document that opens on a number its own body contradicts is worse than
    one with no number: the headline is the part people quote. So when the
    audit's downgrades change the figure, the headline says both and points
    at the rows responsible.
    """
    pub = out.get("published") or {}
    aud = out.get("audited") or {}
    moved = out.get("moved") or []
    if not aud or aud.get("score") == pub.get("score"):
        return ""
    pts = round(sum(r["w"] * r["points"] for r in aud.get("rows") or []), 1)
    rows = ", ".join(m["row"] for m in moved[:8])
    at = f"At `{head}`: " if head else ""
    return (f"{at}**Audited: {pts} points, {aud.get('score')} out of 100.** The "
            f"figure above counts every row's own verdict; this one counts "
            f"only what the tree backs. {len(moved)} row(s) differ "
            f"({rows}), and each is named with its reason in the table "
            "below.")


def _render(out: dict, rows: list, behind: list, nums: dict) -> str:
    p, s = out["published"], out["audited"]
    n = nums
    L = ["# The score, audited against the merged tree", "",
         "Generated. Do not hand-edit: every figure below is printed by "
         "`backend/scripts/score_audit.py`, which refuses to write this file "
         "if the numbers in it do not close.", "",
         (f"Computed at `{_git_head()}`. Recompute at that commit and these "
          "figures must match; if they do not, this file describes a "
          "different tree. That commit may be behind `main`: the stamp says "
          "which tree these figures describe, not that it is the newest one."
          if _git_head() else
          "Computed at an unknown commit: git could not say, so these "
          "figures cannot be tied to a tree."), "",
         _mode_sentence(out), "",
         "## What the number is", "",
         f"At `{_git_head() or 'an unknown commit'}`: "
         f"**{n['got']}** points over **{n['scored']}** scored rows carrying "
         f"weight {n['weight']}, which is **{n['score']}** out of 100 "
         f"(100 x {n['got']} / {n['weight']}). Solus ahead {n['ahead']}, tie "
         f"{n['tie']}, another agent ahead {n['other']}.", "",
         _audited_line(out, _git_head()), "",
         "The points are the count that matters: a tie is half its weight, a "
         "row Solus leads is all of it, a row another agent leads is none. "
         "The percentage is derived from them, and it moves when the rows "
         "being counted move even if no point does.", "",
         "Reproduce the figures above, at the commit they are stamped with, "
         "with:", "",
         "    cd backend && python3 scripts/score_audit.py", "",
         "Run on any other tree, that same command answers a different "
         "question and prints a different number, and its output says which "
         "mode it ran in. A run with `--no-tests --no-prove` resolves markers "
         "and states only: it is not an audit, because a resolve-only pass "
         "proves nothing, so its figure is not comparable to the audited one "
         "here. A test-only change provably moves nothing either: the same "
         "machinery run on a tree and on that tree plus a test branch prints "
         "an identical line.", "",
         "The run that wrote this file resolved every row's claim against the "
         "tree, checked every \"this is missing\" claim for the absence it "
         "asserts, and ran the test a row names, one file at a time. The "
         "audited number from that run, which counts a row as not there when "
         f"its code is not on the tree, was **{s['score']}** over "
         f"{s['scored']} rows carrying weight {s['weight']}.", "",
         "When the audited number and the published number disagree, that is "
         "a finding and not a rounding: a row claims something this tree does "
         "not have, or a test it names fails here. Each such row is listed "
         "under \"Verdicts that moved\" with the reason the resolver gave, "
         "and it is fixed by changing the row or the tree, never by editing "
         "the figure.", "",
         "## The arithmetic", "",
         f"- {n['scored']} scored rows, total weight {n['weight']}, points "
         f"{n['got']} (a tie is half its weight, a row Solus leads is all of "
         f"it, a row another agent leads is none).",
         f"- {n['score']} = 100 x {n['got']} / {n['weight']}.",
         "- The row count moves only when a row's weight or verdict "
         "moves. Rows 11, 87, 102 and 112 went to weight 0 in eca2df45: "
         "the count is 104 rather than 108 and the figure 45.5 rather than "
         "44.7, with the points unchanged at 101.5. That is a re-score, "
         "not this audit's fix: the fix changes no row and no count. "
         "Commit 371ab375's message says the old audit produced the "
         "104-row count, and it did not.",
         f"- {n['behind']} behind rows carry a `missing=` marker, weight "
         f"{n['behind_w']}. Closing every one of them to a tie would add "
         f"+{n['delta']} points, from {n['score']} to {n['hyp']}.", "",
         "## Verdicts that moved, and what each rests on", ""]
    if out["moved"]:
        L += ["| Row | Feature | W | Was | Is | Why |", "|---|---|---|---|---|---|"]
        for m in out["moved"]:
            L.append(f"| {m['row']} | {m['feature']} | {m['w']} | "
                     f"{m['published']} | {m['audited']} | {m['why']} |")
    else:
        L.append("No row moved on this run.")
    L += ["", "## What each row's named test actually proves", "",
          f"{n['claimed']} rows carry a claim marker; {n['named']} of them "
          "name a test. The rest name no test at all, so nothing in the "
          "repository ties them to one.", ""]
    # the sentences below used to print whether or not the proofs ran, and a
    # --no-prove run wrote "0 of the 15 go red ... the proof is not skipped"
    # over a table that said "not run on this pass". A document that claims a
    # measurement it did not make is worse than one with a missing table, so
    # the claim is emitted only when there is a measurement behind it.
    if out.get("proofs"):
        L += ["A named test is evidence only if it fails when the code it "
              "covers is broken. Each row below ran green, then a literal "
              "from its own `code=` marker was broken in place, then the test "
              f"ran again, on the box this pass ran on: a red that depends on "
              "an optional package being installed is not reproducible by a "
              "reader who has not installed it, so a skipped test is not a "
              f"red. {n['proven']} of the {n['named']} go red. "
              f"{n['vacuous']} stay green with their own code broken and are "
              f"not evidence for their row. {n['unproven']} name no code "
              f"literal to break, and {n['red_base']} name a test that "
              "already fails here. "
              f"{n['skipped']} red only where every test the row names "
              "actually ran: a skipped test is not evidence either way, so "
              "those rows carry their counts and are not called proven here. "
              f"{n['uncollectable']} could not be broken without breaking "
              "the module's import, which is not proof either way, and the "
              "table below names each one and says what the break did. "
              "The proofs cost "
              f"{n['proof_seconds']} seconds of test time in total, which is "
              "why this command is slow and why the proof is not skipped.", ""]
    else:
        L += ["This pass did not run the proofs (`--no-prove`). The "
              "arithmetic above was computed from the table; no row's test was "
              "broken to see whether it goes red, so nothing here is evidence "
              "that any row's test can fail. The table below says so row by "
              "row rather than leaving it to this paragraph.", ""]
    L += ["| Row | Test the row names | What breaking its code did |",
          "|---|---|---|"]
    if out.get("proofs"):
        for k in sorted(out["proofs"], key=int):
            v = out["proofs"][k]
            L.append(f"| {k} | {', '.join(t.partition('::')[0] for t in v['tests'])} "
                     f"| {v['result']} - {v['detail']} |")
    else:
        L.append("| - | - | not run on this pass (--no-prove) |")
    L += ["", "## The rows still behind, with a machine-checked gap", "",
          f"{n['behind']} behind rows carry a `missing=` marker: the token "
          "whose appearance would close the gap. The audit checks that the "
          "token really is absent, so a row that claims a gap it does not "
          "have is caught.", "",
          "| Row | W | Gap, as a checkable token |", "|---|---|---|"]
    for b in behind:
        L.append(f"| {b['row']} | {b['w']} | `{b['token']}` - {b['feature']} |")
    if not behind:
        L.append("| - | - | nothing behind names a checkable token |")
    L += ["", "## Rows whose gap has closed and needs a re-score", "",
          f"{len(out.get('closed') or [])} rows carry a `missing=` marker "
          "naming a token that is now in the tree. They are not counted as "
          "gaps: the capability arrived. Until each is re-scored it keeps the "
          "verdict it was published with, which understates it.", "",
          "| Row | W | Feature | The token that is now there |",
          "|---|---|---|---|"]
    if out.get("closed"):
        for c in out["closed"]:
            L.append(f"| {c['row']} | {c['w']} | {c['feature']} | {c['why']} |")
    else:
        L.append("| - | - | nothing behind has closed its gap | - |")
    L += ["", "## Rows that claim nothing checkable", "",
          "These keep their published verdict. They are not evidence for the "
          "number; they are the part of it this command cannot stand behind. "
          "The last column says what would make the row checkable: a named "
          "artefact for a row that claims something, and nothing for a row "
          "whose cell already says the capability is absent (absence needs no "
          "marker; it is scored as behind).", "",
          "| Row | W | Verdict | What would make it checkable |",
          "|---|---|---|---|"]
    for u in sorted(out["unverified"], key=lambda x: int(x["row"])):
        L.append(f"| {u['row']} | {u['w']} | {u['verdict']} | {u['needs']} |")
    if out["doubts"]:
        L += ["", "## Rows whose cell and verdict disagree", "",
              "| Row | Verdict | The cell says |", "|---|---|---|"]
        for d in out["doubts"]:
            L.append(f"| {d['row']} | {d['verdict']} | {d['said']} |")
    return "\n".join(L) + "\n"


def _verify(text: str, nums: dict) -> list:
    """Re-read the rendered document and check its own arithmetic.

    Independent of how the text was built: the figures are parsed back out and
    recomputed, so a document that says one thing and a table that sums to
    another is refused instead of written.
    """
    bad = []

    def one(pat, what, cast=float):
        m = re.search(pat, text)
        if not m:
            bad.append(f"the document does not state {what}")
            return None
        try:
            return cast(m.group(1))
        except (TypeError, ValueError):
            bad.append(f"the document's {what} is not a number")
            return None

    points = one(r"\*\*(\d+(?:\.\d+)?)\*\* points over", "the points")
    score = one(r"which is \*\*(\d+(?:\.\d+)?)\*\* out of 100",
                "the score")
    scored = one(r"over \*\*(\d+)\*\* scored rows",
                 "the scored row count", int)
    weight = one(r"carrying weight (\d+), which is", "the total weight", int)
    ahead = one(r"Solus ahead (\d+)", "the rows Solus leads", int)
    tie = one(r"tie (\d+)", "the tied rows", int)
    other = one(r"another agent ahead (\d+)", "the rows behind", int)
    behind_n = one(r"(\d+) behind rows carry a `missing=` marker",
                   "the behind row count", int)
    behind_w = one(r"marker, weight (\d+)", "the behind weight", int)
    hyp = one(r"add \+[\d.]+ points, from [\d.]+ to (\d+(?:\.\d+)?)",
              "the closing figure")
    delta = one(r"add \+(\d+(?:\.\d+)?) points", "the closing delta")

    claim_m = re.search(r"(\d+) rows carry a claim marker; (\d+) of them "
                        r"name a test", text)
    proof_rows = re.findall(r"^\| \d+ \| tests/[^|]*\| ([a-z-]+) ",
                            text, re.M)
    if claim_m:
        c_claimed, c_named = int(claim_m.group(1)), int(claim_m.group(2))
        for got_n, want in ((c_claimed, nums.get("claimed")),
                            (c_named, nums.get("named"))):
            if want is not None and got_n != want:
                bad.append(f"the document says {got_n}, the run computed "
                           f"{want}")
        if c_named > c_claimed:
            bad.append(f"{c_named} rows name a test out of {c_claimed} "
                       "claimed rows")
        if proof_rows and len(proof_rows) != c_named:
            bad.append(f"the prose says {c_named} rows name a test and the "
                       f"table has {len(proof_rows)}")
        for word, key in (("proven", "proven"), ("vacuous", "vacuous"),
                          ("unproven", "unproven"),
                          ("red-baseline", "red_base"),
                          ("skipped", "skipped")):
            if proof_rows and proof_rows.count(word) != nums.get(key):
                bad.append(f"the table has {proof_rows.count(word)} {word} "
                           f"rows, the run computed {nums.get(key)}")

    closed_m = re.search(r"^(\d+) rows carry a `missing=` marker naming a "
                         r"token that is now in the tree", text, re.M)
    closed_rows = len(re.findall(r"^\| \d+ \| \d+ \| .+ \| .+now has", 
                                 text, re.M))
    if closed_m and int(closed_m.group(1)) != closed_rows:
        bad.append(f"the prose says {closed_m.group(1)} closed gaps and the "
                   f"table has {closed_rows}")

    rows_in_table = len(re.findall(r"^\| \d+ \| \d+ \| `", text, re.M))
    w_in_table = sum(int(x) for x in
                     re.findall(r"^\| \d+ \| (\d+) \| `", text, re.M))
    if behind_n is not None and rows_in_table != behind_n:
        bad.append(f"the prose says {behind_n} behind rows and the table has "
                   f"{rows_in_table}")
    if behind_w is not None and w_in_table != behind_w:
        bad.append(f"the prose says behind weight {behind_w} and the table "
                   f"sums to {w_in_table}")
    if None not in (ahead, tie, other, scored) and ahead + tie + other != scored:
        bad.append(f"{ahead} + {tie} + {other} is not the {scored} scored rows")
    if None not in (points, score, weight) and weight:
        derived = round(100.0 * points / weight, 1)
        if abs(derived - score) > 0.05:
            bad.append(f"100 x {points} / {weight} is {derived}, the document "
                       f"says {score}")
        if nums.get("got") is not None and abs(points - nums["got"]) > 0.001:
            bad.append(f"the document says {points} points, the run computed "
                       f"{nums['got']}")
    # a document with no weight at all cannot close anything: dividing by it
    # raised ZeroDivisionError instead of a sentence, which is a check that
    # stops the run with a traceback (20 Dec, #290)
    if None not in (score, weight, hyp, delta, behind_w) and weight:
        want = round(score + 0.5 * behind_w / weight * 100.0, 1)
        if abs(want - hyp) > 0.05:
            bad.append(f"closing every behind row comes to {want}, the "
                       f"document says {hyp}")
        if abs(round(hyp - score, 1) - delta) > 0.05:
            bad.append(f"the delta {delta} is not {hyp} - {score}")
    for k, v in (("score", score), ("scored", scored), ("weight", weight),
                 ("behind rows", behind_n), ("behind weight", behind_w)):
        if v is not None and nums.get({"behind rows": "behind",
                                       "behind weight": "behind_w"}.get(k, k)) \
                != v:
            bad.append(f"the document says {k} {v}, the run computed "
                       f"{nums.get(k)}")
    return bad


def _stamps():
    """scripts/stamps.py, loaded from beside this file.

    IT IS NOT A BARE IMPORT (12-20): `import stamps` resolves only when the
    process started in scripts/, which is false under pytest - the same reason
    docs_truth loads this module by path. One reading of "a generated line
    names a commit this tree has" for both instruments.
    """
    global _STAMPS
    if _STAMPS is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_stamps_for_score_audit",
            os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "stamps.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _STAMPS = mod
    return _STAMPS


def write_markdown(path: str, out: dict, rows: list,
                   lines_by_row: dict | None = None) -> list:
    """Write the audit document, or refuse and leave it alone.

    The prose is emitted by the generator, not kept in the file: the header
    sentences, the commit stamp and the "At <sha>" labels all come out of
    _render below. A hand edit to docs/SCORE-AUDIT.md is overwritten the next
    time this runs, so a correction belongs here, where it survives. That is
    not a style rule - the prose and the figures living in one file with no
    boundary is why a correct hand-edited version kept going red in a tree
    where the generator had already rewritten it.

    Returns the problems found. An empty list means the file was written: the
    document's own figures were parsed back out and recomputed, and a document
    whose numbers do not close is never written over the old one.
    """
    behind = _behind_with_markers(rows, lines_by_row or {}, out)
    nums = _numbers(out, behind)
    text = _render(out, rows, behind, nums)
    problems = _verify(text, nums)
    if problems:
        return problems
    # A STAMP IS A CLAIM THAT THE FIGURES CAN BE RECOMPUTED THERE (12-20): the
    # header named a commit this repository does not carry, so the claim was
    # unanswerable and read as provenance anyway. The rendered text is checked
    # before it is written, which catches the one way this can go wrong that
    # the figures cannot - a stamp pointing at a commit the tree does not have.
    bad = _stamps().problems(text)
    if bad:
        return [f"{b['detail']} (line {b['line']} of the document)"
                for b in bad]
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return []


if __name__ == "__main__":
    raise SystemExit(main())


def document_numbers(doc: str) -> dict:
    """Every figure COMPARISON.md states, computed from its own table.

    The numbers in that document were typed by a pass that ran once; the table
    below them is edited by every lane. So a sentence and the table drift
    apart, and nothing notices - the headline read 122.5 points while the table
    scored 121.5, and the marker count was a constant that recorded its own
    history rather than the file's. This derives them so a test can compare the
    sentence to the table instead of to another typed number.
    """
    rows = rows_of(doc)
    out = compute(rows, {r[0]: {"state": "backed"} for r in rows},
                  downgrade=False)
    if out.get("errors"):
        # a verdict this cannot read used to drop the row out of the
        # denominator here without a word: row 51 read "Behind" on 12-17 and the
        # weight fell 224 to 221, which made the score look BETTER by hiding a
        # gap. main() refuses to score for this reason; this function has to
        # refuse too, or the sentence tests read a figure nobody can trust.
        bad = "; ".join(f"row {e['row']} reads {e['verdict']!r}"
                        for e in out["errors"][:5])
        raise ValueError(f"refusing to compute figures from an unreadable "
                         f"verdict: {bad}")
    points = round(sum(r["w"] * r["points"] for r in out["rows"]), 1)
    tally = {"ahead": 0, "tie": 0, "other": 0, "nc": 0}
    for r in rows:
        try:
            p = points_of(r[VERDICT])
        except ValueError:
            p = None
        tally["ahead" if p == 1.0 else "tie" if p == 0.5 else
              "other" if p == 0.0 else "nc"] += 1
    weights = {0: 0, 1: 0, 2: 0, 3: 0}
    for r in rows:
        w = weight_of(r[FIT])
        if w in weights:
            weights[w] += 1
    # only a matrix row can carry a marker: a sentence that talks about
    # markers contains the literal too, and counting it made the file one
    # marker richer every time the sentence was written
    marked_lines = [l for l in doc.splitlines()
                    if "<!--claim:" in l and len(cells(l)) == COLS
                    and cells(l)[0].isdigit()]
    marked = {cells(l)[0] for l in marked_lines}
    markers = sum(l.count("<!--claim:") for l in marked_lines)
    # a row may carry more than one marker: each one is a separate claim, and
    # a stronger claim (this row was validated by a checkpoint) is not the
    # same sentence as a weaker one (this row never replays a call). So the
    # counts are reported rather than forced equal, and what is checked is
    # that every marker names a row that exists and sits on that row.
    table_ids = {r[0] for r in rows}
    named_rows, off_their_row = set(), []
    for l in marked_lines:
        here = cells(l)[0]
        for name in re.findall(r"<!--claim:\s*([A-Za-z0-9_]+)", l):
            m = re.match(r"row_(\d+)", name)
            if not m:
                off_their_row.append((name, here, "the name does not start "
                                                  "with row_<n>"))
                continue
            named_rows.add(m.group(1))
            if m.group(1) != here:
                off_their_row.append((name, here, "the name says row %s"
                                      % m.group(1)))
    orphan_markers = sorted(named_rows - table_ids)
    scored_ids = {r["row"] for r in out["rows"]
                  if r["w"] and r["points"] is not None}
    return {
        "points": points, "weight": out["weight"], "scored": out["scored"],
        "score": out["score"], "rows": len(rows), "tally": tally,
        "weights": weights, "markers": markers,
        "marker_rows": len(marked),
        "scored_with_marker": len(scored_ids & marked),
        "markers_on_unscored": len(marked - scored_ids),
        "orphan_markers": orphan_markers,
        "markers_off_their_row": off_their_row,
    }
