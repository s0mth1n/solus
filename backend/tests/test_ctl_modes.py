"""solus-ctl's modes and the table that documents them have to agree.

The operator command is written by deploy/install.sh and described in
docs/DEPLOY-VPS.md. A mode nobody documented is a mode nobody will use, and a
documented mode that is not there is a lie, so this reads both and compares.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
INSTALL = os.path.join(ROOT, "deploy", "install.sh")
DOC = os.path.join(ROOT, "docs", "DEPLOY-VPS.md")

# the case labels inside the solus-ctl writer
_LABELS = re.compile(r"^  (?P<modes>[a-z|-]+)\)\s", re.M)
_ROW_MODE = re.compile(r"`(?P<mode>[a-z][a-z-]+)`")


def _documented() -> set:
    """Every backticked mode named in a table row of the doc."""
    out = set()
    for line in open(DOC, encoding="utf-8").read().splitlines():
        if not line.startswith("| "):
            continue
        out.update(_ROW_MODE.findall(line))
    return out


def _ctl_text() -> str:
    text = open(INSTALL, encoding="utf-8").read()
    start = text.index("cat > \"$BIN_DIR/solus-ctl\"")
    return text[start:text.index("SH\n", start)]


def _modes() -> set:
    out = set()
    for m in _LABELS.finditer(_ctl_text()):
        for mode in m.group("modes").split("|"):
            if mode:
                out.add(mode)
    return out


def test_every_mode_the_installer_writes_is_documented():
    documented = _documented()
    assert documented, "the doc has no mode table"
    missing = _modes() - documented
    assert not missing, f"undocumented solus-ctl modes: {sorted(missing)}"


def test_every_documented_mode_exists():
    documented = _documented()
    assert not (documented - _modes()), \
        f"documented but not in the installer: {sorted(documented - _modes())}"


def test_the_usage_line_lists_the_modes():
    ctl = _ctl_text()
    usage = re.search(r'echo "usage: solus-ctl (?P<list>[^"]+)"', ctl)
    assert usage
    listed = set(usage.group("list").split("|"))
    assert listed == _modes(), (sorted(listed), sorted(_modes()))
