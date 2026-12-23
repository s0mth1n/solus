import os

import pytest

from stick import codepatch as cp
from stick import repo

PY = '''def total(prices):
    out = 0
    for p in prices:
        out -= p
    return out
'''


def _tree(tmp_path, files: dict) -> str:
    for name, text in files.items():
        p = tmp_path / name
        os.makedirs(os.path.dirname(str(p)), exist_ok=True)
        with open(str(p), "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    return str(tmp_path)


def _read(p):
    with open(p, encoding="utf-8", newline="") as fh:
        return fh.read()


# ---- finding the project root -------------------------------------------

def test_the_root_is_found_from_the_file(tmp_path):
    root = _tree(tmp_path, {"pyproject.toml": "[project]\n",
                            "pkg/deep/mod.py": PY})
    assert repo.find_root(os.path.join(root, "pkg/deep/mod.py")) == root


def test_git_alone_marks_the_root(tmp_path):
    root = _tree(tmp_path, {".git/HEAD": "ref: refs/heads/main\n",
                            "a/b/c.py": PY})
    assert repo.find_root(os.path.join(root, "a/b/c.py")) == root


def test_a_file_outside_any_repo_is_its_own_root(tmp_path):
    p = os.path.join(str(tmp_path), "loose.py")
    open(p, "w").write(PY)
    assert repo.find_root(p) == str(tmp_path)


# ---- the repo's own conventions, each with its source -------------------

def test_pyproject_pytest_section_is_the_test_command(tmp_path):
    root = _tree(tmp_path, {"pyproject.toml":
                            "[tool.pytest.ini_options]\ntestpaths = ['tests']\n",
                            "a.py": PY})
    conv = repo.conventions(root)
    assert conv["test"] == "python -m pytest -q"
    assert conv["test_source"] == "pyproject.toml [tool.pytest]"


def test_a_makefile_test_target_is_the_command(tmp_path):
    root = _tree(tmp_path, {"Makefile": "test:\n\tpython -m pytest -q\n",
                            "a.py": PY})
    conv = repo.conventions(root)
    assert conv["test"] == "make test"
    assert "Makefile" in conv["test_source"]


def test_a_package_json_test_script_is_the_command(tmp_path):
    root = _tree(tmp_path, {"package.json":
                            '{"scripts": {"test": "jest"}}',
                            "a.js": "x\n"})
    conv = repo.conventions(root)
    assert conv["test"] == "npm test --silent"
    assert "package.json" in conv["test_source"]


def test_a_package_json_placeholder_is_not_a_test_command(tmp_path):
    root = _tree(tmp_path, {"package.json":
                            '{"scripts": {"test": "echo \\"no test '
                            'specified\\" && exit 1"}}', "a.js": "x\n"})
    assert repo.conventions(root)["test"] == ""


def test_the_stated_default_needs_both_pytest_and_a_tests_folder(tmp_path):
    root = _tree(tmp_path, {"requirements-dev.txt": "pytest==8.0\n",
                            "tests/test_a.py": "def test_a():\n    pass\n",
                            "a.py": PY})
    conv = repo.conventions(root)
    assert conv["test"] == "python -m pytest -q"
    assert "requirements-dev.txt" in conv["test_source"]
    bare = _tree(tmp_path / "bare", {"requirements-dev.txt": "pytest\n",
                                     "a.py": PY})
    assert repo.conventions(bare)["test"] == ""


def test_no_declaration_says_so_rather_than_running_something(tmp_path):
    root = _tree(tmp_path, {"a.py": PY})
    conv = repo.conventions(root)
    assert conv["test"] == ""
    assert "does not declare a test command" in repo.describe(conv)


def test_a_declared_formatter_is_named_with_its_source(tmp_path):
    root = _tree(tmp_path, {"pyproject.toml":
                            "[tool.ruff]\nline-length = 88\n", "a.py": PY})
    checks = repo.conventions(root)["checks"]
    assert ("ruff", "pyproject.toml [tool.ruff]") in checks
    assert "ruff" in repo.describe(repo.conventions(root))


# ---- scoping the tests to the files touched -----------------------------

def test_pytest_gets_the_test_files_appended(tmp_path):
    got = repo.scoped_test("python -m pytest -q",
                           ["/r/a.py", "/r/tests/test_a.py"], "/r")
    assert got == "python -m pytest -q tests/test_a.py"


def test_jest_gets_the_files_after_a_double_dash():
    got = repo.scoped_test("npm test --silent", ["/r/a.test.js"], "/r")
    assert got == "npm test --silent -- a.test.js"


def test_make_test_is_left_alone(tmp_path):
    assert repo.scoped_test("make test", ["/r/a.py"], "/r") == "make test"


def test_a_source_file_is_not_handed_to_pytest(tmp_path):
    """pytest on a source file collects nothing and exits 5, which reads as
    a test failure when there was no test in it."""
    assert repo.scoped_test("python -m pytest -q", ["/r/demo.py"],
                            "/r") == "python -m pytest -q"


def test_a_monorepo_default_names_the_subproject_and_runs_there(tmp_path):
    root = _tree(tmp_path, {"backend/requirements-dev.txt": "pytest==8.0\n",
                            "backend/tests/test_a.py": "def test_a():\n    pass\n",
                            "backend/a.py": PY})
    conv = repo.conventions(root)
    assert conv["test"] == "python -m pytest -q"
    assert conv["test_source"].startswith("backend/")
    assert conv["cwd"] == os.path.join(root, "backend")


# ---- the repo's style ----------------------------------------------------

def test_crlf_line_endings_survive_an_edit(tmp_path):
    root = _tree(tmp_path, {"a.py": PY.replace("\n", "\r\n")})
    p = os.path.join(root, "a.py")
    said = cp.edit(p, "        out -= p\r\n", "        out += p\r\n")
    assert said["applied"] is True
    raw = _read(p)
    assert "\r\n" in raw
    assert raw.count("\n") == raw.count("\r\n"), "line endings were rewritten"


def test_tabs_in_a_tab_indented_file_are_accepted(tmp_path):
    root = _tree(tmp_path, {"a.py": "def f():\n\treturn 1\n"})
    p = os.path.join(root, "a.py")
    said = cp.edit(p, "\treturn 1\n", "\treturn 2\n")
    assert said["applied"] is True


def test_spaces_in_a_tab_indented_file_are_refused(tmp_path):
    root = _tree(tmp_path, {"a.py": "def f():\n\treturn 1\n"})
    p = os.path.join(root, "a.py")
    with pytest.raises(cp.EditError) as e:
        cp.edit(p, "\treturn 1\n", "    return 2\n")
    assert "tabs" in str(e.value) and "spaces" in str(e.value)
    assert _read(p) == "def f():\n\treturn 1\n"


def test_tabs_in_a_space_indented_file_are_refused(tmp_path):
    root = _tree(tmp_path, {"a.py": "def f():\n    return 1\n"})
    p = os.path.join(root, "a.py")
    with pytest.raises(cp.EditError):
        cp.edit(p, "    return 1\n", "\treturn 2\n")


def test_untouched_lines_are_not_reformatted(tmp_path):
    body = "def f():\n    x  =  1   # odd spacing, his\n    return x\n"
    root = _tree(tmp_path, {"a.py": body})
    p = os.path.join(root, "a.py")
    cp.edit(p, "    return x\n", "    return x + 0\n")
    assert "x  =  1   # odd spacing, his" in _read(p)


# ---- an edit inside a real project --------------------------------------

def test_an_edit_uses_the_repo_command_and_names_its_source(tmp_path,
                                                            monkeypatch):
    root = _tree(tmp_path, {
        "pyproject.toml": "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        "demo.py": PY,
        "tests/test_demo.py": ("from demo import total\n\n\n"
                               "def test_total():\n"
                               "    assert total([2, 3]) == 5\n")})
    p = os.path.join(root, "demo.py")
    # A missing runner is the honest answer, never a claim that the tests
    # passed. The absence is faked rather than assumed: on a machine that has
    # pytest installed the real run happens, ran is True, and this assertion
    # would be the thing that was wrong - the gate caught exactly that on a
    # box with the runner on PATH (main 12-16).
    class _NoRunner:
        returncode = 1
        stdout = ""
        stderr = "/usr/bin/python: No module named pytest\n"
    monkeypatch.setattr(cp.subprocess, "run", lambda *a, **k: _NoRunner())
    said = cp.edit(p, "        out -= p\n", "        out += p\n")
    assert said["applied"] is True
    assert said["test_source"] == "pyproject.toml [tool.pytest]"
    assert said["tests"]["ran"] is False
    assert "not available here" in said["tests"]["why"]
    text = cp.render(said)
    assert "pyproject.toml" in text


def test_a_named_command_beats_the_repo_one(tmp_path):
    root = _tree(tmp_path, {"pyproject.toml":
                            "[tool.pytest.ini_options]\n", "a.py": PY})
    p = os.path.join(root, "a.py")
    said = cp.edit(p, "        out -= p\n", "        out += p\n",
                   test="python3 -c 'pass'")
    assert said["test_source"] == "the command you gave me"
    assert said["tests"]["ok"] is True


# ---- still no git --------------------------------------------------------

def test_the_repo_reader_issues_no_git_command():
    src = open(repo.__file__, encoding="utf-8").read()
    assert "subprocess" not in src
    for verb in ("git add", "git commit", "git push"):
        assert verb not in src


def test_a_runner_that_is_there_is_reported_as_ran(tmp_path, monkeypatch):
    """The other half of the same contract, and the reason the test above is
    not allowed to assume the runner is missing: when the command really
    runs, the report says it ran and carries its result."""
    root = _tree(tmp_path, {
        "pyproject.toml": "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        "demo.py": PY})
    p = os.path.join(root, "demo.py")

    class _Ran:
        returncode = 0
        stdout = "1 passed in 0.01s\n"
        stderr = ""
    monkeypatch.setattr(cp.subprocess, "run", lambda *a, **k: _Ran())
    said = cp.edit(p, "        out -= p\n", "        out += p\n")
    assert said["tests"]["ran"] is True and said["tests"]["ok"] is True
    assert "The tests passed." in cp.render(said)
