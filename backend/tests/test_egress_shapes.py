"""Egress scrub: the labelled shapes that used to reach the model.

Every case here was measured by hand against redact_egress() before it was
a test: a token under a label was only scrubbed when the value happened to
carry a digit, an upper and a lower character, so a hex token - which is
what an API token usually is - went to the provider untouched. The same
label in JSON ({"token": "..."}) missed even that, because the pattern
wanted the separator straight after the label and JSON puts a quote there.
"""
from stick.redact import redact_egress, scrub_messages


def test_a_lowercase_hex_token_under_a_label_is_scrubbed():
    assert "abcdef1234567890abcdef" not in redact_egress(
        "token=abcdef1234567890abcdef")
    assert "abcdef1234567890abcdef" not in redact_egress(
        "export API_KEY=abcdef1234567890abcdef")


def test_a_labelled_value_in_json_is_scrubbed():
    for line in ('{"token": "abcdef1234567890abcdef"}',
                 '{"api_key":"Xk9dL2mQ7pR4tV8w"}',
                 '{"password": "hunter2hunter2"}',
                 '{"client_secret": "Abc123Xyz789Qwe456Rty"}'):
        out = redact_egress(line)
        assert "[redacted]" in out, line
        assert out.count('"') == line.count('"'), out


def test_a_tool_call_argument_carrying_a_token_is_scrubbed_before_it_leaves():
    msgs = [{"role": "assistant", "content": None, "tool_calls": [
        {"id": "call_AbCd1234EfGh5678IjKl", "type": "function",
         "function": {"name": "run",
                      "arguments": '{"token": "abcdef1234567890abcdef"}'}}]}]
    out, changed = scrub_messages(msgs)
    args = out[0]["tool_calls"][0]["function"]["arguments"]
    assert "abcdef1234567890abcdef" not in args and changed == 1
    # the id the provider matches against is untouched
    assert out[0]["tool_calls"][0]["id"] == "call_AbCd1234EfGh5678IjKl"


def test_a_password_in_a_connection_string_with_no_user_is_scrubbed():
    out = redact_egress("redis://:hunter2@cache:6379")
    assert "hunter2" not in out and "cache:6379" in out


def test_a_credential_under_a_url_key_is_scrubbed():
    msgs = [{"role": "tool", "tool_call_id": "call_1",
             "content": "fetched https://api.example/x?token=Abc123Xyz789Qwe456Rty"}]
    out, _ = scrub_messages(msgs)
    assert "Abc123Xyz789Qwe456Rty" not in out[0]["content"]


def test_a_credential_in_a_url_field_is_scrubbed():
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "look", "url": "https://api.example/x?token=Abc123Xyz789Qwe456Rty"}]}]
    out, _ = scrub_messages(msgs)
    assert "Abc123Xyz789Qwe456Rty" not in out[0]["content"][0]["url"]


def test_an_image_under_any_key_is_left_alone():
    uri = "data:image/png;base64," + "A" * 5000
    out, n = scrub_messages([{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": uri}},
        {"type": "text", "text": uri}]}])
    assert n == 0
    assert out[0]["content"][0]["image_url"]["url"] == uri
    assert out[0]["content"][1]["text"] == uri


def test_the_prose_he_typed_still_goes_through_verbatim():
    """The reason the prose patterns are off this path: the model has to be
    able to read the number his message was about."""
    for line in ("the gate code is 48291", "pin 48291",
                 "my password is hunter2", "max_tokens=4096",
                 "token = parts[2]", '"token_count": 12345678901234567'):
        assert redact_egress(line) == line, line
