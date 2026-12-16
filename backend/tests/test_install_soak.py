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
import subprocess
import time
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "deploy" / "install.sh"


def _soak_text() -> str:
    lines = INSTALL.read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("soak_check() {"))
    for j in range(start + 1, len(lines)):
        if lines[j] == "}":
            return "\n".join(lines[start:j + 1])
    raise AssertionError("soak_check has no closing brace at column 0")


def _box(tmp_path, answers_then_hangs: bool):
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
    if answers_then_hangs:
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


def _run(tmp_path, answers_then_hangs):
    prefix, data, etc, holder = _box(tmp_path, answers_then_hangs)
    script = (
        "set -u\n"
        f"DATADIR={data}\nPREFIX={prefix}\nETC={etc}\nstartlog=''\n"
        "SOLUS_SOAK_SECONDS=1\nSOLUS_SOAK_HEALTH_TIMEOUT=2\n"
        + _soak_text() + "\nsoak_check\n")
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


def test_the_kill_takes_the_child_too(tmp_path):
    """A kill that ends the install and leaves the wedged thing running is
    half a bound. The stand-in spawns a child that would outlive a plain kill;
    afterwards that child must be GONE, not merely signalled."""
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

    gone = False
    for _ in range(40):
        if not _running(pid):
            gone = True
            break
        time.sleep(0.1)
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


def test_the_soak_text_is_the_installed_one():
    """It must be extracted, not restated: a copy would drift."""
    text = _soak_text()
    assert "SOLUS_SOAK_SECONDS" in text
    assert "kill -9" in text          # the bound is the shell's own
    assert "timeout " not in text     # and does not depend on coreutils
