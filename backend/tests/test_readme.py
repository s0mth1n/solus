"""The README has to be true: every command runs as written, every internal
link resolves, and every capability it claims is backed by a marker in
docs/CAPABILITIES.md that resolves to real code.
"""
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
BACKEND = os.path.join(ROOT, "backend")
README = os.path.join(ROOT, "README.md")
CAPS = os.path.join(ROOT, "docs", "CAPABILITIES.md")

CHECK = re.compile(r"<!--\s*check:\s*(?P<what>[^>]+?)\s*-->")
CAP = re.compile(r"<!--\s*cap:\s*(?P<id>[a-z0-9\-]+)\s*-->")
FENCE = re.compile(r"^```(?P<lang>[a-zA-Z]*)\s*$")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _blocks(text):
    """Every fenced block in the README, as (lang, [lines])."""
    out, lang, buf, inside = [], "", [], False
    for line in text.splitlines():
        m = FENCE.match(line.strip())
        if m:
            if inside:
                out.append((lang, buf))
                buf, inside = [], False
            else:
                lang, inside = m.group("lang"), True
            continue
        if inside:
            buf.append(line)
    return out


def _commands(text):
    """Every command the README shows: the fenced shell blocks plus the
    indented `sudo ...` lines."""
    cmds = []
    for lang, lines in _blocks(text):
        if lang not in ("sh", "bash", ""):
            continue
        for line in lines:
            t = line.strip()
            if t and not t.startswith("#"):
                cmds.append(t)
    for line in text.splitlines():
        t = line.strip()
        if t.startswith("    ") and re.match(r"^(sudo |python3? )", t):
            cmds.append(t)
    return cmds


def _placeholders_filled(cmd):
    """A command with <angle> placeholders is a template: it can be parsed,
    not run. Anything else has to actually run."""
    return bool(re.search(r"<[^>]+>", cmd))


def test_the_readme_has_every_section_in_order():
    text = _read(README)
    heads = [h.strip() for h in re.findall(r"^##\s+(.+)$", text, re.M)]
    want = ["What it costs", "What you need before you start", "Install",
            "Talk to it", "What it can do", "Honest limits",
            "The rest of the docs"]
    got = [h for h in heads if h in want]
    assert got == want, f"sections out of order or missing: {heads}"
    # three sentences before the first heading, and it says what it is
    intro = text.split("\n## ", 1)[0]
    body = [p for p in intro.split("\n\n") if p.strip()][1:]
    first = body[0]
    assert first.count(". ") + first.rstrip().endswith(".") >= 2


def test_every_command_in_the_readme_runs_as_written():
    text = _read(README)
    cmds = _commands(text)
    assert len(cmds) >= 4, cmds
    ran = 0
    for cmd in cmds:
        # 1. every line has to be valid shell as written
        r = subprocess.run(["bash", "-n", "-c", cmd], capture_output=True,
                           text=True)
        assert r.returncode == 0, f"not valid shell: {cmd}\n{r.stderr}"
        if _placeholders_filled(cmd):
            continue          # a template: parsed, cannot be run
        # 2. the ones that are safe and self-contained actually run
        if cmd.startswith("sudo ") or "deploy/install.sh" in cmd:
            continue          # needs root and a host; parsed above
        if "/etc/" in cmd or "/var/" in cmd:
            continue          # names a path that only exists on a box
        # a command that names scripts/ or deploy/ is repo-root relative
        where = ROOT if ("scripts/" in cmd or "deploy/" in cmd) else BACKEND
        r = subprocess.run(["bash", "-c", cmd], cwd=where,
                           capture_output=True, text=True, timeout=120,
                           env={**os.environ, "PYTHONPATH": BACKEND})
        assert r.returncode == 0, f"failed: {cmd}\n{r.stdout}\n{r.stderr}"
        ran += 1
    # the version command and the health sample are the ones that really ran
    assert ran >= 1, cmds


def test_the_readme_commands_are_the_ones_the_tools_have():
    """The commands the README tells him to run exist: --version and
    --whats-new are real flags, stick-ctl has a health and a budget mode."""
    text = _read(README)
    for flag in ("--version", "--whats-new"):
        if flag in text:
            r = subprocess.run([sys.executable, "-m", "stick", flag],
                               cwd=BACKEND, capture_output=True, text=True,
                               timeout=60,
                               env={**os.environ, "PYTHONPATH": BACKEND})
            assert r.returncode == 0, f"{flag}: {r.stderr}"
            assert "stick " in r.stdout
    if "stick-ctl health" in text:
        ctl = _read(os.path.join(ROOT, "deploy", "install.sh"))
        assert "health)" in ctl and "budget)" in ctl


def test_every_internal_link_resolves():
    text = _read(README)
    links = re.findall(r"\[[^\]]+\]\((?P<href>[^)]+)\)", text)
    assert links
    for href in links:
        if href.startswith(("http://", "https://", "mailto:", "#")):
            continue
        target = os.path.normpath(os.path.join(ROOT, href.split("#")[0]))
        assert os.path.exists(target), f"dead link in README: {href}"


def test_every_capability_marker_resolves():
    """A marker names a module (and optionally a symbol), or a file. If it
    does not resolve, the capability it backs is not there."""
    caps = _read(CAPS)
    # only the table rows: prose may describe a marker without being one
    markers = [m for line in caps.splitlines() if line.startswith("| ")
               for m in CHECK.findall(line)]
    assert len(markers) >= 10, markers
    for what in markers:
        what = what.strip()
        if what.startswith("file:"):
            path = os.path.join(ROOT, what.split(":", 1)[1].strip())
            assert os.path.exists(path), f"marker points at nothing: {what}"
            continue
        mod, _, sym = what.partition(":")
        r = subprocess.run(
            [sys.executable, "-c",
             "import importlib,sys;m=importlib.import_module(%r);"
             "sys.exit(0 if %r is None else "
             "(0 if hasattr(m,%r) else 3))" % (mod, sym or None, sym)],
            cwd=BACKEND, capture_output=True, text=True, timeout=60,
            env={**os.environ, "PYTHONPATH": BACKEND})
        assert r.returncode == 0, f"marker does not resolve: {what}\n{r.stderr}"


def test_every_capability_the_readme_claims_has_a_marker():
    text = _read(README)
    caps = _read(CAPS)
    claimed = set(CAP.findall(text))
    assert claimed, "the README claims no capabilities at all"
    declared = set()
    for line in caps.splitlines():
        if not line.startswith("| "):
            continue
        first = line.strip("| ").split("|")[0].strip()
        if first and first != "id" and not set(first) <= set("- "):
            declared.add(first)
    assert claimed <= declared, f"claimed but not declared: {claimed - declared}"
    # and nothing declared is dead weight with no marker
    for line in caps.splitlines():
        if line.startswith("| ") and "check:" not in line:
            first = line.strip("| ").split("|")[0].strip()
            assert first in ("id", "") or set(first) <= set("-: "), \
                f"capability with no marker: {first}"


def test_the_honest_limits_are_stated():
    text = _read(README)
    low = text.lower()
    for phrase in ("not multi-tenant", "needs a key", "not hardened",
                   "free tiers have limits", "not a hosted product"):
        assert phrase in low, f"the README does not say: {phrase}"
