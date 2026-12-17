"""The slow marker is un-skipped by NAMING the slow test, not by a word that
happens to appear in an argument (main 12-17).

The first version asked whether the joined arguments contained "slow", "soak"
or "rehearsal", so selecting tests/test_rollback_rehearsal.py un-skipped every
slow test in that run - and that is the file a gate selects while it is already
fighting the soak's wall clock. These cases drive the real hook, so a trigger
that widens again fails here instead of in someone's two-minute wait.
"""
import argparse
from pathlib import Path

import conftest as C

TESTS = Path(C.__file__).resolve().parent
SOAK_FILE = TESTS / "test_the_deploy_still_answers_after_the_soak.py"
SOAK_TEST = "test_the_deploy_still_answers_after_the_real_soak"


class _Item:
    """The parts of a collected item the hook reads."""

    def __init__(self, path):
        self.keywords = {"slow"}
        self.path = Path(path)
        self.fspath = str(path)
        self.nodeid = "tests/" + Path(path).name + "::" + SOAK_TEST
        self.markers = []

    def add_marker(self, marker):
        self.markers.append(marker)


def _skipped(*args):
    """Would the slow test be skipped in a run with these arguments?"""
    item = _Item(SOAK_FILE)
    C.pytest_collection_modifyitems(argparse.Namespace(args=list(args)),
                                    [item])
    return bool(item.markers)


#: Every selection that must NOT un-skip the soak. A word in an argument is
#: not a name for this test, and a directory names nothing in particular.
MUST_NOT_UNSKIP = [
    (),
    ("tests/",),
    (str(TESTS),),
    ("tests/test_rollback_rehearsal.py",),
    (str(TESTS / "test_rollback_rehearsal.py"),),
    (str(TESTS / "test_upgrade_rehearsal.py"),),
    ("tests/test_the_deploy_soak_is_still_120.py",),
    (str(TESTS / "test_the_deploy_soak_is_still_120.py"),),
    ("tests/test_resume_no_replay.py",),
    ("-k", "soak"),
    ("-k", "rehearsal"),
    ("-q", "--maxfail", "1"),
]


def test_no_other_selection_unskips_the_slow_test():
    for args in MUST_NOT_UNSKIP:
        assert _skipped(*args), ("this selection un-skipped the slow test",
                                 args)


def test_naming_the_slow_file_or_its_node_id_does_unskip_it():
    assert not _skipped(str(SOAK_FILE)), "naming the file must run it"
    assert not _skipped("tests/" + SOAK_FILE.name), "a relative name counts"
    assert not _skipped(str(SOAK_FILE) + "::" + SOAK_TEST), "a node id counts"


def test_the_environment_switch_still_unskips_everything(monkeypatch):
    monkeypatch.setenv("SOLUS_RUN_SLOW", "1")
    assert not _skipped("tests/"), "SOLUS_RUN_SLOW=1 must still run it"
