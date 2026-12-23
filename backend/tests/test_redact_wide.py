import pytest

from stick.redact import redact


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
    # THE SEPARATOR IS PART OF THE KEY (12-18): a config dump in this shape
    # leaked - redact("passwd: 'x1'") came back unchanged while
    # "password=abc123" was masked, because the trailing colon was not a
    # keyword boundary and the value was too short to pass the shape gate.
    ("passwd: 'x1'", "x1"),
    ("pwd: 'x1'", "x1"),
    ("passwd: \"x1\"", "x1"),
    ("passwd='x1'", "x1"),
    ("secret: 's3cr3t'", "s3cr3t"),
    ("token: 'abc'", "abc"),
    ("api_key: 'k1'", "k1"),
    ("token: abcdef123456", "abcdef123456"),
])
def test_secret_shapes_hidden(text, secret):
    assert secret not in redact(text)


@pytest.mark.parametrize("text", [
    "git@github.com:x/y.git", "see https://example.com/page?id=5",
    "user@host.com wrote hi", "the pin is important", "I need a password manager",
    # DELIBERATELY NOT REDACTED (12-18): a bare key/session word with a quoted
    # value is prose far more often than a secret, and an UNQUOTED short value
    # after a password key is not distinguishable from a sentence - quoting is
    # what makes it a value. The keys above are the family that was masked.
    "key: 'k'", "session: 'abc'", "pwd: x1",
    "the password: it changed yesterday",
])
def test_plain_text_untouched(text):
    assert redact(text) == text


def test_a_four_digit_code_survives_egress_but_a_key_does_not():
    """The stitched turn reached the provider as "the gate code is
    [redacted]": scrub_messages ran the broad prose patterns, so a gate code
    or an OTP the owner sends was invisible to the model.  Credentials still
    go, and so does a registered secret."""
    from stick.redact import scrub_messages, register_secret
    msgs = [{"role": "user",
             "content": "the gate code is 4417, save it"},
            {"role": "user", "content": "key gsk_" + "A" * 24 + " here"},
            {"role": "user", "content": "call me on 9876543210 please"}]
    out, changed = scrub_messages(msgs)
    text = " ".join(m["content"] for m in out)
    assert "4417" in text
    assert "gsk_" + "A" * 24 not in text
    assert changed >= 1
    register_secret("hunter2hunter2")
    out2, _ = scrub_messages([{"role": "user",
                               "content": "the password is hunter2hunter2 ok"}])
    assert "hunter2hunter2" not in out2[0]["content"]


def test_egress_keeps_the_code_and_still_strips_every_credential_shape():
    """One payload, both invariants.  What the model must be able to use
    survives verbatim; what is actually a credential does not leave the
    device, whatever its shape."""
    from stick.redact import scrub_messages
    payload = (
        "the gate code is 4417 and the OTP was 903112. "
        "card 4111 1111 1111 1111 exp 12/28, ssn 123-45-6789, "
        "key gsk_" + "B" * 24 + ", aws AKIA" + "C" * 16 + ", "
        "ghp_" + "D" * 24 + ", bearer sk-" + "E" * 24)
    out, changed = scrub_messages([{"role": "user", "content": payload}])
    text = out[0]["content"]
    assert "4417" in text and "903112" in text      # codes survive
    for secret in ("4111 1111 1111 1111", "123-45-6789",
                   "gsk_" + "B" * 24, "AKIA" + "C" * 16,
                   "ghp_" + "D" * 24, "sk-" + "E" * 24):
        assert secret not in text, secret
    assert changed >= 1


def test_a_private_key_block_never_leaves_the_device():
    from stick.redact import scrub_messages
    pem = ("-----BEGIN OPENSSH PRIVATE KEY-----\\n"
           "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ\\n"
           "-----END OPENSSH PRIVATE KEY-----")
    out, _ = scrub_messages([{"role": "user", "content": "here: " + pem}])
    assert "b3BlbnNzaC1rZXktdjE" not in out[0]["content"]


def test_a_secret_saved_the_ordinary_way_is_masked_on_the_egress_path(tmp_path):
    """Two filters, one store. The chat egress path masks only REGISTERED
    literals (redact_literals, telegram.py:701 and whatsapp.py:657) and does
    not scrub the store; the reply and summary paths call redact(), which does.
    A normal vault save stored the value and registered nothing, so a secret
    was masked where the scrub runs and in clear where it does not - at any
    length, and at 8 too until something happened to register it."""
    from stick import redact as _r
    from stick import secrets

    secrets.configure(str(tmp_path))
    val = "zq7xk2mnp"           # above the registration floor: length is not the excuse
    secrets.save("SYNTH_PROBE", val, ["example.invalid"])
    assert val not in _r.redact(f"the value is {val}"), "scrub path"
    assert val not in _r.redact_literals(f"the value is {val}"), "egress path"


def test_a_stored_secret_is_registered_again_at_boot(tmp_path):
    """The literal set is per process. A restart that did not re-register the
    store would reopen the same window on the egress path until the next save."""
    from stick import redact as _r
    from stick import secrets

    secrets.configure(str(tmp_path))
    val = "zq7xk2mnp"
    secrets.save("SYNTH_PROBE", val, ["example.invalid"])
    _r._LITERALS.clear()             # a fresh process: nothing registered yet
    secrets.configure(str(tmp_path))  # boot reads the store
    assert val not in _r.redact_literals(f"the value is {val}")


def test_a_value_straddling_a_trace_cut_does_not_leak_a_fragment(tmp_path):
    """Traces cut first and redacted second: `cmd[:120]` was stored and
    redact() ran on the stored fragment, so a value straddling the cut was
    written to disk in two pieces, neither of which matches anything. Measured
    before the fix: the whole value is masked, the head fragment "zq7xk" and
    the tail fragment "2mnpq" are not.

    redact.cut() is the one place that decides the order - scrub, then cut -
    and every trace site goes through it. Hermes' redaction/exact_stream.py
    names the same shape; its stream half is not ported because we have no
    streaming cut site."""
    from stick import redact as _r
    from stick import secrets

    secrets.configure(str(tmp_path))
    val = "zq7xk2mnpq"
    secrets.save("PROBE", val, ["example.invalid"])
    whole = f"curl -H 'X-Key: {val}' https://x.example"
    assert val not in _r.redact(whole)
    # the defect, stated: a fragment alone matches nothing
    assert "zq7xk" in _r.redact("curl -H 'X-Key: zq7xk")
    # the fix: cut at any length, and no fragment of the value survives
    for n in (8, 12, 16, 20, 24):
        out = _r.cut(whole, n)
        assert val not in out, (n, out)
        for frag in ("zq7xk", "2mnpq", "zq7xk2mnpq"):
            assert frag not in out, (n, frag, out)


def test_a_redacted_query_value_does_not_eat_the_rest_of_the_url():
    """Masking a pagination key is fine; eating the parameters after it makes
    the log useless to whoever is debugging with it (12-18)."""
    url = "https://x.com/p?key=A1b2C3d4E5f6G7h8I9j0&n=1"
    out = redact(url)
    assert "A1b2C3d4E5f6G7h8I9j0" not in out, out
    assert out.endswith("&n=1"), out


def test_query_flow_flags_are_not_credentials():
    """?auth=1 and ?sid=42 are flags in an oauth flow, not secrets: a labelled
    key is not enough to mask a value that does not look like one."""
    for url in ("https://x.com/t?sid=42&auth=1&sig=ok&session=7",
                "https://app.com/cb?code=4%2F0AX&state=1"):
        assert redact(url) == url, redact(url)
