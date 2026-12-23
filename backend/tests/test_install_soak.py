"""The soak the installer runs, tested as the text that ships.

The install now waits and asks the service again, because a service that
answers once can wedge (main 12-16). That check had no test: the harness it
was measured with lived on a box and nobody else could re-run it. So this
test extracts `soak_check` from deploy/install.sh verbatim - not a copy, the
same text - and runs it against a stand-in that answers the boot health check
and then stops answering, which is the case that maps to what happened on his
box.
"""

import os
import re
import subprocess
import time
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "deploy" / "install.sh"


def _soak_text(install=None) -> str:
    path = Path(install) if install else INSTALL
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("soak_check() {"))
    for j in range(start + 1, len(lines)):
        if lines[j] == "}":
            return "\n".join(lines[start:j + 1])
    raise AssertionError("soak_check has no closing brace at column 0")


def _box(tmp_path, answers_then_hangs: bool, spawn_child: bool = False):
    prefix = tmp_path / "opt" / "solus"
    (prefix / "venv" / "bin").mkdir(parents=True)
    (prefix / "backend").mkdir()
    data = tmp_path / "data"
    data.mkdir()
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "config.yaml").write_text("x: 1\n")
    counter = tmp_path / "calls"
    # the boot health check has already happened: the soak's read is the
    # second call, which is the one that stops answering
    counter.write_text("1" if answers_then_hangs else "0")
    # a stand-in for the venv's python: answers the first call, then hangs
    py = prefix / "venv" / "bin" / "python"
    child_pid = tmp_path / "child.pid"
    if spawn_child and not answers_then_hangs:
        # answers the soak's read and leaves a child behind that keeps
        # breathing, so "still running" is a fact about a live process and not
        # about a pid that happens to exist
        beat = tmp_path / "beat"
        py.write_text(
            "#!/bin/sh\n"
            f"( while :; do echo tick >> {beat}; sleep 0.2; done ) "
            f">/dev/null 2>&1 & echo $! > {child_pid}\n"
            "exit 0\n")
    elif answers_then_hangs:
        py.write_text(
            "#!/bin/sh\n"
            f"n=$(cat {counter})\n"
            f"echo $((n + 1)) > {counter}\n"
            "[ \"$n\" -lt 1 ] && exit 0\n"
            # a child that would outlive a plain kill of this process, which
            # is what a wedged service leaves behind
            f"sleep 300 >/dev/null 2>&1 & echo $! > {child_pid}\n"
            # exec, so the process the soak kills is the one that hangs
            "exec sleep 300\n")
    else:
        py.write_text("#!/bin/sh\nexit 0\n")
    py.chmod(0o755)
    # a live pid, because the soak checks it is still there
    holder = subprocess.Popen(["sleep", "60"])
    (data / "solus.pid").write_text(str(holder.pid))
    return prefix, data, etc, holder


def _run(tmp_path, answers_then_hangs, install=None, spawn_child=False,
         health_timeout=2):
    prefix, data, etc, holder = _box(tmp_path, answers_then_hangs, spawn_child)
    script = (
        "set -u\n"
        f"DATADIR={data}\nPREFIX={prefix}\nETC={etc}\nstartlog=''\n"
        "SOLUS_SOAK_SECONDS=1\n"
        f"SOLUS_SOAK_HEALTH_TIMEOUT={health_timeout}\n"
        + _soak_text(install) + "\nsoak_check\n")
    try:
        p = subprocess.run(["bash", "-c", script], capture_output=True,
                           text=True, timeout=90)
    finally:
        holder.kill()
    return p


def test_a_service_that_answers_once_and_stops_is_caught(tmp_path):
    p = _run(tmp_path, answers_then_hangs=True)
    assert p.returncode == 1, (p.returncode, p.stdout, p.stderr)
    assert "has wedged" in p.stdout, p.stdout


def _gone(tmp_path, pid):
    def _running(p):
        """Alive and not a zombie: a defunct process is not running, and in a
        container without a reaper it can sit there for a while."""
        try:
            with open(f"/proc/{p}/stat") as f:
                return f.read().split(") ", 1)[1].split()[0] != "Z"
        except OSError:
            return False

    for _ in range(40):
        if not _running(pid):
            return True
        time.sleep(0.1)
    return False


