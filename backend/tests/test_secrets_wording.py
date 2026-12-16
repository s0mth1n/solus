"""What a refused save tells him about the consequence.

The message used to say the value "would reach a reply or an approval card
unredacted". The card's command has its own full display pass and the reply
path has its own scrub, so the generalisation is wider than the truth: what the
length floor costs is the masking where the value appears in the channels'
output. The sentence says that now, because a refusal he cannot act on is a
refusal he will try again.
"""
import pytest

from solus import secrets


def test_the_refusal_names_the_channels_and_not_a_card():
    with pytest.raises(secrets.SecretError) as e:
        secrets.save("short", "abc", ["example.com"])
    text = str(e.value)
    assert "at least" in text, text
    assert "Telegram" in text or "WhatsApp" in text, text
    assert "approval card" not in text, text
