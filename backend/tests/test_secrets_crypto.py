"""Secrets at rest: encrypted with a 0600 key file, legacy plaintext
migrated on first read, and never readable from a copy of the data dir."""
import json
import os
import stat

import pytest

from stick import secrets

CANARY = "enc-c4n4ry-31ad-77bd-90cc-value"


@pytest.fixture(autouse=True)
def _store(tmp_path):
    secrets.configure(str(tmp_path))
    yield
    secrets.configure(str(tmp_path / "none"))


def _raw(path) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def test_a_saved_value_is_encrypted_at_rest(tmp_path):
    assert secrets.encrypted() is True
    secrets.save("SHOP_PW", CANARY, ["shop.example"])

    path = tmp_path / "secrets.json"
    raw = _raw(str(path))
    assert CANARY.encode() not in raw             # not a dict of values
    assert b'"v": 2' in raw and b"fernet" in raw
    assert _mode(str(path)) == 0o600

    key = tmp_path / "secrets.key"
    assert key.exists() and _mode(str(key)) == 0o600
    assert CANARY.encode() not in _raw(str(key))  # the key is not the value

    # and it still resolves for the model-blind fill
    assert secrets.resolve("{{secret:SHOP_PW}}",
                           "https://shop.example/login") == CANARY
    assert secrets.listing() == [{"name": "SHOP_PW",
                                  "hosts": ["shop.example"]}]


def test_a_legacy_plaintext_file_is_migrated_and_not_left_behind(tmp_path):
    path = tmp_path / "secrets.json"
    path.write_text(json.dumps(
        {"OLD": {"value": CANARY, "hosts": ["old.example"]}}))
    os.chmod(str(path), 0o600)
    secrets.configure(str(tmp_path))

    assert secrets.resolve("{{secret:OLD}}", "https://old.example/") == CANARY
    raw = _raw(str(path))
    assert CANARY.encode() not in raw             # rewritten in place
    assert b'"v": 2' in raw
    assert _mode(str(path)) == 0o600
    assert not (tmp_path / "secrets.json.tmp").exists()
    # a second read is the encrypted path, and the value survives it
    secrets.configure(str(tmp_path))
    assert secrets.resolve("{{secret:OLD}}", "https://old.example/") == CANARY


def test_the_key_survives_a_restart(tmp_path):
    secrets.save("K", CANARY, ["a.example"])
    key_before = _raw(str(tmp_path / "secrets.key"))
    secrets.configure(str(tmp_path))               # a fresh start over the same dir
    assert _raw(str(tmp_path / "secrets.key")) == key_before
    assert secrets.resolve("{{secret:K}}", "https://a.example/") == CANARY


def test_a_wrong_key_reads_as_empty_and_never_echoes(tmp_path):
    secrets.save("K", CANARY, ["a.example"])
    (tmp_path / "secrets.key").write_bytes(
        b"6vJ0m0Yy3n0m0Q0l0b4xW0jJ0c0m0Z0p0k0r0t0u0v0w=")  # a different key
    os.chmod(str(tmp_path / "secrets.key"), 0o600)
    secrets.configure(str(tmp_path))
    assert secrets.names() == []                   # unreadable, not wrong data
    with pytest.raises(secrets.SecretError) as e:
        secrets.resolve("{{secret:K}}", "https://a.example/")
    assert CANARY not in str(e.value)
    assert CANARY not in json.dumps(secrets.listing())


def test_without_the_dependency_it_falls_back_to_0600_plaintext(
        tmp_path, monkeypatch):
    monkeypatch.setattr(secrets, "available", lambda: False)
    assert secrets.encrypted() is False
    secrets.save("K", CANARY, ["a.example"])
    path = tmp_path / "secrets.json"
    assert CANARY.encode() in _raw(str(path))      # the documented fallback
    assert _mode(str(path)) == 0o600
    assert secrets.resolve("{{secret:K}}", "https://a.example/") == CANARY


def test_an_empty_store_creates_nothing(tmp_path):
    assert secrets.names() == []
    assert not (tmp_path / "secrets.json").exists()
    assert not (tmp_path / "secrets.key").exists()
