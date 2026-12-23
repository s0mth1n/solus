"""One owner, one way in: the config refuses a box nobody can reach.

The row claims "single owner; one persona", and the part of that a test can
hold is the boot check: a config with no allowed_users, no app API and no
WhatsApp has no way for the owner to talk to the box at all, and
Config.validate() refuses it by name instead of starting a process that
answers nobody. The persona half (one owner, not profiles) is a product
decision and is not testable here.
"""
import pytest

from stick.config import Config, Provider


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch):
    """The provider key this file names is set here, not inherited from
    the shell (tests/test_test_env_hygiene.py, 12-19)."""
    monkeypatch.setenv("K_FOD", "x")


def _provider() -> Provider:
    return Provider(name="p", base_url="http://p.test/v1",
                    api_key_env="K_FOD", model="m")


def test_a_config_with_no_front_door_is_refused():
    cfg = Config(telegram_token_env="T", allowed_users=[], providers=[_provider()])
    with pytest.raises(ValueError) as e:
        cfg.validate()
    assert "no front door" in str(e.value), str(e.value)


def test_one_front_door_is_enough():
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[_provider()])
    cfg.validate()          # the owner's id is a door: no refusal
