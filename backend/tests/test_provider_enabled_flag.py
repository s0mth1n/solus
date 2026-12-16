"""A provider turned off in the config file is off.

`enabled` is a bool in the dataclass, and nothing coerces it on the way in, so
`enabled: "false"` - a quoted YAML value, or any JSON value, where the word
stays a string - is truthy. The provider is called as if it were on, and the
doctor warns that a provider he turned off "is enabled but its key is not set",
which is a warning about a decision he already made.
"""
import pytest

from solus.config import Config, Provider


def _prov(**kw):
    base = dict(name="p", base_url="http://127.0.0.1:1/v1",
                api_key_env="NOPE_KEY", model="m")
    base.update(kw)
    return Provider(**base)


@pytest.mark.parametrize("value", ["false", "off", "no", "0", "", False, 0])
def test_a_value_meaning_off_is_off(value):
    assert _prov(enabled=value).enabled is False, value


@pytest.mark.parametrize("value", ["true", "on", "yes", "1", True, 1])
def test_a_value_meaning_on_is_on(value):
    assert _prov(enabled=value).enabled is True, value


def test_no_flag_means_on():
    assert _prov().enabled is True


def test_a_provider_turned_off_is_not_a_missing_key():
    cfg = Config(telegram_token_env="X", allowed_users=[1],
                 providers=[_prov(enabled="off")])
    assert cfg.unkeyed() == [], "a provider he turned off is reported as unkeyed"
    assert cfg.any_usable() is False
