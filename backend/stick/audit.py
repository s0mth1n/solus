"""Secret audit: does any stored text still hold something redact() would
hide? Reports counts per place, never the values. With scrub=True the small
curated stores (facts, notes, summaries, memory files, standing rules,
promises) are rewritten with the secret masked; chat history is reported
only, never edited here."""
from __future__ import annotations

import json
import os
import re

from .redact import redact

# (table, text column, scrubbable)
_TABLES = [
    ("memory", "text", True), ("daily_notes", "text", True),
    ("constraints", "text", True), ("commitments", "text", True),
    ("summary_versions", "text", True),
    ("messages", "content", False), ("history_archive", "content", False),
    ("app_history", "text", False), ("task_notes", "text", False),
    ("tasks", "result", False),
]


def secret_audit(store, scrub: bool = False) -> dict:
    found: dict = {}
    fixed = 0
    for tbl, col, can in _TABLES:
        try:
            rows = store.db.execute(
                f"SELECT rowid AS rid, {col} AS t FROM {tbl} "
                f"WHERE {col} IS NOT NULL").fetchall()
        except Exception:
            continue
        n = 0
        for r in rows:
            t = r["t"]
            if not isinstance(t, str) or not t:
                continue
            red = redact(t)
            if red == t:
                continue
            n += 1
            if scrub and can:
                if tbl == "memory":
                    # the search index holds the old text: drop it first
                    try:
                        store.db.execute(
                            "INSERT INTO memory_fts(memory_fts, rowid, text)"
                            " VALUES('delete', ?, ?)", (r["rid"], t))
                        store.db.execute(
                            "INSERT INTO memory_fts(rowid, text) "
                            "VALUES (?, ?)", (r["rid"], red))
                    except Exception:
                        pass
                store.db.execute(
                    f"UPDATE {tbl} SET {col}=? WHERE rowid=?",
                    (red, r["rid"]))
                fixed += 1
        if n:
            found[tbl] = n
    store.db.commit()
    for k in [k for (k,) in store.db.execute(
            "SELECT k FROM kv WHERE k='chat_summary' "
            "OR k LIKE 'chat_summary:%'").fetchall()]:
        try:
            d = json.loads(store.kv_get(k, "{}"))
        except ValueError:
            continue
        t = d.get("text") if isinstance(d, dict) else None
        if isinstance(t, str) and redact(t) != t:
            found["summary"] = found.get("summary", 0) + 1
            if scrub:
                d["text"] = redact(t)
                store.kv_set(k, json.dumps(d))
                fixed += 1
    try:
        from . import memfiles
        for key in ("user", "memory", "people", "projects"):
            body = memfiles.read(store.data_dir, key)
            if body and redact(body) != body:
                found["memory_files"] = found.get("memory_files", 0) + 1
                if scrub:
                    memfiles.write(store.data_dir, key, redact(body))
                    fixed += 1
    except Exception:
        pass
    return {"clean": not found, "found": found,
            "scrubbed": fixed if scrub else 0}


# ---------------------------------------------------------------------------
# What is already stored: a read-only inventory, counted by kind and place.
#
# The audit above asks one question per curated table ("would redact() change
# this?"). This asks a different one: of the text already in the database, how
# much of it is shaped like a secret, and where does it sit? It walks every
# text column the schema actually has - chat history, the FTS shadow tables,
# facts, kv, whatever a later migration added - so nothing is missed by a list
# going stale, and it reports counts only. No value is returned, printed or
# logged: the caller cannot leak what it never receives.
# ---------------------------------------------------------------------------

_KIND_PATTERNS = (
    ("pem", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"
                       r"\.[A-Za-z0-9_-]{5,}")),
    ("provider_key", re.compile(
        r"\b(?:sk-ant-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{16,}"
        r"|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
        r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}"
        r"|glpat-[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{20,}"
        r"|(?:sk|rk)_live_[A-Za-z0-9]{16,}"
        # Groq (gsk_) and NVIDIA (nvapi-): the two most likely on his box -
        # Groq is the provider his VPS can reach, NVIDIA is the one the
        # deploy docs tell him to paste in - and neither carries an sk- or
        # AKIA prefix, so they were invisible to this inventory
        r"|gsk_[A-Za-z0-9]{20,}|nvapi-[A-Za-z0-9_-]{20,})\b")),
    ("connection_string", re.compile(
        r"\b[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@[^\s/]+", re.I)),
    ("ssn", re.compile(r"(?<!\d)(\d{3})-(\d{2})-(\d{4})(?!\d)")),
    ("card", re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")),
)


def _luhn(digits: str) -> bool:
    """The card-number checksum: 16 random digits pass it about one time in
    ten, so a shape alone would count phone numbers and order ids."""
    total, alt = 0, False
    for ch in reversed(digits):
        n = ord(ch) - 48
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


def _ssn_ok(m) -> bool:
    area, group, serial = m.group(1), m.group(2), m.group(3)
    if area in ("000", "666") or area.startswith("9"):
        return False
    return group != "00" and serial != "0000"


def kinds_in(text: str) -> dict:
    """{kind: how many} for one piece of text. Never returns the matches."""
    out: dict = {}
    if not text or not isinstance(text, str):
        return out
    for kind, pat in _KIND_PATTERNS:
        n = 0
        for m in pat.finditer(text):
            if kind == "card":
                digits = re.sub(r"\D", "", m.group(0))
                if not (13 <= len(digits) <= 19) or len(set(digits)) == 1:
                    continue
                if not _luhn(digits):
                    continue
            elif kind == "ssn" and not _ssn_ok(m):
                continue
            n += 1
        if n:
            out[kind] = n
    return out


