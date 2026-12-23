"""The app's half of the event stream, checked where it can be checked (12-19).

The Android app module cannot be compiled here (no SDK), so the decisions live
in android/core as pure Kotlin with JUnit tests: ReplyDraft folds "delta"
events into the reply being written, StreamPolicy says how long a quiet
stream is trusted, TolerantJson keeps an event whose one field is malformed.
This file pins what the JUnit tests cannot see: that the agent still speaks
the shape the app folds (event names, the keepalive interval), and that the
app module still routes the stream through those pieces.

A wiring check is not a behaviour test: it cannot tell whether the bubble
renders. It catches the part that rots silently, a renamed event or a
keepalive retuned on one side only.
"""
import os
import re

from stick import appapi

HERE = os.path.dirname(os.path.abspath(__file__))
ANDROID = os.path.join(os.path.dirname(os.path.dirname(HERE)), "android")
CORE = "core/src/main/kotlin/dev/stick/core/"
APP = "app/src/main/kotlin/dev/stick/app/"


def _read(rel):
    with open(os.path.join(ANDROID, rel), encoding="utf-8") as f:
        return f.read()


def _const(src, name):
    m = re.search(r"const val %s = ([^\n]+)" % name, src)
    assert m, name
    return m.group(1).strip()


def test_the_read_timeout_outlasts_the_agents_keepalive():
    # The app cuts a stream silent for READ_TIMEOUT; the agent writes a
    # keepalive every KEEPALIVE. Retuning one side alone would either cut
    # healthy idle streams or leave dead ones hanging.
    src = _read(CORE + "StreamPolicy.kt")
    keep = int(_const(src, "KEEPALIVE_SECONDS").rstrip("L"))
    assert keep == appapi.KEEPALIVE, (keep, appapi.KEEPALIVE)
    m = re.fullmatch(r"KEEPALIVE_SECONDS \* (\d+)", _const(src, "READ_TIMEOUT_SECONDS"))
    assert m, "READ_TIMEOUT_SECONDS should be a multiple of the keepalive"
    assert int(m.group(1)) >= 2


def test_the_stream_client_uses_the_policy_not_an_endless_read():
    api = _read(APP + "AgentApi.kt")
    assert "readTimeout(0" not in api.replace(" ", "")
    assert "readTimeout(StreamPolicy.READ_TIMEOUT_SECONDS" in api


def test_the_events_the_draft_folds_are_events_the_agent_sends():
    draft = _read(CORE + "ReplyDraft.kt")
    for t in ("delta", "reply", "stop", "turn_start", "turn_end"):
        assert '"%s"' % t in draft, t
        assert t in appapi.EVENT_TYPES, t


def test_the_session_feeds_the_draft_and_the_screen_renders_it_streaming():
    session = _read(APP + "Session.kt")
    assert "replyDraft.apply(e)" in session
    assert "draft = replyDraft.text" in session
    screens = _read(APP + "Screens.kt")
    assert re.search(r"MarkdownText\(text,[^\n]*streaming = true", screens)
    assert "Session.draft" in screens


def test_the_draft_preview_is_guarded():
    model = _read(APP + "ui/MarkdownModel.kt")
    assert "StreamingMarkdown.safePreview(" in model
    assert "StreamingMarkdown.preview(" not in model
