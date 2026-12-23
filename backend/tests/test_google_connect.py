"""The last step of the Google consent: the code he pastes becomes a token.

The failure this file exists to prevent is a consent link that leads to a code
nobody can spend, and a code that survives in the reply, the chat row or a log.
So the code is traded here, the token is what gets stored, and the code itself
never appears in anything the owner or the model sees afterwards.
"""
import asyncio
from types import SimpleNamespace

import pytest

from stick import gauth, redact, secrets


def run(c):
    return asyncio.run(c)


CODE = "4/0AX4XfWh_code-only-for-this-test-9f2b"
WRITE_SCOPE = ("https://www.googleapis.com/auth/documents "
               "https://www.googleapis.com/auth/drive.file")


@pytest.fixture(autouse=True)
def _connected(tmp_path):
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    yield
    gauth.reset()
    redact.forget_secret(CODE)


def _token_post(status, body):
    async def post(_body):
        return status, body
    return post


def test_the_code_is_traded_for_a_refresh_token_and_saved(monkeypatch):
    saved = {}
    monkeypatch.setattr(gauth, "_token_post",
                        _token_post(200, {"refresh_token": "rt-live-123456",
                                          "scope": WRITE_SCOPE}))
    monkeypatch.setattr(secrets, "save",
                        lambda name, value, hosts=None: saved.update(
                            {name: value}))
    monkeypatch.setattr(gauth, "can_write", lambda: True)
    out = run(gauth.exchange_code(CODE))
    assert out.startswith("Connected.")
    assert "I can create a Doc now" in out
    assert saved.get(gauth.REFRESH_TOKEN) == "rt-live-123456"
    assert CODE not in out
    assert "rt-live-123456" not in out


def test_a_refused_code_says_so_without_quoting_the_code(monkeypatch):
    monkeypatch.setattr(gauth, "_token_post",
                        _token_post(400, {"error": "invalid_grant"}))
    with pytest.raises(gauth.GoogleError) as e:
        run(gauth.exchange_code(CODE))
    msg = str(e.value)
    assert "Google refused that code" in msg
    assert "invalid_grant" in msg
    assert "Open the link again" in msg
    assert CODE not in msg


def test_the_code_is_registered_for_redaction_before_anything_else(monkeypatch):
    monkeypatch.setattr(gauth, "_token_post",
                        _token_post(400, {"error": "invalid_grant"}))
    with pytest.raises(gauth.GoogleError):
        run(gauth.exchange_code(CODE))
    # from now on the value is scrubbed out of anything on its way out
    assert CODE not in redact.redact_literals("code " + CODE + " ok")


def test_no_refresh_token_says_what_the_link_has_to_do(monkeypatch):
    monkeypatch.setattr(gauth, "_token_post", _token_post(200, {"scope": ""}))
    with pytest.raises(gauth.GoogleError) as e:
        run(gauth.exchange_code(CODE))
    msg = str(e.value)
    assert "no refresh token" in msg
    assert "consent prompt" in msg
    assert CODE not in msg


def test_an_empty_code_asks_for_the_one_in_the_address_bar():
    with pytest.raises(gauth.GoogleError) as e:
        run(gauth.exchange_code("   "))
    assert "address bar" in str(e.value)


def test_the_instruction_comes_before_the_explanation():
    gauth.reset()
    text = gauth.write_refusal("creating a Google Doc")
    if not text:
        pytest.skip("no client id in this environment")
    assert text.index("Open this link") < text.index("will not load")
    link = [l for l in text.splitlines() if l.startswith("http")][0]
    assert "accounts.google.com/o/oauth2/v2/auth" in link
    assert "auth%2Fdocuments" in link or "auth/documents" in link


def test_a_pasted_code_is_found_and_taken_out_of_what_gets_stored():
    assert gauth.find_code("code=" + CODE + "&scope=x") == CODE
    assert gauth.find_code("here: " + CODE) == CODE
    assert gauth.find_code("no code in here") == ""
    assert gauth.strip_code("here: " + CODE) == "here: [code]"
    assert CODE not in gauth.strip_code("code=" + CODE)


def test_a_message_that_carries_the_code_and_a_request_keeps_the_request():
    code, rest = gauth.split_code(
        "here: " + CODE + " also book me a table at 8")
    assert code == CODE
    assert rest == "book me a table at 8"
    code, rest = gauth.split_code(
        "pasted: " + CODE + " - now make the doc titled Notes")
    assert rest == "now make the doc titled Notes"


def test_a_message_that_is_only_the_code_leaves_nothing_to_answer():
    assert gauth.split_code(CODE) == (CODE, "")
    assert gauth.split_code("here is the code: " + CODE) == (CODE, "")
    assert gauth.split_code(CODE + " thanks!") == (CODE, "")


def test_a_copied_address_bar_leaves_no_query_string_behind():
    code, rest = gauth.split_code(
        "code=" + CODE + "&scope=https%3A%2F%2Fwww.googleapis.com%2Fauth"
        "%2Fdocuments&authuser=0")
    assert code == CODE
    assert rest == ""
    # and the URL-encoded form of the code itself is read the same way
    assert gauth.find_code("code=4%2F0AX4XfWh_code-only-for-this-test-9f2b") == CODE


def test_a_message_with_no_code_is_left_alone():
    assert gauth.split_code("book me a table") == ("", "book me a table")
