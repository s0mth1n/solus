"""Does this environment actually contain what requirements.txt declares?

A venv that is thirty packages short does not fail loudly: every import that
needs one of them fails as a test, and the box looks like broken code. That is
what happened to a 440-file sweep - a short environment was read as a broken
build, and the real failures were buried under it.

So the install says it in his terms before anything on that box reports a test
result: how many declared packages are missing and which ones. It is a guard,
not a resolver - it reads the declaration and asks the environment, and it does
not try to fix anything.

Usage: python -m stick.envcheck backend/requirements.txt
Prints the sentence and exits 1 when something is missing, prints nothing and
exits 0 when the environment is complete.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys

# "indic-transliteration>=2.7" -> "indic-transliteration"; a line that is a
# flag (-r, --index-url) or a comment is not a package
_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

# asks the environment for the distributions it actually has, by the same
# normalisation the packaging spec uses, so "PyYAML" and "pyyaml" agree
_ASK = r"""
import importlib.metadata as m, json, re, sys
def norm(n):
    return re.sub(r"[-_.]+", "-", n).lower()
wanted = json.load(sys.stdin)
have = set()
for d in m.distributions():
    try:
        name = d.metadata["Name"]
    except Exception:
        name = None
    if name:
        have.add(norm(name))
print(json.dumps(sorted(n for n in wanted if norm(n) not in have)))
"""


def declared(path: str) -> list[str]:
    """Every package the file declares, in the order it declares them."""
    names: list[str] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if not line or line.startswith("-"):
                continue
            m = _NAME.match(line)
            if m and m.group(1) not in names:
                names.append(m.group(1))
    return names


def missing(python: str, names: list[str]) -> list[str]:
    """Which of these the given interpreter cannot find. Raises OSError or
    ValueError when the interpreter itself cannot answer: a guard that cannot
    measure must not report a complete environment."""
    p = subprocess.run([python, "-c", _ASK], input=json.dumps(names),
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise ValueError((p.stderr or p.stdout or "").strip()[:200])
    return list(json.loads(p.stdout or "[]"))


def sentence(gone: list[str], total: int) -> str:
    """His terms: how many of how many, and which. Not pip output."""
    if not gone:
        return ""
    shown = ", ".join(gone[:8])
    if len(gone) > 8:
        shown += " and %d more" % (len(gone) - 8)
    return ("this install is missing %d of %d declared packages (%s). "
            "The app will fail on the imports that need them, and every test "
            "on this box will look like a broken build until they are there. "
            "Install them with: venv/bin/pip install -r requirements.txt"
            % (len(gone), total, shown))


def main(argv: list[str]) -> int:
    path = argv[1] if len(argv) > 1 else "requirements.txt"
    python = argv[2] if len(argv) > 2 else sys.executable
    names = declared(path)
    try:
        gone = missing(python, names)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        print("could not read this environment's packages (%s), so nothing is "
              "known about it" % str(e)[:160])
        return 1
    said = sentence(gone, len(names))
    if said:
        print(said)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
