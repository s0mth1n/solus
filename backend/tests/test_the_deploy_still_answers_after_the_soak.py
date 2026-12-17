"""The property the rehearsals no longer pay, paid once for real.

main 12-17: the two duration-bound rehearsals pass SOLUS_SOAK_SECONDS=5 so they
can run at all, and what they stopped proving is "still answering two minutes
later" - a wedge that appears between 5s and 120s would pass a rehearsal and
fail a deploy. This test pays the deploy's real soak on one install and then
asks whether the process is still there.

It is SLOW ON PURPOSE: about two and a half minutes, most of it the soak. It is
excluded from the default run (tests/conftest.py deselects the `slow` marker
unless the run names it), so it costs nobody anything until someone asks for
it: `pytest tests/test_the_deploy_still_answers_after_the_soak.py`, or
SOLUS_RUN_SLOW=1 for the whole suite.
"""
import os
import shutil
import tempfile

import pytest

from solus import rehearsal, smoke

SOAK = 120


@pytest.mark.slow
@pytest.mark.skipif(shutil.which("git") is None, reason="git is needed")
def test_the_deploy_still_answers_after_the_real_soak():
    pytest.importorskip("yaml")
    pytest.importorskip("httpx")
    src, branch, head, _dirty = rehearsal._source()
    tg = smoke.TelegramStub(initial=False)
    tmp = tempfile.mkdtemp(prefix="solus-soak-")
    root = os.path.join(tmp, "root")
    os.makedirs(root)
    prefix = os.path.join(root, "opt/solus")
    cfg = os.path.join(root, "etc/solus/config.yaml")
    datadir = os.path.join(root, "var/lib/solus/data")
    py = os.path.join(prefix, "venv", "bin", "python")
    env = dict(os.environ)
    env.update({
        "SOLUS_ROOT": root, "SOLUS_REPO": src, "SOLUS_BRANCH": branch,
        "SOLUS_NO_SYSTEMD": "1",
        "SOLUS_TG_TOKEN": smoke.FAKE_TOKEN,
        "SOLUS_TG_USER_ID": str(rehearsal.OWNER_ID),
        "SOLUS_TG_API": tg.url,
        "NVIDIA_API_KEY": rehearsal.REHEARSAL_KEY,
        "SOLUS_REHEARSAL_KEY": rehearsal.REHEARSAL_KEY,
        "SOLUS_TEST_FAST": "1",
        # the deploy's own number, not the rehearsal's 5
        "SOLUS_SOAK_SECONDS": str(SOAK),
        "PYTHONUNBUFFERED": "1",
    })
    try:
        rc, out = rehearsal._run(
            ["bash", os.path.join(src, "deploy", "install.sh")], env,
            timeout=600)
        assert rc == 0, out[-2000:]
        assert "solus up" in out, out[-2000:]
        # the install's second read is the soak; it must have waited it
        assert f"waiting {SOAK}s and asking it again" in out, out[-2000:]
        health = rehearsal._health(py, cfg, prefix, env)
        assert health.get("ok") is True, health
    finally:
        try:
            rehearsal._stop_pid(datadir)
        except Exception:                      # noqa: BLE001 - cleanup only
            pass
        shutil.rmtree(tmp, ignore_errors=True)
