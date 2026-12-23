"""A download that finishes with no turn running still arrives.

The flow this closes: the browser writes into data_dir/downloads, which the
delivery path refuses (outside his folder) and the app never listed, so a file
that finished while he was not in a turn existed and he could not get it.

Both paths are exercised, because a sweep and a turn copying the same file at
the same time is where a copy-and-mark collides: the copy is written under a
temporary name and renamed, so no reader ever sees half a file.
"""
import os
import shutil
import threading
import time

from stick import downloads, shellrun


def _download(tmp_path, name="report.pdf", body=b"%PDF-1.4 hello\n",
              age=10.0):
    d = os.path.join(str(tmp_path), "downloads")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    with open(p, "wb") as f:
        f.write(body)
    old = time.time() - age
    os.utime(p, (old, old))
    return p


def test_a_finished_download_lands_in_his_folder_with_no_turn(tmp_path,
                                                              monkeypatch):
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(tmp_path / "ws"))
    _download(tmp_path)
    got = downloads.sweep(str(tmp_path), shellrun.workspace_root())
    assert [g["name"] for g in got] == ["report.pdf"], got
    landed = os.path.join(downloads.dest_dir(shellrun.workspace_root()),
                          "report.pdf")
    assert os.path.exists(landed)
    with open(landed, "rb") as f:
        assert f.read() == b"%PDF-1.4 hello\n"
    mode = os.stat(landed).st_mode & 0o777
    assert mode == 0o660, oct(mode)


def test_the_sweep_is_idempotent_and_leaves_partials(tmp_path, monkeypatch):
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(tmp_path / "ws"))
    _download(tmp_path, "done.zip")
    _download(tmp_path, "half.zip.crdownload")
    first = downloads.sweep(str(tmp_path), shellrun.workspace_root())
    assert [g["name"] for g in first] == ["done.zip"], first
    second = downloads.sweep(str(tmp_path), shellrun.workspace_root())
    assert second == [], second
    dest = downloads.dest_dir(shellrun.workspace_root())
    assert not os.path.exists(os.path.join(dest, "half.zip.crdownload"))


def test_a_file_still_growing_is_left_until_it_settles(tmp_path, monkeypatch):
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(tmp_path / "ws"))
    _download(tmp_path, "big.iso", age=0.0)
    assert downloads.sweep(str(tmp_path), shellrun.workspace_root()) == []
    later = downloads.sweep(str(tmp_path), shellrun.workspace_root(),
                            now=time.time() + 10)
    assert [g["name"] for g in later] == ["big.iso"], later


def test_a_turn_copying_at_the_same_time_does_not_collide(tmp_path,
                                                          monkeypatch):
    """The sweep and send_download copy through the same function; run both at
    once and assert one good file, no temporary left behind, same bytes."""
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(tmp_path / "ws"))
    src = _download(tmp_path, "both.bin", body=b"x" * 4096, age=10.0)
    dest = downloads.dest_dir(shellrun.workspace_root())
    errors = []

    def _turn():
        try:
            downloads.copy_into_his_folder(src, dest)
        except Exception as e:      # noqa: BLE001
            errors.append(e)

    # five rounds: one pass can get lucky with a shared temporary name
    for _round in range(5):
        for name in list(os.listdir(dest)) if os.path.isdir(dest) else []:
            os.unlink(os.path.join(dest, name))
        threads = [threading.Thread(target=_turn) for _ in range(3)]
        threads.append(threading.Thread(
            target=lambda: downloads.sweep(str(tmp_path),
                                           shellrun.workspace_root())))
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == [], errors
        landed = os.path.join(dest, "both.bin")
        assert os.path.getsize(landed) == 4096
        assert sorted(os.listdir(dest)) == ["both.bin"], os.listdir(dest)


def test_two_copies_never_share_a_temporary_name(tmp_path, monkeypatch):
    """A fixed temporary name is a race, not a guard.

    12-17: the copy went to `dest + ".part-copy"`, so two copies of the same
    filename wrote into ONE temporary file and whichever renamed second found
    nothing to rename. Both copies are held at a barrier between the write and
    the rename, so the collision is the test's own doing and not luck.
    """
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(tmp_path / "ws"))
    dest = downloads.dest_dir(shellrun.workspace_root())
    a = _download(tmp_path / "a", "same.bin", body=b"a" * 4096, age=10.0)
    b = _download(tmp_path / "b", "same.bin", body=b"b" * 4096, age=10.0)
    both = threading.Barrier(2, timeout=10)
    real = shutil.copyfile

    def _copy_then_wait(src, dst):
        real(src, dst)
        both.wait()         # both copies written, neither renamed yet

    monkeypatch.setattr(downloads.shutil, "copyfile", _copy_then_wait)
    errors = []

    def _one(src):
        try:
            downloads.copy_into_his_folder(src, dest)
        except Exception as e:      # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=_one, args=(p,)) for p in (a, b)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errors == [], errors
    assert os.path.getsize(os.path.join(dest, "same.bin")) == 4096
    assert [n for n in os.listdir(dest) if n != "same.bin"] == [], \
        os.listdir(dest)


def test_two_state_writes_never_share_a_temporary_name(tmp_path, monkeypatch):
    """The state file's temporary name had the same defect one line down: a
    fixed `.tmp`, so two sweeps wrote into one file and the second rename
    found nothing. A clobbered state file means a download arrives twice or
    not at all."""
    data = str(tmp_path / "data")
    os.makedirs(data, exist_ok=True)
    seen_names = []
    both = threading.Barrier(2, timeout=10)
    real_replace = os.replace

    def _replace(src, dst):
        seen_names.append(src)
        both.wait()
        real_replace(src, dst)

    monkeypatch.setattr(downloads.os, "replace", _replace)
    errs = []

    def _one(tag):
        try:
            downloads._record(data, {tag: 1})
        except Exception as e:      # noqa: BLE001
            errs.append(e)

    ts = [threading.Thread(target=_one, args=(t,)) for t in ("a", "b")]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errs == [], errs
    assert len(set(seen_names)) == 2, seen_names
    left = [n for n in os.listdir(data) if n != downloads.STATE]
    assert left == [], left
    assert isinstance(downloads._seen(data), dict)
