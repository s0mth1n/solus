"""The lifetime of a photo kept so it can be looked at twice.

WHY THIS EXISTS. A photo used to live only for the turn that read it: the
bytes were in memory, vision.py read them, and when the turn ended nothing
could ask a second question about that image. Keeping the file on disk is what
makes a re-look possible - and a folder that only ever grows is the other half
of the same bug, so the file needs a lifetime and the lifetime needs to be
somewhere one place can answer for.

THE CONTRACT, FOR WHOEVER WRITES A PHOTO (the photos lane, and anyone after
it). Do not invent a second convention: this module owns the cache.

    photocache.keep(store, data_dir, path, conversation, message_id)

`path` is the file the photo is already written to, and it must be inside
photocache.root(data_dir) - `keep` moves nothing and copies nothing, it records
where the file is and what it belongs to. `conversation` is the session the
photo was shown in and `message_id` is the message it came with, both of which
are what make "can a live conversation still reference this?" answerable. A
directory of hashed files with no mapping cannot answer it: the only way left
would be to read every message body, and a cleaner that does that gets it wrong
once and deletes his photo.

WHAT MAY NEVER BE DELETED. A photo whose MESSAGE is still in the conversation,
whatever the caps say. The reference is the message, not the folder: a cap that
reaches a referenced photo means the path on a note stops resolving while the
note is still in the chat, and the tool then tells him it no longer has a
picture he can see two messages above - a lie about something in front of him,
which is worse than a large directory. The caps below are therefore a bound on
the backlog (photos whose message is gone or whose conversation was cleared),
and the bound on a live album-heavy thread is the conversation's own message
trimming, which is a different lane's row and not a reason for this module to
delete a live file. The clear hook is not a cap at all: after a conversation is
cleared the model cannot be asked about the photo, so keeping it is the only
wrong answer, and that is the one deletion that is exact rather than a policy.

WHEN A PHOTO IS GONE the tool that would have looked at it says so in a
sentence that names it (`missing_line`), rather than letting an OSError reach
the model and then him as an error string.
"""
from __future__ import annotations

import os
import time

# THE THREE CAPS, EACH NAMED WHERE IT IS USED, like the other retentions in
# the tree (cmdhist.KEEP_DAYS, rollup.KEEP_DAYS, store.SCHEDULE_RUNS_DAYS).
# Age alone is not enough - one long album-heavy thread grows without bound -
# and a count alone keeps forty screenshots of a 12 MP camera forever.
KEEP_DAYS = 7                              # how long a photo is kept at all
MAX_PER_CONVERSATION = 40                  # newest kept, older ones go first
MAX_BYTES_PER_CONVERSATION = 40 * 1024 * 1024


def root(data_dir: str) -> str:
    """Where the photos live: one folder, under the data dir, so the nightly
    sweep and a backup both find them without a second list."""
    return os.path.join(str(data_dir), "photos")


def keep(store, data_dir: str, path: str, conversation: str,
         message_id=None) -> dict:
    """Record a photo that is kept so it can be looked at again.

    The file is not touched: the caller has written it (or is about to), and
    this records what it belongs to. Returns the row it wrote.
    """
    path = str(path)
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    now = time.time()
    store.db.execute(
        "INSERT INTO photo_cache(path, conversation, message_id, bytes, added)"
        " VALUES(?,?,?,?,?)"
        " ON CONFLICT(path) DO UPDATE SET conversation=excluded.conversation,"
        " message_id=excluded.message_id, bytes=excluded.bytes,"
        " added=excluded.added",
        (path, str(conversation), None if message_id is None
         else str(message_id), int(size), now))
    store.db.commit()
    return {"path": path, "conversation": str(conversation),
            "message_id": message_id, "bytes": int(size), "added": now}


def kept(store, path: str) -> dict | None:
    """The manifest row for a path, or None when nothing is kept there."""
    r = store.db.execute(
        "SELECT path, conversation, message_id, bytes, added FROM photo_cache"
        " WHERE path=?", (str(path),)).fetchone()
    if r is None:
        return None
    return {"path": r[0], "conversation": r[1], "message_id": r[2],
            "bytes": int(r[3] or 0), "added": float(r[4] or 0)}


def still_referenced(store, path: str) -> bool:
    """Can a live conversation still ask about this photo?

    The question is about the MESSAGE, not the folder: a photo is referenced
    while the message it came with is still in the conversation. A message
    that has been trimmed out of the history, or a conversation that was
    cleared, cannot be asked about - so the photo is not referenced any more,
    and that is the only ground on which a cap is allowed to reach it.
    """
    got = kept(store, path)
    if got is None:
        return False
    return _message_live(store, got["conversation"], got["message_id"])


