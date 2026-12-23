"""The move to the Stick names (12-23): an install from before keeps everything.

A box installed when the project was called solus has /opt/solus, /etc/solus,
/var/lib/solus, solus.env with SOLUS_* settings, a config that names them, and
solus.db. The installer moves all of it once; the code reads what the installer
never touched (a checkout run by hand, an old env) under the new names.
"""
import os
import sqlite3
import subprocess

import stick
from stick import config as C
from stick.store import Store, carry_old_db

from install_vps_support import (SCRIPT, _env, _repo, _shim,  # noqa: F401
                                 _small_host_shim, _zfs_swap_shims)


def test_an_old_setting_moves_to_its_new_name():
    env = {"SOLUS_DATA_DIR": "/old"}
    assert stick.carry_old_env(env) == ["STICK_DATA_DIR"]
    assert env == {"STICK_DATA_DIR": "/old"}


def test_a_new_setting_wins_and_the_old_one_is_still_removed():
    env = {"SOLUS_TG_TOKEN": "old", "STICK_TG_TOKEN": "new"}
    assert stick.carry_old_env(env) == []
    assert env == {"STICK_TG_TOKEN": "new"}


def test_an_old_config_names_its_settings_by_the_new_names():
    raw = {"telegram": {"token_env": "SOLUS_TG_TOKEN"},
           "providers": [{"api_key_env": "SOLUS_KEY"}],
           "env": {"SOLUS_X": "1"}, "paths": {"data": "./data"}}
    out = C._new_names(raw)
    assert out["telegram"]["token_env"] == "STICK_TG_TOKEN"
    assert out["providers"][0]["api_key_env"] == "STICK_KEY"
    assert out["env"] == {"STICK_X": "1"}
    assert out["paths"] == {"data": "./data"}


def _old_db(data):
    os.makedirs(data, exist_ok=True)
    db = sqlite3.connect(os.path.join(data, "solus.db"))
    db.execute("CREATE TABLE marker (v TEXT)")
    db.execute("INSERT INTO marker VALUES ('his data')")
    db.commit()
    db.close()


def test_an_old_database_is_renamed_once_and_opens(tmp_path):
    data = str(tmp_path / "data")
    _old_db(data)
    st = Store(data)
    try:
        assert not os.path.exists(os.path.join(data, "solus.db"))
        assert os.path.exists(os.path.join(data, "stick.db"))
        assert st.db.execute("SELECT v FROM marker").fetchone()[0] == "his data"
    finally:
        st.db.close()


def test_an_old_database_never_replaces_a_new_one(tmp_path):
    data = str(tmp_path / "data")
    _old_db(data)
    open(os.path.join(data, "stick.db"), "wb").close()
    assert carry_old_db(data) is False
    assert os.path.exists(os.path.join(data, "solus.db"))


def _box(tmp_path):
    repo = _repo(tmp_path, with_package=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    _small_host_shim(bin_dir)
    _zfs_swap_shims(bin_dir)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    return repo, bin_dir


def _install(env):
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True, timeout=240)
    return r.returncode, r.stdout + r.stderr


def _old_layout(tmp_path, repo, bin_dir):
    """A box as an old install left it: the paths, the files and the names."""
    root = tmp_path / "root"
    env = _env(tmp_path, repo, bin_dir, STICK_PREFIX="/opt/solus",
               STICK_ETC="/etc/solus", STICK_DATA="/var/lib/solus")
    code, out = _install(env)
    assert code == 0, out
    etc = root / "etc/solus"
    os.rename(etc / "stick.env", etc / "solus.env")
    text = (etc / "solus.env").read_text().replace("STICK_", "SOLUS_")
    (etc / "solus.env").write_text(text)
    cfg = (etc / "config.yaml").read_text().replace("STICK_", "SOLUS_")
    (etc / "config.yaml").write_text(cfg)
    data = root / "var/lib/solus/data"
    for p in data.glob("stick.*"):
        p.unlink()
    _old_db(str(data))
    return root


def test_the_installer_moves_an_old_install_and_keeps_his_data(tmp_path):
    repo, bin_dir = _box(tmp_path)
    root = _old_layout(tmp_path, repo, bin_dir)
    code, out = _install(_env(tmp_path, repo, bin_dir))
    assert code == 0, out
    assert "moving the solus install to the Stick names" in out, out
    for old in ("opt/solus", "etc/solus", "var/lib/solus"):
        assert not (root / old).exists(), old
    etc, data = root / "etc/stick", root / "var/lib/stick/data"
    env_file = (etc / "stick.env").read_text()
    assert "STICK_TG_TOKEN=" in env_file and "SOLUS_" not in env_file
    assert not (etc / "solus.env").exists()
    assert "SOLUS_" not in (etc / "config.yaml").read_text()
    assert not (data / "solus.db").exists()
    db = sqlite3.connect(str(data / "stick.db"))
    try:
        assert db.execute("SELECT v FROM marker").fetchone()[0] == "his data"
    finally:
        db.close()


def test_with_both_layouts_it_changes_nothing_and_says_so(tmp_path):
    repo, bin_dir = _box(tmp_path)
    root = _old_layout(tmp_path, repo, bin_dir)
    (root / "opt/stick").mkdir(parents=True)
    code, out = _install(_env(tmp_path, repo, bin_dir))
    assert code != 0
    assert "both the old solus layout and the new stick one" in out, out
    assert (root / "opt/solus").exists() and (root / "etc/solus/solus.env").exists()


def test_a_rollback_to_before_the_move_is_refused_in_words():
    text = open(SCRIPT, encoding="utf-8").read()
    assert 'cat-file -e "$rev:deploy/stick.service"' in text
    assert "cannot be rolled back to" in text


def test_an_old_secrets_file_still_carries_the_token(tmp_path):
    repo, bin_dir = _box(tmp_path)
    secrets = tmp_path / "solus-secrets"
    secrets.write_text("SOLUS_TG_TOKEN=123:fake\nSOLUS_TG_USER_ID=424242\n")
    env = _env(tmp_path, repo, bin_dir)
    env.pop("STICK_TG_TOKEN")
    env.pop("STICK_TG_USER_ID")
    r = subprocess.run(["bash", SCRIPT, "--secrets", str(secrets)], env=env,
                       capture_output=True, text=True, timeout=240)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    env_file = (tmp_path / "root/etc/stick/stick.env").read_text()
    assert "STICK_TG_TOKEN=123:fake" in env_file, env_file
    assert "SOLUS_" not in env_file
