"""Can each test we call a pin actually fail?

    cd backend && python3 scripts/canfail.py            (or --only <name>)

docs/CHECKS-THAT-CANNOT-FAIL.md says how a test earns the word "pin". Nothing
enforced it, so this runs the registry: for each entry it breaks the mechanism
the test exists for, runs that one test, and requires it to go red. A test
that stays green under its own mutation is a test that reads as a pin and is
not, which is the defect the document is about.

An entry is one of two kinds:

    {"name", "file", "find", "replace", "test"}    automated: the mutation is
        applied to `file`, `find` must occur exactly once, then `test` must
        fail, then the file is restored and `test` must pass again.

    {"name", "test", "manual"}                     the mutation cannot be
        automated (a live network, a human, a whole-machine state), so the
        test has to carry the command that breaks it in its own docstring and
        a person can run it. This command checks the docstring has it.

Fails when a mutation no longer applies (the code moved, so the registry is
lying about what it covers), when a named test does not exist, when a test
stays green under its own mutation, or when a manual entry's test does not
carry its command. The tree is restored even when the run is interrupted.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
REGISTRY = os.path.join(ROOT, "backend", "scripts", "canfail_registry.json")


def load(path: str = "") -> list:
    with open(path or REGISTRY, encoding="utf-8") as f:
        got = json.load(f)
    return got if isinstance(got, list) else got.get("entries", [])


def _pytest(test: str, root: str = "") -> int:
    """Run one test file or node. Returns the exit code."""
    where = root or ROOT
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", test, "-q", "-x", "--no-header",
         "-p", "no:cacheprovider"],
        cwd=os.path.join(where, "backend") if not os.path.isabs(test) else where,
        capture_output=True, text=True, env=env)
    return proc.returncode


def _docstring_of(test: str, root: str = "") -> str:
    """The test function's own docstring, or ''."""
    where = root or ROOT
    path, _, name = test.partition("::")
    full = path if os.path.isabs(path) else os.path.join(where, path)
    try:
        src = open(full, encoding="utf-8").read()
    except OSError:
        return ""
    i = src.find("def %s(" % name)
    if i < 0:
        return ""
    j = src.find('"""', i)
    if j < 0 or j - i > 400:            # no docstring on this def
        return ""
    k = src.find('"""', j + 3)
    return src[j:k] if k > 0 else ""


def run_entry(entry: dict, root: str = "") -> dict:
    """Apply one entry's mutation, run its test, restore. Returns what happened."""
    where = root or ROOT
    name = entry.get("name") or "?"
    test = str(entry.get("test") or "")
    if not test:
        return {"name": name, "verdict": "bad_entry", "why": "no test named"}
    tpath = test.split("::")[0]
    if not os.path.exists(tpath if os.path.isabs(tpath)
                          else os.path.join(where, "backend", tpath)):
        return {"name": name, "verdict": "stale", "why": "test file is gone"}
    if entry.get("manual"):
        got = _docstring_of(test, where)
        if not got:
            return {"name": name, "verdict": "cannot_fail",
                    "why": "manual entry and the test has no docstring"}
        want = str(entry["manual"]).strip()
        if want not in got:
            return {"name": name, "verdict": "cannot_fail",
                    "why": "manual entry: the test's docstring does not carry "
                           "the command that breaks it"}
        return {"name": name, "verdict": "manual_ok", "why": want}
    path = os.path.join(where, str(entry.get("file") or ""))
    find = str(entry.get("find") or "")
    replace = str(entry.get("replace") or "")
    if not (path and find):
        return {"name": name, "verdict": "bad_entry",
                "why": "needs file, find, replace"}
    try:
        with open(path, encoding="utf-8") as f:
            src = f.read()
    except OSError as e:
        return {"name": name, "verdict": "stale", "why": str(e)}
    if src.count(find) != 1:
        return {"name": name, "verdict": "stale",
                "why": "the mutation matches %d places, not 1 - the code moved "
                       "and this entry no longer covers it" % src.count(find)}
    if find == replace:
        return {"name": name, "verdict": "bad_entry",
                "why": "the mutation changes nothing, so no test could fail"}
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(src.replace(find, replace))
        mutated = _pytest(test, where)
    finally:
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)
        # A same-size mutation inside one second leaves a .pyc that Python
        # still trusts (it compares mtime and size), so the clean run would
        # read the mutated bytecode and the entry would look unfalsifiable.
        # That is the same defect this script hunts, one layer down.
        shutil.rmtree(os.path.join(os.path.dirname(path), "__pycache__"),
                      ignore_errors=True)
    if mutated == 0:
        return {"name": name, "verdict": "cannot_fail",
                "why": "the test passed with the mechanism broken"}
    clean = _pytest(test, where)
    if clean != 0:
        return {"name": name, "verdict": "red_without_the_mutation",
                "why": "the test does not pass on a clean tree, so its red "
                       "proves nothing"}
    return {"name": name, "verdict": "caught",
            "why": "red with the mutation, green without it"}


def _require_pytest() -> None:
    """Refuse to report a verdict when this interpreter has no pytest.

    Every entry has to prove its test passes BEFORE the mechanism is broken.
    Without pytest no test passes on a clean tree, so every entry comes back
    red_without_the_mutation and the summary reads "N could not be failed" -
    a verdict about the interpreter wearing the registry's clothes (12-17).
    """
    if os.environ.get("CANFAIL_ALLOW_NO_PYTEST"):
        return
    proc = subprocess.run([sys.executable, "-c", "import pytest"],
                          capture_output=True)
    if proc.returncode == 0:
        return
    print("canfail: refusing to report a verdict - this interpreter cannot "
          "import pytest: " + sys.executable, file=sys.stderr)
    print("  that is not a stale registry. Run scripts/canfail-check.sh, or "
          "point CANFAIL_PYTHON at an interpreter that has pytest.",
          file=sys.stderr)
    raise SystemExit(2)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", default="", help="one entry, by part of its name")
    ap.add_argument("--registry", default="")
    args = ap.parse_args(argv)
    _require_pytest()
    entries = load(args.registry)
    if args.only:
        entries = [e for e in entries if args.only in (e.get("name") or "")]
    if not entries:
        print("no entries to check")
        return 1
    bad = 0
    for e in entries:
        got = run_entry(e)
        ok = got["verdict"] in ("caught", "manual_ok")
        bad += 0 if ok else 1
        print("%-4s %-44s %-22s %s"
              % ("ok" if ok else "FAIL", got["name"][:44], got["verdict"],
                 got["why"][:90]))
    print("\n%d entries, %d could not be failed" % (len(entries), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
