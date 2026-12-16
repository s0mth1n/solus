"""The people in his life and work, and what he knows about them.

He talks about Suresh, Rahul, the landlord, a recruiter. This is the record
that turns those mentions into something he can use: who they are to him,
what was discussed, what he owes them and what they owe him, and when they
last spoke. Every fact carries where it came from, so an answer can say it,
and a correction he makes wins over anything inferred.

Rules this module keeps:
  - a person exists only because he named them in his own message; nothing
    here invents a person or a fact;
  - a name that matches more than one person asks which, rather than picking;
  - a correction is a fact with source "correction" and it suppresses the
    earlier inferred fact of the same kind (correction wins);
  - this is his record: the tool refuses to read it from a background task,
    and nothing here sends anything anywhere.
"""
from __future__ import annotations

import re
import time

KINDS = ("about", "owes_me", "i_owe", "discussed", "sent", "follow_up")
# the sources that mean HE said it himself, in his own chat: the only facts
# that count as "what I know about X from you"
HIS_SOURCES = ("his message", "correction")
KIND_WORDS = {"about": "who they are to you", "owes_me": "owes you",
              "i_owe": "you owe", "discussed": "discussed",
              "sent": "you sent them", "follow_up": "come back to them about"}

# "I'll send Suresh the invoice", "I will pay Rahul 500", "I promised Suresh"
_PROMISE = re.compile(
    r"(?i:\b(?:i'?ll|i will|i promised|i owe|i have to|i need to))\s+"
    r"([a-zA-Z]+)\s+(?:to\s+)?([A-Z][a-zA-Z]{2,})\b([^.!?\n]{0,80})")


def _name(text: str) -> str:
    return " ".join(str(text or "").split())[:60]


def ensure(store, name: str) -> int | None:
    """The person's id, created if this is the first mention. None if the
    name is empty."""
    name = _name(name)
    if not name:
        return None
    row = store.db.execute(
        "SELECT id FROM people WHERE name = ? COLLATE NOCASE",
        (name,)).fetchone()
    if row:
        return int(row["id"])
    now = time.time()
    cur = store.db.execute(
        "INSERT INTO people(name, relation, created, updated)"
        " VALUES (?,?,?,?)", (name, "", now, now))
    store.db.commit()
    return int(cur.lastrowid)


def _rows(store) -> list:
    return [dict(r) for r in store.db.execute(
        "SELECT id, name, relation, last_spoke, merged_into, tg_chat_id FROM people"
        " ORDER BY name").fetchall()]


def _keeper(store, row: dict) -> dict:
    """The record a merged name answers from (chains followed)."""
    for _ in range(8):
        if not row or not row.get("merged_into"):
            break
        nxt = store.db.execute(
            "SELECT id, name, relation, last_spoke, merged_into, tg_chat_id FROM people"
            " WHERE id = ?", (int(row["merged_into"]),)).fetchone()
        if not nxt:
            break
        row = dict(nxt)
    return row


def _uniq(store, rows) -> list:
    out, seen = [], set()
    for r in rows:
        k = _keeper(store, r)
        if k["id"] in seen:
            continue
        seen.add(k["id"])
        out.append(k)
    return out


def find(store, name: str) -> tuple[list, list]:
    """(exact matches, other matches). A partial name that hits two people
    comes back as two, so the caller asks instead of guessing. A merged
    name resolves to the record it was folded into."""
    q = _name(name).lower()
    if not q:
        return [], []
    rows = _rows(store)
    exact = _uniq(store, [r for r in rows if r["name"].lower() == q])
    if exact:
        return exact, []
    return [], _uniq(store, [r for r in rows if q in r["name"].lower()])


def _ids(store, person_id: int) -> list:
    """This record and every record merged into it."""
    out, frontier = [int(person_id)], [int(person_id)]
    for _ in range(8):
        nxt = []
        for pid in frontier:
            for r in store.db.execute(
                    "SELECT id FROM people WHERE merged_into = ?", (pid,)):
                i = int(r["id"])
                if i not in out:
                    out.append(i)
                    nxt.append(i)
        if not nxt:
            break
        frontier = nxt
    return out


