"""An existing install upgrades to this build and keeps everything (12-16).

The upgrade path is the one his VPS will take, and it was the one nobody had
run: install the old revision for real, use it (a message, a reply, a pairing
made through the pairing code), then run the same install command with the new
revision and check that his data, his config and his pairing are all still
there and the new version says what changed.

The two revisions are real commits on a bare origin made for the run; the new
side carries one release commit (VERSION 1.1.0 and its changelog entry),
because what an upgrade has to say is what a release says.

A clone carries commits only, so this rehearses the committed tree.
"""
import os
import shutil

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))


@pytest.mark.skipif(shutil.which("git") is None, reason="git is needed")
def test_an_existing_install_upgrades_and_keeps_his_data():
    pytest.importorskip("yaml")
    pytest.importorskip("httpx")
    from stick import rehearsal

    # WHAT THE OLD REVISION NEEDS IS A FACT OF THE BOX (main 12-19): a shallow
    # clone does not have it, and its frozen preflight refuses to start
    # without bubblewrap. Neither is this build's defect, so say which.
    needs = rehearsal.old_rev_needs()
    if needs:
        pytest.skip("cannot install the old revision here: " + "; ".join(needs))
    result = rehearsal.run_upgrade_rehearsal(fast_venv=True, timeout=300)
    assert result["ok"], "\n".join(result["lines"])
    # FROM BEFORE THE MOVE TO STICK (12-23) THE UPGRADE IS THE MOVE: the config
    # changes in its names and nothing else, and the move itself is a check
    moved = rehearsal.predates_the_move(REPO, rehearsal.old_rev(REPO))
    config_check = ("the config was not touched beyond the names" if moved
                    else "the config was not touched")
    if moved:
        assert result["checks"].get("it moved the old install to the Stick names")
    for name in ("the old revision answered, so there is data to lose",
                 "a pairing exists before the upgrade",
                 "it ran the migration preflight on a copy",
                 "it recorded what it replaced",
                 config_check,
                 "the pairing file was not touched",
                 "he is still paired",
                 "every message is still there",
                 "his memory is still there",
                 "whats-new names the new version",
                 "whats-new says what changed",
                 "it answers after the upgrade"):
        assert result["checks"].get(name), f"not checked: {name}"


def test_the_upgrade_rehearsal_installs_the_old_revision_first():
    """A rehearsal that upgraded from the new revision to itself would prove
    nothing: the old side has to be a different, older commit."""
    from stick import rehearsal
    src, branch, head, dirty = rehearsal._source()
    old = rehearsal.old_rev(src)
    assert old, (f"{rehearsal.OLD_REV_REF} does not resolve in {src}: the "
                 "upgrade would have no old side (#490)")
    assert head and old != head, (head, old)
    assert os.path.isdir(os.path.join(src, "deploy"))
