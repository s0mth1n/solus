import asyncio
import os
import subprocess
import types

import pytest

from stick import patchfile as pf

A = '''def total(prices):
    out = 0
    for p in prices:
        out -= p
    return out
'''
B = '''def show(n):
    return "n=%s" % n
'''


def _tree(tmp_path, files=None):
    root = str(tmp_path / "repo")
    os.makedirs(root, exist_ok=True)
    for name, text in (files or {"demo.py": A, "view.py": B}).items():
        p = os.path.join(root, name)
        os.makedirs(os.path.dirname(p) or root, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    return root


def _edits(root):
    return [{"path": os.path.join(root, "demo.py"),
             "old": "        out -= p\n", "new": "        out += p\n"},
            {"path": os.path.join(root, "view.py"),
             "old": '"n=%s" % n', "new": '"n = %s" % n'}]


def _read(p):
    with open(p, encoding="utf-8", newline="") as fh:
        return fh.read()


# ---- a standard patch ----------------------------------------------------

def test_the_patch_is_a_git_unified_diff_with_relative_paths(tmp_path):
    root = _tree(tmp_path)
    got = pf.export(_edits(root), root, os.path.join(str(tmp_path), "x.patch"))
    text = got["patch"]
    assert text.startswith("diff --git a/demo.py b/demo.py\n")
    assert "--- a/demo.py\n+++ b/demo.py\n" in text
    assert "@@ -1,5 +1,5 @@" in text
    assert "diff --git a/view.py b/view.py" in text
    assert str(root) not in text                 # no absolute path anywhere
    assert "/tmp/" not in text


def test_the_export_names_files_and_the_line_count(tmp_path):
    root = _tree(tmp_path)
    got = pf.export(_edits(root), root, os.path.join(str(tmp_path), "x.patch"))
    assert got["files"] == ["demo.py", "view.py"]
    assert got["changed_lines"] == 4


# ---- proven before it is handed over ------------------------------------

def test_the_patch_really_applies_to_a_clean_copy(tmp_path):
    """The proof: git apply on a clean copy, then compare with the plan."""
    root = _tree(tmp_path)
    out = os.path.join(str(tmp_path), "x.patch")
    got = pf.export(_edits(root), root, out)
    clean = _tree(tmp_path / "clean")
    res = subprocess.run(["git", "apply", out], cwd=clean,
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert "out += p" in _read(os.path.join(clean, "demo.py"))
    assert 'return "n = %s" % n' in _read(os.path.join(clean, "view.py"))


def test_a_patch_that_would_not_apply_is_never_written(tmp_path):
    root = _tree(tmp_path)
    out = os.path.join(str(tmp_path), "x.patch")
    real = pf.verify

    def refuse(patch, parts, root_):
        return "the patch does not apply cleanly to a clean copy"

    pf.verify = refuse
    try:
        with pytest.raises(pf.PatchError) as e:
            pf.export(_edits(root), root, out)
    finally:
        pf.verify = real
    assert "does not apply" in str(e.value)
    assert not os.path.exists(out), "an unproven patch was written anyway"


def test_a_region_that_is_not_there_is_refused_before_any_patch(tmp_path):
    root = _tree(tmp_path)
    out = os.path.join(str(tmp_path), "x.patch")
    edits = _edits(root)
    edits[0]["old"] = "this is not in the file\n"
    with pytest.raises(pf.PatchError):
        pf.export(edits, root, out)
    assert not os.path.exists(out)


def test_a_file_outside_the_project_cannot_be_patched(tmp_path):
    root = _tree(tmp_path)
    outside = os.path.join(str(tmp_path), "elsewhere.py")
    open(outside, "w").write(A)
    with pytest.raises(pf.PatchError) as e:
        pf.export([{"path": outside, "old": "        out -= p\n",
                    "new": "        out += p\n"}], root,
                  os.path.join(str(tmp_path), "x.patch"))
    assert "outside the project folder" in str(e.value)


def test_a_file_without_a_trailing_newline_is_refused(tmp_path):
    root = _tree(tmp_path, {"demo.py": "x = 1"})
    with pytest.raises(pf.PatchError) as e:
        pf.export([{"path": os.path.join(root, "demo.py"), "old": "x = 1",
                    "new": "x = 2"}], root,
                  os.path.join(str(tmp_path), "x.patch"))
    assert "newline" in str(e.value)


# ---- what must never leave in a patch -----------------------------------

def test_a_secret_in_the_change_is_refused(tmp_path):
    root = _tree(tmp_path)
    with pytest.raises(pf.PatchError) as e:
        pf.export([{"path": os.path.join(root, "demo.py"),
                    "old": "    out = 0\n",
                    "new": '    out = 0\n    token = "ghp_abcdefghijklmnop"\n'}],
                  root, os.path.join(str(tmp_path), "x.patch"))
    assert "secret" in str(e.value)


def test_an_absolute_path_in_the_change_is_refused(tmp_path):
    root = _tree(tmp_path)
    with pytest.raises(pf.PatchError) as e:
        pf.export([{"path": os.path.join(root, "demo.py"),
                    "old": "    out = 0\n",
                    "new": '    out = 0\n    p = "/home/sandbox/x"\n'}],
                  root, os.path.join(str(tmp_path), "x.patch"))
    assert "absolute path" in str(e.value)


def test_a_temp_path_in_the_change_is_refused(tmp_path):
    root = _tree(tmp_path)
    with pytest.raises(pf.PatchError) as e:
        pf.export([{"path": os.path.join(root, "demo.py"),
                    "old": "    out = 0\n",
                    "new": "    out = 0\n    p = '/tmp/tmp9x/demo.py'\n"}],
                  root, os.path.join(str(tmp_path), "x.patch"))
    assert "temporary path" in str(e.value)


# ---- the repo is untouched ----------------------------------------------

def test_the_export_writes_nothing_into_the_repo(tmp_path):
    root = _tree(tmp_path)
    before = {n: _read(os.path.join(root, n)) for n in ("demo.py", "view.py")}
    listing = sorted(os.listdir(root))
    out = os.path.join(str(tmp_path), "x.patch")
    pf.export(_edits(root), root, out)
    assert {n: _read(os.path.join(root, n)) for n in before} == before
    assert sorted(os.listdir(root)) == listing
    assert os.path.exists(out)
    src = open(pf.__file__, encoding="utf-8").read()
    for verb in ("git add", "git commit", "git push", "git stash"):
        assert verb not in src


# ---- the tool ------------------------------------------------------------

class _Ctx:
    def __init__(self, data_dir):
        self.cfg = types.SimpleNamespace(data_dir=data_dir)
        self.store = types.SimpleNamespace(kv_get=lambda k, d=None: d,
                                           kv_set=lambda k, v: None)

    def data_path(self, p):
        return os.path.join(self.cfg.data_dir, p)


class _App:
    def trace(self, *a, **k):
        pass


def _run(coro):
    """One coroutine, one loop of its own.

    The thread's current event loop is whatever an earlier test left behind,
    and a test that ran before this one with asyncio.run() leaves none at all
    - which is how a file that passes on its own failed in a full run.
    """
    return asyncio.run(coro)


def test_the_tool_returns_the_command_the_files_and_the_path(tmp_path):
    from stick import tools
    root = _tree(tmp_path)
    ctx = _Ctx(root)
    edits = [{"path": e["path"], "old": e["old"], "new": e["new"]}
             for e in _edits(root)]
    out = _run(tools._export_patch({"edits": edits, "name": "fix"},
                                   ctx, _App()))
    assert "2 files, 4 changed lines:" in out
    assert "Patch: " + os.path.join(root, "out/patches/fix.patch") in out
    assert "git apply out/patches/fix.patch" in out
    assert os.path.exists(os.path.join(root, "out/patches/fix.patch"))
    assert _read(os.path.join(root, "demo.py")) == A      # repo untouched


def test_the_tool_refuses_a_secret_and_writes_no_patch(tmp_path):
    from stick import tools
    root = _tree(tmp_path)
    out = _run(tools._export_patch(
        {"edits": [{"path": os.path.join(root, "demo.py"),
                    "old": "    out = 0\n",
                    "new": '    out = 0\n    k = "AKIAABCDEFGHIJKLMNOP"\n'}]},
        _Ctx(root), _App()))
    assert out.startswith("error:")
    assert not os.path.exists(os.path.join(root, "out/patches"))


def test_the_tool_is_registered():
    from stick import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"export_patch": _export_patch' in src
