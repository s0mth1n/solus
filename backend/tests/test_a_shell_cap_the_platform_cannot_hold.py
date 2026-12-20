"""A command's shell is not given an address-space cap it cannot start
under (issue #316).

The worker's own cap (#300) was one half of the same defect. This is the
other half: `shellrun._limits` set `RLIMIT_AS = shell_mem_mb` on every shell
command, unconditionally, and the cap is inherited by the shell that runs the
command. On the A34 the linker could not reserve about 1.1 MB of address
space for libiconv under that cap, so bash never exec'd: every background
job's command died before its first line, its log was 169 bytes of linker
error, and the registry recorded the job as lost with no exit status.

So the shell gets the same measured guard the interpreter got: the cap is
imposed only where a shell can start under it, and the number comes from a
shell on this box.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))

from solus import shellrun  # noqa: E402


def test_the_shell_baseline_is_measured_not_guessed():
    mb = shellrun.shell_vmsize_mb()
    assert mb > 0, "a shell on this box must be measurable"
    # cached: a second ask costs nothing and answers the same
    assert shellrun.shell_vmsize_mb() == mb


def test_a_cap_the_shell_cannot_start_under_is_refused_with_both_numbers():
    cap, why = shellrun.as_cap_mb(1, 900)
    assert cap == 0
    assert "1 MB" in why and "900" in why
    assert "stop the command instead of bounding it" in why


def test_a_cap_with_room_is_applied():
    cap, why = shellrun.as_cap_mb(4096, 20)
    assert cap == 4096 and why == ""


def test_an_unmeasurable_shell_gets_no_cap_and_no_pretence():
    cap, why = shellrun.as_cap_mb(256, 0)
    assert cap == 0
    assert "could not be measured" in why


def test_a_command_runs_with_a_budget_its_shell_cannot_hold(tmp_path):
    """The phone's shape, on a box that can run it: a 1 MB shell budget. The
    guard refuses the cap, so the command runs and prints what it printed."""
    pre = shellrun._limits(60, 1, 64, 0)
    out = subprocess.run(["sh", "-c", "echo hello"],
                         capture_output=True, text=True, preexec_fn=pre,
                         cwd=str(tmp_path), timeout=60)
    assert out.returncode == 0, out.stderr[-400:]
    assert out.stdout.strip() == "hello"


def test_without_the_guard_the_same_command_never_runs(tmp_path):
    """The canfail: the cap the old code set, and the command's shell dies
    before it can print anything. Without this the test above could pass by
    the cap never having been the problem."""
    import resource

    def pre():
        resource.setrlimit(resource.RLIMIT_AS, (1024 * 1024,) * 2)

    out = subprocess.run(["sh", "-c", "echo hello"],
                         capture_output=True, text=True, preexec_fn=pre,
                         cwd=str(tmp_path), timeout=60)
    assert out.returncode != 0, out.stdout
    assert out.stdout.strip() == ""


def test_the_doctor_says_which_shell_ceiling_this_box_has(tmp_path):
    from solus import doctor
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    try:
        app.cfg.shell_mem_mb = 1
        by = {c["id"]: c for c in doctor.doctor(app)["checks"]}
        assert "shell_mem" in by, sorted(by)
        assert by["shell_mem"]["level"] == "warn", by["shell_mem"]
        assert "no address-space cap" in by["shell_mem"]["message"]

        app.cfg.shell_mem_mb = 4096
        by = {c["id"]: c for c in doctor.doctor(app)["checks"]}
        assert by["shell_mem"]["level"] == "ok", by["shell_mem"]
        assert "4096 MB" in by["shell_mem"]["message"]
    finally:
        srv.stop()
