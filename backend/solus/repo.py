"""The repo a file lives in, and the conventions that repo already states.

An edit outside a repo can only guess a test command. Inside one there are
answers on disk: the test command in pyproject, a Makefile target, a
package.json script, or - when none of those exist - a tests folder and a
pytest requirement, which is a default worth naming rather than a guess.

Everything found here carries the file and the key it came from, so the
answer can say "python -m pytest -q, from pyproject.toml [tool.pytest]" and
he can correct it when it is wrong.

Nothing here touches git. Reading a .git directory to find a root is not a
git command and not a write.
"""
from __future__ import annotations

import json
import os
import re

ROOT_MARKS = (".git", "pyproject.toml", "package.json", "Makefile",
              "setup.cfg", "tox.ini", "setup.py")
_MAX_UP = 8


def find_root(path: str) -> str:
    """The project root above this file, or its own folder when there is
    no marker anywhere."""
    d = os.path.dirname(os.path.abspath(path)) or "."
    start = d
    for _ in range(_MAX_UP):
        for mark in ROOT_MARKS:
            if os.path.exists(os.path.join(d, mark)):
                return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return start


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _pyproject(root: str) -> tuple:
    text = _read(os.path.join(root, "pyproject.toml"))
    if not text:
        return "", ""
    # the test command: an explicit pytest section, or a project that ships
    # tests and depends on pytest
    if re.search(r"^\[tool\.pytest", text, re.M):
        return "python -m pytest -q", "pyproject.toml [tool.pytest]"
    if re.search(r"\bpytest\b", text) and os.path.isdir(
            os.path.join(root, "tests")):
        return ("python -m pytest -q",
                "pyproject.toml (pytest is a dependency)")
    return "", ""


def _makefile(root: str) -> tuple:
    text = _read(os.path.join(root, "Makefile"))
    if text and re.search(r"^test\s*:", text, re.M):
        return "make test", "Makefile target 'test'"
    return "", ""


def _package_json(root: str) -> tuple:
    raw = _read(os.path.join(root, "package.json"))
    if not raw:
        return "", ""
    try:
        got = json.loads(raw)
    except ValueError:
        return "", ""
    script = (got.get("scripts") or {}).get("test") or ""
    if not script or "no test specified" in script:
        return "", ""
    runner = "npm test --silent"
    return runner, "package.json scripts.test"


def _default_in(d: str, label: str = "") -> tuple:
    """(command, source, where to run it) - the folder is part of the answer:
    `python -m pytest` in a monorepo runs in the subproject that declares it,
    not at the top."""
    has_tests = os.path.isdir(os.path.join(d, "tests"))
    for req in ("requirements-dev.txt", "requirements.txt",
                "requirements_dev.txt"):
        text = _read(os.path.join(d, req))
        if text and re.search(r"^\s*pytest\b", text, re.M):
            if has_tests:
                return ("python -m pytest -q",
                        "%s%s lists pytest and there is a tests folder"
                        % (label, req), d)
            return "", "", ""
    return "", "", ""


def _stated_default(root: str) -> tuple:
    """No declaration, but the shape of a python project with tests.

    A monorepo keeps its tests one level down (backend/tests with pytest in
    backend/requirements-dev.txt), so a subfolder with both is a stated
    default too - named with the subfolder, so he can see where it came from.
    """
    cmd, src, where = _default_in(root)
    if cmd:
        return cmd, src, where
    try:
        subs = sorted(n for n in os.listdir(root)
                      if os.path.isdir(os.path.join(root, n))
                      and not n.startswith("."))
    except OSError:
        return "", "", ""
    found = []
    for name in subs[:20]:
        cmd, src, where = _default_in(os.path.join(root, name), name + "/")
        if cmd:
            found.append((cmd, src, where))
    if len(found) == 1:
        return found[0]
    return "", "", ""


