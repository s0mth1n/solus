"""Real secret shapes through every outbound path, and the benign shapes that
must come through untouched (rows 24 and 52, 12-19).

Measured on main before this file: a Google refresh token, a Slack or Discord
webhook URL, a Vault token, an Atlassian token, a Supabase or Shopify secret,
a Discord bot token, an unlabelled AWS secret key and any high-entropy blob
with a '/' or '+' in it came out of every path verbatim - the stored message,
the rolled summary, the worker report, the deliverable scan, the model egress
and the tool result alike. A JWT and a Telegram bot token were hidden from the
model but not from a tool result or an error body. A provider key in a chat
reply was not hidden at all: that path only knew registered literals.

The other direction was measured too: a data:image base64 body, a long class
name, an IMG_2024... filename and a skill_... identifier were all redacted by
redact(), so the deliverable scan refused an HTML file with an inline image
and a source file with a long class name as "holds a secret".

No value below is a literal in this file: each is built from a prefix and a
seeded body, so the source never carries a real-looking key.
"""
import json
import os
import random
import string

import pytest

from stick import agent as A
from stick import redact as R
from stick import tools
from stick.store import Store

_RNG = random.Random(1219)
A62 = string.ascii_letters + string.digits
U64 = A62 + "-_"
HEX = "0123456789abcdef"


def _body(n, alpha=A62):
    """A seeded random body with an upper, a lower and a digit in it, which
    is what a real key of that alphabet has almost always."""
    classes = [f for f in (str.isupper, str.islower, str.isdigit)
               if any(f(c) for c in alpha)]
    while True:
        s = "".join(_RNG.choice(alpha) for _ in range(n))
        if all(any(f(c) for c in s) for f in classes):
            return s


# (name, the text that carries it, the part that must not survive, chat)
# chat=True marks a key with an issuer's prefix: those are hidden in a chat
# reply too. A labelled or unlabelled value is not (see redact_literals).
_JWT = ("eyJ" + _body(20, U64) + ".eyJ" + _body(30, U64) + "." + _body(43, U64))
_AWS_SECRET = (_body(13) + "/" + _body(7) + "/" + _body(18))
LEAKS = [
    ("openai project key", "sk-" + "proj-" + _body(64, U64), True),
    ("anthropic key", "sk-" + "ant-api03-" + _body(80, U64), True),
    ("google api key", "AI" + "za" + _body(35, U64), True),
    ("google oauth secret", "GOC" + "SPX-" + _body(28, U64), True),
    ("google refresh token", "1//0" + "g" + _body(60, U64), True),
    ("github classic", "gh" + "p_" + _body(36), True),
    ("github fine-grained", "github" + "_pat_11" + _body(20) + "_" + _body(59),
     True),
    ("github oauth", "gh" + "o_" + _body(36), True),
    ("slack bot", "xo" + "xb-1234567890123-1234567890123-" + _body(24), True),
    ("slack refresh", "xo" + "xe-1-" + _body(140, U64), True),
    ("slack webhook", "https://hooks.slack.com/services/T0" + _body(8).upper()
     + "/B0" + _body(8).upper() + "/" + _body(24), True),
    ("discord webhook", "https://discord.com/api/webhooks/1234567890123456/"
     + _body(68, U64), True),
    ("discord bot token", "MTA" + _body(23) + "." + _body(6, U64) + "."
     + _body(38, U64), True),
    ("telegram bot", "123456789:AA" + _body(33, U64), True),
    ("aws access key id", "AK" + "IA" + _body(16, string.ascii_uppercase
                                               + string.digits), True),
    ("stripe live", "sk" + "_live_51" + _body(40), True),
    ("stripe webhook", "wh" + "sec_" + _body(32), True),
    ("jwt", _JWT, True),
    ("vault token", "hv" + "s." + _body(90, U64), True),
    ("atlassian token", "ATA" + "TT3x" + _body(150, U64) + "=" + _body(8).upper(),
     True),
    ("supabase", "sb" + "p_" + _body(40, HEX), True),
    ("shopify app secret", "shp" + "ss_" + _body(32, HEX), True),
    ("twilio api key", "S" + "K" + _body(32, HEX), True),
    ("sendgrid", "S" + "G." + _body(22, U64) + "." + _body(43, U64), True),
    ("age secret key", "AGE-" + "SECRET-KEY-1"
     + _body(58, string.ascii_uppercase + string.digits), True),
    ("postman", "PM" + "AK-" + _body(24, HEX) + "-" + _body(34, HEX), True),
    ("new relic", "NR" + "AK-" + _body(27, string.ascii_uppercase
                                       + string.digits), True),
    ("databricks", "da" + "pi" + _body(32, HEX), True),
    ("pem block", "-----BEGIN OPENSSH PRIVATE KEY-----\n" + _body(70, U64)
     + "\n-----END OPENSSH PRIVATE KEY-----", True),
    # labelled and unlabelled: not a chat-path shape
    ("url userinfo", "https://admin:" + _body(14) + "@example.com/p", False),
    ("postgres url", "postgresql://app:" + _body(16) + "@db.example.com/app",
     False),
    ("dotenv secret", "SECRET_KEY_BASE=" + _body(40, HEX), False),
    ("dotenv odd chars", "DJANGO_SECRET=k#9xq!2mz@7vw$4pQ", False),
    ("sentry dsn", "SENTRY_DSN=https://" + _body(32, HEX)
     + "@o123456.ingest.sentry.io/1234567", False),
    ("aws secret, unlabelled", _AWS_SECRET, False),
    ("base64 blob, unlabelled", _body(20) + "+" + _body(19) + "/" + _body(8),
     False),
    ("urlsafe blob, unlabelled", _body(43, U64), False),
]


