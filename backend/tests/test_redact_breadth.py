"""Three rows, both directions: the credential classes are hidden on every
path a value leaves by (a log line, an error body, a tool result), and
ordinary text is not over-redacted."""
import asyncio
import json

import pytest

from solus import tools
from solus.config import Config
from solus.redact import redact, redact_credentials
from solus.store import Store

CONN = "postgresql://app:S3cretPass@db.internal:5432/prod"
DB_URL = "redis://default:mypassword@cache:6379/0"
DB_QUERY = "https://db.example/connect?sslmode=require&password=Hunter2x"
HEADER = "Authorization: Bearer abcdef1234567890abcdef"
HEADER2 = "x-api-key: 9f8e7d6c5b4a39281706f5e4"
PARTIAL = "the diff shows ghp_ab12cd34**** and sk-or-v1-ab12cd34ef56..."
LABELLED = "token=Ab12cd34Ef56 in the paste"
ENTROPY = "the body held A9f8K2mQ7pX4vB1nC6sD3gH5"

# EACH CLASS WITH THE VALUE INSIDE IT THAT MUST NOT SURVIVE (12-20): the three
# tests below used to assert the mask SPELLING ("[redacted]" in out), and in
# run 50611574480 that failed with both sides printing identically - the value
# was a secret the log masks, so the evidence a reader needed was the one
# thing the message could not show. What the test means is that the secret is
# gone, so that is what it asserts now, and a failure says which value
# survived and where, with the value itself cut out of the message.
CLASSES = [
    ("connection string", CONN, "S3cretPass"),
    ("redis url", DB_URL, "mypassword"),
    ("query value", DB_QUERY, "Hunter2x"),
    ("authorization header", HEADER, "abcdef1234567890abcdef"),
    ("api-key header", HEADER2, "9f8e7d6c5b4a39281706f5e4"),
    ("key cut short for display", PARTIAL, "ab12cd34ef56"),
    ("labelled token", LABELLED, "Ab12cd34Ef56"),
    ("unlabelled key", ENTROPY, "A9f8K2mQ7pX4vB1nC6sD3gH5"),
]

# every value that must not survive, per class
VALUES = [value for _, _, value in CLASSES]

JOINED = " ".join(line for _, line, _ in CLASSES)


def _survives(path, out, label, value):
    """Assert the value is gone, and if it is not, say what the reader needs:
    which path, which class, and the output with the secret cut out of it so
    the message survives whatever the log does to a secret it recognises."""
    if value in out:
        # RAISED, NOT ASSERTED (12-20): pytest rewrites an assert and prints
        # the operands in the failure, so the secret came back into the very
        # message that cut it out - measured on the first run of this change,
        # where the check's own failure reprinted the header it was hiding.
        raise AssertionError(
            "%s let a secret through: the %d-character value in the %s class "
            "is still in the output. The output, with that value cut out, "
            "reads %r" % (path, len(value), label,
                          out.replace(value, "<THE SECRET>")))


def _cfg(tmp_path):
    return Config(telegram_token_env="T", allowed_users=[1], providers=[],
                  data_dir=str(tmp_path))


def _ctx(tmp_path):
    cfg = _cfg(tmp_path)
    return tools.ToolContext(cfg, Store(str(tmp_path)))


def test_every_class_is_redacted_in_a_log_line():
    """redact() is the path a log line and a trace take."""
    for label, line, value in CLASSES:
        _survives("redact()", redact(line), label, value)
    for value in VALUES:
        assert value not in redact(JOINED), value


def test_every_class_is_redacted_in_a_tool_result(tmp_path):
    """The tool result path (tools.redact_secrets) shares the same set, so a
    connection string or an auth header that a tool printed is hidden."""
    for label, line, value in CLASSES:
        _survives("tools.redact_secrets()", tools.redact_secrets(line),
                  label, value)
    out = tools.redact_secrets(JOINED)
    for value in VALUES:
        assert value not in out, value


