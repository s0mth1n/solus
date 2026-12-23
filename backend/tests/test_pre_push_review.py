import os
import subprocess

from stick import prepush as pp


def _git(root, *args, check=True):
    return subprocess.run(["git"] + list(args), cwd=root, capture_output=True,
                          text=True, check=check).stdout


def _repo(tmp_path):
    root = str(tmp_path / "repo")
    os.makedirs(root, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    return root


def _write(root, name, text):
    p = os.path.join(root, name)
    os.makedirs(os.path.dirname(p) or root, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    return p


def _commit(root, msg="c"):
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", msg)
    return _git(root, "rev-parse", "HEAD").strip()


CLEAN = '''def work(fn):
    try:
        return fn()
    except Exception:
        raise
'''

SWALLOW = '''def work(fn):
    try:
        return fn()
    except Exception:
        pass
'''


def _refs(sha, remote="0" * 40):
    return "refs/heads/main %s refs/heads/main %s\n" % (sha, remote)


# ---- only the commits being pushed --------------------------------------

def test_only_the_commits_in_this_push_are_reviewed(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    first = _commit(root, "clean")
    _write(root, "b.py", SWALLOW)
    second = _commit(root, "swallow")
    # pushing from the first commit: only the second is new
    got = pp.review(root, _refs(second, first))
    assert got["commits"] == [second]
    assert [f["class"] for f in got["blocking"]] == ["swallowed exception"]
    # pushing the whole branch to a new remote ref reviews both commits
    got2 = pp.review(root, _refs(second))
    assert len(got2["commits"]) == 2


def test_a_delete_ref_has_nothing_to_review(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    _commit(root)
    got = pp.review(root, "refs/heads/main %s refs/heads/main %s\n"
                    % ("0" * 40, "1" * 40))
    assert got["commits"] == []
    assert "nothing to push" in pp.render(got)


# ---- what blocks and what does not --------------------------------------

def test_a_new_swallowed_exception_blocks(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    base = _commit(root, "clean")
    _write(root, "a.py", SWALLOW)
    head = _commit(root, "swallow")
    got = pp.review(root, _refs(head, base))
    assert len(got["blocking"]) == 1
    text = pp.render(got)
    assert "BLOCKED" in text
    assert "SOLUS_SKIP_HOOK=1" in text
    assert "a.py:4" in text


def test_a_secret_blocks(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    base = _commit(root, "clean")
    _write(root, "b.py", 'TOKEN = "ghp_abcdefghijklmnopqrst"\n')
    head = _commit(root, "secret")
    got = pp.review(root, _refs(head, base))
    assert [f["class"] for f in got["blocking"]] == ["secret"]
    assert "history" in got["blocking"][0]["cost"]


def test_a_test_that_cannot_fail_blocks(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    base = _commit(root, "clean")
    _write(root, "tests/test_x.py", "def test_nothing():\n    pass\n")
    head = _commit(root, "test")
    got = pp.review(root, _refs(head, base))
    assert "test cannot fail" in [f["class"] for f in got["blocking"]]


def test_a_resource_leak_is_a_note_not_a_block(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    base = _commit(root, "clean")
    _write(root, "b.py", "def read(p):\n    f = open(p)\n    return f.read()\n")
    head = _commit(root, "leak")
    got = pp.review(root, _refs(head, base))
    assert got["blocking"] == []
    assert got["advisory"]
    text = pp.render(got)
    assert "Nothing to block on" in text
    assert "note:" in text


def test_a_clean_push_allows_and_says_nothing_to_block(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    base = _commit(root, "clean")
    _write(root, "a.py", CLEAN.replace("return fn()", "return fn(1)"))
    head = _commit(root, "change")
    got = pp.review(root, _refs(head, base))
    assert got["blocking"] == [] and got["advisory"] == []
    assert "Nothing to block on." in pp.render(got)


# ---- it says how long it took -------------------------------------------

def test_the_time_is_in_the_output(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    head = _commit(root)
    got = pp.review(root, _refs(head), now=__import__("time").time() + 0.5)
    assert "s" in pp.render(got)
    assert got["seconds"] >= 0


# ---- the hook ------------------------------------------------------------

def test_install_writes_a_hook_and_keeps_the_old_one(tmp_path):
    root = _repo(tmp_path)
    hooks = os.path.join(root, ".git", "hooks")
    os.makedirs(hooks, exist_ok=True)
    old = os.path.join(hooks, "pre-push")
    with open(old, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\necho mine\n")
    got = pp.install(root)
    assert got["kept"], "the existing hook was not kept"
    body = open(old, encoding="utf-8").read()
    assert "Installed by Solus" in body
    assert "pre-push.before-solus" in body
    assert open(got["kept"], encoding="utf-8").read().strip().endswith(
        "echo mine")
    assert os.access(got["runner"], os.X_OK)


def test_install_is_idempotent(tmp_path):
    root = _repo(tmp_path)
    pp.install(root)
    got = pp.install(root)
    assert got["kept"] == ""
    body = open(os.path.join(root, ".git", "hooks", "pre-push"),
                encoding="utf-8").read()
    assert body.count("Installed by Solus") == 1


def test_the_bypass_is_named_and_recorded(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    pp.install(root)
    monkeypatch.setenv(pp.BYPASS_ENV, "1")
    monkeypatch.chdir(root)
    assert pp.main([]) == 0
    out = capsys.readouterr().out
    assert "skipped" in out and pp.BYPASS_ENV in out
    log = os.path.join(pp.hooks_dir(root), pp.LOG)
    assert "bypassed" in open(log, encoding="utf-8").read()


def test_it_never_rewrites_history(tmp_path):
    src = open(pp.__file__, encoding="utf-8").read()
    for verb in ('"rebase"', '"reset"', '"commit"', '"push"', '"amend"'):
        assert verb not in src, verb


def test_the_tool_is_registered():
    from stick import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"pre_push_review": _pre_push_review' in src


# ---- the docs gate is the one the tree has, not a second copy of it -----

GATE_FAIL = """import sys
print("FAIL  docs/DESIGN.md:71  interfaces_as_built  - "
      "android/ is not there")
sys.exit(1)
"""
GATE_OK = """import sys
print("21 claims checked and backed, 0 failed")
sys.exit(0)
"""
GATE_BROKEN = "raise SystemExit(3)\n"


def _gate(root, body):
    _write(root, "backend/scripts/docs_truth.py", body)


def test_a_doc_the_gate_contradicts_blocks_the_push(tmp_path):
    root = _repo(tmp_path)
    _gate(root, GATE_FAIL)
    _write(root, "docs/DESIGN.md", "# design\n")
    sha = _commit(root)
    got = pp.review(root, _refs(sha))
    assert "doc contradiction" in [f["class"] for f in got["blocking"]]
    f = [x for x in got["blocking"] if x["class"] == "doc contradiction"][0]
    assert f["path"] == "docs/DESIGN.md" and f["line"] == 71
    out = pp.render(got)
    assert "DESIGN.md:71  doc contradiction" in out
    assert "interfaces_as_built" in out


def test_a_clean_gate_lets_the_push_through_and_says_it_ran(tmp_path):
    root = _repo(tmp_path)
    _gate(root, GATE_OK)
    _write(root, "docs/DESIGN.md", "# design\n")
    sha = _commit(root)
    got = pp.review(root, _refs(sha))
    assert got["docs"]["ran"] is True and got["docs"]["docs"] == 1
    assert not got["blocking"]
    assert "Docs: backend/scripts/docs_truth.py at" in pp.render(got)


def test_a_change_to_code_the_docs_name_runs_the_gate(tmp_path):
    root = _repo(tmp_path)
    _gate(root, GATE_FAIL)
    _write(root, "backend/stick/tools.py", "x = 1\n")
    sha = _commit(root)
    got = pp.review(root, _refs(sha))
    assert got["docs"]["ran"] is True and got["docs"]["code"] == 1


def test_a_push_that_touches_no_doc_skips_the_gate_and_says_why(tmp_path):
    root = _repo(tmp_path)
    _gate(root, GATE_FAIL)
    _write(root, "front/app.kt", "val x = 1\n")
    sha = _commit(root)
    got = pp.review(root, _refs(sha))
    assert got["docs"]["ran"] is False
    assert "no doc and no code the docs name" in got["docs"]["why"]
    assert not got["blocking"]
    assert "Docs: not checked -" in pp.render(got)


def test_a_gate_that_cannot_run_blocks(tmp_path):
    root = _repo(tmp_path)
    _gate(root, GATE_BROKEN)
    _write(root, "docs/DESIGN.md", "# design\n")
    sha = _commit(root)
    got = pp.review(root, _refs(sha))
    assert [f["class"] for f in got["blocking"]] == ["docs check could not run"]
    assert "Docs: could not run -" in pp.render(got)


def test_a_branch_without_the_gate_says_so_instead_of_passing_quietly(tmp_path):
    root = _repo(tmp_path)
    _write(root, "docs/DESIGN.md", "# design\n")
    sha = _commit(root)
    # a topic branch, not main: a branch that predates the gate can still go
    # up, and the hook says the docs went unchecked rather than going quiet
    got = pp.review(root, "refs/heads/topic %s refs/heads/topic %s\n"
                    % (sha, "0" * 40))
    assert got["docs"]["ran"] is False
    assert "no docs gate yet" in got["docs"]["why"]
    assert "Docs: not checked -" in pp.render(got)
    # a gate that is not in the tree is not a gate that failed: it is said,
    # not blocked on, so the hook still works on a branch that predates it
    assert not got["blocking"]


def test_the_hook_calls_the_tree_gate_and_keeps_no_rules_of_its_own():
    import inspect
    src = inspect.getsource(pp)
    assert "docstruth" not in src          # no second checker, ever
    assert pp.DOC_GATE == os.path.join("backend", "scripts", "docs_truth.py")


def test_a_push_to_main_without_the_gate_is_refused(tmp_path):
    """Absence is allowed on a branch that predates the gate and never on
    the default branch: main has to carry the thing that checks the docs."""
    root = _repo(tmp_path)
    _write(root, "docs/DESIGN.md", "# design\n")
    sha = _commit(root)
    got = pp.review(root, _refs(sha))            # refs/heads/main
    assert [f["class"] for f in got["blocking"]] == ["docs check could not run"]
    assert "which has to carry it" in got["blocking"][0]["cost"]
    assert "Docs: could not run -" in pp.render(got)


def test_main_is_the_ref_the_remote_calls_its_default(tmp_path):
    root = _repo(tmp_path)
    assert pp.default_branch(root) == "refs/heads/main"      # no origin/HEAD
    assert pp.pushed_refs("refs/heads/topic %s refs/heads/topic %s\n"
                          % ("a" * 40, "b" * 40)) == ["refs/heads/topic"]


# ---- the installed hook, fired ------------------------------------------
#
# A HOOK THAT NEVER RUNS READS EXACTLY LIKE A HOOK THAT WORKS (issue #15). The
# tests above install the hook and read the file back, which proves the
# installer wrote what it meant to write and nothing about whether the hook
# would ever fire: this box carries core.hookspath=/dev/null in
# GIT_CONFIG_PARAMETERS, so a hook that could not run at all passed the same
# way. These run the installed hook for real, through git, in a temp repo, and
# ask hooks_live for a box where that is possible.

def _a_push_that_trips_the_review(tmp_path):
    """(root, remote): a repo whose next push carries a test that cannot fail.

    The base commit is pushed before the hook is installed, so the hook sees a
    real range to review: a first commit on a brand-new branch has no parent,
    and a hook that reviewed it would find no added lines to look at.
    """
    remote = str(tmp_path / "remote.git")
    _git(str(tmp_path), "init", "--bare", "-q", remote)
    root = _repo(tmp_path)
    _git(root, "remote", "add", "origin", remote)
    _write(root, "README.md", "base\n")
    _commit(root, "base")
    _git(root, "push", "-q", "origin", "HEAD:refs/heads/main")
    pp.install(root)
    _write(root, "backend/tests/test_x.py", "def test_nothing():\n    pass\n")
    _commit(root, "a test that cannot fail")
    return root, remote


def _log(root):
    d = pp.hooks_dir(root)
    return os.path.join(d if os.path.isabs(d) else os.path.join(root, d),
                        pp.LOG)


def _push(root):
    return subprocess.run(["git", "push", "origin", "HEAD:refs/heads/main"],
                          cwd=root, capture_output=True, text=True)


def test_the_installed_hook_blocks_a_real_push(tmp_path, hooks_live):
    root, _ = _a_push_that_trips_the_review(tmp_path)
    out = _push(root)
    blob = out.stdout + out.stderr
    assert out.returncode != 0, "the hook let a push through: " + blob
    assert "BLOCKED" in blob, blob
    # and it blocked for the review's own reason, not because the hook crashed
    assert pp.BYPASS_ENV in blob, blob
    assert "cannot fail" in blob, blob


def test_the_bypass_line_is_written_by_the_hook_itself(tmp_path, hooks_live,
                                                      monkeypatch):
    root, _ = _a_push_that_trips_the_review(tmp_path)
    monkeypatch.setenv(pp.BYPASS_ENV, "1")
    out = _push(root)
    blob = out.stdout + out.stderr
    assert out.returncode == 0, blob
    assert "bypassed" in open(_log(root), encoding="utf-8").read(), blob