def _needle(value: str) -> str:
    """The part of a value that must not come back: the last 12 characters
    of what follows its label, its userinfo or its header line."""
    v = value
    if v.startswith("-----BEGIN"):
        v = v.split("\n")[1]
    elif "=" in v.split("://")[0][:24] and not v.startswith("eyJ"):
        v = v.split("=", 1)[1]
    if "://" in v and "@" in v and "/api/" not in v:
        v = v.split("://", 1)[1].split("@")[0].split(":")[-1]
    return v[-12:]


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return Store(str(tmp_path_factory.mktemp("leaks")))


def _stored(store, text):
    rid = store.add_message("chat", "user", text)
    row = store.db.execute("SELECT content FROM messages WHERE id=?",
                           (rid,)).fetchone()
    return row["content"]


def _summary(store, text):
    store.chat_summary_set(text, 1)
    return store.chat_summary()["text"]


def _deliverable_flags(tmp_path, text, name="out.txt"):
    p = tmp_path / name
    p.write_text(text)
    return A._final_check("", "", "", [str(p)]) is not None


PATHS = {
    "stored message": lambda st, t: _stored(st, t),
    "summary": lambda st, t: _summary(st, t),
    "worker report": lambda st, t: A._redact_deep({"r": t})["r"],
    "model egress": lambda st, t: R.scrub_messages(
        [{"role": "user", "content": t}])[0][0]["content"],
    "tool result": lambda st, t: tools.redact_secrets(t),
    "log line": lambda st, t: R.log_text(t),
}


@pytest.mark.parametrize("path", sorted(PATHS))
@pytest.mark.parametrize("name,value,chat", LEAKS, ids=[x[0] for x in LEAKS])
def test_a_secret_does_not_leave_by_any_path(store, path, name, value, chat):
    text = "here it is: " + value + " - keep it safe"
    out = PATHS[path](store, text)
    assert _needle(value) not in out, (name, path, out)


@pytest.mark.parametrize("name,value,chat", LEAKS, ids=[x[0] for x in LEAKS])
def test_the_deliverable_scan_refuses_a_file_holding_it(tmp_path, name, value,
                                                         chat):
    assert _deliverable_flags(tmp_path, "notes\n" + value + "\nend\n"), name


@pytest.mark.parametrize("name,value",
                         [(n, v) for n, v, c in LEAKS if c],
                         ids=[n for n, v, c in LEAKS if c])
def test_a_provider_key_is_not_echoed_in_a_chat_reply(name, value):
    out = R.redact_literals("Here is the key you asked about: " + value)
    assert _needle(value) not in out, (name, out)


def test_a_key_at_the_end_of_a_sentence_is_still_hidden():
    """The unlabelled run refused to match when a full stop followed it, so a
    key that ended a sentence was kept (a filename's dot is not a full stop)."""
    tok = _body(40, U64)
    for text in ("the key is " + tok + ".", "the key is " + tok + ". Next"):
        assert tok not in R.redact(text), text
        assert tok not in R.redact_credentials(text), text


