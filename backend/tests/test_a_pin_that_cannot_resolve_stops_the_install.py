"""A requirement that cannot be installed on the machine we ship to stops the
whole file at that line, not just that package.

#316, from a real install on the A34 (aarch64, Termux, Python 3.14.10):
requirements.txt pinned indic-transliteration>=2.7, and every 2.7.x release of
it ships exactly one file - a manylinux_2_34_x86_64 wheel - with no sdist. On
the phone pip said "Could not find a version that satisfies the requirement
indic-transliteration>=2.7" and stopped there. It does not skip an
unsatisfiable line: ddgs, edge-tts, sherpa-onnx and the transliterator itself,
everything below line 20, never installed. One x86-only pin left the phone
with no search, no voice and no local TTS at once.

So the check is a property of the file, not of one package: every declared
requirement has to admit a release that a machine with no wheel built for it
can still install - an sdist, or a py3-none-any wheel. The release facts come
from tests/fixtures/platform_audit.json, written by scripts/platform_audit.py,
so this test needs no network; a requirement with no entry in that file is a
red of its own, because an unaudited pin is how the last one got in.
"""
import datetime
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
REQ = os.path.join(BACKEND, "requirements.txt")
AUDIT = os.path.join(HERE, "fixtures", "platform_audit.json")

_NAME = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)")
_FLOOR = re.compile(r">=\s*([0-9][0-9A-Za-z.*-]*)")
_PIN = re.compile(r"==\s*([0-9][0-9A-Za-z.*-]*)")


def canon(name: str) -> str:
    """The name the way pip compares it (PEP 503), so PyYAML and pyyaml are
    the same package and the fixture can be keyed one way."""
    return re.sub(r"[-_.]+", "-", name).lower()


def declared(path: str = REQ) -> list[tuple[str, str]]:
    """(name, specifier) for every package the file declares, in order. A
    commented line is not a declaration: both files comment the optional
    lanes, and those are deliberately not installed."""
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
            if canon(name) in seen:
                continue
            seen.add(canon(name))
            out.append((name, line[len(name):].strip()))
    return out


def floor(spec: str) -> str:
    """The lowest version a specifier allows, or "" when it allows any."""
    m = _PIN.search(spec) or _FLOOR.search(spec)
    return m.group(1) if m else ""


def vkey(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v))


# how old the release table may be before it stops being evidence for a pin:
# a fixture nobody has regenerated is describing releases that have moved on,
# and it goes on vouching for whatever the file says today
#
# A dated consequence, said here so whoever meets it knows what it is: the
# fixture was read on 2026-12-20, so this file goes RED on 2027-06-18 for
# everyone - not because anything broke, but because the table will then be
# older than this limit. The fix is one command, not an investigation:
#
#     python3 backend/scripts/platform_audit.py --write
#
# which re-reads PyPI and stamps a new `queried_at`. Nothing else in the test
# changes. A canfail entry dates the table to last year on purpose and
# requires that red, so the red is a proven behaviour, not an accident.
MAX_AGE_DAYS = 180


def audit() -> dict:
    """The whole document: the packages, and when PyPI was asked."""
    with open(AUDIT, encoding="utf-8") as f:
        return json.load(f)


def test_every_declared_requirement_can_install_without_a_wheel_for_one_machine():
    """The floor is at or below the newest release that ships an sdist or a
    py3-none-any wheel: a machine with no prebuilt wheel for its architecture
    can install that one, and that is the machine the phone is."""
    facts = audit()["packages"]
    bad = []
    for name, spec in declared():
        got = facts.get(canon(name))
        if got is None:
            bad.append("%s has no audit entry - run "
                       "backend/scripts/platform_audit.py --write" % name)
            continue
        if got.get("error"):
            bad.append("%s could not be audited (%s)" % (name, got["error"]))
            continue
        low = floor(spec)
        ceiling = got.get("newest_universal") or ""
        if not low:
            continue
        if not ceiling:
            bad.append("%s: no release of it can be installed without a wheel "
                       "built for one machine" % name)
        elif vkey(low) > vkey(ceiling):
            bad.append(
                "%s%s: the floor is above %s, the newest release a box "
                "without an x86_64 wheel can install - pip stops the whole "
                "file at this line" % (name, spec, ceiling))
    assert not bad, "\n".join(bad)


def test_the_audit_covers_the_file_and_nothing_else():
    """A stale table is a table nobody re-ran: every declared package has an
    entry, and an entry for a package the file no longer declares is removed
    by rerunning the script rather than left to describe a dependency that is
    gone."""
    facts = audit()["packages"]
    named = {canon(n) for n, _s in declared()}
    missing = sorted(named - set(facts))
    stale = sorted(set(facts) - named)
    assert not missing, (
        "no audit entry for %s - run backend/scripts/platform_audit.py "
        "--write" % ", ".join(missing))
    assert not stale, (
        "the audit still describes %s, which requirements.txt no longer "
        "declares - rerun backend/scripts/platform_audit.py --write"
        % ", ".join(stale))


def test_the_audit_is_young_enough_to_be_evidence():
    """The table is a measurement, not a fact: it says what PyPI published on
    the day it was written. Past MAX_AGE_DAYS it is a record whose freshness is
    invisible - it would go on passing a pin written today against releases
    from last season - so it reds instead, and the red says the age and the
    command that refreshes it."""
    got = audit()
    stamp = str(got.get("queried_at") or "")
    assert stamp, (
        "the audit carries no queried_at, so nothing can tell how old it is - "
        "rerun backend/scripts/platform_audit.py --write")
    when = datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=datetime.timezone.utc)
    age = (datetime.datetime.now(datetime.timezone.utc) - when).days
    assert age <= MAX_AGE_DAYS, (
        "the release table was read %d days ago (%s) and is no longer "
        "evidence for these pins - rerun backend/scripts/platform_audit.py "
        "--write" % (age, stamp))