def test_no_child_of_a_wedged_read_is_left_running(tmp_path):
    """What this establishes: no child of the read is running when soak_check
    returns. By which mechanism it died - the deadline's group kill or the
    sweep after the wait - is not what this asserts; the test below is the one
    that isolates the sweep."""
    p = _run(tmp_path, answers_then_hangs=True)
    assert p.returncode == 1, (p.returncode, p.stdout, p.stderr)
    pid_file = tmp_path / "child.pid"
    assert pid_file.exists(), "the stand-in never spawned its child"
    pid = int(pid_file.read_text().strip())
    def _running(p):
        """Alive and not a zombie: a defunct process is not running, and in a
        container without a reaper it can sit there for a while."""
        try:
            with open(f"/proc/{p}/stat") as f:
                return f.read().split(") ", 1)[1].split()[0] != "Z"
        except OSError:
            return False

    gone = _gone(tmp_path, pid)
    if not gone:
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass
    assert gone, f"the child {pid} survived the soak's kill"


def test_a_service_that_keeps_answering_passes(tmp_path):
    p = _run(tmp_path, answers_then_hangs=False)
    assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)
    assert "still answering" in p.stdout, p.stdout


def _soak_result_line(lines):
    """Where soak_check reports its own result: the printf immediately before
    the function's final `return 0`.

    FOUND BY STRUCTURE, NOT BY ITS WORDING (main 12-17). The first version of
    this test anchored on the exact sentence the installer printed and broke
    the moment the fix changed the variable that sentence interpolates - a
    change of no interest to this test. What the test needs is a line that runs
    on the healthy path, and by position the success printf is exactly that:
    the last thing soak_check prints before it returns 0.
    """
    start = next(i for i, ln in enumerate(lines)
                 if ln.startswith("soak_check() {"))
    end = next(j for j in range(start + 1, len(lines)) if lines[j] == "}")
    rets = [i for i in range(start, end) if lines[i].strip() == "return 0"]
    assert rets, "soak_check no longer returns 0 on the healthy path"
    prints = [i for i in range(start, rets[-1])
              if lines[i].lstrip().startswith("printf ")]
    assert prints, "soak_check prints nothing before its final return 0"
    return prints[-1]


def test_a_change_in_the_installer_comes_through(tmp_path):
    """A MUTATION, NOT A SUBSTRING CHECK (main 12-16).

    Change one line inside soak_check in a copy of install.sh and require that
    change to come out of the run. If this fixture ever restates the function
    instead of extracting it, the mutation cannot appear and this fails - which
    is the scenario the old version of this test could not detect.

    Only the format string of that line is replaced, so the arguments it
    interpolates stay the installer's own, and the line is chosen by position
    rather than by its text: editing the sentence, or the variable in it, does
    not move the line this test edits.
    """
    lines = INSTALL.read_text(encoding="utf-8").splitlines()
    i = _soak_result_line(lines)
    m = re.match(r"(\s*printf\s+)'([^']*)'(.*)$", lines[i])
    assert m, ("the soak's result line is no longer a printf with a quoted "
               f"format string: {lines[i]!r}")
    lines[i] = m.group(1) + "'  MUTATED MARKER %ss\\n'" + m.group(3)
    copy = tmp_path / "install.sh"
    copy.write_text("\n".join(lines) + "\n", encoding="utf-8")
    p = _run(tmp_path, answers_then_hangs=False, install=copy)
    assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)
    assert "MUTATED MARKER" in p.stdout, p.stdout


def test_a_passing_read_still_leaves_no_child(tmp_path):
    """The sweep's own test. The read ANSWERS here, so the deadline's killer
    never fires (its deadline is 60s and this run takes about a second), and
    the child can only be gone if the sweep after the wait did it."""
    p = _run(tmp_path, answers_then_hangs=False, spawn_child=True,
             health_timeout=60)
    assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)
    beat = tmp_path / "beat"
    assert beat.exists(), "the stand-in's child never started breathing"
    # a live process keeps writing; a dead or defunct one cannot
    first = len(beat.read_text().splitlines())
    time.sleep(0.6)
    second = len(beat.read_text().splitlines())
    pid = int((tmp_path / "child.pid").read_text().strip())
    if second > first:
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass
    assert second == first, ("the child outlived a passing soak: it wrote "
                             f"{second - first} more ticks after the soak "
                             "returned")
