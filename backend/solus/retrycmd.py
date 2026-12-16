"""What /retry may replay, ported from hermes-agent.

Source: NousResearch/hermes-agent, `session_rules/turns.py::retryable_user_text`
(the rules) and `gateway/slash_commands_session.py::_handle_retry_command` (the
command), read at main on 12-16.

TAKEN: the refusals, which are the whole safety of a retry. Only plain text may
be replayed. A turn that carried an image, a voice note, a file, or anything the
store cannot reconstruct losslessly is refused BEFORE anything is touched,
because a re-send that carries neither the file nor the description the model
was given answers a different question than the one he asked. A turn with no
text is refused for the same reason. Their wording for the same condition:
"retry does not support media content".

CHANGED to fit ours: their handler rewinds the transcript to before the last
user turn and re-sends into the shortened history. We do not delete his rows -
a retry that fails would then have destroyed the record of what he asked - so
the retried text goes in as a new turn through the normal path and the earlier
attempt stays where it is. Same text, same turn shape; the history keeps both.

LEFT BEHIND: the transcript rewind and its admission fence, the composite
carrier (compaction scaffold) handling, the readmission pre-check, and the
rewind-replay across a lost acknowledgement. All of those exist for their
session-admission ledger, which we do not have; porting them would mean porting
their transport.
"""

# a media turn reaches the store as one of these markers, not as text
_MEDIA_MARKS = ("[photo/voice/file]", "[photo]", "[voice note]", "[document",
                "[video]", "[sticker]")


class NotRetryable(ValueError):
    """This turn cannot be replayed, and the message says why in his terms."""


def retryable_text(text) -> str:
    """The text a retry may re-send, or raise NotRetryable.

    Ported from retryable_user_text: plain text only, non-empty, and never a
    media marker. Raising here is the point - the caller refuses before it
    touches anything, so a refused retry leaves the turn exactly as it was.
    """
    if text is None or not isinstance(text, str):
        raise NotRetryable("retry does not support non-text content")
    stripped = text.strip()
    if not stripped:
        raise NotRetryable("retry found no text to send")
    low = stripped.lower()
    if any(mark in low for mark in _MEDIA_MARKS):
        raise NotRetryable("retry does not support media content")
    return stripped


def last_user_text(store, session: str = "chat"):
    """The last thing he actually asked, or None.

    Their projection skips bookkeeping rows and pure handoffs; ours are plain
    rows, so the skip is the same idea in one place: a retried turn is a thing
    he typed, not a command, not a marker, not our own line.
    """
    rows = store.db.execute(
        "SELECT role, content FROM messages WHERE session=? "
        "ORDER BY id DESC LIMIT 40", (session,)).fetchall()
    for row in rows:
        if str(row["role"]) != "user":
            continue
        content = str(row["content"] or "")
        if not content.strip() or content.lstrip().startswith("/"):
            continue
        return content
    return None
