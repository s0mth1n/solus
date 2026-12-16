import os
import subprocess

from solus import prepush as pp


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
    from solus import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"pre_push_review": _pre_push_review' in src
