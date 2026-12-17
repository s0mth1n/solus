"""A key=value pair is judged by the key's vocabulary and the value's shape
together (COMPARISON row 24, ported 12-17 from NousResearch/hermes-agent
agent/redact.py: _should_redact_assignment, _looks_like_opaque_credential).

Our value-pattern list cannot see these: "hunter2" and "abc123" match no
vendor prefix and survive every pattern we had, while sitting under a key
that says exactly what they are.

The refusals are the point, not the detail - a programmatic env lookup is
code, an all-caps underscore name is a variable, a call is code, a config
literal is not a secret, a path or a $VAR is configuration unless the key is
password-class - and the word-bounding on key/token/secret is what keeps
KEYBOARD and secretary readable.
"""

import solus.redact as R
from solus.redact import redact


def test_a_weak_value_under_a_naming_key_is_masked():
    for text in ('password = "hunter2"',
                 'api_key: "abc123"',
                 'client_secret="s3cr3t"',
                 'privateKey="abc"',
                 'password: hunter2'):
        assert "[redacted]" in redact(text), text


def test_an_opaque_value_under_a_generic_key_is_masked():
    assert "[redacted]" in redact("token=8f3kd9sKd0alsQ")
    assert "[redacted]" in redact("session = 9d8f7a6b5c4d3e2f1a0b")
    assert "[redacted]" in redact("TOKEN=tok-from-env-777")


def test_the_refusals_hold():
    assert "getenv" in redact("db_password = os.getenv('DB_PASSWORD')")
    assert redact("redact_secrets: true") == "redact_secrets: true"
    assert redact("SSH_AUTH_SOCK=$HOME/.ssh/agent.sock") == \
        "SSH_AUTH_SOCK=$HOME/.ssh/agent.sock"
    assert redact("CPU=30") == "CPU=30"
    assert redact("timeout_seconds=30") == "timeout_seconds=30"
    # the credential pass is where these two are asserted: redact() carries
    # an older, broader label rule that masks CLIENT_SECRET whatever the
    # value is, which is pre-existing and not this row's subject
    assert "GOOGLE_CLIENT_SECRET" in R.redact_credentials(
        'CLIENT_SECRET = "GOOGLE_CLIENT_SECRET"')
    assert "unquote" in R.redact_credentials(
        'token = unquote(parts[2]) if len(parts) == 3 else ""')


def test_the_keywords_are_word_bounded():
    assert redact("KEYBOARD=us") == "KEYBOARD=us"
    assert redact("secretary: joan") == "secretary: joan"


def test_prose_with_a_password_label_stays_readable():
    """Pre-existing on main 12-17: "the password: it changed yesterday" was
    masked to "password: [redacted] changed yesterday" because the label
    pattern took any following word. An unquoted value now has to look like
    one."""
    line = "the password: it changed yesterday"
    assert redact(line) == line
    assert "[redacted]" in redact("password: hunter2")


def test_both_password_rules_call_the_same_judgement():
    """The rule existed twice in redact.py - once in _PATTERNS and once in
    _CRED_CLASSES - so gating one left the other mangling prose. Both lists
    now hold the same object, and this test fails if a third copy appears."""
    assert R._PASSWORD_ASSIGN_RE in R._PATTERNS
    assert R._PASSWORD_ASSIGN_RE in R._CRED_CLASSES
    calls = []
    real = R._should_redact_assignment
    R._should_redact_assignment = lambda k, v: calls.append(k) or real(k, v)
    try:
        R.redact("password: hunter2")
        in_prose_pass = len(calls) > 0
        calls.clear()
        R.redact_credentials("password: hunter2")
        in_cred_pass = len(calls) > 0
    finally:
        R._should_redact_assignment = real
    assert in_prose_pass and in_cred_pass
