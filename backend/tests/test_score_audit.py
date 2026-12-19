"""The score audit's own tests: what a row's cell names, and how each kind
of claim is resolved against the tree.

The point of the command is that a row cannot be scored on a branch that is
not merged, so the resolver has to say "missing" for a file, a symbol, a
route or a config field the tree does not have, and "unverified" for a row
that names nothing at all. A wrong "missing" is as bad as a wrong "backed":
it downgrades a row for something that is there.
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pytest

import score_audit as A

# the audit copies the tree and runs real test files: a slow machine must
# not manufacture a red, so the whole file gets headroom rather than a cap
pytestmark = pytest.mark.timeout(300)


def test_a_cell_names_its_artefacts():
    n = A.named_in("browser.py + browser_ax.py: store.recall, /v1/memory/probe, "
                   "config: probe_enabled = True")
    assert "browser.py" in n["files"] and "browser_ax.py" in n["files"]
    assert ("store", "recall") in n["symbols"]
    assert "/v1/memory/probe" in n["routes"]
    assert ("probe_enabled", "True") in n["config"]


def test_a_file_extension_is_not_a_symbol():
    n = A.named_in("summ.py guards and store.recall")
    assert ("summ", "py") not in n["symbols"]
    assert ("store", "recall") in n["symbols"]


def test_a_missing_file_is_missing():
    a = A.audit_row("nonexistent_module_xyz.py does the work", {}, False)
    assert a["state"] == "missing"
    assert any("not in the tree" in m for m in a["missing"])


def test_a_present_file_is_present_and_not_called_proven():
    a = A.audit_row("store.py holds the schema", {}, False)
    # a file that exists is present, not proven: existence is weaker than
    # evidence that behaviour depends on the code (12-17)
    assert a["state"] == "present" and not a["missing"]


def test_a_missing_symbol_is_missing():
    a = A.audit_row("store.no_such_function_xyz does the work", {}, False)
    assert a["state"] == "missing"


def test_a_real_symbol_is_present():
    """A symbol the tree has is present. Behaviour needs a marker and a
    mutation; a name in prose proves only that the name is there."""
    a = A.audit_row("store.recall returns facts", {}, False)
    assert a["state"] == "present", a


def test_a_route_is_checked_against_appapi():
    ok = A.audit_row("the app answers /v1/memory/probe", {}, False)
    assert ok["state"] == "present"
    bad = A.audit_row("the app answers /v1/nothing_like_this_xyz", {}, False)
    assert bad["state"] == "missing"


def test_a_config_field_is_checked_against_config():
    ok = A.audit_row("config: probe_enabled = True", {}, False)
    assert ok["state"] == "present"
    bad = A.audit_row("config: no_such_field_xyz = True", {}, False)
    assert bad["state"] == "missing"


def test_a_row_that_names_nothing_is_unverified_not_missing():
    a = A.audit_row("it works well and the owner likes it", {}, False)
    assert a["state"] == "unverified" and not a["missing"]


def test_a_row_whose_cell_contradicts_its_verdict_is_listed_as_a_doubt():
    rows = [["89", "Credential pool", "One key per provider entry", "peers",
             "Unknown", "Solus ahead", "3 core.", "", "D"],
            ["10", "Something", "a full implementation here", "peers",
             "Unknown", "Tie", "2 useful.", "", "D"]]
    got = A.doubts(rows)
    assert [d["row"] for d in got] == ["89"]


def test_the_matrix_parses_and_one_stray_pipe_does_not_hide_a_row():
    text = open(A.DOC, encoding="utf-8").read()
    rows = A.rows_of(text)
    ids = {r[0] for r in rows}
    assert "48" in ids and "89" in ids      # both were unreadable once
    for r in rows:
        assert len(r) == 9


def test_a_claim_marker_is_the_rows_own_evidence():
    line = ('| 3 | Fragment stitching | burst merge | peers | Unknown | '
            'Solus ahead | 2 useful. | note | D <!--claim: row_3 | '
            'code=solus/config.py::burst_debounce --> |')
    marks = A.markers_of(line)
    assert marks and marks[0]["code"] == ["solus/config.py::burst_debounce"]
    a = A.audit_row("burst merge", {}, False, line)
    assert a["state"] == "backed", a


# a proof copies the tree and runs a test file twice, which is
# slow on purpose: the budget here is headroom, not a cap
@pytest.mark.timeout(300)
def test_every_artefact_a_marker_names_is_kept_and_checked():
    """A row may name three files and two tests. Keeping only the last one
    checked one of them and quietly dropped the rest, which is how a row
    whose code was gone read as backed."""
    line = ('| 3 | x | y | peers | Unknown | Solus ahead | 2 useful. | n | D '
            '<!--claim: row_3 | code=solus/llm.py::def chat | '
            'code=solus/nothing_xyz.py::nope | test=tests/test_risk.py | '
            'test=tests/test_nothing_xyz.py --> |')
    marks = A.markers_of(line)
    assert marks[0]["code"] == ["solus/llm.py::def chat",
                                "solus/nothing_xyz.py::nope"]
    assert marks[0]["test"] == ["tests/test_risk.py",
                                "tests/test_nothing_xyz.py"]
    a = A.audit_row("y", {}, False, line)
    assert a["state"] == "missing"
    assert any("nothing_xyz.py" in m for m in a["missing"]), a["missing"]
    assert any("test_nothing_xyz.py" in m for m in a["missing"]), a["missing"]


# a proof copies the tree and runs a test file twice, which is
# slow on purpose: the budget here is headroom, not a cap
@pytest.mark.timeout(300)
def test_a_green_test_that_ignores_the_rows_code_is_called_vacuous():
    """The proof is a mutation: break the literal the row names and the
    named test has to go red. A test that stays green with its own subject
    broken is not evidence, and the audit has to say so."""
    line = ('| 3 | x | y | peers | Unknown | Solus ahead | 2 useful. | n | D '
            '<!--claim: row_3 | code=solus/llm.py::def _turn_digest(turn: '
            'list) -> str: | test=tests/test_risk.py --> |')
    got = A.prove_row(A.markers_of(line), {})
    assert got["result"] == "vacuous", got
    assert "test_risk.py" in got["detail"]


# a proof copies the tree and runs a test file twice, which is
# slow on purpose: the budget here is headroom, not a cap
@pytest.mark.timeout(300)
def test_a_test_that_goes_red_when_its_code_is_broken_is_proven():
    line = ('| 48 | x | y | peers | Unknown | Tie | 2 useful. | n | D '
            '<!--claim: row_48 | code=solus/risk.py::def cannot_see(cmd: '
            'str, depth: int = 0) -> str: | test=tests/test_risk.py --> |')
    got = A.prove_row(A.markers_of(line), {})
    assert got["result"] == "proven", got
    assert "test_risk.py" in got["detail"]


def test_a_closed_gap_is_out_of_date_and_not_missing():
    """A `missing=` marker asserts an absence. Once the token is in the tree
    the row is out of date, not wrong, and it must not be counted as a gap:
    that read a closed gap as an open one and understated the score."""
    line = ('| 92 | x | y | peers | Unknown | Hermes ahead | 3 core. | n | D '
            '<!--claim: row_92 | missing=solus/llm.py::def chat --> |')
    a = A.audit_row("y", {}, False, line)
    assert a["state"] == "out-of-date", a
    assert a["missing"] == [], a["missing"]
    assert a["closed"] and "llm.py" in a["closed"][0]
    # a gap that is still open is the row being right about the absence
    line2 = ('| 92 | x | y | peers | Unknown | Hermes ahead | 3 core. | n | D '
             '<!--claim: row_92 | missing=solus/nothing_xyz.py::nope --> |')
    b = A.audit_row("y", {}, False, line2)
    # a missing= marker is an absence claim, not behaviour: the row says the
    # token is not here, and it is not, so it reads present. Only a
    # code=/stub=/frozen=/test= marker proves behaviour and reads backed.
    assert b["state"] == "present", b
    assert b["closed"] == []


# a proof copies the tree and runs a test file twice, which is
# slow on purpose: the budget here is headroom, not a cap
@pytest.mark.timeout(300)
def _tracked_sources(repo):
    """Every python file a proof could touch, by path, as bytes."""
    got = {}
    for base in ("backend/solus", "backend/scripts", "backend/tests"):
        for dirpath, _dirs, files in os.walk(os.path.join(repo, base)):
            for name in files:
                if name.endswith(".py"):
                    full = os.path.join(dirpath, name)
                    with open(full, "rb") as f:
                        got[full] = f.read()
    return got


def _child_groups(pid: int) -> set:
    """The process groups of pid's direct children, other than our own."""
    import os
    mine = os.getpgid(0)
    out = set()
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as fh:
                parts = fh.read().rsplit(b")", 1)[-1].split()
            if int(parts[1]) == pid and int(parts[2]) != mine:
                out.add(int(parts[2]))
        except (OSError, IndexError, ValueError):
            continue
    return out