def test_every_class_is_redacted_in_an_error_body(tmp_path):
    """An error body was the path with no scrub on it: a failed request that
    echoes the URL it used handed the password back."""
    ctx = _ctx(tmp_path)
    for label, line, value in CLASSES:
        _survives("_tool_refusal()",
                  tools._tool_refusal("web_fetch", {}, ValueError(line), ctx),
                  label, value)
    out = tools._tool_refusal("web_fetch", {}, ValueError(JOINED), ctx)
    for value in VALUES:
        assert value not in out, value


def test_a_tool_that_prints_a_secret_does_not_hand_it_back(tmp_path):
    """End to end through run_tool: the value the tool printed is gone from
    what the model reads."""
    ctx = _ctx(tmp_path)
    tools._IMPLS["probe_leak"] = lambda a, c, ap: JOINED
    try:
        out = asyncio.run(tools.run_tool("probe_leak", {}, ctx))
    finally:
        tools._IMPLS.pop("probe_leak", None)
    for value in VALUES:
        assert value not in out, (value, out)


def test_a_failure_says_which_value_survived_without_printing_it():
    """The message is the fix: a test that fails with two identical strings
    cannot tell a reader whether the value was masked differently or not at
    all, which is exactly how this failed unreadably in run 50611574480."""
    leaked = "before Authorization: Bearer abcdef1234567890abcdef after"
    try:
        _survives("the log path", leaked, "authorization header",
                  "abcdef1234567890abcdef")
    except AssertionError as exc:
        said = str(exc)
    else:
        raise AssertionError("the check passed on a value that survived")
    assert "abcdef1234567890abcdef" not in said, said
    assert "<THE SECRET>" in said, said
    assert "the log path" in said and "authorization header" in said, said


def test_ordinary_text_is_not_over_redacted():
    """The other direction: prose, a URL, a commit sha, an upper-case id, a
    line of code and a place's gate code all read as written."""
    ordinary = [
        "the team met at 10:30 in Pune and reviewed 42 items",
        "see https://example.com/docs/path/to/page?page=2&sort=asc",
        "commit 59b9f8a1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e6f7 pushed",
        "message wamid.HBgMOTE5MDAwMDAwMDAwFQIAEhggQUMyMzgwMEIzNjkwQTZEODkw",
        "ToolContextStateMachine2 and PostgresConnectionPoolFactory3",
        "token = unquote(parts[2]) if len(parts) == 3 else \"\"",
        "CLIENT_SECRET = \"GOOGLE_CLIENT_SECRET\"",
        "model sentence-transformers/all-MiniLM-L6-v2 loaded",
        "the farmhouse gate code is 4417",
        # CHANGED 12-17: this used to assert the line stays readable. It does
        # not any more, deliberately. A lowercase hyphenated value under a key
        # called TOKEN is a secret by any reading, and the conservatism this
        # line encoded is what let `token=tok-from-env-777` reach the model.
        # The assignment judgement (row 24) masks it.
        "LEAK=none",
    ]
    for line in ordinary:
        assert redact_credentials(line) == line, line


def test_the_credential_path_leaves_prose_alone_that_the_log_path_hides():
    """A gate code is a fact about a place, not a credential: redact() hides
    it (as it always did), the credential path does not, so a recall answer
    still reads."""
    said = "the farmhouse gate code is 4417"
    assert redact_credentials(said) == said
    assert "4417" not in redact(said)


def test_a_placeholder_is_not_a_secret_and_survives():
    """{{secret:NAME}} is the only way the model can name a stored secret."""
    line = "fill {{secret:SHOP_PASSWORD_LONG}} into the form"
    assert "{{secret:SHOP_PASSWORD_LONG}}" in redact_credentials(line)
    assert "{{secret:SHOP_PASSWORD_LONG}}" in tools.redact_secrets(line)


def test_a_registered_secret_is_hidden_whatever_its_shape(tmp_path):
    """A value the app saved is scrubbed by exact value, on both paths."""
    from solus import redact as R
    R.register_secret("plainword-nolabel-1")
    try:
        assert "plainword-nolabel-1" not in redact("it was plainword-nolabel-1")
        assert "plainword-nolabel-1" not in redact_credentials(
            "it was plainword-nolabel-1")
    finally:
        R.forget_secret("plainword-nolabel-1")