def _text_columns(store) -> list:
    """Every (table, column) the schema actually stores text in."""
    out = []
    try:
        names = [r["name"] for r in store.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()]
    except Exception:
        return out
    for t in names:
        try:
            cols = store.db.execute(f"PRAGMA table_info({t})").fetchall()
        except Exception:
            continue
        for c in cols:
            if str(c["type"] or "").upper() in ("TEXT", "CLOB", ""):
                out.append((t, str(c["name"])))
    return out


def secret_inventory(store, scan_cap: int = 200000) -> dict:
    """Counts only: which kinds of secret-shaped text are already stored, and
    in which table and column. Read only - it changes nothing and returns no
    value it found."""
    places: dict = {}
    by_kind: dict = {}
    scanned = 0
    columns = _text_columns(store)
    for tbl, col in columns:
        if scanned >= scan_cap:
            break
        try:
            rows = store.db.execute(
                f"SELECT {col} AS t FROM {tbl}"
                f" WHERE {col} IS NOT NULL LIMIT ?",
                (max(1, scan_cap - scanned),)).fetchall()
        except Exception:
            continue        # a column this schema version does not have
        hit: dict = {}
        for r in rows:
            scanned += 1
            for kind, n in kinds_in(r["t"]).items():
                hit[kind] = hit.get(kind, 0) + n
        if hit:
            places[f"{tbl}.{col}"] = hit
            for kind, n in hit.items():
                by_kind[kind] = by_kind.get(kind, 0) + n
    return {"clean": not by_kind, "total": sum(by_kind.values()),
            "by_kind": by_kind, "places": places,
            "columns_scanned": len(columns), "rows_scanned": scanned}


# ---------------------------------------------------------------------------
# The purge. Same places, same counts, but it rewrites in place and keeps the
# row: the message stays, the secret becomes [redacted]. The FTS copy of that
# row is repaired in the same pass - deleting the entry and inserting the
# redacted one - because an index that still holds the old text makes the
# purge theatre: a search would still find it.
#
# It is two-phase on purpose. dry_run=True returns the plan and writes
# nothing, so the first run on a real store is a report he can read; only
# dry_run=False commits.
# ---------------------------------------------------------------------------

_REDACTED = "[redacted]"


def _mask(text: str) -> str:
    """The text with every secret-shaped span replaced. The spans are the
    ones kinds_in counted, so the mask covers exactly what the audit found;
    redact() then takes anything else it knows about."""
    out = text
    for kind, pat in _KIND_PATTERNS:
        def _sub(m, _kind=kind):
            if _kind == "card":
                digits = re.sub(r"\D", "", m.group(0))
                if not (13 <= len(digits) <= 19) or len(set(digits)) == 1 \
                        or not _luhn(digits):
                    return m.group(0)
            elif _kind == "ssn" and not _ssn_ok(m):
                return m.group(0)
            return _REDACTED
        out = pat.sub(_sub, out)
    try:
        return redact(out)
    except Exception:
        return out


def _fts_repair(store, table: str, col: str, rowid: int,
                old: str, new: str) -> bool:
    """Replace one FTS entry in place. Returns True when the index was
    rewritten, False when this table does not take the delete/insert form."""
    try:
        store.db.execute(
            f"INSERT INTO {table}({table}, rowid, {col})"
            f" VALUES('delete', ?, ?)", (rowid, old))
        store.db.execute(
            f"INSERT INTO {table}(rowid, {col}) VALUES(?, ?)", (rowid, new))
        return True
    except Exception:
        return False


def secret_purge(store, dry_run: bool = True, scan_cap: int = 200000) -> dict:
    """Redact secret-shaped text in place, repair its FTS copy, and say what
    changed per table. dry_run=True writes nothing."""
    plan: dict = {}
    changed: dict = {}
    unfixed: dict = {}
    scanned = 0
    for tbl, col in _text_columns(store):
        if scanned >= scan_cap:
            break
        try:
            rows = store.db.execute(
                f"SELECT rowid AS rid, {col} AS t FROM {tbl}"
                f" WHERE {col} IS NOT NULL LIMIT ?",
                (max(1, scan_cap - scanned),)).fetchall()
        except Exception:
            continue
        is_fts = tbl.endswith("_fts") or "_fts_" in tbl
        for r in rows:
            scanned += 1
            t = r["t"]
            if not isinstance(t, str) or not t:
                continue
            kinds = kinds_in(t)
            if not kinds:
                continue
            new = _mask(t)
            if new == t:
                continue                      # nothing this module can mask
            place = f"{tbl}.{col}"
            plan[place] = plan.get(place, 0) + 1
            if kinds_in(new):
                unfixed[place] = unfixed.get(place, 0) + 1
            if dry_run:
                continue
            store.db.execute(
                f"UPDATE {tbl} SET {col}=? WHERE rowid=?", (new, r["rid"]))
            changed[place] = changed.get(place, 0) + 1
            if is_fts:
                _fts_repair(store, tbl, col, int(r["rid"]), t, new)
    if dry_run:
        return {"dry_run": True, "would_change": plan,
                "rows": sum(plan.values()), "rows_scanned": scanned,
                "unmaskable": unfixed, "committed": False}
    store.db.commit()
    after = secret_inventory(store, scan_cap=scan_cap)
    return {"dry_run": False, "changed": changed,
            "rows": sum(changed.values()), "rows_scanned": scanned,
            "unmaskable": unfixed, "committed": True,
            "after": {"total": after["total"], "by_kind": after["by_kind"]}}
