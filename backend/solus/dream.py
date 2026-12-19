"""N, AE, AF: memory upkeep that runs without the owner.

N  nightly dream pass: once a day the light model reads recent daily notes
   and tentative memories, and proposes a few durable facts to add and
   stale tentative ones to drop. Additions are stored as tentative, drops
   only touch tentative rows, both are capped. Never edits confirmed memory.
AE step fold: old tool results in a model message list shrink to a short
   stub, keeping every assistant/tool pairing valid for the API.
AF post-compaction recovery: after history is compacted, a short system
   note restates what was in flight (running tasks, upcoming reminders,
   today's notes) so the agent does not lose its thread.

No import of agent.py. dream() takes chat(messages) -> str (async).
"""

from __future__ import annotations

import json
import re
import time
from . import dates as _ds

KV_DAY = "dream_last_day"
KV_CURSOR = "dream_cursor"      # highest daily_notes.id already reviewed
MAX_ADD = 5
MAX_DROP = 5
MAX_PEOPLE = 5
MAX_FACT = 240
KINDS = ("fact", "preference", "project", "note", "lesson")

SYSTEM = (
    "You tidy an assistant's long-term memory overnight. Given recent daily "
    "notes, tentative and confirmed memories and the owner's recent "
    "messages, reply with ONLY a JSON object: "
    '{"add": [{"kind": "fact|preference|project|lesson", "text": "..."}], '
    '"drop": [{"id": ..., "src": ..., "quote": "..."}], '
    '"retire": [{"id": ..., "src": ..., "quote": "..."}], '
    '"people": [{"name": "...", "relation": "...", "notes": "..."}]}. '
    "EVIDENCE RULE: every add, drop and retire must carry src (a message "
    "id from the Recent owner messages list) and quote (that message's "
    "exact words supporting it); entries without both are discarded, and "
    "adds cite their source the same way. drop is for tentative memories "
    "that are wrong, stale or duplicates; retire is for a CONFIRMED memory "
    "a newer message contradicts - nothing is ever deleted, retired rows "
    "stay archived. Add only durable things the owner said or clearly "
    "showed. People: one entry per named person who matters to the owner "
    "(relation like sister, colleague, flatmate; notes one short phrase). "
    "Skip people already in the known list unless you have something new. "
    "At most 5 adds, 5 drops, 5 people. Nothing to change: "
    '{"add": [], "drop": [], "retire": [], "people": []}.')

MAX_RETIRE = 5


def schema() -> list:
    return []


def tools() -> list:
    return []


# ---- N: nightly pass ----

def _lst(v) -> list:
    return v if isinstance(v, list) else []


def _evidence(entry) -> dict | None:
    """Parse one evidence-carrying op ({id?, src, quote}); None when the
    shape is unusable. Verification against the real message happens in
    apply_proposal, not here."""
    if not isinstance(entry, dict):
        return None
    try:
        src = int(entry.get("src"))
    except (TypeError, ValueError):
        return None
    quote = " ".join(str(entry.get("quote") or "").split())[:MAX_FACT]
    if len(quote) < 4 or src < 1:
        return None
    out = {"src": src, "quote": quote}
    if "id" in entry:
        try:
            out["id"] = int(entry["id"])
        except (TypeError, ValueError):
            return None
        if out["id"] < 1:
            return None
    return out


def parse_proposal(text) -> dict:
    """Tolerant JSON read; anything unusable becomes an empty proposal.
    Ops without evidence never even parse (memory survey step 2: source
    msg id + verbatim quote or the op is dropped; idea: Nod's dream
    quotes)."""
    empty = {"add": [], "drop": [], "retire": [], "people": []}
    t = (text or "").strip()
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        return empty
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return empty
    if not isinstance(obj, dict):
        return empty
    adds = []
    for a in _lst(obj.get("add")):
        if not isinstance(a, dict):
            continue
        kind = str(a.get("kind") or "fact").lower()
        text_ = " ".join(str(a.get("text") or "").split())[:MAX_FACT]
        if kind not in KINDS:
            kind = "fact"
        ev = _evidence(a)
        if len(text_) >= 8 and ev:
            adds.append({"kind": kind, "text": text_, **ev})
    drops = [ev for ev in (_evidence(d) for d in _lst(obj.get("drop")))
             if ev and ev.get("id")]
    retires = [ev for ev in (_evidence(r) for r in _lst(obj.get("retire")))
               if ev and ev.get("id")]
    people = []
    for p in _lst(obj.get("people")):
        if not isinstance(p, dict):
            continue
        name = " ".join(str(p.get("name") or "").split())[:80]
        if len(name) < 2:
            continue
        people.append({
            "name": name,
            "relation": " ".join(str(p.get("relation") or "").split())[:120],
            "notes": " ".join(str(p.get("notes") or "").split())[:300]})
    return {"add": adds[:MAX_ADD], "drop": drops[:MAX_DROP],
            "retire": retires[:MAX_RETIRE], "people": people[:MAX_PEOPLE]}


