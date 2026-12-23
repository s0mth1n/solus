"""The box must be able to say which build it is running (main 12-18).

/status reported version 1.0.0 with build "unknown" while the code on disk was
a real sha, because buildinfo's last resort is git in the package directory and
the process runs as the service user against a root-owned checkout: git refuses
with "detected dubious ownership" and buildinfo answers "unknown". The install's
no-op rule then could never match, so every deploy restarted - the safe
direction, and the no-op path was dead in production.

The installer knows which commit it put on the box, so it writes that where the
package reads it first: stick/BUILD, ahead of git. These cases run the real
install.sh and then ask for the build the way the process asks, with git made to
fail the way it fails on the box.
"""
import os
import subprocess
import textwrap

from install_vps_support import *  # noqa: F401,F403


def _box(tmp_path):
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    return repo, _env(tmp_path, repo, bin_dir)


def _install(env):
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=180)
    return r.returncode, r.stdout + r.stderr


def _head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True,
                          check=True).stdout.strip()


def _build_the_process_would_report(tmp_path, prefix_backend):
    """Ask buildinfo, with git failing the way it fails on the box.

    A shim git that answers 128 with the ownership refusal is what the service
    user sees; with it on PATH only the stamped file can answer.
    """
    nogit = tmp_path / "nogit"
    nogit.mkdir(exist_ok=True)
    _shim(nogit, "git", textwrap.dedent("""\
        #!/bin/sh
        echo "fatal: detected dubious ownership in repository" >&2
        exit 128
    """))
    env = dict(os.environ)
    env["PATH"] = f"{nogit}:{env['PATH']}"
    env.pop("SOLUS_BUILD", None)
    r = subprocess.run(
        ["python3", "-c",
         "import sys; sys.path.insert(0, sys.argv[1]);"
         "from stick import buildinfo; print(buildinfo.sha())",
         str(prefix_backend)],
        cwd=str(prefix_backend), env=env, capture_output=True, text=True,
        timeout=60)
    return r.stdout.strip(), r.stderr


def test_the_install_stamps_the_build_it_checked_out(tmp_path):
    repo, env = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out
    prefix_backend = tmp_path / "root/opt/solus/backend"
    stamp = (prefix_backend / "stick/BUILD").read_text().strip()
    assert stamp and _head(repo).startswith(stamp), (stamp, _head(repo))
    assert "build stamp:" in out, out

    said, err = _build_the_process_would_report(tmp_path, prefix_backend)
    assert said == stamp, (said, err)
    assert said != "unknown", said


def test_a_box_that_cannot_be_stamped_reports_unknown(tmp_path):
    """The defect itself, kept as the red case: with no BUILD file and git
    refusing, buildinfo answers "unknown" - which is what the box reported and
    what no comparison can match."""
    repo, env = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out
    prefix_backend = tmp_path / "root/opt/solus/backend"
    (prefix_backend / "stick/BUILD").unlink()
    said, _err = _build_the_process_would_report(tmp_path, prefix_backend)
    assert said == "unknown", said


def test_the_stamp_is_written_on_the_already_current_path_too(tmp_path):
    """The no-op rule is where the stamp has to agree with itself.

    A second install over the same commit takes the already-current path, which
    skips the update block; the stamp must still be the commit on disk, or the
    process reports a build the comparison cannot match and every re-run
    restarts. This is the path the deploy rehearsal does not walk (it installs
    once, from nothing) and the upgrade rehearsal does not either (it moves to a
    new revision), so it is pinned here.
    """
    repo, env = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out
    prefix_backend = tmp_path / "root/opt/solus/backend"
    first = (prefix_backend / "stick/BUILD").read_text().strip()
    assert first and _head(repo).startswith(first), (first, _head(repo))

    code, out = _install(env)
    assert code == 0, out
    assert "already current" in out, out
    assert "build stamp:" in out, out
    second = (prefix_backend / "stick/BUILD").read_text().strip()
    assert second == first, (first, second)
    said, err = _build_the_process_would_report(tmp_path, prefix_backend)
    assert said == first, (said, err)


def test_the_stamp_names_the_new_revision_after_an_update(tmp_path):
    """THE UPDATE PATH IS THE ONE EVERY DEPLOY TAKES (main 12-18).

    An install over a box already running a different revision moves the
    checkout and then writes the stamp. The fresh-clone and already-current
    paths each have a case; this is the third, and it is the one that has to
    name the NEW revision, because the process that is about to start is the new
    code and the no-op rule compares its answer with the commit on disk.
    """
    repo, env = _box(tmp_path)
    code, out = _install(env)
    assert code == 0, out
    prefix_backend = tmp_path / "root/opt/solus/backend"
    old_stamp = (prefix_backend / "stick/BUILD").read_text().strip()
    old_head = _head(repo)
    assert old_head.startswith(old_stamp), (old_stamp, old_head)

    # a new revision on the origin the install fetches from
    src = tmp_path / "src"
    with open(src / "backend" / "requirements.txt", "a") as f:
        f.write("# a second revision\n")
    subprocess.run(["git", "-C", str(src), "-c", "user.email=a@b",
                    "-c", "user.name=a", "commit", "-qam", "two"], check=True)
    subprocess.run(["git", "-C", str(src), "push", "-q", str(repo), "main"],
                   check=True)
    new_head = _head(repo)
    assert new_head != old_head, (old_head, new_head)

    code, out = _install(env)
    assert code == 0, out
    assert "updating the existing checkout" in out, out   # the update path, not a no-op
    stamp = (prefix_backend / "stick/BUILD").read_text().strip()
    assert new_head.startswith(stamp), (stamp, new_head)
    assert stamp != old_stamp, (old_stamp, stamp)
    said, err = _build_the_process_would_report(tmp_path, prefix_backend)
    assert said == stamp, (said, err)
    assert new_head.startswith(said), (said, new_head)
