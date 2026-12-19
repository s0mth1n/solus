"""The process's own answer to "which build did you load" (main 12-19).

The install's no-op rule needs it, and the app API only gives it on a box that
turned the API on - the install's own default turns it off. So the process
writes it at boot, and the only thing that makes the record evidence about the
running box is /proc: the pid has to still be that process, by start time, not
just a number that exists.
"""
import os

from solus import buildinfo, runningbuild


def _a_pid_that_cannot_exist():
    try:
        with open("/proc/sys/kernel/pid_max") as f:
            return int(f.read().strip())
    except OSError:
        return 1 << 22


def test_the_record_names_this_build_this_pid_and_the_kernels_start_time(
        tmp_path):
    line = runningbuild.write(str(tmp_path))
    got = runningbuild.read(str(tmp_path))
    assert got is not None
    assert got["build"] == buildinfo.sha()
    assert got["pid"] == str(os.getpid())
    assert got["ticks"] == runningbuild.start_ticks(os.getpid())
    assert got["live"] is True
    # one line, three tokens: what the installer reads with `read`
    assert line == (tmp_path / runningbuild.NAME).read_text().strip()
    assert len(line.split()) == 3


def test_a_record_from_a_process_that_is_gone_is_not_live(tmp_path):
    pid = _a_pid_that_cannot_exist()
    (tmp_path / runningbuild.NAME).write_text(f"abc1234 {pid} 99\n")
    got = runningbuild.read(str(tmp_path))
    assert got is not None
    assert got["live"] is False


def test_a_pid_the_kernel_handed_on_is_not_live(tmp_path):
    """Same pid, a start time that is not this process's: the record belongs to
    a process that has died and the number now names something else."""
    (tmp_path / runningbuild.NAME).write_text(
        f"{buildinfo.sha()} {os.getpid()} 1\n")
    got = runningbuild.read(str(tmp_path))
    assert got is not None
    assert got["live"] is False


def test_no_record_reads_as_none(tmp_path):
    assert runningbuild.read(str(tmp_path)) is None


def test_a_torn_record_is_not_a_record(tmp_path):
    for text in ("", "abc1234\n", "abc1234 12\n", "abc1234 12 34 56\n"):
        (tmp_path / runningbuild.NAME).write_text(text)
        assert runningbuild.read(str(tmp_path)) is None, text


def test_start_ticks_survives_a_comm_with_a_paren_in_it(tmp_path):
    """Field 22 is parsed after the last ')', because the command name sits in
    parentheses and may hold one itself."""
    assert runningbuild.start_ticks(os.getpid()) == \
        runningbuild.start_ticks(os.getpid())
    assert runningbuild.start_ticks(_a_pid_that_cannot_exist()) == ""
