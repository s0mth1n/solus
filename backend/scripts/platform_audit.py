"""Which requirements can a box without an x86_64 wheel install?

#316: requirements.txt pinned indic-transliteration>=2.7, and every 2.7.x
release of it publishes exactly one file - a manylinux_2_34_x86_64 wheel -
with no sdist. On the phone (aarch64, Termux, Python 3.14) pip could not
satisfy that line, and pip does not skip an unsatisfiable requirement: it
stops the whole file there, so ddgs, edge-tts, sherpa-onnx and the
transliterator itself - everything below the line - never installed. One
x86-only pin left the phone with no search, no voice and no local TTS at once.

The pin cannot answer this on its own, so this asks PyPI: for each declared
package, what is the newest release that ships an artifact any machine can
install (an sdist, or a py3-none-any wheel), and is the declared floor at or
below it? A floor above that ceiling is a line that resolves on the machine it
was written on and nowhere else.

    cd backend && python3 scripts/platform_audit.py           # the table
    cd backend && python3 scripts/platform_audit.py --write   # refresh the fixture

tests/test_a_pin_that_cannot_resolve_stops_the_install.py reads
tests/fixtures/platform_audit.json, so the suite itself stays offline; this
script is what refreshes that file, and what a lane runs before it raises a
floor.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
REQ = os.path.join(BACKEND, "requirements.txt")
FIXTURE = os.path.join(BACKEND, "tests", "fixtures", "platform_audit.json")

_NAME = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)")
_FLOOR = re.compile(r">=\s*([0-9][0-9A-Za-z.*-]*)")
_PIN = re.compile(r"==\s*([0-9][0-9A-Za-z.*-]*)")
# a release candidate is not what a floor resolves to, so it never counts as
# the newest anything
_PRE = re.compile(r"(?:^|[.\-_])(a|b|c|rc|alpha|beta|pre|dev|post)[.\-_]?[0-9]*$",
                  re.I)


def declared(path: str = REQ) -> list[tuple[str, str]]:
    """(name, specifier) for every package the file declares, in order.

    A commented line is not a declaration here: the two files use comments for
    the optional lanes as well, and those are deliberately not installed."""
    out: list[tuple[str, str]] = []
    seen = set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if not line or line.startswith("-"):
                continue
            m = _NAME.match(line)
            if not m:
                continue
            name = m.group(1)
            if name.lower() in seen:
                continue
            seen.add(name.lower())
            out.append((name, line[len(name):].strip()))
    return out


def floor(spec: str) -> str:
    """The lowest version the specifier allows, or "" when it has no floor."""
    m = _PIN.search(spec) or _FLOOR.search(spec)
    return m.group(1) if m else ""


def vkey(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v))


def _stable(v: str) -> bool:
    return not _PRE.search(v)


def universal(files: list) -> str:
    """How this release can be installed on a machine with no wheel for it:
    "sdist", "py3-none-any", or "" when it cannot."""
    for f in files:
        if f.get("packagetype") == "sdist":
            return "sdist"
    for f in files:
        fn = str(f.get("filename") or "")
        if fn.endswith("-py3-none-any.whl") or fn.endswith(
                "-py2.py3-none-any.whl"):
            return "py3-none-any"
    return ""


def archs(files: list) -> list[str]:
    """The architectures the newest release ships a wheel for, roughly: it is
    for the table a person reads, not for a resolver."""
    seen = set()
    for f in files:
        if f.get("packagetype") != "bdist_wheel":
            continue
        fn = str(f.get("filename") or "")
        if "none-any" in fn:
            seen.add("any")
        elif "android" in fn:
            seen.add("android")
        elif "aarch64" in fn or "arm64" in fn:
            seen.add("aarch64")
        elif "x86_64" in fn or "amd64" in fn or "win" in fn:
            seen.add("x86_64")
        elif "macosx" in fn or "universal2" in fn:
            seen.add("macos")
        else:
            seen.add("other")
    return sorted(seen)


def now() -> str:
    """The moment the table was read, to the second, in UTC.

    A table with no date is a record whose freshness is invisible: it goes on
    vouching for whatever requirements.txt says today long after the releases
    it describes have moved. The fixture carries this stamp and the test reds
    when it is old, so the next pin meets an audit that is current rather than
    one that merely exists (#316 review, 2cce55bb)."""
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def canon(name: str) -> str:
    """A distribution name the way pip compares it (PEP 503): case and runs of
    - _ . do not matter, and the fixture is keyed this way so a lookup is a
    lookup rather than a guess at the author's capitalisation."""
    return re.sub(r"[-_.]+", "-", name).lower()


def one(name: str) -> dict:
    url = "https://pypi.org/pypi/%s/json" % name
    with urllib.request.urlopen(url, timeout=30) as r:
        data = json.load(r)
    releases = data.get("releases") or {}
    stable = [v for v in releases if _stable(v) and releases[v]]
    if not stable:
        return {"error": "no stable release"}
    newest = max(stable, key=vkey)
    usable = [v for v in stable if universal(releases[v])]
    ceiling = max(usable, key=vkey) if usable else ""
    return {"newest": newest,
            "newest_universal": ceiling,
            "universal_kind": universal(releases.get(newest, [])),
            "newest_archs": archs(releases.get(newest, []))}


def audit(rows=None) -> dict:
    rows = rows if rows is not None else declared()
    out = {}
    for name, _spec in rows:
        try:
            out[canon(name)] = one(name)
        except Exception as e:      # noqa: BLE001 - one package, not the run
            out[name] = {"error": "%s: %s" % (type(e).__name__, e)}
    return out


def verdict(name: str, spec: str, got: dict) -> str:
    if got.get("error"):
        return "unknown: " + got["error"]
    f = floor(spec)
    if not f:
        return "ok (no floor)"
    ceiling = got.get("newest_universal") or ""
    if not ceiling:
        return "RED: no release can be installed without a wheel for one machine"
    if vkey(f) > vkey(ceiling):
        return ("RED: floor %s is above %s, the newest release a box without "
                "an x86_64 wheel can install" % (f, ceiling))
    return "ok"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--requirements", default=REQ)
    ap.add_argument("--fixture", default=FIXTURE)
    ap.add_argument("--write", action="store_true",
                    help="rewrite the fixture the test reads")
    args = ap.parse_args(argv[1:])

    rows = declared(args.requirements)
    got = audit(rows)
    worst = 0
    print("%-24s %-10s %-10s %-12s %-26s %s" % (
        "package", "newest", "universal", "kind", "archs of newest", "verdict"))
    for name, spec in rows:
        v = verdict(name, spec, got[canon(name)])
        if v.startswith("RED") or v.startswith("unknown"):
            worst = 1
        print("%-24s %-10s %-10s %-12s %-26s %s" % (
            name, got[canon(name)].get("newest", "?"),
            got[canon(name)].get("newest_universal", "-"),
            got[canon(name)].get("universal_kind", "-"),
            ",".join(got[canon(name)].get("newest_archs") or []) or "-", v))
    print("\nread from PyPI at %s" % now())
    if args.write:
        with open(args.fixture, "w", encoding="utf-8") as f:
            json.dump({"queried_at": now(), "packages": got}, f, indent=1,
                      sort_keys=True)
            f.write("\n")
        print("wrote %s" % args.fixture)
    return worst


if __name__ == "__main__":
    sys.exit(main(sys.argv))
