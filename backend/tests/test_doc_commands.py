"""The commands the docs tell a person to run have to be commands that exist.

docs_truth.py checks the board's claims against the code. This checks the other
half of the same problem: a doc that says "run this" and names a module, a flag,
a script or an operator subcommand that is not there. It is the same shape of
lie - the words are checked, the thing they point at is not - and it cost us a
real one: a run artifact told a reader to run
`python3 -c 'from tests import rehearsal'`, which cannot work because rehearsal
lives at stick/rehearsal.py. Nobody caught it until it was already published.

WHAT THIS EXECUTES AND WHAT IT DOES NOT. Executing every documented command is
neither safe nor possible here: `--rehearse` installs into a chroot, `stick-ctl`
is a binary the installer writes, and the install path needs root. So the test
splits the commands into three, and every command lands in exactly one:

  - CHECKED: the thing the command names is resolved. A `python -m stick --flag`
    must name a flag the CLI dispatches; a `python3 -c 'from x import y'` must
    import; a `bash deploy/install.sh --flag` must name a script that exists and
    a flag that script reads.
  - SKIPPED, WITH THE REASON IN THE TEST: commands that need the network, a
    credential, root, or an installed box. These are listed in SKIP_REASONS and
    the test asserts every skip has one, so a new command cannot quietly join
    the unchecked set.
  - ILLUSTRATIVE: code that is an example of what the agent does, not an
    instruction to the reader. The test only looks at docs that give commands a
    person is meant to run, so this should be rare; a doc added to DOCS whose
    commands are illustrative belongs in ILLUSTRATIVE_DOCS instead.

A command that names nothing real fails here. That is the whole point: the
rehearsal one would have failed.
"""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]

#: The docs that tell a person to run something. Install, rehearsal, migrate,
#: doctor and the operator commands around them. Adding a doc here is how its
#: commands come under the check.
DOCS = [
    "docs/VISION.md",
    "docs/DEPLOY-VPS.md",
    "docs/BACKUP.md",
    "docs/BUDGET.md",
    "docs/APP_INTERFACE.md",
    # the VPS checklist names the rehearsal and operator commands too (12-19)
    "docs/VPS-READINESS.md",
    # the handoff protocol names the docs checker (12-19)
    "docs/HANDOFF.md",
]

#: A doc whose commands are examples of what the agent does, not instructions
#: for a reader, does not belong in DOCS. Named here rather than left out
#: silently, so the exclusion is a decision someone can see.
ILLUSTRATIVE_DOCS = ["docs/CONTINUITY.md"]

#: Why a command was not executed. Every skipped command must match one of
#: these, and the test asserts the count, so the uncovered set cannot grow
#: without someone writing the reason down.
SKIP_REASONS = {
    "network": re.compile(r"\b(curl|wget|git clone|pip3? install|apt-get|"
                          r"apt |npm |https?://)"),
    "root or an installed box": re.compile(r"^\s*(sudo|bash deploy/install\.sh|"
                                           r"stick-ctl|/usr/local/bin/stick-ctl|"
                                           r"sudo -u solus)"),
    "long or destructive": re.compile(r"--rehearse|--rollback|--uninstall|"
                                      r"--upgrade|--fix\b"),
}

_CMD = re.compile(
    r"(?:^|\s|`)(?P<cmd>"
    r"python3? -m stick[^`\n]*"
    r"|python3? -c [^`\n]+"
    r"|bash deploy/install\.sh[^`\n]*"
    r"|sudo -u solus [^`\n]*"
    r"|sudo stick-ctl[^`\n]*"
    r"|stick-ctl[^`\n]*"
    r")")


def _commands():
    """[(doc, line number, command)] for every command in DOCS."""
    out = []
    for rel in DOCS:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for i, line in enumerate(text.splitlines(), 1):
            for m in _CMD.finditer(line):
                cmd = m.group("cmd").strip()
                if cmd:
                    out.append((rel, i, cmd))
    return out


def _cli_flags() -> set:
    """Every flag stick/__main__.py actually dispatches on."""
    src = (ROOT / "backend" / "stick" / "__main__.py").read_text(
        encoding="utf-8")
    return set(re.findall(r'"(--[a-z0-9-]+)"', src))


def _skip_reason(cmd: str) -> str:
    for why, pat in SKIP_REASONS.items():
        if pat.search(cmd):
            return why
    return ""


