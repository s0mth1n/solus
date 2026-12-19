"""One audit at a time, and a lock that cannot wedge.

The audit takes minutes and writes one artifact. Two passes over the same
artifact interleave their writes, and a pass killed with its pid still on
disk would block the next one for ever, so the lock has to be taken before
the write and it has to expire.

These tests hold the lock the way another process would - a live pid that is
not this one - and check that the second pass refuses with a sentence and
writes nothing, that a lock left by a dead process does not block, and that
a live pid whose lock is older than the ceiling does not block either.
"""

import json
import os
import subprocess
import sys
import time

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND)

import pytest  # noqa: E402

from solus import scoreboard  # noqa: E402

SCRIPT = os.path.join(BACKEND, "scripts", "score_audit.py")


def _lock_file(data_dir):
    return os.path.join(str(data_dir), "score-audit.lock")


def _write_lock(data_dir, pid, age_s=0.0, name="score-audit.lock"):
    with open(os.path.join(str(data_dir), name), "w", encoding="utf-8") as fh:
        json.dump({"pid": pid, "started": time.time() - age_s}, fh)


@pytest.fixture
def other_process():
    """A live pid that is not this test process."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        yield p.pid
    finally:
        p.kill()
        p.wait()


def _dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_a_second_audit_refuses_and_writes_nothing(tmp_path, other_process):
    _write_lock(tmp_path, other_process)
    target = tmp_path / "score-audit.pickle"
    # A SUITE TIMEOUT IS THE WORST FAILURE SHAPE (review, 12-19): without the
    # lock the script does not refuse, it starts a real pass and sits there,
    # so the suite hangs instead of redding and says nothing about which test
    # did it. The cap turns that into a sentence in a second or two.
    try:
        r = subprocess.run([sys.executable, SCRIPT, "--resolve", str(target)],
                           cwd=BACKEND, capture_output=True, text=True,
                           timeout=20)
    except subprocess.TimeoutExpired:
        raise AssertionError(
            "the second audit ran: it did not refuse, it started a pass - "
            "which is what this test exists to stop")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert f"an audit is already running (pid {other_process})" in r.stderr
    assert not target.exists(), "the refused pass wrote the artifact anyway"


def test_a_lock_from_a_dead_process_does_not_block(tmp_path):
    _write_lock(tmp_path, _dead_pid())
    assert scoreboard.running(str(tmp_path)) is None
    ok, why = scoreboard.take_lock(str(tmp_path))
    assert ok, why


def test_a_lock_older_than_the_ceiling_does_not_block(tmp_path):
    # the pid is alive but the lock is past LOCK_STALE_S: a wedged audit,
    # not a running one
    _write_lock(tmp_path, os.getpid(), age_s=scoreboard.LOCK_STALE_S + 1)
    assert scoreboard.running(str(tmp_path)) is None
    ok, why = scoreboard.take_lock(str(tmp_path), pid=os.getppid())
    assert ok, why


def test_the_lock_records_its_holder_and_its_time(tmp_path):
    ok, why = scoreboard.take_lock(str(tmp_path))
    assert ok, why
    with open(_lock_file(tmp_path), encoding="utf-8") as fh:
        held = json.load(fh)
    assert held["pid"] == os.getpid()
    assert time.time() - held["started"] < 60
    scoreboard.release_lock(str(tmp_path))
    assert not os.path.exists(_lock_file(tmp_path))


def test_one_run_does_not_release_anothers_lock(tmp_path, other_process):
    _write_lock(tmp_path, other_process)
    scoreboard.release_lock(str(tmp_path))
    assert os.path.exists(_lock_file(tmp_path)), (
        "a pass that never held the lock removed it")


def test_the_app_reservation_for_its_own_child_is_not_a_conflict(tmp_path):
    # scoreboard.start writes the lock for the pid it spawned; the child
    # must find that and proceed rather than refuse itself
    pid = os.getpid()
    _write_lock(tmp_path, pid)
    ok, why = scoreboard.take_lock(str(tmp_path))
    assert ok, why


def test_a_board_write_refuses_while_another_writer_holds_the_file(
        tmp_path, other_process):
    """#211: --write wrote the board and took no lock, so a board write could
    run beside an audit or beside another board write."""
    target = tmp_path / "board.md"
    target.write_text("the board as it was\n", encoding="utf-8")
    _write_lock(str(tmp_path), other_process, name="board.md.lock")
    try:
        r = subprocess.run([sys.executable, SCRIPT, "--write", str(target)],
                           cwd=BACKEND, capture_output=True, text=True,
                           timeout=20)
    except subprocess.TimeoutExpired:
        raise AssertionError(
            "the board write ran: without the lock it starts a full pass "
            "instead of refusing")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "another writer holds board.md.lock" in r.stderr, r.stderr
    assert target.read_text() == "the board as it was\n", (
        "the refused write changed the board anyway")


def test_a_stale_board_lock_does_not_block(tmp_path):
    target = tmp_path / "board.md"
    _write_lock(str(tmp_path), _dead_pid(), name="board.md.lock")
    ok, why = scoreboard.take_write_lock(str(target))
    assert ok, why
    scoreboard.release_write_lock(str(target))
    assert not os.path.exists(str(target) + ".lock")
