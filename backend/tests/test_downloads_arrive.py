"""A download that finishes with no turn running still arrives.

The flow this closes: the browser writes into data_dir/downloads, which the
delivery path refuses (outside his folder) and the app never listed, so a file
that finished while he was not in a turn existed and he could not get it.

Both paths are exercised, because a sweep and a turn copying the same file at
the same time is where a copy-and-mark collides: the copy is written under a
temporary name and renamed, so no reader ever sees half a file.
"""
import os
import threading
import time

from solus import downloads, shellrun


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
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "ws"))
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
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "ws"))
    _download(tmp_path, "done.zip")
    _download(tmp_path, "half.zip.crdownload")
    first = downloads.sweep(str(tmp_path), shellrun.workspace_root())
    assert [g["name"] for g in first] == ["done.zip"], first
    second = downloads.sweep(str(tmp_path), shellrun.workspace_root())
    assert second == [], second
    dest = downloads.dest_dir(shellrun.workspace_root())
    assert not os.path.exists(os.path.join(dest, "half.zip.crdownload"))


def test_a_file_still_growing_is_left_until_it_settles(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "ws"))
    _download(tmp_path, "big.iso", age=0.0)
    assert downloads.sweep(str(tmp_path), shellrun.workspace_root()) == []
    later = downloads.sweep(str(tmp_path), shellrun.workspace_root(),
                            now=time.time() + 10)
    assert [g["name"] for g in later] == ["big.iso"], later


def test_a_turn_copying_at_the_same_time_does_not_collide(tmp_path,
                                                          monkeypatch):
    """The sweep and send_download copy through the same function; run both at
    once and assert one good file, no temporary left behind, same bytes."""
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "ws"))
    src = _download(tmp_path, "both.bin", body=b"x" * 4096, age=10.0)
    dest = downloads.dest_dir(shellrun.workspace_root())
    errors = []

    def _turn():
        try:
            downloads.copy_into_his_folder(src, dest)
        except Exception as e:      # noqa: BLE001
            errors.append(e)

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