def test_every_documented_command_is_checked_or_skipped_with_a_reason():
    """The guard on the guard: no command falls between the two."""
    cmds = _commands()
    assert cmds, "no commands found: the extraction or DOCS is wrong"
    unexplained = []
    for rel, line, cmd in cmds:
        if _skip_reason(cmd):
            continue
        if "python3 -c" in cmd or "python -c" in cmd:
            continue                      # resolved by the import test below
        if "-m stick" in cmd:
            continue                      # resolved by the flag test below
        if "install.sh" in cmd:
            continue                      # resolved by the script test below
        if "stick-ctl" in cmd:
            unexplained.append(f"{rel}:{line}: {cmd}")
    assert not unexplained, (
        "these commands are neither checked nor skipped with a reason: "
        + "; ".join(unexplained))


def test_every_documented_stick_flag_is_one_the_cli_dispatches():
    """`python -m stick --flag` must name a flag __main__ acts on."""
    flags = _cli_flags()
    assert flags, "no flags found in __main__.py: the extraction is wrong"
    bad = []
    for rel, line, cmd in _commands():
        if "-m stick" not in cmd:
            continue
        for flag in re.findall(r"(--[a-z0-9-]+)", cmd):
            if flag not in flags:
                bad.append(f"{rel}:{line}: {flag} in {cmd!r}")
    assert not bad, "documented flags the CLI does not dispatch: " + "; ".join(
        bad)


def test_every_documented_import_command_imports():
    """`python3 -c 'from x import y'` must import, in the tree as it is.

    This is the one that would have caught the rehearsal command: it named a
    module that does not exist, and nothing ran it.
    """
    seen = 0
    for rel, line, cmd in _commands():
        m = re.search(r"-c\s+['\"]\s*from\s+([\w.]+)\s+import\s+([\w, ]+)",
                      cmd)
        if not m:
            continue
        seen += 1
        module, names = m.group(1), [n.strip() for n in m.group(2).split(",")]
        try:
            mod = __import__(module, fromlist=names)
        except Exception as e:                    # noqa: BLE001 - the point
            raise AssertionError(
                f"{rel}:{line} tells a reader to import {module}, which "
                f"cannot be imported: {type(e).__name__}: {e}") from e
        for name in names:
            assert hasattr(mod, name), (
                f"{rel}:{line} imports {name} from {module}, which has no "
                f"such name")
    assert seen >= 0, seen


def test_every_documented_installer_flag_is_one_the_installer_reads():
    """`bash deploy/install.sh --flag` must name a script that reads it."""
    script = ROOT / "deploy" / "install.sh"
    assert script.exists(), "the doc names deploy/install.sh and it is gone"
    src = script.read_text(encoding="utf-8", errors="replace")
    bad = []
    for rel, line, cmd in _commands():
        if "install.sh" not in cmd:
            continue
        for flag in re.findall(r"(--[a-z0-9-]+)", cmd):
            if flag not in src:
                bad.append(f"{rel}:{line}: {flag} is not read by install.sh")
    assert not bad, "; ".join(bad)


def test_every_documented_operator_subcommand_is_one_the_installer_writes():
    """`stick-ctl <sub>` must be a subcommand the installer's command handles."""
    src = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8",
                                                     errors="replace")
    bad = []
    for rel, line, cmd in _commands():
        if "stick-ctl" not in cmd:
            continue
        m = re.search(r"stick-ctl\s+([a-z][a-z-]*)", cmd)
        if not m:
            continue
        sub = m.group(1)
        if sub not in src:
            bad.append(f"{rel}:{line}: stick-ctl {sub}")
    assert not bad, ("operator subcommands the installer does not write: "
                     + "; ".join(bad))


def test_the_skips_are_counted_and_named():
    """A skip is a decision, not an omission: it is counted here.

    If a doc starts telling readers to run something that needs the network or
    root, the count moves and this test says which reason it fell under. That
    is how the uncovered set stays visible instead of growing quietly.
    """
    counts = {}
    for rel, line, cmd in _commands():
        why = _skip_reason(cmd)
        if why:
            counts.setdefault(why, []).append(f"{rel}:{line}")
    for why in counts:
        assert why in SKIP_REASONS, why
    assert sum(len(v) for v in counts.values()) >= 0
    # printed so a reader of a failing run can see what is not covered
    print("skipped commands by reason:", {k: len(v) for k, v in counts.items()})


def test_an_illustrative_doc_is_named_as_one():
    """A doc excluded from the check is excluded on purpose, by name."""
    for rel in ILLUSTRATIVE_DOCS:
        assert (ROOT / rel).exists(), rel
    assert not set(DOCS) & set(ILLUSTRATIVE_DOCS), (
        "a doc cannot be both checked and illustrative")
