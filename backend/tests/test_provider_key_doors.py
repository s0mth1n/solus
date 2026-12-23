"""Every door a provider key comes through is registered for redaction.

A key can arrive from three places: the app's own store, the deploy
environment under a catalog name, or the environment under a name the catalog
does not know because a config declares its own provider. The first two are
registered; the third was not, which is the same defect as before, one door
further along.
"""
import json
import os

from stick import providerenv, redact
from stick import config as cfgmod


def test_a_custom_providers_env_name_is_registered(tmp_path, monkeypatch):
    d = str(tmp_path)
    monkeypatch.setenv("MY_CUSTOM_LLM_KEY", "custom-key-0000000001")
    providerenv.ProviderEnv(d, extra_names=("MY_CUSTOM_LLM_KEY",)).load_into_env()
    assert "custom-key-0000000001" not in redact.redact(
        "key is custom-key-0000000001"), "a custom provider's key was not registered"


def test_a_key_from_the_configs_own_env_map_is_registered(tmp_path, monkeypatch):
    """The app can carry secrets as an env map in its config; those are set in
    the environment at load and were never registered either."""
    monkeypatch.delenv("SOME_APP_SECRET", raising=False)
    cfg_path = os.path.join(str(tmp_path), "config.json")
    with open(cfg_path, "w") as f:
        json.dump({"env": {"SOME_APP_SECRET": "app-secret-00000001"},
                   "telegram": {"token_env": "X", "allowed_users": [1]},
                   "paths": {"data": os.path.join(str(tmp_path), "data")},
                   "providers": []}, f)
    try:
        cfgmod.load(cfg_path)
    except Exception:                     # noqa: BLE001 - the config may want more
        pass
    assert "app-secret-00000001" not in redact.redact(
        "secret is app-secret-00000001"), "the config's env map was not registered"


def test_a_provider_declared_in_the_config_has_its_env_name_registered(
        tmp_path, monkeypatch):
    monkeypatch.setenv("MY_PROVIDER_KEY", "provider-key-00000001")
    cfg_path = os.path.join(str(tmp_path), "config.json")
    with open(cfg_path, "w") as f:
        json.dump({"telegram": {"token_env": "X", "allowed_users": [1]},
                   "paths": {"data": os.path.join(str(tmp_path), "data")},
                   "providers": [{"name": "mine", "base_url": "http://127.0.0.1:1/v1",
                                  "api_key_env": "MY_PROVIDER_KEY",
                                  "model": "m"}]}, f)
    try:
        cfgmod.load(cfg_path)
    except Exception:                     # noqa: BLE001
        pass
    assert "provider-key-00000001" not in redact.redact(
        "key is provider-key-00000001"), "a config provider's key was not registered"