# ---- the other direction: shapes that look busy and are not secrets ----
_PNG = "iVBORw0KGgo" + "".join(_RNG.choice(A62 + "+/") for _ in range(400)) + "=="
BENIGN = [
    "commit 4f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39 fixed it",
    "see 4f2a9c1 for the fix",
    "request 123e4567-e89b-12d3-a456-426614174000 failed",
    "sha256: 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "md5 d41d8cd98f00b204e9800998ecf8427e",
    "your order #112-3456789-1234567 shipped, tracking 1Z999AA10123456784",
    "ULID 01ARZ3NDEKTSV4RRFFQ69G5FAV",
    "https://github.com/s0mth1n/stick/blob/main/backend/stick/redact.py",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "the image: data:image/png;base64," + _PNG,
    '<img src="data:image/png;base64,' + _PNG + '" alt="chart">',
    "class ThisIsAVeryLongJavaClassNameFactoryBean2 extends Base",
    "AbstractSingletonProxyFactoryBeanV2Impl and HttpServletRequestWrapper2Impl",
    "saved IMG_20241219_143022_HDR_Portrait_Mode2.jpg to the folder",
    "VID_20231105_WA0012_Final_Edit_Version3.mp4",
    "def skill_catalog_entries_for_import_v2(self):",
    "skeleton_animation_controller = load()",
    "from sklearn_preprocessing_pipeline import x",
    "glc_config_default_values_for_all and r8_register_allocation_table_x",
    "cache key-d41d8cd98f00b204e9800998ecf8427e was evicted",
    "pinned to QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG on ipfs",
    "android/app/src/main/java/com/stick/app/MainActivity2.kt",
    '"integrity": "sha512-9tGbwB5h1Kp3mXq2Zr7sYv4nLd8cFe0aHj6iUo+PwQ/xRgTkMlNzVyCbE1sD2fA3gH4jK5lM6nO7pQ8rS9tU0vW=="',
    "the meeting is at 4pm and the room code is on the door",
]


@pytest.mark.parametrize("text", BENIGN)
def test_a_benign_shape_comes_through_every_path(store, tmp_path, text):
    for name, fn in PATHS.items():
        assert fn(store, text) == text, (name, fn(store, text))
    assert R.redact_literals(text) == text
    assert not _deliverable_flags(tmp_path, text + "\n", "page.html"), text


# ---- the unlabelled detector as a measured property ----
def test_the_entropy_gate_catches_random_tokens_and_spares_identifiers():
    """Random tokens of the alphabets keys use, 24 to 64 characters, with an
    upper, a lower and a digit: at least 99 in 100 are caught. Identifiers,
    filenames and paths of the same alphabet and length: none is."""
    rng = random.Random(7)
    caught = total = 0
    for alpha in (A62, U64, A62 + "+/"):
        for n in (24, 28, 32, 40, 43, 48, 64):
            for _ in range(150):
                while True:
                    s = "".join(rng.choice(alpha) for _ in range(n))
                    if (any(c.isupper() for c in s) and any(c.islower() for c in s)
                            and any(c.isdigit() for c in s)
                            and s[0] not in "+/" and s[-1] not in "+/"):
                        break
                total += 1
                caught += R.looks_random(s)
    assert caught / total >= 0.99, (caught, total)
    identifiers = [
        "ThisIsAVeryLongJavaClassNameFactoryBean2",
        "SimpleBeanFactoryAwareAspectInstanceFactory3",
        "ReactNativeAsyncStorageModuleImplementation2",
        "TestRedactBreadthEveryClassIsRedacted1",
        "XMLHttpRequestEventTargetPrototype2Base",
        "MyComponentPropsWithChildren1234Ext",
        "IMG_20241219_143022_HDR_Portrait_Mode2",
        "VID_20231105_WA0012_Final_Edit_Version3",
        "kotlinx_coroutines_core_jvm_1_7_3_sources",
        "test_a_secret_does_not_leave_by_any_path2",
        "src/main/java/com/example/MainActivity2",
        "QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG",
        "4f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39",
        "01ARZ3NDEKTSV4RRFFQ69G5FAV",
    ]
    for word in identifiers:
        assert not R.looks_random(word), word
