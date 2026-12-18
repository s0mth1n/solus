"""The install's no-op rule asks the process, not the files (main 12-18).

Measured on the box: the deploy wrapper checked out 804f7907, install.sh
compared that code with itself, concluded nothing had changed and left the old
process on e2e8a82d running while printing success. Only infra reading the
running sha from health caught it, and what it hides is a box that looks fine
until it goes deaf again.

So the rule asks the running process which build it is on - the app API's
/v1/health, answered out of the running process's own buildinfo - and compares
that with the commit on disk. The box here has a real API on a real port with
the real token file, so the cases go through the same route the deploy uses:

  reports an older build    -> restart, and name both builds
  reports this code         -> no restart
  on and nothing answers    -> restart, and say it could not be asked
  app API off in the config -> restart, and say it could not be asked

THE LAST TWO ARE DELIBERATE (decided 12-18): a needless restart on an install
the operator chose to run costs seconds; a stale process behind a green result
costs a fix that looks deployed and is not. Only "asked and matching" is a
no-op. There is no box where a restart is impossible - the rehearsal and
dry-run paths exit before this decision and the real path already requires
systemd - so no case keeps the old files-only rule.

The box's own install runs step 9 for real (systemd, the journal, the soak) at
over 95 s a run, which is why these take the SOLUS_TEST_FAST path; both paths
carry the same rule, must_restart_for_build.
"""
import subprocess
import textwrap

from install_vps_support import *  # noqa: F401,F403
from install_vps_support import _Api, _point_the_box_at  # noqa: F401


def _box(tmp_path):
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    log = tmp_path / "systemctl.log"
    _shim(bin_dir, "systemctl", textwrap.dedent(f"""\
        #!/bin/sh
        echo "$@" >> {log}
        exit 0
    """))
    return repo, _env(tmp_path, repo, bin_dir), log


def _head_short(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "--short",
                           "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()


def _install(env):
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=180)
    return r.returncode, r.stdout + r.stderr


def test_an_install_restarts_a_process_that_reports_an_older_build(tmp_path):
    """The defect, exactly: the files are right and the process is not.

    The first install puts the box up. The second finds the same code on disk
    and an API that says the process is on something else, which is what a
    deploy that checked out without restarting leaves behind. It must restart,
    and it must name the two builds that disagreed instead of reporting
    success over a stale process.
    """
    repo, env, log = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out
    assert "restart solus" in log.read_text(), out      # a first install starts it

    api = _Api()
    try:
        _point_the_box_at(tmp_path, api)
        api.build = "0" * 7
        log.write_text("")
        code, out = _install(env)
        assert code == 0, out
        assert api.seen and api.seen[0][0] == "/v1/health", api.seen
        assert api.seen[0][1] == "Bearer tok-123", api.seen
        assert "restart solus" in log.read_text(), out
        assert "0" * 7 in out, out                  # the build it reported
        assert _head_short(repo) in out, out        # and the one on disk
        assert "nothing changed: not restarting it" not in out, out
    finally:
        api.stop()


def test_an_install_leaves_a_process_that_reports_this_code_alone(tmp_path):
    """The one no-op left: the process was asked and says it is on the code on
    disk. Anything else restarts."""
    repo, env, log = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out

    api = _Api()
    try:
        _point_the_box_at(tmp_path, api)
        api.build = _head_short(repo)
        log.write_text("")
        code, out = _install(env)
        assert code == 0, out
        assert "nothing changed: not restarting it" in out, out
        assert "restart solus" not in log.read_text(), out
    finally:
        api.stop()


def test_an_install_restarts_when_the_api_is_on_and_says_nothing(tmp_path):
    """Silence from an API the box turned on is not a build. The files cannot
    vouch for the process, so the run restarts and says it could not ask."""
    repo, env, log = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out

    api = _Api()
    try:
        _point_the_box_at(tmp_path, api)
        api.stop()                       # the API is on in config and dead
        log.write_text("")
        code, out = _install(env)
        assert code == 0, out
        assert "restart solus" in log.read_text(), out
        assert "did not answer" in out, out
        assert "could not be" in out, out
    finally:
        pass


def test_an_install_restarts_a_box_that_cannot_be_asked(tmp_path):
    """services.app_api: false - the install's own default - leaves no route to
    the process. That is not evidence that the process is current, so the run
    restarts and says which fact it acted on, rather than reading the files and
    calling them the process."""
    repo, env, log = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out

    log.write_text("")
    code, out = _install(env)                   # app_api: false, as written
    assert code == 0, out
    assert "restart solus" in log.read_text(), out
    assert "the app API is off" in out, out
    assert "so it is restarted rather than assumed" in out, out
    assert "nothing changed: not restarting it" not in out, out


def test_a_process_that_reports_unknown_is_not_this_code(tmp_path):
    """The box's /status said build "unknown": buildinfo's git fallback is
    refused on a root-owned checkout run as the service user, so the installer
    asked the process, got "unknown", could not match, and restarted every
    time. "unknown" is not the code on disk and the rule must not treat it as
    one - the install now stamps the build so the process can answer with a
    real sha and the no-op works again."""
    repo, env, log = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out

    api = _Api()
    try:
        _point_the_box_at(tmp_path, api)
        api.build = "unknown"
        log.write_text("")
        code, out = _install(env)
        assert code == 0, out
        assert "restart solus" in log.read_text(), out
        assert "unknown" in out, out
        assert "nothing changed: not restarting it" not in out, out
    finally:
        api.stop()