def _message_live(store, conversation: str, message_id) -> bool:
    """Is the message this photo came with still in the conversation?

    An unknown message id falls back to the conversation: a photo with no
    message recorded is kept while its conversation lives, because the
    conservative direction is to keep rather than to delete something the
    model may still be asked about.
    """
    if message_id in (None, ""):
        r = store.db.execute(
            "SELECT 1 FROM messages WHERE session=? LIMIT 1",
            (str(conversation),)).fetchone()
        return r is not None
    mid = str(message_id)
    r = store.db.execute(
        "SELECT 1 FROM messages WHERE session=? AND (CAST(id AS TEXT)=?"
        " OR CAST(msg_id AS TEXT)=?) LIMIT 1",
        (str(conversation), mid, mid)).fetchone()
    return r is not None


def missing_line(path: str) -> str:
    """What a re-look says when the photo it was asked about is no longer
    kept: a sentence that names the photo, not an error string."""
    name = os.path.basename(str(path)) or "that photo"
    return (f"I no longer have {name}: photos are only kept for a while, and "
            "that one has gone. Send it again and I will look.")


def _unlink(path: str) -> int:
    try:
        os.unlink(path)
        return 1
    except OSError:
        return 0


def forget_conversation(store, data_dir: str, conversation: str) -> int:
    """Delete every photo kept for a conversation, because it was cleared.

    THE EXACT CASE, not a policy: after the clear the model cannot be asked
    about the photo, so keeping it is the only wrong answer. Returns how many
    files went.
    """
    conv = str(conversation)
    rows = store.db.execute(
        "SELECT path FROM photo_cache WHERE conversation=?",
        (conv,)).fetchall()
    gone = 0
    for (path,) in rows:
        gone += _unlink(path)
    store.db.execute("DELETE FROM photo_cache WHERE conversation=?", (conv,))
    store.db.commit()
    return gone


def sweep(store, data_dir: str, now: float | None = None) -> dict:
    """Bring the cache inside its caps. The nightly job is the only caller.

    THE ORDER IS THE RULE. A photo a live conversation can still reference is
    never deleted - the path on the note has to resolve later, or the tool
    answers a lie. Everything the caps reach is a photo whose message is gone
    (trimmed out of the history) or whose conversation was cleared: it is
    kept for KEEP_DAYS as a grace window, so a re-look just after a trim still
    works, and the count and bytes caps bound that backlog per conversation
    rather than letting it sit for the whole window.

    Returns {"gone", "kept", "bytes", "referenced", "why"} for the trace line.
    """
    now = time.time() if now is None else float(now)
    root_dir = root(data_dir)
    gone = 0
    rows = store.db.execute(
        "SELECT path, conversation, message_id, bytes, added FROM photo_cache"
        " ORDER BY added DESC").fetchall()

    cutoff = now - KEEP_DAYS * 86400
    live: dict = {}
    backlog_n: dict = {}
    backlog_b: dict = {}
    referenced = 0
    for path, conv, mid, size, added in rows:
        key = (conv, mid)
        if key not in live:
            live[key] = _message_live(store, conv, mid)
        if live[key]:
            referenced += 1
            continue                       # never deleted by a cap
        n = backlog_n.get(conv, 0)
        b = backlog_b.get(conv, 0)
        too_old = float(added or 0) < cutoff
        too_many = n >= MAX_PER_CONVERSATION
        too_big = b + int(size or 0) > MAX_BYTES_PER_CONVERSATION and n > 0
        if too_old or too_many or too_big:
            gone += _unlink(path)
            store.db.execute("DELETE FROM photo_cache WHERE path=?", (path,))
            continue
        backlog_n[conv] = n + 1
        backlog_b[conv] = b + int(size or 0)

    # a file the manifest does not know is not a photo of ours to keep
    if os.path.isdir(root_dir):
        known = {p for (p,) in store.db.execute(
            "SELECT path FROM photo_cache").fetchall()}
        for name in os.listdir(root_dir):
            p = os.path.join(root_dir, name)
            if p not in known and os.path.isfile(p):
                gone += _unlink(p)
    store.db.commit()
    left = store.db.execute(
        "SELECT COUNT(*), COALESCE(SUM(bytes),0) FROM photo_cache").fetchone()
    return {"gone": gone, "kept": int(left[0] or 0),
            "bytes": int(left[1] or 0), "referenced": referenced, "why": ""}