def _formatter(root: str) -> list:
    """Declared formatters and linters, each with where it was declared."""
    out = []
    py = _read(os.path.join(root, "pyproject.toml"))
    if re.search(r"^\[tool\.(ruff|black|isort)", py, re.M):
        for tool in ("ruff", "black", "isort"):
            if re.search(r"^\[tool\.%s" % tool, py, re.M):
                out.append((tool, "pyproject.toml [tool.%s]" % tool))
    pkg = _read(os.path.join(root, "package.json"))
    if pkg:
        for tool in ("eslint", "prettier"):
            if re.search(r'"%s"\s*:' % tool, pkg):
                out.append((tool, "package.json (%s)" % tool))
    for name in (".pre-commit-config.yaml", ".pre-commit-config.yml"):
        text = _read(os.path.join(root, name))
        if text:
            out.append(("pre-commit", name))
            break
    return out


def conventions(root: str) -> dict:
    """What this repo says about running and checking its own code."""
    for finder in (_pyproject, _makefile, _package_json):
        cmd, src = finder(root)
        if cmd:
            return {"root": root, "test": cmd, "test_source": src,
                    "cwd": root, "checks": _formatter(root)}
    cmd, src, where = _stated_default(root)
    if cmd:
        return {"root": root, "test": cmd, "test_source": src,
                "cwd": where or root, "checks": _formatter(root)}
    return {"root": root, "test": "", "test_source": "", "cwd": root,
            "checks": _formatter(root)}


def scoped_test(command: str, files: list, root: str = "") -> str:
    """Add the touched files where the runner takes them."""
    if not command or not files:
        return command
    rel = []
    for f in files:
        try:
            rel.append(os.path.relpath(f, root or None))
        except ValueError:
            rel.append(f)
    joined = " ".join(rel)
    # ONLY FILES A RUNNER CAN RUN. Pointing pytest at a source file collects
    # nothing and exits 5, which reads as "the tests failed" when the truth
    # is that there was no test in that file to run.
    tests = [f for f, r in zip(files, rel) if _looks_like_test(r)]
    if not tests:
        return command
    joined = " ".join(os.path.relpath(f, root or None) for f in tests)
    if "pytest" in command:
        return command + " " + joined
    if re.search(r"\b(npm test|jest|vitest)\b", command):
        return command + " -- " + joined
    return command          # make test and the rest take no file list


def _looks_like_test(path: str) -> bool:
    name = os.path.basename(path)
    return (name.startswith("test_") or name.endswith("_test.py")
            or ".test." in name or ".spec." in name
            or name.endswith("_test.go"))


def describe(conv: dict) -> str:
    """What was used, and where it was read - so he can correct it."""
    if not conv.get("test"):
        line = ("This project does not declare a test command (no pyproject, "
                "Makefile, package.json, setup.cfg or tox.ini with one), so I "
                "did not run anything to check it.")
        if conv.get("checks"):
            line += " It does declare " + ", ".join(
                "%s (%s)" % (n, s) for n, s in conv["checks"]) + "."
        return line
    line = "Test command: %s (from %s)." % (conv["test"], conv["test_source"])
    if conv.get("checks"):
        line += " This repo also declares " + ", ".join(
            "%s (%s)" % (name, src) for name, src in conv["checks"]) + "."
    return line


# ---- the repo's style, read out of the file itself ----------------------

def style(text: str) -> dict:
    newline = "\r\n" if "\r\n" in text else "\n"
    tabs = spaces = 0
    width = 0
    for line in text.splitlines():
        if line.startswith("\t"):
            tabs += 1
        elif line.startswith(" "):
            spaces += 1
            n = len(line) - len(line.lstrip(" "))
            if n and (not width or n < width):
                width = n
    indent = "tabs" if tabs > spaces else ("spaces:%d" % (width or 4)
                                           if spaces else "")
    return {"newline": newline, "indent": indent}


def indent_ok(file_text: str, old: str, new: str) -> str:
    """Empty when the new text keeps the file's indentation style."""
    st = style(file_text)
    if not st["indent"]:
        return ""
    added = [ln for ln in new.splitlines()
             if ln.startswith(("\t", " ")) and ln.strip()]
    if not added:
        return ""
    if st["indent"] == "tabs":
        bad = [ln for ln in added if ln.startswith(" ")]
        if bad:
            return ("this file is indented with tabs and that change uses "
                    "spaces, so I have not written it")
    else:
        bad = [ln for ln in added if ln.startswith("\t")]
        if bad:
            return ("this file is indented with spaces and that change uses "
                    "tabs, so I have not written it")
    return ""
