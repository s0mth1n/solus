"""Every script CI runs by path is executable in git.

The docs job failed on its first real run with `Process completed with exit
code 126` - "found but not executable" - because `backend/scripts/docs-check.sh`
is tracked mode 100644 and ci.yml runs it as `backend/scripts/docs-check.sh`
rather than through an interpreter. The check is green on a developer's box,
where the file usually has the bit set locally, and red only in CI, which is
the worst place to find it.

So: any command in ci.yml whose first word is a path in this repo must be
tracked 100755. Commands that go through `python`, `pip`, `sudo` and the like
are not checked, because their mode does not matter.
"""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
PATH_COMMAND = re.compile(r"^(?:\./)?((?:backend|scripts|tools|deploy)/\S+)$")


def _direct_scripts():
    """Paths ci.yml runs directly, as opposed to through an interpreter."""
    out = []
    for line in WORKFLOW.read_text().splitlines():
        stripped = line.strip()
        if not stripped.startswith(("- run:", "run:")):
            continue
        command = stripped.split("run:", 1)[1].strip()
        first = command.split()[0] if command.split() else ""
        match = PATH_COMMAND.match(first)
        if match:
            out.append(match.group(1))
    return out


def _mode(path: str) -> str:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-s", "--", path],
                         capture_output=True, text=True, check=True).stdout
    return out.split()[0] if out.split() else ""


def test_the_workflow_has_a_script_it_runs_by_path():
    # a guard on the guard: if the parser stops finding the command, this file
    # would pass while checking nothing
    assert "backend/scripts/docs-check.sh" in _direct_scripts()


def test_every_script_ci_runs_by_path_is_executable():
    not_executable = [p for p in _direct_scripts() if _mode(p) != "100755"]
    assert not not_executable, (
        f"ci.yml runs {not_executable} by path, but git tracks them without "
        f"the executable bit: the runner fails with exit 126 before the "
        f"script's own work starts")
