"""The other two flags a config can spell as a word.

`enabled` was coerced; `keyless` and `light` carry the same exposure - a quoted
YAML "off", or any JSON value, keeps the word as a string, and a string is
truthy. `keyless` is the dangerous one: it tells the product a provider needs no
key, so "keyless": "false" would call a provider that has no credential.
"""
import pytest

from solus.config import Provider


def _prov(**kw):
    base = dict(name="p", base_url="http://127.0.0.1:1/v1",
                api_key_env="NOPE_KEY", model="m")
    base.update(kw)
    return Provider(**base)


@pytest.mark.parametrize("field", ["keyless", "light"])
@pytest.mark.parametrize("value", ["false", "off", "no", "0", "", False])
def test_a_value_meaning_off_is_off(field, value):
    assert getattr(_prov(**{field: value}), field) is False, (field, value)


@pytest.mark.parametrize("field", ["keyless", "light"])
@pytest.mark.parametrize("value", ["true", "on", "yes", "1", True])
def test_a_value_meaning_on_is_on(field, value):
    assert getattr(_prov(**{field: value}), field) is True, (field, value)


@pytest.mark.parametrize("field", ["keyless", "light"])
def test_absent_keeps_its_old_default(field):
    assert getattr(_prov(), field) is False
