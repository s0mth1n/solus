"""The log line says which filesystem the -shm lives on, and how much space.

For an hour on 12-19 every reader of wal_config took shm_free_mb - a 48GB
/dev/shm - for the filesystem behind the mapped wal-index. It never was: the
-shm is a file in the data dir, on a different filesystem, and a write to a
mapped page that filesystem cannot back is a SIGBUS rather than an error.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import store as store_mod
from stick.store import Store, _fs_type, wal_env


def test_the_field_says_devshm_and_not_shm(tmp_path):
    env = wal_env(str(tmp_path))
    assert "devshm_total_mb" in env and "devshm_free_mb" in env
    assert "shm_total_mb" not in env and "shm_free_mb" not in env, (
        "a field still reads as the -shm when it measures /dev/shm")


def test_the_data_dir_s_filesystem_is_named(tmp_path):
    env = wal_env(str(tmp_path))
    assert env["data_fs"], "the data dir's filesystem type was not read"
    assert env["data_fs"] == _fs_type(str(tmp_path))


def test_the_filesystem_is_the_longest_mount_that_covers_the_path(tmp_path):
    """Not the root's: a data dir under a bind mount has its own type."""
    deep = tmp_path / "a" / "b"
    deep.mkdir(parents=True)
    got = _fs_type(str(deep))
    assert got == _fs_type(str(tmp_path)), (got, _fs_type(str(tmp_path)))


def test_a_low_space_open_says_so(tmp_path, monkeypatch):
    lines = []
    monkeypatch.setattr(store_mod, "LOW_SPACE_MB", 10 ** 9, raising=True)
    real = store_mod.Store._log_line
    monkeypatch.setattr(store_mod.Store, "_log_line",
                        lambda self, kind, **kw: (lines.append((kind, kw)),
                                                  real(self, kind, **kw))[1])
    st = Store(str(tmp_path))
    try:
        kinds = [k for k, _ in lines]
        assert "store_low_space" in kinds, kinds
        got = dict(lines)["store_low_space"]
        assert got["free_mb"] is not None
        assert got["threshold_mb"] == 10 ** 9
        assert "data_fs" in got
    finally:
        st.close()


def test_a_roomy_open_does_not_warn(tmp_path, monkeypatch):
    lines = []
    monkeypatch.setattr(store_mod, "LOW_SPACE_MB", 0, raising=True)
    real = store_mod.Store._log_line
    monkeypatch.setattr(store_mod.Store, "_log_line",
                        lambda self, kind, **kw: (lines.append((kind, kw)),
                                                  real(self, kind, **kw))[1])
    st = Store(str(tmp_path))
    try:
        assert "store_low_space" not in [k for k, _ in lines]
    finally:
        st.close()
