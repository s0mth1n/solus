"""His own past asks, pulled offline and left unlabelled.

Design note 12-10 section 6 asks for a dev set drawn from real phrasing
rather than from hand-written examples, and names the cheapest honest
source: his past asks, from the chat store and the WhatsApp history import.
Free, offline, and a different distribution from anything written for the
exam.

What a script must not do is label them. The class is the prediction under
test, so an item that arrives with a class filled in was graded by the thing
being graded. This module extracts the asks and writes class, band and why
empty, and says why in the file; a person labels them from the class table
in solus/lookup.py.

Reading is read-only and by sqlite's own URI mode, so pointing this at a
live store cannot write to it.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3

# a bare ack is a message, not an ask: it says nothing to classify
_ACK = re.compile(r"(?i)^\W*(?:ok(?:ay)?|k|thanks?|thank you|ty|cheers|yes|"
                  r"yeah|yep|no|nope|nah|hmm+|nice|cool|done|great|sure|"
                  r"lol|ha(?:ha)+|\+1|gm|gn)\W*$")
_ASK_OPENER = re.compile(
    r"(?i)^(?:what|what's|whats|how|how's|hows|when|where|which|who|whose|"
    r"why|is|are|was|were|do|does|did|can|could|would|will|should|shall|"
    r"any|check|find|show|tell|list|get|give|send|make|book|order|buy|"
    r"remind|price|rate|status|compare|search|look)\b")
_MEDIA = re.compile(r"(?i)^(?:<media omitted>|\[?(?:image|video|audio|sticker|"
                    r"gif|document)\]?\s*(?:omitted)?$|this message was "
                    r"deleted)")
MIN_CHARS = 6
MAX_CHARS = 240
# a dev set is a file that gets handed to a person for labelling, so an ask
# that carries a credential is dropped rather than copied: his own history is
# full of pasted keys, and a labelled exam is not a reason to move one
_SECRETY = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{16,}|sk-[A-Za-z0-9_-]{16,}|"
    r"eyJ[A-Za-z0-9._-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"[A-Fa-f0-9]{32,}|[A-Za-z0-9+/]{40,}={0,2})\b")


def looks_like_ask(text: str) -> bool:
    """Whether a message is an ask at all.

    Deliberately generous: the filter only has to keep the noise out, and
    every surviving item is labelled by a person afterwards, so a near miss
    costs a line of reading while a tight rule would quietly narrow the dev
    set to the phrasings this file happens to know."""
    t = " ".join(str(text or "").split())
    if not (MIN_CHARS <= len(t) <= MAX_CHARS):
        return False
    if _ACK.match(t) or _MEDIA.match(t) or _SECRETY.search(t):
        return False
    return bool(t.endswith("?") or _ASK_OPENER.match(t))


def _key(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", str(text).lower()).split())


def asks_from(texts) -> list:
    """The asks in a run of messages, newest order kept, repeats dropped."""
    out, seen = [], set()
    for t in texts:
        s = " ".join(str(t or "").split())
        if not looks_like_ask(s):
            continue
        k = _key(s)
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(s)
    return out


def read_store(path: str, owner: str = "", limit: int = 0) -> list:
    """His own messages from a Solus store, newest first.

    Two tables hold them: `messages` (his turns in the app chat) and
    `import_msgs` (the WhatsApp history import, where `sender` names who
    said it). The import side needs `owner`, because every other sender in
    that file is someone else and their asks are not his."""
    texts = []
    if not os.path.exists(path):
        return []
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        try:
            texts += [r[0] for r in con.execute(
                "SELECT content FROM messages WHERE role='user' "
                "ORDER BY ts DESC")]
        except sqlite3.Error:
            pass
        if owner:
            try:
                texts += [r[0] for r in con.execute(
                    "SELECT text FROM import_msgs WHERE sender=? "
                    "ORDER BY ts DESC", (owner,))]
            except sqlite3.Error:
                pass
    finally:
        con.close()
    asks = asks_from(texts)
    return asks[:limit] if limit else asks


def asks_from_json(path: str) -> list:
    """Asks from a JSON file: a list of strings, or of objects with a
    `text`, `body` or `ask` key.

    For a source that is not a Solus store - an exported chat, a query dump -
    so the extraction and the unlabelled output are the same code whatever
    the box happens to hold."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get("items") or data.get("rows") or data.get("messages") \
            or []
    texts = []
    for d in data:
        if isinstance(d, str):
            texts.append(d)
        elif isinstance(d, dict):
            texts.append(str(d.get("text") or d.get("body")
                             or d.get("ask") or ""))
    return asks_from(texts)


def write_devset(path: str, asks) -> int:
    """Write the asks as dev-set items with the class left empty.

    `_about` carries the instruction to a reader who opens the file cold,
    because an unlabelled dev set that looks finished is the failure this
    mode exists to avoid."""
    items = [{"ask": a, "class": "", "band": "", "why": ""} for a in asks]
    payload = {
        "_about": ("His own past asks, pulled offline from the chat store and "
                   "the WhatsApp import. class, band and why are empty on "
                   "purpose: the class is the prediction under test, so a "
                   "script that filled it in would be grading its own answer. "
                   "Label each item by hand from the class table in "
                   "solus/lookup.py, then score with "
                   "python3 -m solus.lookup_metrics --devset this-file."),
        "items": items,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return len(items)


def main(argv=None) -> int:
    """One command: python3 -m solus.lookup_asks --store data/solus.db \\
    --owner "Tester" --out /tmp/devset.json

    Exits 2 when no asks came out, because an empty dev set written to disk
    looks like a finished one."""
    import argparse
    ap = argparse.ArgumentParser(
        prog="python3 -m solus.lookup_asks",
        description="Pull his past asks into an unlabelled lookup dev set.")
    ap.add_argument("--store", default="", help="path to a Solus store db")
    ap.add_argument("--from-json", default="",
                    help="a JSON file of messages, for a source that is not a "
                         "Solus store")
    ap.add_argument("--owner", default="",
                    help="his sender name in the WhatsApp import")
    ap.add_argument("--out", required=True, help="where to write the dev set")
    ap.add_argument("--limit", type=int, default=200,
                    help="most asks to keep (default 200)")
    a = ap.parse_args(argv)
    if a.from_json:
        if not os.path.exists(a.from_json):
            print(f"no file at {a.from_json}")
            return 2
        asks = asks_from_json(a.from_json)
        asks = asks[:a.limit] if a.limit else asks
    elif a.store:
        if not os.path.exists(a.store):
            print(f"no store at {a.store}")
            return 2
        asks = read_store(a.store, owner=a.owner, limit=a.limit)
    else:
        print("nothing to read: pass --store or --from-json")
        return 2
    if not asks:
        print(f"no asks found in {a.from_json or a.store}")
        return 2
    n = write_devset(a.out, asks)
    print(f"{n} asks written to {a.out}, unlabelled: fill class, band and why "
          f"from the class table in solus/lookup.py before scoring")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
