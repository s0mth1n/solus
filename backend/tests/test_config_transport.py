"""A setting that names a transport nobody built is a lie in the config.

config.py offered telegram.transport with "webhook" as a value, and nothing
in solus/ ever read it: the product polls, and the outbox handles the
retries. A reader of the config would take a webhook transport for a
capability that exists. Removed, and this holds it removed (12-16)."""
import json
import pathlib

from stick import config as C


def _cfg(tmp_path, tg):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"telegram": tg,
                           "providers": [{"name": "openai",
                                          "api_key_envs": ["K"],
                                          "base_url": "http://x",
                                          "model": "m"}]}), encoding="utf-8")
    return C.load(str(p))


def test_a_config_asking_for_a_webhook_keeps_no_such_setting(tmp_path):
    cfg = _cfg(tmp_path, {"token_env": "TG", "allowed_users": [1],
                          "transport": "webhook"})
    assert not hasattr(cfg, "telegram_transport")


def test_no_module_offers_a_transport_setting_that_is_not_implemented():
    root = pathlib.Path(C.__file__).parent
    hits = [p.name for p in root.rglob("*.py")
            if "telegram_transport" in p.read_text(encoding="utf-8")]
    assert hits == [], hits