def _tentative(store, limit: int = 40) -> list:
    return store.db.execute(
        "SELECT id, kind, text FROM memory WHERE status='tentative' AND "
        "superseded_by IS NULL ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def _new_notes(store, cursor: int, limit: int = 60) -> list:
    return store.db.execute(
        "SELECT id, day, text FROM daily_notes WHERE id > ? ORDER BY id "
        "LIMIT ?", (cursor, limit)).fetchall()


def _recent_notes(store, days: int = 3, limit: int = 40) -> list:
    from .dates import owner_day
    # HIS DAYS (main 12-16): the notes the dream reads were written against
    # his days, so the window has to be his too
    days_ = [owner_day(time.time() - i * 86400) for i in range(days)]
    q = ",".join("?" * len(days_))
    return store.db.execute(
        f"SELECT day, text FROM daily_notes WHERE day IN ({q}) "
        "ORDER BY id DESC LIMIT ?", (*days_, limit)).fetchall()


def _quote_ok(store, src, quote) -> bool:
    """The op's evidence must exist: a real owner message whose text
    contains the quoted words (whitespace/case-insensitive). Anything
    else means the model cited thin air and the op is dropped."""
    try:
        src = int(src)
    except (TypeError, ValueError):
        return False
    row = store.db.execute(
        "SELECT content FROM messages WHERE id=? AND role='user'",
        (src,)).fetchone()
    if not row:
        return False
    norm = lambda s: " ".join(str(s).split()).casefold()
    q = norm(quote)
    return len(q) >= 4 and q in norm(row["content"])


def apply_proposal(store, prop: dict, source_message_id=None,
                   source: str = "dream") -> dict:
    """Evidence-gated upkeep: every op must verify against a real owner
    message (src + verbatim quote) or it is dropped untouched. New facts
    are tentative, agent-trust, tied to their verified source message;
    drops retire stale tentative rows and retires archive contradicted
    confirmed rows - both via supersede, so nothing is ever deleted and
    pinned rows are untouched. People merge into the structured people
    table, agent-trust: an owner-said relation already there is never
    overwritten. `source` marks which pass wrote the rows (dream or
    consolidate); both are outsider sources in the dedupe trust rules.

    A LOST OP IS SAID, NOT SWALLOWED (12-19, #45). Every refusal used to
    `continue` before any counter moved, so a proposal with one good add and
    one fabricated one applied the first and answered "dropped 0": a pass
    that quietly half-applied looked clean. `lost` counts the ops that did
    not apply and `lost_ops` names each one, while `dropped` keeps its
    existing meaning - the rows this pass retired - because a row retired and
    an op thrown away are different events and one field cannot hold both.
    """
    added = dropped = retired = 0
    lost: list = []
    prop = {"add": list(prop.get("add") or [])[:MAX_ADD],
            "drop": list(prop.get("drop") or [])[:MAX_DROP],
            "retire": list(prop.get("retire") or [])[:MAX_RETIRE],
            "people": list(prop.get("people") or [])[:MAX_PEOPLE]}
    for a in prop["add"]:
        if not isinstance(a, dict):
            lost.append({"op": "add", "why": "it is not an op I can read"})
            continue
        if not _quote_ok(store, a.get("src"), a.get("quote")):
            lost.append({"op": "add",
                         "text": " ".join(str(a.get("text") or "").split())
                         [:MAX_FACT],
                         "why": "its quote is not in the message it names"})
            continue
        if store.remember(a["kind"], a["text"], status="tentative",
                          source=source, trust="agent",
                          source_message_id=a["src"]):
            added += 1
    for d in prop["drop"]:
        if not isinstance(d, dict):
            lost.append({"op": "drop", "why": "it is not an op I can read"})
            continue
        if not _quote_ok(store, d.get("src"), d.get("quote")):
            lost.append({"op": "drop", "id": d.get("id"),
                         "why": "its quote is not in the message it names"})
            continue
        row = store.db.execute(
            "SELECT id FROM memory WHERE id=? AND status='tentative' "
            "AND pinned=0 AND superseded_by IS NULL",
            (d["id"],)).fetchone()
        if row and store.supersede(d["id"], 0):
            dropped += 1
        else:
            lost.append({"op": "drop", "id": d["id"],
                         "why": f"row {d['id']} is not a tentative row this "
                                "pass can drop"})
    for r_ in prop["retire"]:
        if not isinstance(r_, dict):
            lost.append({"op": "retire", "why": "it is not an op I can read"})
            continue
        if not _quote_ok(store, r_.get("src"), r_.get("quote")):
            lost.append({"op": "retire", "id": r_.get("id"),
                         "why": "its quote is not in the message it names"})
            continue
        row = store.db.execute(
            "SELECT id FROM memory WHERE id=? AND status='confirmed' "
            "AND pinned=0 AND superseded_by IS NULL",
            (r_["id"],)).fetchone()
        if row and store.supersede(r_["id"], 0):
            retired += 1
        else:
            lost.append({"op": "retire", "id": r_["id"],
                         "why": f"row {r_['id']} is not a confirmed row this "
                                "pass can retire"})
    people = 0
    for p in prop["people"]:
        if store.people_upsert(p["name"], p.get("relation") or "",
                               p.get("notes") or "", trust="agent",
                               source=source):
            people += 1
    return {"added": added, "dropped": dropped, "retired": retired,
            "people": people, "lost": len(lost), "lost_ops": lost}


async def dream(store, chat, today: str | None = None) -> dict:
    """Run the pass at most once per local day, and only when there are
    daily notes newer than the stored cursor (a quiet night costs no model
    call). The cursor moves only after a good pass, so a failed call is
    retried and a repeat never double-applies. Returns a result dict with
    `ran` False and a `why` when skipped."""
    from .dates import owner_day
    today = today or owner_day()
    if store.kv_get(KV_DAY, "") == today:
        return {"ran": False, "why": "already_ran"}
    try:
        cursor = int(store.kv_get(KV_CURSOR, "0") or 0)
    except ValueError:
        cursor = 0
    notes = _new_notes(store, cursor)
    if not notes:
        # a quiet check is free, so it does not use up today: notes that
        # arrive later the same day still get reviewed
        return {"ran": False, "why": "nothing_to_review"}
    tent = _tentative(store)
    conf = store.db.execute(
        "SELECT id, kind, text FROM memory WHERE status='confirmed' AND "
        "superseded_by IS NULL ORDER BY id DESC LIMIT 40").fetchall()
    msgs = store.db.execute(
        "SELECT id, content FROM messages WHERE role='user' ORDER BY id "
        "DESC LIMIT 40").fetchall()
    known = store.people_render(limit=30, chars=1200)
    body = "Daily notes:\n" + "\n".join(
        f"{r['day']}: {r['text']}" for r in notes) \
        + "\n\nTentative memories:\n" + "\n".join(
        f"[{r['id']}] {r['kind']}: {r['text']}" for r in tent) \
        + "\n\nConfirmed memories:\n" + "\n".join(
        f"[{r['id']}] {r['kind']}: {r['text']}" for r in conf) \
        + "\n\nRecent owner messages:\n" + "\n".join(
        f"[{m['id']}] {str(m['content'])[:200]}" for m in msgs)
    if known:
        body += "\n\nKnown people:\n" + known
    try:
        reply = await chat([{"role": "system", "content": SYSTEM},
                            {"role": "user", "content": body}])
    except Exception:
        return {"ran": False, "why": "error"}   # retry on the next tick
    res = apply_proposal(store, parse_proposal(reply))
    if any(res.get(k) for k in ("added", "dropped", "retired")):
        try:
            from . import vault
            vault.git_commit(
                store.data_dir,
                f"dream {today}: +{res['added']} -{res['dropped']} "
                f"~{res.get('retired', 0)}"
                + (f" !{res['lost']} lost" if res.get("lost") else ""))
        except Exception:
            pass
    store.kv_set(KV_CURSOR, str(notes[-1]["id"]))
    store.kv_set(KV_DAY, today)
    return {"ran": True, **res}


# ---- memory rebuild step 7: cursor-based consolidator ----

CON_CURSOR = "consolidate_cursor"   # highest messages.id consolidated

CON_SYSTEM = (
    "You consolidate the owner's chat messages into durable memory. "
    "Read the messages and propose ONLY the durable facts: his plans, "
    "preferences, people, dates, prices and decisions. Small talk, "
    "questions, requests and one-off errands are not facts. Every op "
    "needs src (the exact message id) and quote (the words in that "
    "message the fact comes from, verbatim). Reply with JSON only: "
    '{"add":[{"kind":"fact|preference|project|note|lesson",'
    '"text":"...","src":1,"quote":"..."}]}.')


def _new_owner_messages(store, cursor: int, limit: int = 80) -> list:
    """The consolidator's input window: the owner's own messages newer
    than the cursor. User rows ONLY - assistant rows are the agent's
    own output, and consolidating them would feed its restatements
    back in as new facts (the never-ingest-own-output rule; the
    evidence gate in _quote_ok refuses assistant rows a second time)."""
    return store.db.execute(
        "SELECT id, content FROM messages WHERE id > ? AND role='user' "
        "ORDER BY id LIMIT ?", (cursor, limit)).fetchall()


async def consolidate(store, chat, limit: int = 80) -> dict:
    """Batch sweep over raw owner messages, catching durable facts the
    per-turn extraction missed. Same evidence discipline as the dream
    pass: every op carries src + verbatim quote and lands tentative,
    agent-trust. The cursor moves only after a good pass, so a failed
    model call is retried and a repeat never double-applies; facts the
    consolidator wrote are memory rows, never messages, so they can
    never come back as its own input."""
    try:
        cursor = int(store.kv_get(CON_CURSOR, "0") or 0)
    except ValueError:
        cursor = 0
    rows = _new_owner_messages(store, cursor, limit)
    if not rows:
        return {"ran": False, "why": "nothing_to_consolidate"}
    body = "Owner messages:\n" + "\n".join(
        f"[{r['id']}] {str(r['content'])[:300]}" for r in rows)
    try:
        reply = await chat([{"role": "system", "content": CON_SYSTEM},
                            {"role": "user", "content": body}])
    except Exception:
        return {"ran": False, "why": "error"}   # cursor stays, retried
    res = apply_proposal(store, parse_proposal(reply),
                         source="consolidate")
    store.kv_set(CON_CURSOR, str(rows[-1]["id"]))
    return {"ran": True, "seen": len(rows), **res}


# ---- AE: step fold ----

def fold_steps(messages: list, keep_recent: int = 6,
               stub_chars: int = 160) -> list:
    """Return a copy of an OpenAI-style message list where tool results
    older than the last `keep_recent` tool results are cut to a stub.
    Roles, tool_call ids and ordering are untouched, so the list stays a
    valid conversation. Idempotent."""
    tool_idx = [i for i, m in enumerate(messages)
                if isinstance(m, dict) and m.get("role") == "tool"]
    old = set(tool_idx[:-keep_recent] if keep_recent > 0 else tool_idx)
    out = []
    for i, m in enumerate(messages):
        if i in old:
            c = m.get("content")
            c = c if isinstance(c, str) else json.dumps(c)
            if len(c) > stub_chars and not c.startswith("[folded]"):
                m = dict(m)
                m["content"] = (f"[folded] {c[:stub_chars].rstrip()}"
                                f" ... ({len(c)} chars)")
        out.append(m)
    return out


# ---- AF: post-compaction recovery ----

def recovery_note(store, now: float | None = None) -> str:
    """A system message for right after compaction: what is in flight.
    Empty string when there is nothing worth restating."""
    now = now or time.time()
    parts = []
    running = [t for t in store.tasks(10) if t["status"] == "running"]
    for t in running[:5]:
        parts.append(f"- running task: {t['title']} "
                     f"({int((now - t['created']) / 60)}m so far)")
    for r in store.reminders_upcoming(3):
        parts.append("- reminder "
                     + _ds.owner_str(r["due"], "%a %H:%M")
                     + f": {r['text']}")
    try:
        for c in store.commitments("open", 5):
            due = (" (due " + _ds.owner_str(c["due"], "%a %H:%M") + ")") if c["due"] else ""
            parts.append(f"- promised: {c['text']}{due}")
    except Exception:
        pass
    for n in store.daily_notes_recent()[-4:]:
        parts.append(f"- note {n}")
    if not parts:
        return ""
    return ("Context was just compacted. Still in flight:\n"
            + "\n".join(parts)
            + "\nContinue from here; do not restart finished work.")


PROBE_PROMPT = (
    "For each numbered fact about a person, write ONE short question a "
    "friend might ask that this fact answers, using different words than "
    "the fact (no copying of its key nouns). Reply with ONLY a JSON list of "
    "strings, one question per fact, same order.\n")


def parse_probe(text, n: int) -> list:
    m = re.search(r"\[.*\]", str(text or ""), re.S)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
    except ValueError:
        return []
    if not isinstance(arr, list):
        return []
    return [" ".join(str(x).split())[:200] if isinstance(x, str) else ""
            for x in arr[:n]]


async def paraphrase_probe(store, chat, facts: int = 8,
                           min_rate: float = 0.6) -> dict:
    """Weekly check that recall still finds a fact when the question uses
    other words. One model call. A low hit rate means word search is not
    enough and embeddings are worth revisiting (flag `revisit`)."""
    rows = store.db.execute(
        "SELECT id, text FROM memory WHERE status='confirmed' AND "
        "superseded_by IS NULL AND kind != 'session' ORDER BY id DESC "
        "LIMIT 200").fetchall()
    if not rows:
        return {"ran": False, "why": "no_facts"}
    # a different slice each week, same slice for the same week
    wk = int(time.time() // (7 * 86400))
    pick = [rows[(wk * 7 + i * 13) % len(rows)] for i in range(min(facts, len(rows)))]
    uniq = {r["id"]: r for r in pick}
    pick = list(uniq.values())
    prompt = PROBE_PROMPT + "\n".join(
        f"{i + 1}. {r['text']}" for i, r in enumerate(pick))
    try:
        reply = await chat([{"role": "user", "content": prompt}])
    except Exception as e:
        return {"ran": False, "why": "model_error:" + type(e).__name__}
    qs = parse_probe(reply, len(pick))
    tested = hits = 0
    for r, q in zip(pick, qs):
        if len(q) < 8:
            continue
        tested += 1
        got = store.recall(q, limit=8, dated=False)
        if any(r["text"].strip().lower() in g.lower() for g in got):
            hits += 1
    if not tested:
        return {"ran": False, "why": "no_questions"}
    rate = hits / tested
    out = {"ran": True, "tested": tested, "hits": hits,
           "rate": round(rate, 2), "revisit": rate < min_rate,
           "ts": time.time()}
    store.kv_set("paraphrase_probe", json.dumps(out))
    return out


def register(app):
    """One-line hook: app.dream_pass is an async callable the nightly loop
    awaits; app.fold_steps and app.recovery_note are plain helpers."""
    import sys
    mod = sys.modules[__name__]

    async def chat(msgs):
        m = await app.llm.chat(msgs, max_tokens=500, light=True, task="memory",
                               background=True)
        return m.get("content") or ""

    async def dream_pass():
        return await dream(app.store, chat)

    async def consolidate_pass():
        return await consolidate(app.store, chat)

    async def probe_pass():
        c = app.cfg
        return await paraphrase_probe(app.store, chat, c.probe_facts,
                                      c.probe_min_rate)

    app.probe_pass = probe_pass
    app.dream_pass = dream_pass
    app.consolidate_pass = consolidate_pass
    app.fold_steps = mod.fold_steps
    app.recovery_note = lambda: recovery_note(app.store)
    return app.dream_pass
