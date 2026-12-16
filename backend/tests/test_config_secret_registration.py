"""The block whose job is to not leak must not swallow its own failure.

config.load puts the app's own secrets into the environment. If registering one
with the redactor fails, the value still reached the environment unregistered
and nothing said so - a fail-open swallow inside the one block that exists to
keep secrets out of the open.
"""
import json
import os

import pytest

from solus import config as cfgmod
from solus import redact


def _write(tmp_path, env_map):
    path = os.path.join(str(tmp_path), "config.json")
    with open(path, "w") as f:
        json.dump({"env": env_map,
                   "telegram": {"token_env": "X", "allowed_users": [1]},
                   "paths": {"data": os.path.join(str(tmp_path), "data")},
                   "providers": [{"name": "p", "model": "m", "keyless": True,
                                  "api_key_env": "NOPE_KEY",
                                  "base_url": "http://127.0.0.1:1/v1"}]}, f)
    return path


def test_a_registration_failure_is_not_swallowed(tmp_path, monkeypatch):
    monkeypatch.delenv("SOME_APP_SECRET", raising=False)

    def boom(value):
        raise RuntimeError("redactor unavailable")
    monkeypatch.setattr(redact, "register_secret", boom)
    path = _write(tmp_path, {"SOME_APP_SECRET": "app-secret-00000001"})
    with pytest.raises(Exception) as e:
        cfgmod.load(path)
    assert "redactor" in str(e.value) or "unavailable" in str(e.value), e.value


def test_the_secret_never_reaches_the_environment_unregistered(tmp_path, monkeypatch):
    """Either it is registered, or it is not in the environment at all. A value
    that is in the environment and unknown to the redactor is the one outcome
    that must not happen."""
    monkeypatch.delenv("SOME_APP_SECRET", raising=False)

    def boom(value):
        raise RuntimeError("redactor unavailable")
    monkeypatch.setattr(redact, "register_secret", boom)
    path = _write(tmp_path, {"SOME_APP_SECRET": "app-secret-00000001"})
    try:
        cfgmod.load(path)
    except Exception:                      # noqa: BLE001 - the failure is the point
        pass
    assert os.environ.get("SOME_APP_SECRET") != "app-secret-00000001", \
        "an unregistered secret was left in the environment"


def test_the_normal_path_still_registers_and_sets(tmp_path, monkeypatch):
    monkeypatch.delenv("SOME_APP_SECRET", raising=False)
    path = _write(tmp_path, {"SOME_APP_SECRET": "app-secret-00000001"})
    cfgmod.load(path)
    assert os.environ["SOME_APP_SECRET"] == "app-secret-00000001"
    assert "app-secret-00000001" not in redact.redact("x app-secret-00000001")
