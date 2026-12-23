"""Row 77: the store of kept versions has a budget and cleans up after itself.

Measured before the fix: 201 distinct versions of a 24 KB file came to 4.6 MB,
and because the index keeps only the last 50 rows per path, 151 versions -
3.5 MB - became blobs nothing could name again, with no prune, rmtree or
unlink anywhere in the module. An ordinary editing turn is five versions
(0.4 MB on a 74 KB file): nothing per turn, unbounded over months.

Every test here drives snapshot(), the way codepatch and the shell do, so a
store that grows without bound or leaves orphans behind goes red.
"""
import os

from stick import checkpoints


def write(path, body):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        f.write(body)


def objects(d):
    return os.path.join(d, "checkpoints", "objects")


def blobs(d):
    try:
        return [n for n in os.listdir(objects(d)) if not n.endswith(".tmp")]
    except OSError:
        return []


def named(d):
    got = set()
    for rows in checkpoints._read_index(d).values():
        got |= {r["ref"] for r in rows}
    return got


def store_bytes(d):
    total = 0
    for n in blobs(d):
        try:
            total += os.path.getsize(os.path.join(objects(d), n))
        except OSError:
            pass
    return total


def test_orphaned_blobs_are_collected_as_it_goes(tmp_path):
    d = str(tmp_path)
    f = os.path.join(d, "out", "a.py")
    for i in range(60):                      # past the 50 rows a path keeps
        write(f, "x = %d\n" % i)
        checkpoints.snapshot(d, f, root=d)
    assert len(named(d)) == 50
    # nothing on disk that no row names: this is the 3.5 MB case
    assert set(blobs(d)) == named(d)
    assert store_bytes(d) < 60 * 12


def test_the_budget_holds_and_the_oldest_goes_first(tmp_path, monkeypatch):
    d = str(tmp_path)
    f = os.path.join(d, "out", "a.py")
    monkeypatch.setattr(checkpoints, "BUDGET_BYTES", 1000)
    first = ""
    for i in range(20):
        write(f, ("y = %d\n" % i) * 40)      # ~280 bytes a version
        ref = checkpoints.snapshot(d, f, root=d)
        first = first or ref
        # THE STORE IS UNDER BUDGET IN BYTES, not merely that rows were
        # dropped: a prune that forgets the blobs keeps the disk full.
        assert store_bytes(d) <= 1000, store_bytes(d)
    assert first not in blobs(d)
    newest = checkpoints.versions(d, "out/a.py")[-1]["ref"]
    assert checkpoints.undo(d, newest, "out/a.py", root=d)["ok"]


def test_the_newest_version_of_a_path_is_never_given_back(tmp_path):
    d = str(tmp_path)
    f = os.path.join(d, "out", "only.py")
    write(f, "keep me\n")
    ref = checkpoints.snapshot(d, f, root=d)
    got = checkpoints.prune(d, budget=0)      # cannot get under any budget
    assert not got["ok"]
    assert "newest of its file" in got["why"]
    assert ref in blobs(d), "it deleted the only way back"
    assert checkpoints.undo(d, ref, "out/only.py", root=d)["ok"]


def test_over_budget_with_nothing_to_give_back_is_a_refusal(tmp_path,
                                                            monkeypatch):
    d = str(tmp_path)
    f = os.path.join(d, "out", "a.py")
    write(f, "a\n")
    checkpoints.snapshot(d, f, root=d)
    monkeypatch.setattr(checkpoints, "BUDGET_BYTES", 1)
    write(f, "b\n")
    try:
        checkpoints.snapshot(d, f, root=d)
        raised = ""
    except checkpoints.StoreFull as e:
        raised = str(e)
    assert raised, "a store that cannot keep the copy said nothing"
    assert "budget" in raised and "newest of its file" in raised


def test_a_write_that_dies_leaves_no_blob_and_no_tmp(tmp_path, monkeypatch):
    d = str(tmp_path)
    f = os.path.join(d, "out", "a.py")
    write(f, "whole\n")
    real = os.fsync

    def die(fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", die)
    try:
        checkpoints.snapshot(d, f, root=d)
    except OSError:
        pass
    monkeypatch.setattr(os, "fsync", real)
    # nothing half-written survives, at the blob path or as a tmp
    assert blobs(d) == []
    assert not [n for n in os.listdir(objects(d)) if n.endswith(".tmp")]
    ref = checkpoints.snapshot(d, f, root=d)      # and the next one is whole
    assert ref and ref in blobs(d)
    assert checkpoints.undo(d, ref, "out/a.py", root=d)["ok"]


def test_a_stale_tmp_is_cleaned_on_the_next_run(tmp_path):
    d = str(tmp_path)
    f = os.path.join(d, "out", "a.py")
    write(f, "a\n")
    os.makedirs(objects(d), exist_ok=True)
    stale = os.path.join(objects(d), "deadbeef.1234.tmp")
    with open(stale, "wb") as fh:
        fh.write(b"half a file")
    os.utime(stale, (0, 0))                   # long dead
    write(f, "b\n")
    checkpoints.snapshot(d, f, root=d)
    assert not os.path.exists(stale)


def test_unchanged_content_still_costs_nothing(tmp_path):
    d = str(tmp_path)
    f = os.path.join(d, "out", "a.py")
    write(f, "same\n")
    checkpoints.snapshot(d, f, root=d)
    before = store_bytes(d)
    checkpoints.snapshot(d, f, root=d)
    assert store_bytes(d) == before            # the skip stays
    assert len(checkpoints.versions(d, "out/a.py")) == 2
