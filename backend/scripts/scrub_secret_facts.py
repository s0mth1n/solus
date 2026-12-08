"""One-off scrub for the auto-memory secret-gate bug (fixed in 9c8682e):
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

from solus.tools import looks_secret  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    data_dir = sys.argv[1]
    apply = "--yes" in sys.argv[2:]
    db = sqlite3.connect(os.path.join(data_dir, "solus.db"))
    rows = db.execute(
        "SELECT id, kind, trust, source, text FROM memory"
        " WHERE superseded_by IS NULL").fetchall()
    hits = [r for r in rows if looks_secret(r[4])]
    if not hits:
        print("no secret-shaped memory rows")
        return 0
    for rid, kind, trust, source, text in hits:
        print(f"id={rid} kind={kind} trust={trust} source={source}: "
              f"{text[:80]}")
    if not apply:
        print(f"\n{len(hits)} row(s) match; re-run with --yes to delete")
        return 1
    db.executemany("DELETE FROM memory WHERE id=?",
                   [(r[0],) for r in hits])
    db.commit()
    print(f"\ndeleted {len(hits)} row(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