def merge(store, keep_name: str, other_name: str) -> dict:
    """Two names, one person. Nothing is moved or deleted: the folded record
    points at the keeper, so every fact keeps its own source, its own time
    and its own row, and a split puts them back exactly as they were."""
    keep, _ = find(store, keep_name)
    other, _ = find(store, other_name)
    if not keep:
        return {"error": f"I have no record of anyone called {keep_name}."}
    if not other:
        return {"error": f"I have no record of anyone called {other_name}."}
    k, o = keep[0], other[0]
    if int(k["id"]) == int(o["id"]):
        return {"error": f"{keep_name} and {other_name} are already one "
                         "record.", "same": True}
    now = time.time()
    store.db.execute(
        "UPDATE people SET merged_into = ?, merged_at = ?, updated = ?"
        " WHERE id = ?", (int(k["id"]), now, now, int(o["id"])))
    # anything already folded into the dropped record follows it
    store.db.execute(
        "UPDATE people SET merged_into = ? WHERE merged_into = ?",
        (int(k["id"]), int(o["id"])))
    if (o.get("last_spoke") or 0) > (k.get("last_spoke") or 0):
        store.db.execute("UPDATE people SET last_spoke = ? WHERE id = ?",
                         (o["last_spoke"], int(k["id"])))
    store.db.commit()
    return {"kept": k["name"], "merged": o["name"],
            "facts": len(facts(store, int(k["id"])))}


def split(store, name: str) -> dict:
    """Undo a merge: every record folded into this one becomes its own again,
    with exactly the facts it had."""
    keep, _ = find(store, name)
    if not keep:
        return {"error": f"I have no record of anyone called {name}."}
    k = keep[0]
    rows = [dict(r) for r in store.db.execute(
        "SELECT id, name FROM people WHERE merged_into = ? ORDER BY name",
        (int(k["id"]),)).fetchall()]
    if not rows:
        return {"error": f"Nothing was merged into {k['name']}, so there is "
                         "nothing to split."}
    for r in rows:
        store.db.execute(
            "UPDATE people SET merged_into = NULL, merged_at = NULL,"
            " updated = ? WHERE id = ?", (time.time(), int(r["id"])))
    store.db.commit()
    return {"kept": k["name"], "split": [r["name"] for r in rows]}


def add_fact(store, person_id: int, kind: str, text: str,
             source: str = "his message", ts: float | None = None,
             due: float = 0) -> int:
    """One fact about a person, with where it came from.

    due is only set on a follow-up: the day he wants to come back to them
    about it. Everything else carries 0 and is never due."""
    kind = kind if kind in KINDS else "about"
    text = " ".join(str(text or "").split())[:400]
    if not text:
        return 0
    cur = store.db.execute(
        "INSERT INTO person_facts(person_id, kind, text, source, ts, due)"
        " VALUES (?,?,?,?,?,?)", (person_id, kind, text, source,
                                  ts or time.time(), float(due or 0)))
    store.db.execute(
        "UPDATE people SET updated = ? WHERE id = ?", (time.time(), person_id))
    store.db.commit()
    return int(cur.lastrowid)


def touch(store, person_id: int, ts: float | None = None) -> None:
    """He spoke to or about them: the last-spoke clock moves."""
    store.db.execute("UPDATE people SET last_spoke = ? WHERE id = ?",
                     (ts or time.time(), person_id))
    store.db.commit()


def facts(store, person_id: int, only_his: bool = False) -> list:
    """Their facts, a correction winning over the earlier inferred fact of
    the same kind. only_his keeps just what he said himself."""
    ids = _ids(store, person_id)
    marks = ",".join("?" for _ in ids)
    rows = [dict(r) for r in store.db.execute(
        f"SELECT kind, text, source, ts, due, done FROM person_facts"
        f" WHERE person_id IN ({marks}) ORDER BY ts DESC", tuple(ids)).fetchall()]
    seen_corrected = set()
    out = []
    for r in rows:
        if only_his and r["source"] not in HIS_SOURCES:
            continue
        if r["source"] == "correction":
            seen_corrected.add(r["kind"])
            out.append(r)
        elif r["kind"] in seen_corrected:
            continue            # a correction already answered this kind
        else:
            out.append(r)
    return out


def _when(ts) -> str:
    if not ts:
        return "never"
    return time.strftime("%d %b %H:%M", time.localtime(float(ts)))


