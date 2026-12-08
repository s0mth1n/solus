"""Chat-bot-only defaults (owner 12-09): no app API, no phone control."""
from solus.config import Config


def test_app_api_and_phone_are_off_by_default():
    c = Config(telegram_token_env="TG", allowed_users=[1], providers=[])
    assert c.app_api is False
    assert c.phone_enabled is False
