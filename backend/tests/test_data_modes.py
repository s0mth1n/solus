"""The files that hold his words are private to the user the service runs as.

Measured on his VPS (12-16): the store and the log were 0644 and the data
folder 0750, so every other user on the device could read his memory and his
conversations. The doctor said so, correctly, every time - which is a warning
nobody can act on. The modes are now a property of the product: 0700 for every
folder under the data folder, 0600 for every file, asserted at boot and by
`solus doctor --fix`, so an older box is repaired the next time it runs.
"""
import os

from stick import modes


def _loose(path, mode):
    os.chmod(path, mode)
    return path


def test_a_loose_tree_is_tightened_and_the_changes_are_named(tmp_path):
    data = tmp_path / "data"
    (data / "out").mkdir(parents=True)
    (data / "backups").mkdir()
    log = data / "log.jsonl"
    log.write_text("{}\n", encoding="utf-8")
    db = data / "stick.db"
    db.write_bytes(b"x")
    for p, m in ((data, 0o755), (data / "out", 0o755),
                 (data / "backups", 0o750), (log, 0o644), (db, 0o640)):
        _loose(p, m)
    changed = modes.harden(str(data))
    assert len(changed) == 5, changed
    assert (data.stat().st_mode & 0o777) == 0o700
    assert (data / "out").stat().st_mode & 0o777 == 0o700
    assert (data / "backups").stat().st_mode & 0o777 == 0o700
    assert log.stat().st_mode & 0o777 == 0o600
    assert db.stat().st_mode & 0o777 == 0o600
    assert modes.summary(changed).startswith("made the data folder private")


def test_it_is_idempotent_so_a_boot_does_not_report_work_it_did_not_do(
        tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    _loose(data, 0o755)
    assert modes.harden(str(data))
    assert modes.harden(str(data)) == []
    assert modes.summary([]) == ""


def test_a_symlink_inside_the_folder_does_not_change_a_mode_outside_it(
        tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("his\n", encoding="utf-8")
    _loose(outside, 0o644)
    data = tmp_path / "data"
    data.mkdir()
    (data / "link").symlink_to(outside)
    modes.harden(str(data))
    assert outside.stat().st_mode & 0o777 == 0o644


def test_a_missing_folder_is_not_an_error(tmp_path):
    assert modes.harden("") == []
    assert modes.harden(str(tmp_path / "nope")) == []


def test_the_boot_repairs_a_box_installed_before_this(tmp_path):
    """An older box is fixed the next time the agent starts, which is the only
    repair an operator will ever get without a reinstall."""
    from test_core import make_app

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    log = data / "log.jsonl"
    log.write_text("{}\n", encoding="utf-8")
    _loose(data, 0o755)
    _loose(log, 0o644)
    app, srv = make_app(tmp_path, [])
    try:
        assert (data.stat().st_mode & 0o777) == 0o700, data.stat().st_mode
        assert (log.stat().st_mode & 0o777) == 0o600, log.stat().st_mode
    finally:
        srv.stop()


def test_the_shells_shared_folder_is_left_working(tmp_path, monkeypatch):
    """out/ is setgid to the shell user's group so the service can read what a
    command wrote. Forcing 0600 there would fix a leak by breaking the shell,
    so it keeps its group and its files become 0640 - group, never world."""
    data = tmp_path / "data"
    data.mkdir()
    out = data / "out"
    out.mkdir()
    f = out / "result.txt"
    f.write_text("x", encoding="utf-8")
    os.chmod(out, 0o2771)
    os.chmod(f, 0o644)
    real_group = modes._group
    base = real_group(str(data))
    # the shell's group is a different gid, which is what makes out/ shared
    monkeypatch.setattr(modes, "_group",
                        lambda p: base + 1 if str(p).startswith(str(out))
                        else real_group(p))
    modes.harden(str(data))
    assert (data.stat().st_mode & 0o777) == 0o700
    assert (out.stat().st_mode & 0o2777) == 0o2771, oct(out.stat().st_mode)
    assert (f.stat().st_mode & 0o777) == 0o640, oct(f.stat().st_mode)


def test_the_warning_says_what_is_true_about_reachability(tmp_path):
    """Measured on his box: the files were 0644 inside a 0750 folder, so no
    other user could reach them. The warning says the mode is open and the
    folder is what keeps it private - not "other users can read it", which the
    measurement contradicts."""
    from stick import doctor
    from test_core import make_app

    app, srv = make_app(tmp_path, [])
    try:
        data = str(app.cfg.data_dir)
        db = os.path.join(data, "stick.db")
        with open(db, "ab"):
            pass
        os.chmod(db, 0o644)
        os.chmod(data, 0o755)
        rows = {c["id"]: c for c in doctor.doctor(app)["checks"]}
        row = rows["perm:stick.db"]
        assert "readable by anyone who can reach this folder" in row["message"]
        assert "0644" in row["message"]
        assert "only the folder's permissions keep it private" in row["message"]
        assert "other users on this device" not in row["message"]
        folder = rows["perm:data_dir"]
        assert "0755" in folder["message"]
        assert "folder above it" in folder["message"]
    finally:
        srv.stop()