def summary(store, person: dict, only_his: bool = False) -> str:
    """What Solus knows, each line saying where it came from."""
    pid = int(person["id"])
    rows = facts(store, pid, only_his=only_his)
    name = person["name"]
    lines = [f"{name}: spoke last {_when(person.get('last_spoke'))}."]
    if person.get("relation"):
        lines.append(f"Who they are: {person['relation']}.")
    for r in rows:
        dated = ""
        if r["kind"] == "follow_up" and r.get("due"):
            dated = f", due {_day(r['due'])}"
        lines.append(f"{KIND_WORDS.get(r['kind'], r['kind'])}: {r['text']}"
                     f" (from {r['source']}, {_when(r['ts'])}{dated}).")
    if len(lines) == 1:
        lines.append("Nothing else recorded about them yet.")
    return " ".join(lines)


def group_mentions(store, chat_id: int, name: str, limit: int = 6) -> list:
    """What was said about this person in one group, by whom and when."""
    q = _name(name)
    if not q or not chat_id:
        return []
    out = []
    for r in store.group_log_since(int(chat_id), 0):
        text = str(r.get("text") or "")
        if q.lower() not in text.lower():
            continue
        out.append({"who": str(r.get("from_name") or "someone"),
                    "text": text[:200], "ts": float(r.get("ts") or 0)})
    return out[-limit:]


def groups_mentioning(store, name: str) -> list:
    """Which of his own groups have anything about this person."""
    out = []
    for g in store.groups_all():
        if not g.get("owner_present"):
            continue
        if group_mentions(store, int(g["chat_id"]), name, limit=1):
            out.append(g)
    return out


def render_mentions(name: str, title: str, rows: list) -> str:
    if not rows:
        return f"Nothing about {name} was said in {title}."
    bits = [f'"{r["text"]}" - {r["who"]}, {_when(r["ts"])}' for r in rows]
    return f"What was said about {name} in {title}: " + "; ".join(bits) + "."


def answer(store, name: str, want: str = "", only_his: bool = False) -> str:
    """The answer to a question about a person, or the question back.

    only_his answers from what he said himself and nothing else: that is the
    "what do I know about them from you" question, and it is the only form
    that ever leaves his own chat.
    """
    exact, others = find(store, name)
    if not exact and len(others) > 1:
        return ("Which one: " + ", ".join(r["name"] for r in others)
                + "? Say the full name and I will answer from that record.")
    if not exact and len(others) == 1:
        exact = others
    if not exact:
        # no record of his own: say where the little it has came from
        mentioned = groups_mentioning(store, name)
        if mentioned:
            g = mentioned[0]
            return (f"I have no record of anyone called {_name(name)} from "
                    f"you. The only place they come up is the group "
                    f"{g.get('title') or g.get('chat_id')} - ask about that "
                    "group if you want what was said there.")
        return (f"I have no record of anyone called {_name(name)}. Nothing "
                "here invents a person: tell me who they are and I will keep "
                "it.")
    person = exact[0]
    rows = facts(store, int(person["id"]), only_his=only_his)
    low = (want or "").lower()
    if "due" in low or "come back" in low:
        mine = set(_ids(store, int(person["id"])))
        rows_due = [r for r in due(store) if int(r["person_id"]) in mine]
        if not rows_due:
            return (f"Nothing due to come back to {person['name']} about. "
                    f"Last spoke {_ago(person.get('last_spoke'))}.")
        return render_due(rows_due)
    if "owe" in low:
        mine = [r for r in rows if r["kind"] == "i_owe"]
        theirs = [r for r in rows if r["kind"] == "owes_me"]
        out = []
        if mine:
            out.append("You owe " + person["name"] + ": " + "; ".join(
                f"{r['text']} (from {r['source']})" for r in mine))
        if theirs:
            out.append(person["name"] + " owes you: " + "; ".join(
                f"{r['text']} (from {r['source']})" for r in theirs))
        return " ".join(out) if out else (
            f"Nothing owed either way with {person['name']} on record.")
    if "tell" in low or "sent" in low or "message" in low:
        sent = [r for r in rows if r["kind"] == "sent"]
        if not sent:
            return f"Nothing on record was sent to {person['name']}."
        return (f"You told {person['name']} on {_when(sent[0]['ts'])}: "
                f"\"{sent[0]['text']}\" (from {sent[0]['source']}).")
    if "last" in low or "when" in low:
        return (f"You last spoke about {person['name']} on "
                f"{_when(person.get('last_spoke'))} (from the message that "
                "mentioned them).")
    if not rows and only_his:
        return f"You have not told me anything about {person['name']}."
    return summary(store, person, only_his=only_his)


