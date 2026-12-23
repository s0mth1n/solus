"""The rollback, rehearsed (12-16).

The upgrade rehearsal proved .previous-version is written. Nothing ran the
rollback itself, and it is the one command that puts an OLDER build in front of
data a NEWER one has already migrated: exactly the case that mangles a store
when it is wrong.

The installer's rollback called systemctl unconditionally, so it could not run
anywhere but a VPS; with STICK_NO_SYSTEMD it now stops the running instance and
starts the old code itself, which is what makes this rehearsal possible.
"""
import os
import shutil

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))


@pytest.mark.skipif(shutil.which("git") is None, reason="git is needed")
def test_a_rollback_keeps_his_data_and_still_answers():
    pytest.importorskip("yaml")
    pytest.importorskip("httpx")
    from stick import rehearsal

    # WHAT THE OLD REVISION NEEDS IS A FACT OF THE BOX (main 12-19): a shallow
    # clone does not have it, and its frozen preflight refuses to start
    # without bubblewrap. Neither is this build's defect, so say which.
    needs = rehearsal.old_rev_needs()
    if needs:
        pytest.skip("cannot install the old revision here: " + "; ".join(needs))
    result = rehearsal.run_rollback_rehearsal(fast_venv=True, timeout=300)
    assert result["ok"], "\n".join(result["lines"])
    # A VERSION FROM BEFORE THE MOVE TO STICK CANNOT COME BACK (12-23): the
    # rollback refuses in words and the box keeps running the newer build
    if rehearsal.predates_the_move(REPO, rehearsal.old_rev(REPO)):
        names = ("the upgrade went through",
                 "the rollback refused, since the old build is from before the move",
                 "the newer build is still installed",
                 "every message is still there",
                 "the store still opens",
                 "it came up on the same build",
                 "it answers after the rollback")
    else:
        names = ("the upgrade went through",
                 "the rollback finished",
                 "the old build is installed again",
                 "the record of the previous version is gone",
                 "every message is still there",
                 "the store still opens on the older build",
                 "it came up on the older build",
                 "it answers after the rollback")
    for name in names:
        assert result["checks"].get(name), f"not checked: {name}"


def test_the_rollback_is_reachable_without_systemd():
    """The line that makes the rehearsal possible: the rollback must start the
    old code itself when there is no systemd, not call systemctl and die."""
    script = os.path.join(os.path.dirname(os.path.dirname(HERE)),
                          "deploy", "install.sh")
    text = open(script).read()
    rollback = text[text.index('if [ "$MODE" = "rollback" ]'):
                    text.index('say "Stick install:')]
    assert "STICK_NO_SYSTEMD" in rollback
    assert "setsid" in rollback
