import pytest

from solus.redact import redact


@pytest.mark.parametrize("text,secret", [
    ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"),
    ("-H 'X-API-Key: abcd1234efgh'", "abcd1234efgh"),
    ("postgres://app:S3cretPw@db.x.io:5432/app", "S3cretPw"),
    ("mongodb+srv://u:p%40ss@c.mongodb.net/x", "p%40ss"),
    ("Server=db;User Id=sa;Password=hunter22;", "hunter22"),
    ('{"api_key": "abcdef123456"}', "abcdef123456"),
    ("OPENAI_API_KEY=abcdef12345", "abcdef12345"),
    ("the key was sk-or-v1-ab12cd34ef...", "ab12cd34ef"),
    ("ghp_ab12cd34ef56****", "ab12cd34ef56"),
    ("token hf_abcdefghijklmnop1234", "abcdefghijklmnop"),
    ("redis://:mypassword@host:6379", "mypassword"),
])
def test_secret_shapes_hidden(text, secret):
    assert secret not in redact(text)


@pytest.mark.parametrize("text", [
    "git@github.com:x/y.git", "see https://example.com/page?id=5",
    "user@host.com wrote hi", "the pin is important", "I need a password manager",
])
def test_plain_text_untouched(text):
    assert redact(text) == text
