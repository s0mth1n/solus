"""The deploy rehearses on a box that has never had Solus (12-16).

Until now the last mile of `deploy/install.sh` (preflight, start, "solus up",
health) could only run on his VPS: the test root skipped it and the smoke test
built its own config by hand. These two tests run it here, into an empty root,
with nothing of Solus in it.

The first is the rehearsal itself: install, first answer, a restart, an answer
after it. The second is the planted failure: a config that cannot pass the
preflight must stop the start rather than half-start it, which is exactly what
`ExecStartPre` does on the VPS.

A clone carries committed revisions only, so both rehearse the committed tree.
"""
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))   # backend/tests
REPO = os.path.dirname(os.path.dirname(HERE))       # the checkout
SCRIPT = os.path.join(REPO, "deploy", "install.sh")


def _have_git():
    return shutil.which("git") is not None


@pytest.mark.skipif(not _have_git(), reason="git is needed for the clone")
def test_the_whole_deploy_runs_on_a_box_that_has_never_had_it():
    pytest.importorskip("yaml")
    pytest.importorskip("httpx")
    from solus import rehearsal

    # the soak runs at a scale a test can afford (the CLI default is 120s);
    # the hang keeps its default, a poll that never answers at all, because
    # that is the case the client's 45s read timeout exists for
    result = rehearsal.run_rehearsal(fast_venv=True, timeout=420, soak=15)
    assert result["ok"], "\n".join(result["lines"])
    # and the things the row is about are the things that were checked
    for name in ("install.sh finished clean", 'the start reached "solus up"',
                 "config written for a VPS", "unit: restarts always, starts "
                 "on boot, not root, preflight first",
                 "health says the process is up",
                 "the owner's message got an answer",
                 "a message pushed while a poll was hanging still gets an "
                 "answer",
                 "the poll that hung was really served",
                 "health is up while the channel was hanging",
                 "still answering after 15s up",
                 "health is still up after the soak",
                 "the first answer survived the restart",
                 "a second message after the restart is answered too"):
        assert result["checks"].get(name), f"not checked: {name}"


@pytest.mark.skipif(not _have_git(), reason="git is needed for the clone")
def test_a_config_that_cannot_pass_the_preflight_stops_the_start(tmp_path):
    """The planted failure: no bot token, so the preflight must refuse."""
    pytest.importorskip("yaml")
    env = dict(os.environ)
    env.update({
        "SOLUS_ROOT": str(tmp_path / "root"),
        "SOLUS_REPO": REPO,
        "SOLUS_BRANCH": subprocess.run(
            ["git", "-C", REPO, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True).stdout.strip() or "main",
        "SOLUS_TEST_FAST": "1",
        "SOLUS_NO_SYSTEMD": "1",
        "SOLUS_TG_TOKEN": "",            # the failure being planted
        "SOLUS_TG_USER_ID": "424242",
        "NVIDIA_API_KEY": "not-a-key",
    })
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=300)
    assert r.returncode != 0, r.stdout
    out = r.stdout + r.stderr
    assert "preflight failed" in out, out
    assert "solus up" not in out
    assert not (tmp_path / "root/var/lib/solus/data/solus.pid").exists()
