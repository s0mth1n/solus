"""The two env-only settings are reachable from the config file (#187).

SOLUS_SANDBOX_LAUNCHER picks the sandbox launcher - the security-relevant
choice on a box where the sandbox is required - and SOLUS_TG_TOKEN_FILE says
where the bot token is read from. Both were environment-only, with no config
key and no doc, so a person running a different launcher, or using the token
file form, had to know the variable's name from the source. Each is now a
config key, the environment still wins, and the defaults are unchanged.
"""
import json
import os

from stick import config


def _config(tmp_path, limits=None, telegram=None):
    data = {"paths": {"data": str(tmp_path / "data")},
            "services": {"app_api": True},
            "providers": [{"name": "p", "base_url": "https://p.test/v1",
                           "model": "m", "api_key_env": "P_KEY"}]}
    if limits is not None:
        data["limits"] = limits
    if telegram is not None:
        data["telegram"] = telegram
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data))
    return path


def test_the_launcher_key_sets_the_launcher_and_reaches_the_env(tmp_path,
                                                               monkeypatch):
    monkeypatch.delenv("SOLUS_SANDBOX_LAUNCHER", raising=False)
    cfg = config.load(str(_config(tmp_path, limits={
        "sandbox_launcher": "/opt/sandbox/my-launcher"})))
    assert cfg.sandbox_launcher == "/opt/sandbox/my-launcher"
    assert os.environ["SOLUS_SANDBOX_LAUNCHER"] == "/opt/sandbox/my-launcher"


def test_the_token_file_key_is_where_the_token_is_read_from(tmp_path,
                                                           monkeypatch):
    monkeypatch.delenv("SOLUS_TG_TOKEN_FILE", raising=False)
    monkeypatch.delenv("SOLUS_TG_TOKEN", raising=False)
    tok = tmp_path / "token"
    tok.write_text("123:abc\n")
    cfg = config.load(str(_config(tmp_path, telegram={
        "token_file": str(tok)})))
    assert cfg.telegram_token_file == str(tok)
    assert cfg.telegram_token == "123:abc"


def test_nothing_set_leaves_both_defaults_and_the_env_alone(tmp_path,
                                                            monkeypatch):
    monkeypatch.delenv("SOLUS_SANDBOX_LAUNCHER", raising=False)
    monkeypatch.delenv("SOLUS_TG_TOKEN_FILE", raising=False)
    cfg = config.load(str(_config(tmp_path)))
    assert cfg.sandbox_launcher == ""
    assert cfg.telegram_token_file == ""
    assert "SOLUS_SANDBOX_LAUNCHER" not in os.environ


def test_the_environment_still_wins_over_the_config(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLUS_SANDBOX_LAUNCHER", "/from/env")
    monkeypatch.setenv("SOLUS_TG_TOKEN_FILE", str(tmp_path / "env-token"))
    cfg = config.load(str(_config(tmp_path,
                                  limits={"sandbox_launcher": "/from/config"},
                                  telegram={"token_file": "/from/config"})))
    assert os.environ["SOLUS_SANDBOX_LAUNCHER"] == "/from/env"
    assert cfg.sandbox_launcher == "/from/config"
