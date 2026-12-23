"""One-off scrub for secret-shaped rows already on disk.

Two passes: memory rows whose text matches today's looks_secret, and message
rows in the chat log whose text does too. The second pass exists because the
log was written before add_message redacted on the way in (fixed 12-16), so a
card number typed once sat in messages.content and in the FTS index built
from it. The message pass REWRITES the row with the redacted line rather than
deleting it: his history stays where it was, with the secret replaced by
[redacted], which is what the reply promised him. The message index is
rebuilt for the rows it touched.

One-off scrub for the auto-memory secret-gate bug (fixed in 9c8682e):
before looks_secret knew 'gate code is X' shapes, chat auto-memory stored
secret-shaped facts that every gate meant to refuse. This deletes live
memory rows whose text matches today's looks_secret, whatever the trust
label - those rows could only arrive through the buggy path, since the
remember tool refuses unprompted secret saves and owner-dictated saves
were already secret-shaped under the OLD pattern (password/pin/otp).

Dry-run by default; pass --yes to delete. Prints every matching row.

  python3 scripts/scrub_secret_facts.py <data_dir> [--yes]
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick.tools import looks_secret  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    data_dir = sys.argv[1]
    apply = "--yes" in sys.argv[2:]
    db = sqlite3.connect(os.path.join(data_dir, "stick.db"))
    try:
        rows = db.execute(
            "SELECT id, kind, trust, source, text FROM memory"
            " WHERE superseded_by IS NULL").fetchall()
    except sqlite3.OperationalError:
        rows = []                   # a store with no memory table yet
    hits = [r for r in rows if looks_secret(r[4])]
    msgs = [r for r in db.execute(
        "SELECT id, role, content FROM messages").fetchall()
        if looks_secret(r[2] or "")]
    if not hits and not msgs:
        print("no secret-shaped memory rows and no secret-shaped messages")
        return 0
    for rid, kind, trust, source, text in hits:
        print(f"memory id={rid} kind={kind} trust={trust} source={source}: "
              f"{text[:80]}")
    for mid, role, content in msgs:
        print(f"message id={mid} role={role}: {content[:80]}")
    if not apply:
        print(f"\n{len(hits)} memory row(s) and {len(msgs)} message row(s) "
              "match; re-run with --yes to clean them")
        return 1
    if hits:
        db.executemany("DELETE FROM memory WHERE id=?",
                       [(r[0],) for r in hits])
    if msgs:
        from stick import redact as _r
        for mid, role, content in msgs:
            clean = _r.redact(content)
            db.execute("UPDATE messages SET content=? WHERE id=?", (clean, mid))
            db.execute("DELETE FROM vault_fts WHERE source='message' AND ref=?",
                       (str(mid),))
            db.execute("INSERT INTO vault_fts(source, ref, text) "
                       "VALUES ('message', ?, ?)", (str(mid), clean))
    db.commit()
    print(f"\ndeleted {len(hits)} memory row(s), redacted {len(msgs)} "
          "message row(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
