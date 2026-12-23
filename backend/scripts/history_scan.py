"""Scan this repository's history for the owner's personal data.

Twice a scrub looked at the tree while the deleted file's object stayed in the
history, and the export came back with every clone. So this reads objects, not
paths, and it also checks that no branch ref is parked on history older than
the rebuilt main - a branch left behind is old history with a name on it.

THE PATTERNS DO NOT LIVE IN THIS FILE (2026-12-19). The first version of this
script hardcoded the values it was hunting for, which made the scanner the leak
it exists to prevent: a public branch whose tree carried the owner's number in
plain, spaced and base64 forms, all in a regex. A tool that names what it is
looking for cannot be committed to the repository it is scanning.

They come from outside the repo instead: the file named by
STICK_PRIVACY_PATTERNS, or ~/.config/stick/privacy-patterns. One pattern per
line, `name = regex`, where the regex is a Python bytes pattern:

    phone    = re:9\\d{9}
    address  = re:[a-z0-9._%+-]+@example\\.com

A gate that cannot find its patterns is not a pass: it exits 2 and says so,
because "no patterns configured" and "nothing found" must never read the same.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

#: commits that carry chat content that must never be reachable again. A sha is
#: not a secret, so these stay in the file.
FORBIDDEN_ANCESTORS = ("e52015ce", "82a165b8", "01e155e0", "524bfe61")

DEFAULT_PATTERNS = os.path.join("~", ".config", "stick", "privacy-patterns")


def patterns_path(explicit: str | None = None) -> str:
    """Where the patterns are: the flag, the environment, or the default."""
    if explicit:
        return os.path.expanduser(explicit)
    env = os.environ.get("STICK_PRIVACY_PATTERNS")
    if env:
        return os.path.expanduser(env)
    return os.path.expanduser(DEFAULT_PATTERNS)


def load_patterns(path: str) -> dict:
    """Read `name = regex` lines into compiled byte patterns.

    An unreadable or empty file is not "nothing to find": it raises, and the
    caller turns that into the exit code that says the gate did not run.
    """
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        print("privacy scan: cannot read patterns at %s (%s). "
                  "A scan without patterns is not a pass." % (path, e.strerror or e),
                  file=sys.stderr)
        raise SystemExit(2)
    out = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            print("privacy scan: %r in %s is not `name = regex`" % (line, path),
                  file=sys.stderr)
            raise SystemExit(2)
        name, rx = line.split("=", 1)
        rx = rx.strip()
        if rx.startswith("re:"):
            rx = rx[3:]
        try:
            out[name.strip()] = re.compile(rx.encode())
        except re.error as e:
            print("privacy scan: %r does not compile (%s)" % (rx, e),
                  file=sys.stderr)
            raise SystemExit(2)
    if not out:
        print("privacy scan: %s has no patterns in it. A scan without "
              "patterns is not a pass." % path, file=sys.stderr)
        raise SystemExit(2)
    return out


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def blob_ids() -> list:
    out = _git("cat-file", "--batch-all-objects",
               "--batch-check=%(objectname) %(objecttype) %(objectsize)")
    rows = []
    for line in out.split("\n"):
        parts = line.split()
        if len(parts) == 3 and parts[1] == "blob":
            rows.append((parts[0], int(parts[2])))
    return rows


def scan(patterns: dict, max_bytes: int = 4_000_000) -> dict:
    counts = {name: 0 for name in patterns}
    proc = subprocess.Popen(["git", "cat-file", "--batch"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    for sha, size in blob_ids():
        if size > max_bytes:
            continue
        proc.stdin.write((sha + "\n").encode())
        proc.stdin.flush()
        proc.stdout.readline()
        data = proc.stdout.read(size)
        proc.stdout.read(1)
        for name, rx in patterns.items():
            if rx.search(data):
                counts[name] += 1
    proc.stdin.close()
    proc.wait()
    return counts


def stale_refs(main: str = "origin/main") -> list:
    """Branch refs whose tip does not have main as an ancestor."""
    stale = []
    refs = _git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/remotes/origin")
    for line in refs.strip().split("\n"):
        if not line.strip():
            continue
        name, sha = line.split()
        if name.endswith("/HEAD") or name == main:
            continue
        rc = subprocess.run(["git", "merge-base", "--is-ancestor", main, sha],
                            capture_output=True).returncode
        if rc != 0:
            stale.append((name, sha))
    return stale


def _arg(flag: str) -> str | None:
    if flag in sys.argv:
        i = sys.argv.index(flag)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return None


def main_() -> int:
    if "--refs-only" in sys.argv:
        stale = stale_refs()
        print("stale refs      %d" % len(stale))
        for name, sha in stale:
            print("  %s %s" % (name, sha))
        return 0 if not stale else 1
    path = patterns_path(_arg("--patterns"))
    patterns = load_patterns(path)
    counts = scan(patterns)
    stale = stale_refs()
    for name, n in counts.items():
        print("%-16s %d" % (name, n))
    print("stale refs      %d" % len(stale))
    for name, sha in stale:
        print("  %s %s" % (name, sha))
    return 0 if not any(counts.values()) and not stale else 1


if __name__ == "__main__":
    sys.exit(main_())