def _ago(ts, now: float | None = None) -> str:
    """How long since: 'today', 'yesterday', '4 days ago', or 'never'."""
    if not ts:
        return "never"
    days = int(max(0.0, (now or time.time()) - float(ts)) // 86400)
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    return f"{days} days ago"


def _day(ts) -> str:
    if not ts:
        return "no date"
    return time.strftime("%a %d %b", time.localtime(float(ts)))


def follow_up(store, name: str, text: str, due_ts: float,
              source: str = "his message", note: str = "") -> dict:
    """A date to come back to this person about something.

    The date is his: it is resolved from the words he used before this is
    called, so a model never picks the day. When no day can be read, or more
    than one can, the row keeps his own words in note and carries no date:
    nothing here guesses a day he did not name.
    """
    pid = ensure(store, name)
    if not pid:
        return {"error": "a follow-up needs the person's name"}
    if not due_ts and not note:
        return {"error": "a follow-up needs a date"}
    words = " ".join(str(text or "").split())[:400]
    if not words:
        return {"error": "a follow-up needs what to come back to them about"}
    note = " ".join(str(note or "").split())[:160]
    base = words
    if note:
        words = f"{words} [day as he said it: {note}]"
    row = store.db.execute(
        "SELECT id, name, relation, last_spoke, merged_into, tg_chat_id"
        " FROM people WHERE id = ?", (int(pid),)).fetchone()
    keeper = _keeper(store, dict(row)) if row else {"id": pid, "name": name}
    # SAME SUBJECT, SAME VALUE: ONE ROW. Saying the same follow-up twice is
    # one line, not two; saying it for another day replaces the day it had
    # and names the day it replaced. Without this he sees the same thing twice
    # with two different dates and cannot tell which one is real.
    same = _open_follow_up(store, int(keeper["id"]), base)
    if same:
        if due_ts and abs(float(same["due"] or 0) - float(due_ts)) < 60:
            return {"id": same["id"], "person": keeper["name"],
                    "due": float(same["due"] or 0), "text": same["text"],
                    "same": True,
                    "last_contact": store.last_contact(int(keeper["id"]))}
        if due_ts:
            store.db.execute(
                "UPDATE person_facts SET due=?, text=?, done=0 WHERE id=?",
                (float(due_ts), words, int(same["id"])))
            store.db.commit()
            return {"id": same["id"], "person": keeper["name"],
                    "due": float(due_ts), "text": words,
                    "replaced": float(same["due"] or 0),
                    "last_contact": store.last_contact(int(keeper["id"]))}
    fid = add_fact(store, int(keeper["id"]), "follow_up", words,
                   source=source, due=float(due_ts))
    if not fid:
        return {"error": "nothing was recorded"}
    return {"id": fid, "person": keeper["name"], "due": float(due_ts),
            "text": words,
            "last_contact": store.last_contact(int(keeper["id"]))}


def _open_follow_up(store, person_id: int, words: str) -> dict | None:
    """The open follow-up for this person that says the same thing, if any."""
    want = " ".join(str(words or "").split()).lower()
    if not want:
        return None
    ids = _ids(store, int(person_id))
    marks = ",".join("?" for _ in ids)
    for r in store.db.execute(
            f"SELECT id, text, due FROM person_facts WHERE person_id IN"
            f" ({marks}) AND kind='follow_up' AND done=0 ORDER BY id DESC",
            tuple(ids)).fetchall():
        text = str(r["text"] or "").split(" [day as he said it:")[0]
        if " ".join(text.split()).lower() == want:
            return {"id": int(r["id"]), "text": str(r["text"]),
                    "due": float(r["due"] or 0)}
    return None


def due(store, now: float | None = None) -> list:
    """The follow-ups whose day has come, each named and dated."""
    out = []
    for r in store.person_due(now or time.time()):
        row = store.db.execute(
            "SELECT id, name, relation, last_spoke, merged_into, tg_chat_id"
            " FROM people WHERE id = ?", (int(r["person_id"]),)).fetchone()
        if not row:
            continue
        keeper = _keeper(store, dict(row))
        out.append({"id": r["id"], "person": keeper["name"],
                    "person_id": int(keeper["id"]), "text": r["text"],
                    "due": r["due"], "last_contact": r["last_contact"]})
    return out


def close_follow_up(store, name: str, text: str = "") -> dict:
    """Done with it: the open follow-up stops being due. The fact stays, so
    the record still says what he came back to them about and when."""
    found, _ = find(store, name)
    if not found:
        return {"error": f"I have no record of anyone called {name}."}
    person = found[0]
    ids = _ids(store, int(person["id"]))
    marks = ",".join("?" for _ in ids)
    rows = [dict(r) for r in store.db.execute(
        f"SELECT id, text FROM person_facts WHERE person_id IN ({marks})"
        f" AND due > 0 AND done = 0 ORDER BY due", tuple(ids)).fetchall()]
    if not rows:
        return {"error": f"Nothing was waiting on {person['name']}."}
    pick = rows[0]
    if text:
        low = text.lower()
        hit = [r for r in rows if low in str(r["text"]).lower()]
        if hit:
            pick = hit[0]
    store.db.execute("UPDATE person_facts SET done = ? WHERE id = ?",
                     (time.time(), int(pick["id"])))
    store.db.commit()
    return {"person": person["name"], "text": str(pick["text"]),
            "id": int(pick["id"])}


def due_line(row: dict, now: float | None = None) -> str:
    """One line: who, what, the day, and how long since he spoke to them."""
    return (f"{str(row.get('person') or 'someone')[:40]}: "
            f"{str(row.get('text') or '')[:70]} - due "
            f"{_day(row.get('due'))}, last spoke "
            f"{_ago(row.get('last_contact'), now)}")


def render_due(rows: list, now: float | None = None) -> str:
    if not rows:
        return "Nothing is due to come back to anyone about."
    return "Come back to: " + "; ".join(due_line(r, now) for r in rows) + "."


def open_threads(store) -> list:
    """Open promises per person: the open-threads view."""
    rows = store.db.execute(
        "SELECT f.person_id AS pid, f.text AS text, f.source AS source,"
        " f.ts AS ts FROM person_facts f WHERE f.kind = 'i_owe'"
        " ORDER BY f.ts DESC").fetchall()
    out = []
    for r in rows:
        row = store.db.execute(
            "SELECT id, name, relation, last_spoke, merged_into, tg_chat_id FROM people"
            " WHERE id = ?", (int(r["pid"]),)).fetchone()
        if not row:
            continue
        keeper = _keeper(store, dict(row))
        out.append({"person": keeper["name"], "text": r["text"],
                    "source": r["source"], "ts": r["ts"]})
    return out


def record_promise(store, text: str, name: str, said_at: float | None = None,
                   source: str = "his message") -> int:
    """A promise he made in passing, against the person he named."""
    pid = ensure(store, name)
    if not pid:
        return 0
    touch(store, pid, said_at)
    return add_fact(store, pid, "i_owe", text, source=source, ts=said_at)


# "talked to Rahul", "met Suresh", "called Priya": he named someone he was
# in touch with, so they get a record and their clock moves. Only these
# verbs, so no capitalised word becomes a person.
_MENTION = re.compile(
    r"(?i:\b(?:talked to|talked with|spoke to|spoke with|met|met up with|"
    r"called|texted|messaged|saw|visited))\s+"
    r"([A-Z][a-zA-Z]{2,}(?:\s+[A-Z][a-zA-Z]{2,})?)\b")


def mentions_in(text: str) -> list:
    """[(name, the sentence he said it in)] for people he was in touch with."""
    out, seen = [], set()
    for m in _MENTION.finditer(text or ""):
        name = m.group(1)
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        start = max(text.rfind(".", 0, m.start()), text.rfind("\n", 0, m.start()))
        end = len(text)
        for mark in (".", "\n"):
            i = text.find(mark, m.end())
            if i != -1:
                end = min(end, i)
        out.append((name, " ".join(text[start + 1:end].split())[:200]))
    return out


def promises_in(text: str) -> list:
    """[(name, the words)] for a promise he made in this message."""
    out = []
    for m in _PROMISE.finditer(text or ""):
        verb, name, rest = m.group(1), m.group(2), (m.group(3) or "").strip()
        rest = re.split(r"(?i),?\s+and\s+i\b|\bbut\b|[.;\n]", rest)[0]
        words = " ".join(f"{verb} {name} {rest}".split())
        out.append((name, words))
    return out