def _group_members(groups: set) -> set:
    """Pids of the processes in these process groups."""
    out = set()
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as fh:
                parts = fh.read().rsplit(b")", 1)[-1].split()
            if int(parts[2]) in groups:
                out.add(int(name))
        except (OSError, IndexError, ValueError):
            continue
    return out


def _running(pids: set) -> set:
    """The ones still running: not gone, not a zombie waiting to be reaped."""
    out = set()
    for pid in pids:
        try:
            with open(f"/proc/{pid}/stat", "rb") as fh:
                if fh.read().rsplit(b")", 1)[-1].split()[0] != b"Z":
                    out.add(pid)
        except (OSError, IndexError):
            continue
    return out


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="reads /proc")
def test_a_terminated_audit_takes_its_test_run_with_it():
    """Input: the real audit, the way the score answer runs it (--json
    --no-tests, which still proves rows with a pytest per row), sent SIGTERM
    once it has a test run going - what the answer's cap and the agent's exit
    send. Pass: the audit exits on it and the pytest it started, which sits
    in a session of its own where the signal to the audit's group cannot
    reach it, is gone too. Before 12-19 that pytest was left running."""
    import signal
    import subprocess
    import time

    repo = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    p = subprocess.Popen([sys.executable, "scripts/score_audit.py", "--json",
                          "--no-tests"],
                         cwd=os.path.join(repo, "backend"),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    groups = set()
    try:
        deadline = time.time() + 120
        while not groups and time.time() < deadline and p.poll() is None:
            time.sleep(0.2)
            groups = _child_groups(p.pid)
        if not groups:
            pytest.skip("the audit finished or started no test run within "
                        "two minutes, so there was nothing to end")
        kids = _group_members(groups)
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(timeout=30)
        # a second, not five: a proof's pytest finishes a short file in a few
        # seconds on its own, and waiting that long would pass a leak
        deadline = time.time() + 1.0
        while _running(kids) and time.time() < deadline:
            time.sleep(0.02)
        assert not _running(kids), \
            f"its test run outlived it: {sorted(_running(kids))}"
        # it exited on the signal, through its finally blocks
        assert p.returncode == 128 + signal.SIGTERM, p.returncode
    finally:
        for pg in groups | {p.pid}:
            try:
                os.killpg(pg, signal.SIGKILL)
            except OSError:
                pass
        try:
            p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass


def test_a_killed_audit_leaves_every_source_file_byte_identical():
    """A proof breaks source code on purpose. The real tree must never be
    that code: a run killed with SIGKILL cannot run a finally, and every
    harness that caps a slow test will eventually send one. So the audit
    mutates a copy, and this reads every source file back to prove it.

    Byte comparison rather than git status, so it holds in a throwaway
    worktree, and over the whole tree rather than one file, because the run
    walks every row's literals: the failure this catches put _INTERPAUDITMUT
    and schedule_runsAUDITMUT on main twice.
    """
    import os
    import subprocess
    import sys
    import time

    repo = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    before = _tracked_sources(repo)
    p = subprocess.Popen([sys.executable, "scripts/score_audit.py"],
                         cwd=os.path.join(repo, "backend"),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    groups = set()
    try:
        # long enough to be inside a proof on any machine, short enough not
        # to wait for the whole run
        time.sleep(20)
        # ITS TEST RUN GOES TOO (12-19). The audit runs each test file in a
        # pytest of its own session, so killing the audit leaves that pytest
        # (and what it started) running for up to ten minutes after the suite
        # is over - a run was found holding one. Note the audit's children
        # before the kill; their groups are killed after it.
        groups = _child_groups(p.pid)
        p.kill()                      # SIGKILL: no finally, no atexit
    finally:
        p.wait(timeout=60)
        for pg in groups:
            try:
                os.killpg(pg, 9)
            except OSError:
                pass
    after = _tracked_sources(repo)
    changed = sorted(set(before) ^ set(after)) + \
        sorted(k for k in before if k in after and before[k] != after[k])
    assert not changed, ("a killed audit changed source in the working tree: "
                         + ", ".join(os.path.basename(c) for c in changed))


def test_a_marker_naming_code_that_is_not_there_is_missing():
    line = ('| 3 | x | y | peers | Unknown | Solus ahead | 2 useful. | n | D '
            '<!--claim: row_3 | code=solus/nothing_xyz.py::nope --> |')
    a = A.audit_row("y", {}, False, line)
    assert a["state"] == "missing"
    assert any("nothing_xyz.py" in m for m in a["missing"])


def test_a_marker_literal_must_be_in_the_file():
    line = ('| 3 | x | y | peers | Unknown | Solus ahead | 2 useful. | n | D '
            '<!--claim: row_3 | code=solus/llm.py::no_such_literal_xyz --> |')
    a = A.audit_row("y", {}, False, line)
    assert a["state"] == "missing"


def test_every_row_claimed_ahead_carries_its_own_marker():
    text = open(A.DOC, encoding="utf-8").read()
    lines = {}
    for line in text.splitlines():
        c = A.cells(line)
        if len(c) == 9 and c[0].isdigit():
            lines[c[0]] = line
    ahead = [c[0] for c in A.rows_of(text) if c[5] == "Solus ahead"]
    assert ahead, "no row claims a lead"
    for rid in ahead:
        assert A.markers_of(lines[rid]), f"row {rid} claims ahead with no marker"
        assert A.audit_row(
            A.cells(lines[rid])[2], {}, False, lines[rid])["state"] == "backed"


def test_an_unrecognised_verdict_stops_the_run():
    """A verdict this script cannot read used to be a silent skip, and a
    skipped row leaves the average: row 125's cell read "Level: ..." after a
    merge and a weight-3 row vanished from the count. It is an error now."""
    line = ('| # | Feature | Solus | Best other (evidence) | Instinct | '
            'Verdict | Fit for Solus | Gap and fix | Ev |\n'
            '| 125 | x | y | peers | Unknown | Level: both have it | '
            '3 core. | n | D |')
    rows = A.rows_of(line)
    assert rows, "the fixture line did not parse as a row"
    out = A.compute(rows, {"125": {"state": "backed"}}, downgrade=False)
    assert out["errors"], out
    assert out["errors"][0]["row"] == "125"
    assert "Level" in out["errors"][0]["verdict"]


def test_a_missing_marker_asserts_absence_and_goes_out_of_date_when_closed():
    """A behind row names the token whose appearance would close it. If the
    token is there the row is out of date, not missing: the capability
    arrived and the row needs a re-score, and counting it as missing put a
    closed gap back in the gap list and understated the score."""
    # a file that is genuinely absent: whatsapp.py used to be the example
    # here and stopped being absent on 12-16, which is this test's own point
    gone = ('| 92 | WhatsApp | no adapter | peers | Unknown | Hermes ahead | '
            '3 core. | note | D <!--claim: row_92 | '
            'missing=solus/nothing_xyz.py:: --> |')
    assert A.audit_row("no adapter", {}, False, gone)["state"] == "present"
    closed = ('| 48 | Shell risk | x | peers | Unknown | OpenHands ahead | '
              '3 core. | note | D <!--claim: row_48 | '
              'missing=solus/risk.py::_INTERP --> |')
    a = A.audit_row("x", {}, False, closed)
    assert a["state"] == "out-of-date"
    assert a["missing"] == []
    assert any("risk.py" in c for c in a["closed"])


def test_every_behind_row_is_in_the_gap_list_with_a_record():
    text = open(A.DOC, encoding="utf-8").read()
    rows, raw = A.rows_of(text), {}
    for line in text.splitlines():
        c = A.cells(line)
        if len(c) == 9 and c[0].isdigit():
            raw[c[0]] = line
    behind = [r[0] for r in rows
              if any("missing" in m for m in A.markers_of(raw[r[0]]))]
    gaps = A.gap_rows(rows, raw)
    assert sorted(g["row"] for g in gaps) == sorted(behind)
    for g in gaps:
        assert g["files"] and g["proof"], g["row"]
        assert g["size"] in ("S", "M", "L")
        assert g["lane"]
    order = [(-g["weight"], {"S": 0, "M": 1, "L": 2}[g["size"]]) for g in gaps]
    assert order == sorted(order)


# ---------- a gap list that sees branches ----------

def _git_repo(tmp_path):
    """A repo with main, one feature branch that adds a token, and one
    branch stacked on it."""
    import subprocess
    repo = str(tmp_path)
    def g(*a):
        subprocess.run(["git"] + list(a), cwd=repo, check=True,
                       capture_output=True, text=True)
    g("init", "-q", "-b", "main")
    g("config", "user.email", "t@example.com")
    g("config", "user.name", "t")
    p = tmp_path / "backend" / "solus"
    p.mkdir(parents=True)
    (p / "x.py").write_text("def f():\n    pass\n")
    g("add", "-A")
    g("commit", "-q", "-m", "start")
    g("checkout", "-q", "-b", "feat/key-pool")
    (p / "x.py").write_text("def f():\n    pass\n\ndef rotate():\n    pass\n")
    g("commit", "-qam", "key pool: rotate between interchangeable keys")
    g("checkout", "-q", "-b", "feat/key-pool-2")
    (p / "y.py").write_text("x = 1\n")
    g("add", "-A")
    g("commit", "-q", "-m", "follow on")
    g("checkout", "-q", "main")
    return repo


def test_a_branch_that_carries_the_marker_is_done_not_a_gap(tmp_path):
    repo = _git_repo(tmp_path)
    gaps = [{"row": "89", "feature": "Credential pool / multi-key rotation",
             "missing": "solus/x.py::def rotate"}]
    bm = A.branch_map(gaps, repo)
    assert bm["89"]["exact"] is True
    assert "feat/key-pool" in bm["89"]["branches"]
    assert bm["89"]["stacked"]["feat/key-pool-2"] == "feat/key-pool"


def test_a_branch_that_does_not_carry_the_marker_is_only_a_lead(tmp_path):
    repo = _git_repo(tmp_path)
    gaps = [{"row": "89", "feature": "Credential pool / multi-key rotation",
             "missing": "solus/x.py::def nonexistent"}]
    bm = A.branch_map(gaps, repo)
    assert bm["89"]["exact"] is False and bm["89"]["branches"] == []
    assert bm["89"]["leads"]


def test_a_commit_subject_naming_the_row_counts_as_done(tmp_path):
    import subprocess
    repo = _git_repo(tmp_path)
    subprocess.run(["git", "checkout", "-q", "-b", "fix/row-89"],
                   cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m",
                    "row 89: a key pool for one provider"], cwd=repo,
                   check=True, capture_output=True)
    bm = A.branch_map([{"row": "89", "feature": "Credential pool",
                        "missing": "solus/x.py::def nothing"}], repo)
    assert bm["89"]["exact"] is True
    assert "fix/row-89" in bm["89"]["branches"]


def test_the_list_splits_work_from_the_merge_queue():
    gaps = [{"row": "1", "done_on": [], "leads": [], "points": 0.5,
             "weight": 1, "size": "S", "feature": "a"},
            {"row": "2", "done_on": ["feat/x"], "stacked": {"feat/x": "main"},
             "leads": [], "points": 1.0, "weight": 2, "size": "M",
             "feature": "b"}]
    assert [g["row"] for g in A.open_gaps(gaps)] == ["1"]
    assert [g["row"] for g in A.merge_queue(gaps)] == ["2"]


def test_a_marker_that_names_only_a_file_is_answered_by_the_branch_having_it(
        tmp_path):
    """A row whose gap is a whole module (delivery.py, index.py) has no
    token to grep for: the branch that adds the file is the branch that
    built it, and that is the case that cost an agent a day on row 89's
    cousin, row 95."""
    import subprocess
    repo = _git_repo(tmp_path)
    subprocess.run(["git", "checkout", "-q", "feat/key-pool"],
                   cwd=repo, check=True, capture_output=True)
    p = tmp_path / "backend" / "solus" / "delivery.py"
    p.write_text("def send():\n    pass\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True,
                   capture_output=True)
    subprocess.run(["git", "commit", "-qm", "a delivery ledger"], cwd=repo,
                   check=True, capture_output=True)
    bm = A.branch_map([{"row": "95", "feature": "Durable outbound delivery",
                        "missing": "solus/delivery.py::"}], repo)
    assert bm["95"]["exact"] is True
    assert "feat/key-pool" in bm["95"]["branches"]


def test_a_file_that_names_the_row_is_flagged_before_anyone_starts(tmp_path):
    """`solus/redact.py` says "comparison row 52" while the gap list was
    still advertising row 52 as work. The file's own words are the cheapest
    reason to look."""
    p = tmp_path / "backend" / "solus"
    p.mkdir(parents=True)
    (p / "x.py").write_text("def f():\n    pass\n"
                            "# --- wider set (comparison row 52) ---\n")
    got = A.row_mentions([{"row": "52", "missing": "solus/x.py::PATTERNS"}],
                         str(tmp_path))
    assert "52" in got and "row 52" in got["52"]
    assert A.row_mentions([{"row": "53", "missing": "solus/x.py::P"}],
                          str(tmp_path)) == {}


def test_a_branch_name_names_the_row_without_its_marker():
    """origin/solus/reword-dedupe is row 15's work, and the row's marker
    token is not on that branch at all."""
    assert A._named_by("reword dedupe: one fact, one row, however he words it",
                       "Write-time dedupe of reworded repeats")
    assert A._named_by("solus/reword-dedupe",
                       "Write-time dedupe of reworded repeats")
    assert not A._named_by("fix(worker): stop lines read as English and name "
                           "their tool", "Tool count and breadth")
    assert not A._same_word("read", "breadth")
    assert A._same_word("fitting", "fit") and A._same_word("midturn", "turn")


def test_a_named_row_leaves_the_open_list_but_is_not_a_merge():
    gaps = [{"row": "15", "done_on": [], "named": [{"branch": "b",
                                                    "subject": "s"}],
             "leads": [], "weight": 3, "size": "M", "feature": "f",
             "points": 1.0}]
    assert A.open_gaps(gaps) == []
    assert A.merge_queue(gaps) == []
    assert [g["row"] for g in A.named_on_a_branch(gaps)] == ["15"]


# ---- the audit document is the tool's own output ----------------------

_MATRIX = (
    "| 1 | Feature one | built it | other | yes | Tie | 2 useful. | note "
    "| C <!--claim: row_1 \\| code=solus/store.py::superseded_by --> |\n"
    "| 2 | Feature two | absent | other | yes | Hermes ahead | 3 core. "
    "| note | C <!--claim: row_2 \\| missing=solus/kanban.py:: --> |\n"
    "| 3 | Feature three | ahead here | other | yes | Solus ahead | 1 minor. "
    "| note | C |\n")


def _out(text=_MATRIX):
    rows = A.rows_of(text)
    aud = {r[0]: {"state": "unverified", "missing": []} for r in rows}
    pub = A.compute(rows, aud, downgrade=False)
    return {"published": pub, "audited": pub, "moved": [], "unverified": [],
            "doubts": []}, rows


def _lines(text=_MATRIX):
    d = {}
    for line in text.splitlines():
        c = A.cells(line)
        if len(c) == A.COLS and c[0].isdigit():
            d[c[0]] = line
    return d


def test_the_audit_doc_names_the_commit_it_was_computed_at():
    """docs/SCORE-AUDIT.md is outside docs_truth's marker scope, because it
    carries no claim markers - its figures are derived and its header stamps
    the commit they were computed at. That stamp is the thing a reader needs:
    a figure without a commit cannot be checked, and a figure whose commit is
    old is a snapshot, not the current score. This is the guard for that file,
    so its coverage is earned rather than assumed."""
    path = os.path.join(os.path.dirname(__file__), "..", "..",
                        "docs", "SCORE-AUDIT.md")
    text = open(path, encoding="utf-8").read()
    head = text[:2500]
    shas = re.findall(r"\b[0-9a-f]{40}\b", head)
    assert shas, ("the audit doc names no commit in its header: a figure with "
                  "no commit attached cannot be checked by anyone")
    if "states no current score" in head:
        assert shas[0] in head, (
            "the doc says it states no current score but does not name the "
            "commit its figures belong to")
    else:
        assert re.search(r"At `%s`" % shas[0], text), (
            f"the doc states figures without labelling them as {shas[0]}'s")


def test_the_document_states_the_numbers_the_command_computes(tmp_path):
    out, rows = _out()
    path = str(tmp_path / "SCORE-AUDIT.md")
    assert A.write_markdown(path, out, rows, _lines()) == []
    text = open(path, encoding="utf-8").read()
    assert f"**{out['published']['score']}** out of 100" in text
    assert "Generated. Do not hand-edit" in text
    # the behind table comes from the markers, not from a list typed in
    assert "`solus/kanban.py::`" in text
    assert "`solus/store.py::superseded_by`" not in text


def test_a_document_whose_numbers_do_not_close_is_refused(tmp_path):
    out, rows = _out()
    path = str(tmp_path / "SCORE-AUDIT.md")
    open(path, "w", encoding="utf-8").write("the old document\n")
    real = A._verify
    A._verify = lambda text, nums: ["the delta is not the difference"]
    try:
        problems = A.write_markdown(path, out, rows, _lines())
    finally:
        A._verify = real
    assert problems == ["the delta is not the difference"]
    # refused means untouched, not half-written
    assert open(path, encoding="utf-8").read() == "the old document\n"


def test_a_wrong_closing_figure_is_caught_by_re_reading_the_document():
    out, rows = _out()
    behind = A._behind_with_markers(rows, _lines(), out)
    nums = A._numbers(out, behind)
    text = A._render(out, rows, behind, nums)
    assert A._verify(text, nums) == []
    bad = text.replace(f"add +{nums['delta']} points",
                       f"add +{round(nums['delta'] + 3, 1)} points")
    assert any("delta" in p or "comes to" in p for p in A._verify(bad, nums))


def test_a_tie_and_a_lead_are_worth_half_and_all_of_their_weight():
    out, _rows = _out()
    p = out["published"]
    assert p["scored"] == 3 and p["weight"] == 6
    assert p["score"] == round(100.0 * (1 + 0.5 * 2) / 6, 1)

def test_the_headline_agrees_with_the_table():
    """The headline is the only part most people read, and at 6c7fe32d it
    read 101.5 of 227 while the same document's table already scored 106.5
    of 225. Nothing failed for days, because nothing compared the two: the
    header is written by a full audit pass and every lane after that edits
    the table. So compare them here, where every run sees it."""
    path = os.path.join(os.path.dirname(__file__), "..", "..",
                        "docs", "COMPARISON.md")
    doc = open(path, encoding="utf-8").read()
    head = re.search(r"\*\*(\d+(?:\.\d+)?) points of a possible (\d+), "
                     r"across (\d+) scored rows\*\* \(score (\d+(?:\.\d+)?) "
                     r"out of 100", doc)
    assert head, "the headline line is missing or changed shape"
    rows = A.rows_of(doc)
    out = A.compute(rows, {r[0]: {"state": "backed"} for r in rows},
                    downgrade=False)
    points = round(sum(r["w"] * r["points"] for r in out["rows"]), 1)
    assert float(head.group(1)) == points, (
        f"headline says {head.group(1)} points, the table scores {points}")
    assert int(head.group(2)) == out["weight"], (
        f"headline says weight {head.group(2)}, the table carries "
        f"{out['weight']}")
    assert int(head.group(3)) == out["scored"], (
        f"headline says {head.group(3)} scored rows, the table has "
        f"{out['scored']}")
    want = out["score"]
    assert float(head.group(4)) == want, (
        f"headline says {head.group(4)} out of 100, the arithmetic gives "
        f"{want}")

# THE MARKER COUNT IS DERIVED, NOT TYPED (12-17). It was a constant whose own
# comment recorded its history - "went 40 to 38", "38 to 35", "38 to 39" - so
# it caught a marker being dropped by being out of date, and it was out of date:
# it said 53 while the file held 54, because the sentence that talks about
# markers contains the literal and was being counted as one. The number in the
# document is now the claim, and test_comparison_numbers.py compares it to the
# rows that carry a marker. This keeps the shape check: one marker per row, no
# marker on a row that does not exist.
def _marker_problems(doc: str) -> list:
    """Every way a claim marker can be attached to nothing.

    Kept as a function because a property check that cannot fail is worthless:
    test_the_marker_check_still_bites feeds it doctored documents and requires
    a problem from each one. The three failures it names are the three that
    happen - a marker on a line that is not a row, a marker naming a row the
    table does not have, and a marker sitting on a row other than the one it
    names - and they are separate because each one misleads differently.
    """
    n = A.document_numbers(doc)
    bad = []
    if n["markers"] <= 0:
        bad.append("no markers at all: the check is measuring nothing")
    if n["markers"] < n["marker_rows"]:
        bad.append(f"{n['markers']} markers on {n['marker_rows']} rows: a "
                   "marker was counted on a row it is not on")
    loose = doc.count("<!--claim:") - n["markers"]
    if loose:
        bad.append(f"{loose} marker comment(s) sit on a line that is not a "
                   "matrix row")
    if n["orphan_markers"]:
        bad.append(f"markers naming a row the table does not have: "
                   f"{n['orphan_markers']}")
    if n["markers_off_their_row"]:
        bad.append(f"markers sitting on a row they do not name: "
                   f"{n['markers_off_their_row']}")
    return bad


def test_every_marker_sits_on_a_matrix_row_and_names_that_row():
    """A row may carry more than one marker, and the counts are reported
    rather than forced equal.

    Two markers on one row are two claims - row 34 carries "the resume never
    replays a call" and "a checkpoint validated this row" - and the second is
    strictly stronger, so folding them together to keep markers == marker_rows
    would let the bookkeeping decide what the board may say. What has to hold
    is that every marker sits on a matrix row and names that same row: a marker
    on a line that is not a row is a claim attached to nothing, and one that
    names row 9 while sitting on row 12 is evidence filed against the wrong
    feature.
    """
    path = os.path.join(os.path.dirname(__file__), "..", "..",
                        "docs", "COMPARISON.md")
    doc = open(path, encoding="utf-8").read()
    assert _marker_problems(doc) == [], _marker_problems(doc)


def test_no_row_number_appears_twice_in_the_matrix():
    """A row number is only an identifier if it is unique where it is used.

    The document has a master agent list, the capability matrix and a port
    table, and all three used to key on the same bare number: "| 63 |" was
    on three lines, so an edit that matched the number rewrote the wrong
    table and turned a list entry into a scored row (row count 106 to 107,
    weight 225 to 226). The port table now keys on P1..Pn and the master
    list has its own shape, so the collision cannot happen; this test says
    so out loud and fails if a ninth-cell row ever repeats a number.
    """
    path = os.path.join(os.path.dirname(__file__), "..", "..",
                        "docs", "COMPARISON.md")
    rows = A.rows_of(open(path, encoding="utf-8").read())
    seen = [r[0] for r in rows]
    dupes = sorted({n for n in seen if seen.count(n) > 1})
    assert not dupes, f"row numbers scored twice: {dupes}"

def test_a_pending_mention_is_not_a_claim_the_tree_must_satisfy():
    """Row 63's cell records the spawn validator as pending at a gate.

    Naming a file that only exists on a branch is honest bookkeeping, not a
    claim about this tree. Before this, the audit read every filename in the
    cell and marked the row missing, so an honest pending note moved a row
    for a reason that had nothing to do with our capability.
    """
    cell = ("mcp.py holds the client. The spawn validator is pending at a "
            "gate in nosuchmodule_xyz.py and is not counted.")
    a = A.audit_row(cell, {}, False)
    assert a["state"] == "present", a
    # and a real claim in the same cell is still checked
    b = A.audit_row("mcp.py holds the client. It also has "
                    "nosuchmodule_xyz.py inside.", {}, False)
    assert b["state"] == "missing", b


def test_prove_row_ignores_a_poisoned_disk_cache(tmp_path, monkeypatch):
    """prove_row must not take a cached green for the mutated run.

    The measurement below pins run_test_file's switch; this pins the call
    site, where the switch is used. The row is built inside the test rather
    than borrowed from the document: a throwaway tree whose only test calls a
    function defined beside it, so breaking that function's def is known to
    red the test by construction and cannot drift out of biting. A disk cache
    is then poisoned to say the file passed at this head - what a baseline run
    writes - and the row is proved. If prove_row's mutated run reads the
    cache, it takes the green for code it just broke and the row comes back
    vacuous; with the call site right the row is proven. Deleting the
    `disk=False` argument is exactly the regression this catches.
    """
    tree = tmp_path / "tree"
    tests = tree / "backend" / "tests"
    tests.mkdir(parents=True)
    probe = ("def zz_marker():\n    return 1\n\n\n"
             "def test_zz():\n    assert zz_marker() == 1\n")
    (tests / "test_zz_probe.py").write_text(probe, encoding="utf-8")

    saved = (A.REPO, A.BACKEND, A._PROOF_ROOT, A._TEST_CACHE_FILE)
    A.REPO = str(tree)
    A.BACKEND = str(tree / "backend")
    A._PROOF_ROOT = None
    try:
        root = A.proof_root()
        rel = "tests/test_zz_probe.py"
        cache_file = tmp_path / "poison.json"
        cache_file.write_text(json.dumps({
            "head": A._git_head(),
            "rows": {str((root, rel)): [True, ""]},
        }), encoding="utf-8")
        A._TEST_CACHE_FILE = str(cache_file)
        marks = [{"test": [rel], "code": [f"{rel}::def zz_marker"]}]
        rec = A.prove_row(marks, {})
        assert rec["result"] == "proven", (
            "prove_row read the shared cache for the run against broken code: "
            f"{rec['result']} - {rec['detail'][:120]}")
    finally:
        A.drop_proof_root()
        A.REPO, A.BACKEND, A._PROOF_ROOT, A._TEST_CACHE_FILE = saved


def test_a_proof_never_reads_the_shared_test_cache(tmp_path, monkeypatch):
    """The proof run against broken code must not consult --test-cache.

    Measured, not read off the source: a tree whose only test fails, and a
    disk cache that says it passed. With the cache on, the cached green
    answers and the file looks fine; with it off - which is what a proof
    uses - the same call runs the file and sees it fail. The cache is keyed
    by commit and file, not by what the file now says, so a green baseline
    cached from the same commit would otherwise answer for the mutation and
    every row would come back vacuous.
    """
    root = tmp_path / "tree"
    tests = root / "backend" / "tests"
    tests.mkdir(parents=True)
    (tests / "test_always_red.py").write_text(
        "def test_red():\n    assert 1 == 2\n", encoding="utf-8")
    rel = "tests/test_always_red.py"
    cache_file = tmp_path / "cache.json"
    cache_file.write_text(json.dumps({
        "head": A._git_head(),
        "rows": {str((str(root), rel)): [True, ""]},
    }), encoding="utf-8")
    monkeypatch.setattr(A, "_TEST_CACHE_FILE", str(cache_file))
    assert A.run_test_file(rel, {}, str(root), disk=True)[0] is True, (
        "the fixture is wrong: the disk cache did not answer for the file")
    ok, why = A.run_test_file(rel, {}, str(root), disk=False)
    assert ok is False, (
        "a proof read the shared test cache and took a cached green for a "
        "file that fails: every proof row would come back vacuous")
    assert "fails here" in why or "failed" in why, why


def test_the_matrix_keeps_its_rows_and_its_weight():
    """A row that loses its cells leaves the denominator silently.

    Row 78 lost five of its nine cells on 12-17 to a text replacement that ran
    across the separators. The row stopped parsing, so the table lost a weight-1
    Tie: 130 rows became 129 and weight 225 became 224 - and the headline guard
    blessed it, because that guard recomputes the table from whatever parses and
    compares the headline to that. Both sides moved together, so nothing failed.
    These two constants are the part that does not move.
    """
    path = os.path.join(os.path.dirname(__file__), "..", "..", "docs",
                        "COMPARISON.md")
    doc = open(path, encoding="utf-8").read()
    rows = A.rows_of(doc)
    out = A.compute(rows, {r[0]: {"state": "backed"} for r in rows},
                    downgrade=False)
    # 131 -> 132 on 12-17: row 51 split into detection (51) and wrapping (132),
    # weight 3 divided 2 and 1, so the row count moves and the weight does not.
    # 132 -> 140 on 12-18: eight decision and defect rows (133-140), every one
    # of them weight 0, so the count moves and the weight does not - which is
    # why the constant below stayed at 224.
    # 140 -> 143 on 12-19: the peer currency check added rows 141-143 (what
    # Hermes 1.0 and nanobot 0.5 shipped), weight 2, 1 and 2, so 224 -> 229.
    # 143 -> 144 the same day: row 144 from the OpenMausBot re-read, weight 2.
    assert len(rows) == 144, (
        f"the matrix parses {len(rows)} rows, 144 expected: a row that loses "
        "cells leaves the denominator without anything else noticing")
    # 227 -> 224 on 12-17: row 62 (tool count and breadth) went to weight 0 by
    # the owner's ruling, so a weight-3 row left the denominator. A re-score,
    # not a silent edit, so it is dated here and in the weight distribution.
    assert out["weight"] == 231, (
        f"the matrix carries weight {out['weight']}, 231 expected")


def test_every_row_in_the_gap_list_is_a_matrix_row():
    """The gap list names rows by number; a number with no row is a claim that
    the matrix no longer scores, and one with no row is how a row can go
    missing from both places at once."""
    path = os.path.join(os.path.dirname(__file__), "..", "..", "docs",
                        "COMPARISON.md")
    doc = open(path, encoding="utf-8").read()
    matrix = {r[0] for r in A.rows_of(doc)}
    listed = set()
    for line in doc.splitlines():
        m = re.match(r"^\| (\d+) [A-Z][^|]*\|", line)
        if m and len(line.split(" | ")) < 9:
            listed.add(m.group(1))
    assert listed, "no gap-list rows found: the check is measuring nothing"
    missing = sorted(listed - matrix, key=int)
    assert not missing, (
        f"gap list names rows the matrix does not score: {missing}")


def test_every_matrix_row_has_nine_cells():
    """A matrix row that gains or loses a cell changed shape silently.

    Measured with the tool's own parser (A.cells), not a raw count of pipes: a
    marker carrying two or three code= entries contains escaped separators, and
    a raw split reads those as cell boundaries - which is how row 70 was called
    malformed at 13 pipes when it had nine cells all along. Only the block under
    the matrix heading is checked, so the peer and gap tables are left alone.
    """
    path = os.path.join(os.path.dirname(__file__), "..", "..", "docs",
                        "COMPARISON.md")
    doc = open(path, encoding="utf-8").read()
    block, inside = [], False
    for line in doc.splitlines():
        if line.startswith("## "):
            inside = line.strip().lower() == "## matrix"
            continue
        if inside:
            block.append(line)
    assert block, "no matrix block found: the check is measuring nothing"
    bad = []
    for line in block:
        m = re.match(r"^\| (\d+) \|", line)
        if not m:
            continue
        n = len(A.cells(line))
        if n != 9:
            bad.append((m.group(1), n))
    assert not bad, f"matrix rows that are not nine cells: {bad}"


def test_a_marker_literal_may_contain_an_arrow():
    """A marker can name a Python signature, so its literal can contain `->`.

    The claim body used to stop at the first `>`, so such a marker parsed as
    no marker at all and the row came back as "no code= marker: the row names
    no mechanism to find" - a parser limit reported as a bad row. No marker
    may be silently dropped by a character class (gate 3, 12-17).
    """
    line = ("| 1 | f | x | y | z | Tie | 1 minor. | n | "
            "<!--claim: row_1 \\| code=solus/agent.py::def f(self) -> str: "
            "\\| test=tests/test_x.py --> |")
    got = A.markers_of(line)
    assert got, "a marker with an arrow in its literal parsed as no marker"
    assert got[0]["code"] == ["solus/agent.py::def f(self) -> str:"], got
    assert got[0]["test"] == ["tests/test_x.py"], got


def test_the_per_row_view_prints_the_line_the_proof_broke():
    """`broken` is what makes a proof followable: the line the mutation hit.

    A field nothing reads is worse than no field, because it looks
    implemented (gate 3, 12-17).
    """
    import row_evidence as R
    rec = {"row": "1", "feature": "f", "mechanism": "m",
           "code": [("solus/agent.py", "def f(self) -> str:", ["at line 9"])],
           "tests": ["tests/test_x.py"],
           "proof": {"result": "proven", "detail": "broke it",
                     "broken": ["solus/agent.py:9: async def f(self) -> str:"]}}
    out = []
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        R.show(rec)
    out = buf.getvalue()
    assert "broke solus/agent.py:9" in out, out


# ---------- the second mutation mode ----------

def test_freeze_changes_the_value_and_leaves_the_name():
    """A rename cannot break a value, so constants need a freeze.

    `verify_step = 0` is load-bearing by value: renaming it leaves the code
    running, freezing it reds tests/test_worker_verify.py. The sentinel has
    to keep the shape or the file stops parsing, which would be a syntax
    failure rather than the behaviour the row claims.
    """
    assert A._freeze("x = 0") == "x = 1"
    assert A._freeze("n = 7") == "n = 0"
    assert A._freeze('s = "abc"') == 's = ""'
    assert A._freeze("b = True") == "b = False"
    assert A._freeze("xs = [1, 2]") == "xs = []"
    assert A._freeze("f = 1.5") == "f = 0.0"
    # a literal with no value it can change says so instead of guessing
    assert A._freeze("def f(a, b)") is None
    assert A._freeze("no assignment here") is None


@pytest.mark.timeout(120)
def test_a_frozen_marker_proves_what_a_rename_cannot():
    """The case that found the gap: rename vacuous, freeze proven."""
    lit = "solus/agent.py::verify_step = 0          # last step that verified it"
    test = "tests/test_worker_verify.py"
    frozen = A.prove_row([{"frozen": [lit], "test": [test]}], {})
    renamed = A.prove_row([{"code": [lit], "test": [test]}], {})
    assert frozen["result"] == "proven", frozen
    assert renamed["result"] == "vacuous", renamed


def test_a_file_that_does_not_collect_is_not_a_failed_test():
    """An ImportError is not evidence that behaviour changed.

    Gate 6 found two rows "proven" by a collection error: the mutation made
    the module unimportable, pytest exited 2 with zero tests run, and the
    prover counted the red as the mutation being caught. A file that does not
    collect proves nothing, so it has its own result and is never "proven".
    """
    rec = A.prove_row([{"code": ["solus/carddisplay.py::sanitize_command_for_display"],
                        "test": ["tests/test_carddisplay.py"]}], {})
    assert rec["result"] == "uncollectable", rec
    assert "no test ran" in rec["detail"] or "uncollectable" in rec["detail"], rec

def test_the_marker_check_still_bites():
    """The multi-marker change loosened markers == marker_rows, so the point
    of this test is that the loosening did not turn the check into one that
    cannot fail. Each doctored document below is one of the three real ways a
    marker ends up attached to nothing, and each must produce a problem."""
    path = os.path.join(os.path.dirname(__file__), "..", "..",
                        "docs", "COMPARISON.md")
    doc = open(path, encoding="utf-8").read()
    assert _marker_problems(doc) == [], "the real document already fails"
    # 1. a marker on a line that is not a matrix row
    first = doc.splitlines()[0]
    loose = doc.replace(first, first + "\n<!--claim: row_5 \\| "
                        "code=solus/x.py::y -->", 1)
    assert "not a matrix row" in " ".join(_marker_problems(loose)), (
        _marker_problems(loose))
    # 2. a marker naming a row the table does not have
    orphan = doc.replace("<!--claim: row_34_no_replay",
                         "<!--claim: row_999_no_replay", 1)
    assert any("does not have" in p for p in _marker_problems(orphan)), (
        _marker_problems(orphan))
    # 3. a marker sitting on a row other than the one it names
    moved = doc.replace("<!--claim: row_34_no_replay",
                        "<!--claim: row_12_no_replay", 1)
    assert any("they do not name" in p for p in _marker_problems(moved)), (
        _marker_problems(moved))


def test_a_row_whose_tests_skipped_is_never_called_proven():
    """A skipped test is neither a red nor a green, so a row with skips cannot
    be proven on the box that saw them. Row 63 was called proven on a box where
    ten of its fifteen tests skipped; without the mcp SDK the same mutation
    leaves the file green, so the word carried a condition nobody could see."""
    import score_audit as sa
    reds = [("def _storage_class():", "solus/mcp_auth.py",
             "tests/test_mcp_oauth.py")]
    got = sa._skip_cell(reds, 10, 5)
    assert got is not None
    verdict, detail = got
    assert verdict == "skipped", verdict
    assert "10" in detail and "5 passed" in detail and "10 skipped" in detail
    assert "proven" not in verdict
    # a row with no skips keeps the old verdict, whatever its reds
    assert sa._skip_cell(reds, 0, 15) is None


def test_edit_row_keeps_the_claim_comment_that_cells_strips():
    """Rebuilding a row from rows_of drops its marker; edit_row does not."""
    import score_audit as A
    text = open(A.DOC, encoding="utf-8").read()
    line = next(l for l in text.splitlines()
                if len(A.cells(l)) == A.COLS and A.cells(l)[0] == "39"
                and "<!--claim: row_39" in l)
    old = A.cells(line)
    # the naive rebuild every lane reaches for first
    naive = "| " + " | ".join(c.replace("|", "\\|") for c in old) + " |"
    assert A.markers_of(naive) == [], "cells no longer strips the claim comment"
    assert A.markers_of(line), "row 39 is supposed to carry a marker"

    new = list(old)
    new[7] = "rewritten evidence cell with no line numbers"
    out = A.edit_row(text, "39", new)
    fixed = next(l for l in out.splitlines()
                 if len(A.cells(l)) == A.COLS and A.cells(l)[0] == "39"
                 and "<!--claim: row_39" in l)
    assert A.markers_of(fixed) == A.markers_of(line)
    assert A.cells(fixed)[7] == "rewritten evidence cell with no line numbers"


def test_edit_row_refuses_a_cell_count_that_is_not_the_table():
    import score_audit as A
    text = open(A.DOC, encoding="utf-8").read()
    try:
        A.edit_row(text, "39", ["39", "title"])
    except ValueError as e:
        assert "cells" in str(e)
    else:
        raise AssertionError("a short row was accepted")


def _row_with_a_test():
    return ("| 99 | Feature | the thing works | peer | Unknown | Tie | "
            "2 useful. | gap | D <!--claim: row_99 | "
            "test=tests/test_core.py --> |")


def test_a_red_on_main_too_does_not_downgrade_the_row(monkeypatch):
    """Measured 12-17: tests/test_core.py carried five failures on clean main
    and the audit moved rows 23 and 43 - two points - on a tree that caused
    none of them. A row whose proof file is red in both trees is unproven, not
    missing, and moving it charges this tree for somebody else's red."""
    import score_audit as A
    monkeypatch.setattr(A, "main_worktree", lambda: "/tmp/score-audit-main-x")
    monkeypatch.setattr(A, "run_test_file",
                        lambda rel, cache, root=None, disk=True, counts=None:
                        (False, f"{rel} fails here: 5 failed, 157 passed"))
    got = A.audit_row("the thing works", {}, True, _row_with_a_test())
    assert got["state"] != "missing", got
    assert got["missing"] == [], got
    assert got["inherited"], got


def test_a_red_this_tree_caused_still_moves_the_row(monkeypatch):
    """The other half: when the same file is green on main, the red is this
    tree's and the row must move. Without this the fix would excuse every
    red."""
    import score_audit as A
    monkeypatch.setattr(A, "main_worktree", lambda: "/tmp/score-audit-main-x")
    monkeypatch.setattr(A, "run_test_file",
                        lambda rel, cache, root=None, disk=True, counts=None:
                        (root is not None, f"{rel} fails here: 1 failed"))
    got = A.audit_row("the thing works", {}, True, _row_with_a_test())
    assert got["state"] == "missing", got
    assert not got["inherited"], got


def test_edit_row_carries_every_marker_on_a_row(monkeypatch):
    """Row 34 carries two markers and edit_row carried only the first, so the
    guard refused every edit to that row and the row could not be edited by the
    one tool meant to edit it."""
    import score_audit as A
    line = ("| 7 | F | solus/x.py | peer | Unknown | Tie | 2 useful. | gap | D "
            "<!--claim: row_7 | code=solus/x.py::def f | test=tests/test_a.py --> "
            "<!--claim: row_7 | code=solus/y.py::def g | test=tests/test_b.py --> |")
    got = A.edit_row(line, "7", A.cells(line)[:8] + ["2 useful."])
    assert len(A.markers_of(got)) == 2, A.markers_of(got)
    assert len(A.cells(got)) == 9, A.cells(got)


def test_a_pytest_that_rejects_its_own_invocation_is_not_a_red(monkeypatch):
    """Exit 4 is a usage error: pytest ran no test at all.

    Measured on this box 12-17: the venv had no pytest-timeout, so the
    prover's --timeout=180 made pytest exit 4 with an empty stdout, and
    prove_row answered "red-baseline ... fails here: " with an empty reason
    for every row it looked at. A prover that reads a broken invocation as a
    red is the same defect as a guard that calls a fine file broken, so exit 4
    gets its own result and no verdict.
    """
    class _Done:
        returncode = 4
        stdout = "error: unrecognized arguments: --timeout=180\n"
        stderr = ""

    class _DoneProc(_Done):
        """The prover's own shape since it runs pytest in a process group of
        its own (12-19): Popen and communicate, not subprocess.run. Patching
        only run stopped faking the test run at all, so this case ran the real
        pytest and read its green as the answer."""
        pid = 0

        def __init__(self, args, *a, **k):
            self.args = args

        def communicate(self, timeout=None):
            return self.stdout, None

    monkeypatch.setattr(A.subprocess, "run", lambda *a, **k: _Done())
    monkeypatch.setattr(A.subprocess, "Popen", _DoneProc)
    ok, why = A.run_test_file("tests/test_toolsets.py", {}, disk=False)
    assert ok is False, why
    assert A.CANNOT_RUN in why and "exit 4" in why, why
    rec = A.prove_row([{"code": ["solus/tools.py::def filter_tools"],
                        "test": ["tests/test_toolsets.py"]}], {})
    assert rec["result"] == "could-not-run", rec
    assert "could not run" in rec["detail"], rec


def test_a_peers_path_is_not_a_claim_about_this_tree():
    """A file token inside a peer's sentence is theirs, not a claim of ours.

    Rows 63 and 96 were read as "not in integ" because a Solus cell quoted a
    peer's file: hermes_cli/mcp_security.py in row 63 and
    gateway/platforms/base.py in row 96 are real Hermes files and neither is in
    this tree. The same defect as a peer's filename written into a Solus cell,
    from the other side, so the reading rule is pinned here.
    """
    n = A.named_in("Wraps Hermes gateway/platforms/base.py in one place")
    assert "base.py" not in n["files"], n
    n = A.named_in("Hermes hermes_cli/mcp_security.py guards the gate")
    assert "mcp_security.py" not in n["files"], n
    # a file of ours stays ours even when the same sentence names a peer
    n = A.named_in("Hermes reads base.py; our own threatscan.py holds the table")
    assert "threatscan.py" in n["files"], n
    # and a path of ours is never dropped for its folder
    n = A.named_in("solus/threatscan.py holds the pattern table")
    assert "threatscan.py" in n["files"], n


def test_a_stub_keeps_a_wrapped_signature_and_replaces_only_the_body():
    """A signature that spans lines is not a line to replace (12-18).

    _stub wrote its raise on the signature's continuation line, so the module
    stopped parsing and every named test failed at collection: the row was
    reported uncollectable rather than red, and the board understated itself.
    Row 18's _rank_recall is that shape.
    """
    src = ("def outer():\n"
           "    return 1\n"
           "\n"
           "\n"
           "class K:\n"
           "    def f(self, a: int,\n"
           "          b: int,\n"
           "          c: int) -> int:\n"
           "        return a + b + c\n")
    got = A._stub(src, "def f(self, a: int,")
    assert got is not None
    compile(got, "<mutated>", "exec")
    assert "def f(self, a: int,\n" in got
    assert "          c: int) -> int:" in got
    assert 'raise AssertionError("mutated")' in got


def test_a_marker_kind_the_prover_does_not_know_is_refused():
    """One word for the value mode, and a wrong one fails loudly (12-18).

    The prover reads frozen= and docs_truth accepts frozen=; a marker written
    freeze= was silently ignored by the prover, which then proved the row from
    whichever other literals it did understand. A kind nobody reads must be an
    error, not a quiet subtraction.
    """
    marks = [{"freeze": ["solus/store.py::RECALL_LANE_SHARE = True"],
              "test": ["tests/test_recall_rank.py"]}]
    rec = A.prove_row(marks, {})
    assert rec["result"] == "unproven", rec
    assert "freeze" in rec["detail"] and "frozen" in rec["detail"], rec


def _anchor_tree(tmp_path, monkeypatch):
    """A one-file tree the resolver reads instead of the repo."""
    (tmp_path / "solus").mkdir()
    (tmp_path / "solus" / "m.py").write_text(
        "CAP = 5\n"
        "\n"
        "\n"
        "class Pool:\n"
        "    async def compact(self, msgs: list, win: int,\n"
        "                      *, capped: bool = False) -> list:\n"
        "        return msgs\n", encoding="utf-8")
    monkeypatch.setattr(A, "REPO", str(tmp_path))
    monkeypatch.setattr(A, "BACKEND", str(tmp_path / "backend"))


def test_a_moved_anchor_reads_changed_and_a_gone_one_missing(
        tmp_path, monkeypatch):
    """Row 135: a literal that grew a tail is not a vanished thing (12-19).

    Row 2's marker held the full signature of compact_midturn; a patch added a
    keyword-only parameter and the audit said the file did not contain it,
    while the function stood in the file. A reader must tell "signature
    changed" from "gone" without opening the file, so a miss whose symbol is
    still there says CHANGED with what was expected and what is there, and
    only a symbol that is really gone says MISSING. Both still fail: the
    marker no longer names what is in the file.
    """
    _anchor_tree(tmp_path, monkeypatch)
    for kind in ("code", "stub", "frozen"):
        moved = {kind: ["solus/m.py::async def compact(self, msgs: list, "
                        "win: int) -> list:"]}
        bad, closed, _ = A.resolve_marker(moved, {}, False)
        assert len(bad) == 1 and not closed, (kind, bad)
        assert "CHANGED" in bad[0] and "MISSING" not in bad[0], bad[0]
        assert "win: int) -> list:" in bad[0], bad[0]           # expected
        assert "capped: bool = False" in bad[0], bad[0]         # found

        gone = {kind: ["solus/m.py::def vanished(self, x):"]}
        bad, _, _ = A.resolve_marker(gone, {}, False)
        assert len(bad) == 1, (kind, bad)
        assert "MISSING" in bad[0] and "CHANGED" not in bad[0], bad[0]
        assert "def vanished(self, x):" in bad[0], bad[0]

    # a statement anchors on the name it assigns: a moved value is CHANGED
    bad, _, _ = A.resolve_marker({"code": ["solus/m.py::CAP = 3"]}, {}, False)
    assert "CHANGED" in bad[0] and "CAP = 5" in bad[0], bad[0]
    # a sentence has no symbol apart from itself: a miss on it is MISSING
    bad, _, _ = A.resolve_marker(
        {"code": ["solus/m.py::the pool was compacted"]}, {}, False)
    assert "MISSING" in bad[0] and "CHANGED" not in bad[0], bad[0]
    # and a literal that is there is still no complaint at all
    bad, _, _ = A.resolve_marker(
        {"code": ["solus/m.py::async def compact("]}, {}, False)
    assert bad == []


def test_the_companion_count_finds_literals_anchored_to_text():
    """Row 135's companion measure: how many literals carry a parameter list
    or a whole statement, so break on a signature change while the symbol
    stands. `def name(` is anchored to the symbol; anything past it is text.
    """
    assert not A.text_anchored("def compact(")
    assert not A.text_anchored("async def compact")
    assert not A.text_anchored("superseded_by")
    assert A.text_anchored("async def compact(self, msgs: list) -> list:")
    assert A.text_anchored("CAP = 3")
    line = ("| 7 | x | y | peers | Unknown | Solus ahead | 2 useful. | n | D "
            "<!--claim: row_7 \\| code=solus/m.py::def a( "
            "\\| stub=solus/m.py::def b(self, x: int) -> int: "
            "\\| test=tests/t.py::test_a --> |")
    n, total, rows = A.anchor_counts(line)
    assert (n, total, rows) == (1, 2, ["7"])


def test_the_completion_sentence_counts_the_rows_that_say_not_built():
    """The sentence said "none of the N says the thing is not built" whatever
    the table held; with missing= rows on the board that was false (12-19)."""
    text = open(A.DOC, encoding="utf-8").read()
    rows, raw = A.rows_of(text), {}
    for line in text.splitlines():
        c = A.cells(line)
        if len(c) == A.COLS and c[0].isdigit():
            raw[c[0]] = line
    counts = A.completion(rows, raw)
    line = A.completion_sentence(rows, raw, at="abc1234")
    if counts["not_built"]:
        assert f"and {counts['not_built']} of the {counts['considered']} say" \
            in line, line
    else:
        assert f"and none of the {counts['considered']} say" in line, line


# ---- a row that cannot be read -----------------------------------------
#
# A ROW WITH THE WRONG NUMBER OF CELLS LEFT THE MATRIX QUIETLY (12-19). rows_of
# kept only lines whose cell count was exactly COLS, so row 57 left with eight
# cells and row 144 with ten - 144's claim marker had lost its opener and
# become a visible cell - and both took their weight out of the denominator
# with no line saying so. Same class as a verdict points_of cannot read.

_HEAD = ("| # | Feature | Solus | Best other (evidence) | Instinct | "
         "Verdict | Fit for Solus | Gap and fix | Ev |")


def test_a_row_with_the_wrong_number_of_cells_stops_the_run():
    short = "| 57 | x | y | z | w | Tie | 0 not relevant | gap |"
    with pytest.raises(ValueError) as e:
        A.rows_of("\n".join([_HEAD, "|---|---|---|---|---|---|---|---|---|", short]))
    assert "row 57" in str(e.value)
    assert "8 cells where the matrix has 9" in str(e.value)


def test_a_long_row_stops_the_run_too():
    long = "| 144 | x | y | missing=solus/tools.py::def f( --> | z | w | " \
           "peer ahead | 2 useful | gap | R |"
    with pytest.raises(ValueError) as e:
        A.rows_of("\n".join([_HEAD, long]))
    assert "row 144" in str(e.value) and "10 cells" in str(e.value)


def test_a_table_that_is_not_the_matrix_is_left_alone():
    # the document has other tables whose first cell is a number; they are not
    # the board and must not stop a pass
    other = "| 1 | babyclaw | various | small | read | note only |"
    got = A.rows_of("\n".join(["| # | Agent | Repo | What it is | Depth | Note |",
                               "|---|---|---|---|---|---|", other]))
    assert got == []


def test_a_row_with_nine_cells_parses():
    ok = "| 57 | x | y | z | w | Tie | 0 not relevant | gap | D |"
    got = A.rows_of("\n".join([_HEAD, ok]))
    assert len(got) == 1 and got[0][0] == "57"
# ---- a verdict the script cannot read ----------------------------------
#
# A ROW THAT CANNOT BE SCORED MUST NOT LEAVE QUIETLY (12-19). Row 64's verdict
# cell read "Level, with a real difference inside it: ..." - true, and not one
# of the tokens the matrix uses. points_of returns None for anything it cannot
# read unless it raises, and a row that leaves the scored set lowers the total
# with no line saying why. Same class as a check that scanned nothing and a
# guard that could not fail.

def test_the_four_tokens_score_and_nothing_else_does():
    assert A.points_of("Solus ahead") == 1.0
    assert A.points_of("Tie") == 0.5
    assert A.points_of("hermes ahead") == 0.0
    assert A.points_of("Not comparable - different product") is None
    # an open decision is not a scored verdict, and it says so on purpose
    assert A.points_of("Open") is None


def test_a_verdict_the_script_cannot_read_stops_the_run():
    # row 64's wording, verbatim: prose where the matrix expects a token
    with pytest.raises(ValueError) as e:
        A.points_of("Level, with a real difference inside it: theirs re-runs "
                    "the interrupted turn, ours reports it and asks")
    assert "unrecognised verdict" in str(e.value)


def test_an_unreadable_verdict_is_an_error_and_never_a_quiet_drop():
    row = ["900", "a made-up row", "ours", "theirs", "comparable",
           "Level, with a real difference inside it", "3 core", "note", "G"]
    got = A.compute([row], {}, downgrade=False)
    assert got["scored"] == 0
    assert [e["row"] for e in got["errors"]] == ["900"], got["errors"]
    assert "unrecognised verdict" in got["errors"][0]["why"]
    # the same row with a token the matrix uses is scored, so the error above
    # is the verdict's doing and not the row's shape
    row[5] = "Tie"
    got = A.compute([row], {}, downgrade=False)
    assert got["scored"] == 1 and got["errors"] == [] and got["score"] == 50.0
