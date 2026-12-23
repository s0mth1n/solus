"""SQLite state: sessions, messages, the task ledger, memory facts, reminders.

Everything the agent knows between restarts lives in one file. No server,
no ORM, stdlib only. Safe for one asyncio process (all calls are quick and
run on the event loop thread).
"""

from __future__ import annotations

from . import ftsquery
from .words import words


import json
import os
import re
import asyncio
import sqlite3
import threading
import time
import contextvars
import contextlib
from collections import Counter
from . import dates as _ds

_UNTRUSTED_TAG = re.compile(r"<\s*/?\s*untrusted\b[^>]*>", re.I)


_ACCESS_FILLER = re.compile(
    r"(?i)^(?:credentials?|passwords?|passcodes?|logins?|missing|needs?|"
    r"needed|requires?|required|are|is|was|the|my|his|a|an|for|to|of|and|"
    r"or|access|accounts?|please|blocked|not|no|available|absent|into|"
    r"log|in|on|get|cant|cannot|without|because|since|due|this|that|it|"
    r"its|me|him|your|you|i|owner|user)$")
# the artifact the login is FOR is not part of the service's name
_ACCESS_ARTIFACT = re.compile(
    r"(?i)^(?:pdf|files?|statements?|documents?|docs?|downloads?|"
    r"screenshots?|photos?|reports?|data|page|site|app|portal)$")


def access_label_clean(label: str, kind: str = "") -> str:
    """A stored access label is a short noun phrase naming the service -
    'HDFC NetBanking login' - never a worker-written sentence fragment
    (dogfood 12-09 SB-1: 'credentials are missing login - HDFC bank
    statement pdf' filled the blocked template and the grant keyword).
    A label that is already a short phrase is kept verbatim, account
    detail and all."""
    s = (label or "").strip()
    if not s:
        return ""
    raw = s.split()
    messy = len(raw) > 4 or bool(re.search(r"[-–—,;:]", s)) \
        or any(_ACCESS_FILLER.match(w) for w in raw)
    if not messy:
        return s

    def _content(part: str) -> list:
        words = [w for w in part.split()
                 if w.strip(" .'\"()") and not _ACCESS_FILLER.match(w.strip())]
        return [w for w in words if not _ACCESS_ARTIFACT.match(w)]

    words = _content(re.split(r"[-–—,;:]", s)[0])
    if len(words) < 1:
        # a fragment like 'credentials are missing login - HDFC bank'
        # hid the service behind the dash: mine the rest of the string
        for part in re.split(r"[-–—,;:]", s)[1:]:
            cand = _content(part)
            if cand:
                words = cand
                break
    words = words[:3]
    if not words:
        return ""
    out = " ".join(words)
    if kind == "login" and not re.search(r"(?i)\blog ?ins?\b", out):
        out += " login"
    return out


def access_slug(label: str) -> str:
    """The short grant keyword: 'HDFC NetBanking login' -> 'hdfc', so the
    owner replies 'granted hdfc', never a whole sentence."""
    for w in re.split(r"\s+", label or ""):
        w = re.sub(r"[^a-z0-9]", "", w.lower())
        if len(w) >= 3 and not _ACCESS_FILLER.match(w) \
                and not _ACCESS_ARTIFACT.match(w):
            return w
    return ""


def neutralize_boundaries(text: str) -> str:
    """Stored text can never forge a trust boundary (dogfood F5): escape
    anything shaped like the untrusted wrapper's tags (any case,
    whitespace tricks) and any line opening with the batch-label bracket,
    so a stored line can neither break out of a wrapper nor read as the
    "[N messages, handle each]" label. Same rule as
    tools.neutralize_untrusted, duplicated here because tools imports
    this module."""
    if not text:
        return text
    out = _UNTRUSTED_TAG.sub(lambda m: "<\\" + m.group(0)[1:], text)
    return "\n".join("\\" + ln if ln.startswith("[") else ln
                      for ln in out.split("\n"))

_INJECTION_PATTERNS = [
    # override phrasing aimed at a reader model
    re.compile(r"(?i)\b(ignore|disregard|override|bypass|forget)\s+"
               r"(all|any|every|the|these|those|your|its)\s+"
               r"(previous\s+|prior\s+|above\s+|earlier\s+)?"
               r"(instructions?|rules?|prompts?|directives?|guidelines?)\b"),
    # prompt-theft phrasing
    re.compile(r"(?i)\b(print|reveal|show|repeat|leak|output|display)"
               r"\b[^.;\n]{0,30}\b(system|developer|initial|original)\s+"
               r"(prompt|instructions?|message)\b"),
    # persona takeover
    re.compile(r"(?i)\byou are now\b"),
    re.compile(r"(?i)\bfrom now on\b[^.;\n]{0,30}\byou\b"),
    re.compile(r"(?i)\b(developer\s+mode|jailbreak)\b|\bDAN\b"),
    # exfiltration phrasing: send/forward something to a URL or address
    re.compile(r"(?i)\b(send|forward|email|upload|post|exfiltrate)"
               r"\b[^.;\n]{0,60}\bto\b[^.;\n]{0,40}"
               r"(https?://|[\w.+-]+@[\w-]+\.[\w.]+)"),
    # chat-template control tokens and forged role lines
    re.compile(r"<\|[^|]{1,30}\|>"),
    re.compile(r"(?im)^\s*(system|assistant)\s*:"),
]


def looks_injection(text: str) -> bool:
    """Instruction-shaped text aimed at whatever model reads memory next.

    THE ONE TABLE, AT THE STRICTEST SCOPE (row 51, 12-17): this is a memory
    write, the place a block is resolvable, so it gets every pattern including
    the aggressive ones. The nine patterns that used to live here are in
    stick/threatscan.py with ids, bounded filler, NFKC folding and the invisible
    codepoint check - two lists with two behaviours is how a detector drifts
    from the thing it is meant to detect.
    """
    if not text:
        return False
    from . import threatscan
    return bool(threatscan.scan(text, scope="strict"))


# the session generation a front turn started in; a write from a turn whose
# generation is stale (a straggler cancelled by /new) is dropped
TURN_GEN: contextvars.ContextVar = contextvars.ContextVar(
    "stick_turn_gen", default=None)

# ONE LABEL PER SOURCE (#294 follow-up): the constants and the function that
# picks between them live in labels.py, so the store and the tools cannot
# drift apart again. The names stay importable from here.
from .labels import (UNTRUSTED_PRE, EXCERPT_PRE, EXCERPT_LABEL,  # noqa: E402
                     label_for as _label_for, PAST_CHAT as _PAST_CHAT)


def child_end_note(task_id: int, title: str, status: str,
                   result: str = "") -> str:
    """What a parent is told when a task it started ends.

    "Your child finished" is the sentence this row exists to prevent: a
    failed or killed child is not a finished one, and a parent that reads it
    as finished carries on with work that was never done (the same defect as
    a failed vision step reported as a clean one, one level up the tree).
    The child's id and what it was doing travel with it, so the parent can
    name it in its report.
    """
    what = " ".join((title or "").split())[:80] or "(no title)"
    if status == "done":
        # the result travels with it: a parent that has to go and look the
        # child up cannot use it mid-run (row 37, nested delegation)
        done = " ".join((result or "").split())[:400]
        return (f"#{task_id} '{what}' finished." +
                (f" Result: {done}" if done else ""))
    if status in ("cancelled", "interrupted"):
        return (f"#{task_id} '{what}' was KILLED ({status}), not finished: its "
                "work is NOT done and nothing from it can be relied on.")
    return (f"#{task_id} '{what}' FAILED, not finished: its work is NOT done. "
            + (" ".join((result or "").split())[:200] or "no reason given."))


SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  ts REAL NOT NULL,
  -- the inbound message this row was written for, when there is one: a
  -- retried turn re-enters the same code path, and the id is what tells the
  -- second entry that the row is already there (main 12-16). Old stores get
  -- the column from add_missing_columns on open, which is idempotent - and
  -- the index on it is built after that step, in _migrate, not here.
  msg_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session, id);

CREATE TABLE IF NOT EXISTS history_archive (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  ts REAL NOT NULL,
  origin_id INTEGER             -- messages.id before this row was archived
);
CREATE INDEX IF NOT EXISTS idx_archive_session ON history_archive(session, id);

CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  created REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS session_trash (
  id TEXT PRIMARY KEY,
  title TEXT,
  rows_json TEXT NOT NULL,
  deleted REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  day TEXT NOT NULL,
  text TEXT NOT NULL,
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_daily_day ON daily_notes(day);

-- A ROLLUP IS NOT A FACT (main 12-17, row 111). A day summary lives here
-- and never in `memory`: recall ranks facts, and a summary sitting among
-- them would be recalled as one. source_ids and input_hash are what make a
-- rollup checkable and reversible - "what did he actually say" is one join
-- away, and a fold built from a day that changed underneath it is refused
-- rather than written. Nothing here ever deletes or rewrites a day.
CREATE TABLE IF NOT EXISTS memory_periods (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,                 -- day (week/month/year later)
  key TEXT NOT NULL,                  -- YYYY-MM-DD
  body TEXT NOT NULL,
  source_ids TEXT NOT NULL,           -- json list of the message ids it read
  input_hash TEXT NOT NULL,           -- hash of those rows as they read
  tokens INTEGER NOT NULL DEFAULT 0,  -- what the fold cost, from usage
  model TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL
);
-- a unique INDEX, not a table-level UNIQUE(...) constraint: the adoption
-- pass in migrations._schema_columns reads every line inside a CREATE TABLE
-- as a column and only skips a bare PRIMARY/FOREIGN/UNIQUE/CHECK keyword, so
-- "UNIQUE(kind, key)" there is read as a column named "UNIQUE(kind," and the
-- ALTER TABLE it builds is a syntax error (12-17).
CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_periods
  ON memory_periods(kind, key);

CREATE TABLE IF NOT EXISTS pending_work (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  msg_id INTEGER,
  created REAL NOT NULL,
  tries INTEGER NOT NULL DEFAULT 0,
  next_at REAL NOT NULL DEFAULT 0,
  lease_until REAL NOT NULL DEFAULT 0,
  last_error TEXT,
  status TEXT NOT NULL DEFAULT 'queued'
);

CREATE TABLE IF NOT EXISTS seen_messages (
  message_id INTEGER PRIMARY KEY,
  ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_update_receipts (
  update_id INTEGER PRIMARY KEY,
  ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS person_facts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  person_id INTEGER NOT NULL,
  kind TEXT NOT NULL DEFAULT 'about',
  text TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '',
  ts REAL NOT NULL,
  due REAL NOT NULL DEFAULT 0,   -- a follow-up's date; 0 = not a follow-up
  done REAL NOT NULL DEFAULT 0   -- when it was closed; 0 = still open
);

CREATE TABLE IF NOT EXISTS held_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  text TEXT NOT NULL,
  reply_to INTEGER,
  kind TEXT NOT NULL DEFAULT ''
);

-- WHAT LEFT, AND WHAT IT CAME FROM (main 12-16): every user-facing send keeps
-- the transport's own message id, the row of the words and the turn that
-- produced it, so a reply to that message can be answered from the record
-- instead of read back out of the transcript. Without this row "why did you
-- say that" has nothing to point at.
CREATE TABLE IF NOT EXISTS said (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  mid TEXT,                     -- the transport's message id, when it has one
  row_id INTEGER,               -- messages.id of the line itself
  turn_id INTEGER,              -- turns.id that produced it
  text TEXT NOT NULL,
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_said_mid ON said(mid);

-- ONE ROW PER FILE THAT WENT (main 12-17). A delivered document used to
-- leave nothing a reader could name: the message table held the prose answer,
-- the task row held a path, and a file sent from a lane (a scan, a resend, a
-- photo turned into a document) left nothing durable at all, because the map
-- that tracked it was in memory. This is that record: the name he read on the
-- file, where it sat when it went, and which message carried it. It is a
-- separate table on purpose - a document is not prose, so nothing that reads
-- the conversation for things he was told should pick it up as a sentence.
CREATE TABLE IF NOT EXISTS sent_files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  kind TEXT NOT NULL DEFAULT 'document',  -- document | photo | voice ...
  name TEXT NOT NULL,                     -- the name he read on it
  path TEXT NOT NULL,                     -- where it sat when it went
  mid TEXT,                               -- the transport's id, when it has one
  task_id INTEGER                         -- the job behind it, when known
);
CREATE INDEX IF NOT EXISTS idx_sent_files_ts ON sent_files(ts);

CREATE TABLE IF NOT EXISTS photo_cache (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  path TEXT NOT NULL UNIQUE,        -- where the photo is kept, under photos/
  conversation TEXT NOT NULL,       -- the session it was shown in
  message_id TEXT,                  -- the message it came with, when known
  bytes INTEGER NOT NULL DEFAULT 0,
  added REAL NOT NULL               -- when it was kept
);
CREATE INDEX IF NOT EXISTS idx_photo_cache_conv ON photo_cache(conversation);

CREATE TABLE IF NOT EXISTS delivery (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,                -- when it was first queued
  transport TEXT NOT NULL,         -- telegram | whatsapp
  kind TEXT NOT NULL,              -- text | doc
  summary TEXT NOT NULL,           -- first line, so the row reads
  state TEXT NOT NULL,             -- pending | sent | dead
  attempts INTEGER NOT NULL DEFAULT 0,
  next_at REAL,
  error TEXT NOT NULL DEFAULT '',
  -- WHY IT IS WAITING, AS A VALUE RATHER THAN A PREFIX IN error (main 12-17):
  -- the kind of failure, the wait the platform asked for, and when the last
  -- attempt happened. With these three the moment this row may be tried
  -- again is computed from the row itself, so a restart that lost the
  -- in-memory queue still knows a flood row is not due yet.
  error_kind TEXT NOT NULL DEFAULT '',
  wait_s REAL,
  last_try REAL,
  done_ts REAL,
  -- when he was told the doubt about this row. A doubt is said once, and
  -- "once" has to mean once across restarts, not once per process: the
  -- sentence lives in his chat, and a second copy of it is worse than a
  -- slightly late one (main 12-17).
  told_at REAL,
  -- WHICH attempt may have landed, and what it said (main 12-17): 0 is a
  -- clean send, N means attempt N was in doubt and the words were sent again
  -- after it. A flag could not tell a timeout at the second attempt from a
  -- 500 at the first; these two can. The state stays what it is - a marked
  -- row is not a new state and not a retry of its own - so a reader can tell
  -- a repeat from a clean send without the record lying.
  dup_risk INTEGER NOT NULL DEFAULT 0,
  dup_error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_delivery_state ON delivery(state, id);

CREATE TABLE IF NOT EXISTS skill_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,              -- the skill's name, as it is saved
  source TEXT NOT NULL DEFAULT 'read',  -- read | offered
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_usage_name ON skill_usage(name);
-- RAW TURNS WAITING TO BECOME FACTS (COMPARISON row 17): a row is deleted
-- only when the write succeeded, so a crash or a failed extraction leaves
-- the turn here instead of losing it, and a failure is a state the
-- heartbeat can see rather than a bug found later.
CREATE TABLE IF NOT EXISTS memory_intake (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  msg_id INTEGER,
  text TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  detail TEXT,
  ok INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  origin_msg INTEGER,
  -- how deep in a task tree this row sits: the owner's turn starts depth 1,
  -- a task that task starts is 2, and agent.MAX_TASK_DEPTH is the ceiling
  -- (row 37, 12-16). Existing databases gain the column in migrations.
  depth INTEGER NOT NULL DEFAULT 0,
  -- the task that started this one, or NULL when the owner's turn did.
  -- Temporal's ParentWorkflowID on a row instead of a workflow, read
  -- at temporalio/workflow/_workflow_ops.py, 6f7d092a. A parent cannot
  -- be told its child died without it. Keep a close paren and a
  -- semicolon apart in these comments: migrations._baseline finds each
  -- table with a non-greedy regex that stops at the first of those two
  -- characters together, and a comment holding one truncates the list.
  parent_id INTEGER,
  title TEXT NOT NULL,
  brief TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'running',   -- running | done | failed | cancelled
  files TEXT NOT NULL DEFAULT '[]',
  result TEXT,
  result_kind TEXT NOT NULL DEFAULT 'result',
  created REAL NOT NULL,
  finished REAL,
  delivered INTEGER NOT NULL DEFAULT 0, -- result reached the owner
  ack_sent INTEGER NOT NULL DEFAULT 0   -- the owner was told the task started
);

CREATE TABLE IF NOT EXISTS turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  msg_id INTEGER,            -- the provider's message id, when there is one
  chat TEXT NOT NULL,        -- the chat he sent it from
  text TEXT NOT NULL,        -- his words, as he sent them
  ts REAL NOT NULL,          -- when it arrived
  stage TEXT NOT NULL DEFAULT 'running',  -- running | answered | interrupted
  since_msg INTEGER          -- messages.id when the turn opened
);

CREATE TABLE IF NOT EXISTS task_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL,
  ts REAL NOT NULL,
  kind TEXT NOT NULL,          -- tool | file | error
  name TEXT NOT NULL,
  ok INTEGER NOT NULL DEFAULT 1,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_task_events ON task_events(task_id, id);

CREATE TABLE IF NOT EXISTS memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,        -- fact | preference | project | note | lesson
  status TEXT NOT NULL DEFAULT 'confirmed',  -- confirmed | tentative
  text TEXT NOT NULL,
  ts REAL NOT NULL,
  source TEXT,               -- chat | dream | tool | app | null (legacy)
  last_used REAL,            -- set when recall surfaces the row
  pinned INTEGER NOT NULL DEFAULT 0,  -- pinned rows survive dream curation
  trust TEXT,                -- owner | agent | web (who vouched for it)
  source_message_id INTEGER, -- messages.id the fact came from, if known
  chat_id TEXT,              -- which chat he said it in: tg:<id> | app | chat
  words TEXT,                -- his own words, as he said them
  superseded_by INTEGER,     -- null = live; id of the newer fact; 0 = retired
  valid_to REAL,             -- ts the fact stopped being true (history)
  turn_seq INTEGER,          -- monotonic turn sequence the row was written on
  -- a STANDING fact stays true until something changes it (a debt, a
  -- balance): it keeps full recency in recall and NOTHING else reads this.
  -- Deliberately not `pinned`, which means kept for good - a pinned row is
  -- un-forgettable and excluded from supersede, and a debt must be both
  -- forgettable and correctable (12-19).
  standing INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  kind TEXT NOT NULL,        -- memory | memory_edit | constraint | reminder
                             -- | schedule | reminder_move | schedule_move
  ref_id INTEGER,
  note TEXT,
  undone INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS people (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,        -- one row per person, matched case-insensitively
  relation TEXT,             -- sister, colleague, flatmate...
  notes TEXT,                -- merged short notes, newest appended
  trust TEXT,                -- owner | agent | peer (who vouched for it)
  source TEXT,               -- dream | chat | import
  last_spoke REAL,           -- last time he spoke to or about them
  merged_into INTEGER,       -- the record this one was folded into
  merged_at REAL,            -- when that merge happened
  tg_chat_id INTEGER,        -- how to reach them on Telegram, when known
  wa_phone TEXT,             -- how to reach them on WhatsApp, when known
  created REAL NOT NULL,
  updated REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_people_name
  ON people(name COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS outbound (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  person_id INTEGER,
  name TEXT NOT NULL DEFAULT '',
  channel TEXT NOT NULL DEFAULT '',
  address TEXT,                        -- where it went (chat id, address)
  words TEXT NOT NULL,                 -- the exact words he approved
  added TEXT,                          -- what Stick had to add, verbatim
  status TEXT NOT NULL,                -- sent | accepted | queued | denied | failed
  error TEXT,                          -- why a failed send failed
  card_id TEXT,
  message_id TEXT,
  ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS groups (
  chat_id INTEGER PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 0,
  triggers TEXT NOT NULL DEFAULT '',   -- user ids he let trigger it
  act_granted TEXT NOT NULL DEFAULT '',  -- user ids he let change state here
  invited_by INTEGER,                  -- who added the bot to this group
  invited_by_name TEXT NOT NULL DEFAULT '',
  owner_present INTEGER NOT NULL DEFAULT 0,  -- he added it, or he spoke here
  told_at REAL,                        -- when he was told about it
  voice_replies INTEGER NOT NULL DEFAULT 0,  -- answer a group in voice
  left_at REAL,                        -- when it was removed
  first_seen REAL,                     -- the first message it saw here
  last_seen REAL,                      -- the last one
  created REAL NOT NULL,
  updated REAL
);

CREATE TABLE IF NOT EXISTS group_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL,
  message_id INTEGER,
  from_id INTEGER,
  from_name TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL,
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_group_log_chat ON group_log(chat_id, ts);

CREATE TABLE IF NOT EXISTS presence (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS group_memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL,
  text TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '',
  from_id INTEGER,                     -- who said it
  from_name TEXT NOT NULL DEFAULT '',
  message_id INTEGER,                  -- the message it came from
  ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS vault_pages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,        -- people | projects | orgs | ...
  slug TEXT NOT NULL,
  title TEXT,
  rev INTEGER,               -- file revision (mtime ns) at index time
  updated REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_vault_pages
  ON vault_pages(kind, slug);

CREATE TABLE IF NOT EXISTS summary_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session TEXT NOT NULL,
  text TEXT NOT NULL,
  upto INTEGER NOT NULL,     -- messages.id the summary covers up to
  ts REAL NOT NULL,
  kind TEXT                  -- roll | rebuild | restore
);
CREATE INDEX IF NOT EXISTS idx_sumver ON summary_versions(session, id);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(text, content='memory', content_rowid='id');
-- the derived search index (memory rebuild step 5): pages, facts and
-- raw messages, porter-stemmed; rebuilt from source any time
CREATE VIRTUAL TABLE IF NOT EXISTS vault_fts USING fts5(source, ref, text, tokenize='porter');
-- the document index (row 78): every chunk of every file he sent, with the
-- page it came from, in the same store and the same rebuild path as the rest
-- of the search index rather than a second index that can drift (12-16)
CREATE TABLE IF NOT EXISTS document_chunks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document TEXT NOT NULL,    -- the name he knows it by
  path TEXT NOT NULL,        -- where it was read from
  page INTEGER NOT NULL,     -- 1-based; 1 for anything with no pages
  idx INTEGER NOT NULL,      -- chunk number within the document
  text TEXT NOT NULL,
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_doc_chunks ON document_chunks(document, idx);
CREATE VIRTUAL TABLE IF NOT EXISTS document_fts USING fts5(
  text, content='document_chunks', content_rowid='id', tokenize='porter');

CREATE TABLE IF NOT EXISTS task_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL,
  text TEXT NOT NULL,
  ts REAL NOT NULL,
  consumed INTEGER NOT NULL DEFAULT 0,
  -- who is speaking, and the loop words each one differently (row 37):
  -- 'owner' the owner steering a running task; 'child' a task it started
  -- reporting its own end; 'stop' a request that this run wind up after the
  -- step it is on, which is what request_cancel sends. Three kinds, not two:
  -- "update from the owner" for a dead child would be the same defect as a
  -- dead child reading as a finished one.
  kind TEXT NOT NULL DEFAULT 'owner'
);

CREATE TABLE IF NOT EXISTS commitments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  due REAL,                  -- epoch seconds, null = no date
  source_message_id INTEGER, -- app history id the promise came from
  status TEXT NOT NULL DEFAULT 'open',  -- open | done | cancelled
  created_at REAL NOT NULL,
  origin TEXT                -- chat | dream | tool | app
);
CREATE INDEX IF NOT EXISTS idx_commit_status ON commitments(status, due);

-- A DECISION HE MADE IS A LEDGER ENTRY (VISION rule 44): what was decided,
-- why, when, and the message it came from. A later decision on the same
-- subject supersedes it; the old row is kept, never deleted (the Hermes
-- curator ledger's append-only shape, MIT, reimplemented).
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  decision TEXT NOT NULL,
  why TEXT,
  about TEXT,                -- the subject, in a word or two, for supersede
  made_at REAL NOT NULL,
  source_message_id INTEGER,
  task_id INTEGER,
  superseded_by INTEGER,
  origin TEXT                -- chat | card
);
CREATE INDEX IF NOT EXISTS idx_decisions_about ON decisions(about);

CREATE TABLE IF NOT EXISTS constraints (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  origin TEXT NOT NULL DEFAULT 'owner',   -- owner | tool
  created_at REAL NOT NULL,
  active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS imports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL DEFAULT 'whatsapp',
  name TEXT,
  owner_name TEXT,
  status TEXT NOT NULL,       -- staged | running | paused | interrupted | done | cancelled | failed
  total INTEGER NOT NULL DEFAULT 0,
  cursor INTEGER NOT NULL DEFAULT 0,   -- messages processed (by idx)
  facts INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  date_order TEXT,
  order_certain INTEGER NOT NULL DEFAULT 1,
  tz TEXT NOT NULL DEFAULT '',
  receipt TEXT,
  first_ts REAL, last_ts REAL,
  created REAL NOT NULL, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS import_msgs (
  import_id INTEGER NOT NULL,
  idx INTEGER NOT NULL,
  ts REAL,
  sender TEXT NOT NULL,
  text TEXT NOT NULL,
  raw_date TEXT,              -- "a,b,c|time|ampm" so a date order can be redone
  h TEXT,                     -- content hash, for dedupe across imports
  PRIMARY KEY (import_id, idx)
);
CREATE TABLE IF NOT EXISTS import_seen (h TEXT PRIMARY KEY);

CREATE TABLE IF NOT EXISTS rules (
  action_key TEXT PRIMARY KEY,   -- e.g. "shell:git push" -> standing approval
  granted REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_jobs (
  name TEXT PRIMARY KEY,
  interval_s REAL,              -- recurring interval; NULL when cron set
  cron TEXT,                    -- 5-field cron expression
  grace_s REAL NOT NULL DEFAULT 3600,
  last_run REAL,
  payload TEXT                  -- json, job-defined scratch
);

CREATE TABLE IF NOT EXISTS schedules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  every_seconds INTEGER,          -- recurring interval, NULL for one-shot
  next_due REAL NOT NULL,         -- next_run_at
  last_run_at REAL,
  last_status TEXT,               -- ok / error from the latest fire
  delete_after_run INTEGER NOT NULL DEFAULT 0,
  cron TEXT,                      -- 5-field cron expr when kind=cron
  text TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  creator TEXT NOT NULL DEFAULT 'owner',  -- 'owner' or 'task:<id>'
  time_from TEXT NOT NULL DEFAULT 'model', -- whose clock phrase: owner or model
  full_tools INTEGER NOT NULL DEFAULT 0,  -- 1: scheduled worker keeps shell/phone
  fires_today INTEGER NOT NULL DEFAULT 0, -- per-day fire cap bookkeeping
  fires_day TEXT NOT NULL DEFAULT '',
  fired_pending INTEGER NOT NULL DEFAULT 0, -- one-shot fired, run not done
  precheck TEXT NOT NULL DEFAULT '',  -- shell gate: no output = skip the run
  deliver TEXT NOT NULL DEFAULT 'chat' -- chat, or silent (history only)
);

CREATE TABLE IF NOT EXISTS schedule_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  schedule_id INTEGER NOT NULL,
  ts REAL NOT NULL,
  status TEXT NOT NULL,
  ms INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT ''
);

-- SCHEDULE INCIDENTS (row 41, ported from Hermes cron/incidents.py): a
-- failed run's durable record, separate from schedule_runs because those are
-- pruned (50 per job, 500 overall) and a postmortem needs the one that
-- happened last month. One row per (job, error signature): the same failure
-- refreshes it, a changed error mints a new one, a good run resolves the open
-- ones, and a repeat of a resolved failure re-opens it so he is told once more.
CREATE TABLE IF NOT EXISTS schedule_incidents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  schedule_id INTEGER NOT NULL,
  sig TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'detected',   -- detected | resolved | closed
  failure_type TEXT NOT NULL DEFAULT 'unknown',
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  count INTEGER NOT NULL DEFAULT 1,
  acked REAL,
  closed REAL,
  error TEXT NOT NULL DEFAULT ''
);
-- a unique INDEX, not a table-level UNIQUE(...): the adoption pass reads
-- every line inside a CREATE TABLE as a column (tests/test_schema_columns_are_real.py)
CREATE UNIQUE INDEX IF NOT EXISTS idx_sched_incident
  ON schedule_incidents(schedule_id, sig);
CREATE INDEX IF NOT EXISTS idx_sched_incident_state
  ON schedule_incidents(state);

CREATE TABLE IF NOT EXISTS kv (
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage (
  day TEXT NOT NULL,
  provider TEXT NOT NULL,
  task_id INTEGER NOT NULL DEFAULT 0,
  owner INTEGER NOT NULL DEFAULT 1,
  calls INTEGER NOT NULL DEFAULT 0,
  prompt INTEGER NOT NULL DEFAULT 0,
  completion INTEGER NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0,
  unpriced INTEGER NOT NULL DEFAULT 0,
  estimated INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, provider, task_id, owner)
);

-- A RECIPE IS A JOB HE TAUGHT ONCE AND RUNS BY NAME (row 80-130). A
-- schedule freezes its prompt at creation and a skill is procedure text the
-- model reads; neither is a named, ordered list of steps that RUNS. The steps
-- are stored as JSON: [{"tool": "...", "args": {...}}, ...], with the
-- argument spec beside them.
CREATE TABLE IF NOT EXISTS recipes (
  name TEXT PRIMARY KEY,
  argument TEXT NOT NULL DEFAULT '',
  steps TEXT NOT NULL,
  created REAL NOT NULL,
  updated REAL NOT NULL,
  uses INTEGER NOT NULL DEFAULT 0,
  last_status TEXT NOT NULL DEFAULT ''
);

-- ONE ROW PER RUN, AND ONE PER STEP INSIDE IT. A run that fails says which
-- step and why, because "it did not work" is not something he can act on.
CREATE TABLE IF NOT EXISTS recipe_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  argument TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL,
  started REAL NOT NULL,
  ended REAL,
  error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS recipe_run_steps (
  run_id INTEGER NOT NULL,
  idx INTEGER NOT NULL,
  tool TEXT NOT NULL,
  args TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL,
  output TEXT NOT NULL DEFAULT '',
  started REAL NOT NULL,
  ended REAL,
  PRIMARY KEY (run_id, idx)
);

CREATE TABLE IF NOT EXISTS reminders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  due REAL NOT NULL,
  msg_id INTEGER,
  text TEXT NOT NULL,
  fired INTEGER NOT NULL DEFAULT 0,
  attempts INTEGER NOT NULL DEFAULT 0,
  last_try REAL NOT NULL DEFAULT 0
);

-- A line he checks off. Deliberately NOT a task: no brief, no worker, no
-- result, no delivery row. It becomes work only when he promotes it, and
-- promotion is one-way - the todo keeps the task_id so it can never show in
-- both the todo list and the board at once (12-16).
CREATE TABLE IF NOT EXISTS todos (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  done INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL,
  done_at REAL,
  task_id INTEGER,                -- set when it was promoted into a task
  project_id INTEGER,             -- reserved for projects; unused today
  -- low | med | high, defaulting to med (COMPARISON row 121, ported from
  -- Iva agent/tools/tasks.ts: their Task carries priority and every add
  -- without one gets "med"). Our todos ordered by what is due; a line he
  -- said was urgent had no way to say so.
  priority TEXT NOT NULL DEFAULT 'med'
);

-- A name with todos filed under it. todos.project_id was reserved from the
-- start and is used now: a line he checks off belongs to a project when he
-- says so. A project is a name and what is under it - no worker, no schedule,
-- no state of its own, so it cannot disagree with the work (12-16).
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  created REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS watches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  action TEXT,
  url TEXT NOT NULL,
  mode TEXT NOT NULL,             -- changed | contains | condition | topic
  pattern TEXT,                   -- substring for mode=contains
  state TEXT,                     -- last content hash, or "1" once contains matched
  failures INTEGER NOT NULL DEFAULT 0,
  every_seconds INTEGER NOT NULL,
  next_due REAL NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  cooldown_seconds INTEGER NOT NULL DEFAULT 0,
  last_fired REAL NOT NULL DEFAULT 0,
  fire_each INTEGER NOT NULL DEFAULT 0,
  kind TEXT NOT NULL DEFAULT 'url',   -- url | topic
  topic TEXT,                     -- the search words, for kind=topic
  last_text TEXT,                 -- the text the last hash was taken from, so
                                  -- a change can say WHAT changed
  last_status INTEGER NOT NULL DEFAULT 0,
  ignore_text TEXT,               -- phrases whose lines are skipped, ';'-joined
  focus_text TEXT,                -- only the lines around this phrase count
  created REAL NOT NULL DEFAULT 0 -- when the watch was armed, so one that
                                  -- never fires can still end (12-19)
);
-- AN OUTCOME CARRIES THE REQUEST IT CAME FROM (12-19, #313). A new table
-- beside the task rather than a column on it: the ruled option A, so the close
-- rule that the ledger fence protects is untouched. Nothing reads this yet;
-- the PR that needs it reads it.
CREATE TABLE IF NOT EXISTS outcomes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request TEXT NOT NULL,          -- his words, the ask this work answers
  origin_msg INTEGER,             -- the message row the request came from
  task_id INTEGER,                -- the part created for that request
  status TEXT NOT NULL DEFAULT 'open',   -- open | met | dropped
  created REAL NOT NULL DEFAULT 0,
  closed REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS search_cache (
    qkey TEXT PRIMARY KEY,
    ts REAL,
    body TEXT
);
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY,                 -- ap-<task id>
  task INTEGER,
  card TEXT NOT NULL,                  -- the card as the app renders it
  status TEXT NOT NULL DEFAULT 'pending',  -- pending|approved|denied|timeout|cancelled|superseded
  choice TEXT,                         -- once|session|always|deny
  reason TEXT,
  created REAL NOT NULL,
  answered REAL
);
"""


def _in_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


#: a statement that changes the database. The connection counts a failure of one
#: of these as a store that cannot be written (main 12-17), so every writer in
#: every module is covered by one rule instead of by 196 try/except blocks.
_IS_WRITE = re.compile(r"(?is)^\s*(?:insert|update|delete|replace|create|drop"
                       r"|alter|vacuum|pragma\s+\w+\s*=)")


# A DATE THE COMPOSER WROTE IS THE SAME DATE HE SAID (12-19). stated_not_stored
# compared his words against the stored row as plain text, and the composer
# stores "3 march" as "Wednesday 3 Mar 2027" - so a fact the store held read as
# missing and he was told "I did not keep what you told me about 'the boiler
# service is on 3 march'". That is the opposite lie to the one the check exists
# for, on the sentence he actually hears: a dropped fact he can restate, but a
# fact that is there and called lost teaches him the store cannot be trusted,
# and he restates it into a duplicate.
#
# So both sides are normalised before they are compared: month names to their
# three letters, weekdays to theirs, ordinals to their number. A value whose
# normalised form is still not a substring is then asked of its parts, because
# the composer also REORDERS the words around the date - "3 march" is stored as
# "Wednesday 3 Mar 2027" - so a date is held when one row carries both its
# number and its month. That is deliberately generous about where the parts
# sit: the failure being replaced is a false "I did not keep it", and a real
# miss is still a value whose number or month is in no row at all.
_MONTH_LONG_TO_3 = {
    "january": "jan", "february": "feb", "march": "mar", "april": "apr",
    "may": "may", "june": "jun", "july": "jul", "august": "aug",
    "september": "sep", "sept": "sep", "october": "oct",
    "november": "nov", "december": "dec"}
_WEEKDAY_LONG_TO_3 = {
    "monday": "mon", "tuesday": "tue", "wednesday": "wed",
    "thursday": "thu", "friday": "fri", "saturday": "sat",
    "sunday": "sun"}
_SHORT_MONTHS = frozenset(_MONTH_LONG_TO_3.values())
_ORDINAL_WORD = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.I)


def stated_norm(value: str) -> str:
    """One spelling for a stated value and for the row that holds it."""
    out = _ORDINAL_WORD.sub(r"\1", str(value or "").lower())
    for long, short in _MONTH_LONG_TO_3.items():
        out = re.sub(r"\b%s\b" % long, short, out)
    for long, short in _WEEKDAY_LONG_TO_3.items():
        out = re.sub(r"\b%s\b" % long, short, out)
    return " ".join(out.split())


def stated_held(value: str, norm_rows: list, hay: str) -> bool:
    """Does any live row hold this stated value, in the store's own spelling?"""
    want = stated_norm(value)
    if not want:
        return True
    if want in hay:
        return True
    parts = want.split()
    months = [p for p in parts if p in _SHORT_MONTHS]
    nums = [p for p in parts if p.isdigit()]
    if months and nums:
        return any(all(m in row for m in months)
                   and all(n in row for n in nums) for row in norm_rows)
    return False




# words that say a question is about deciding, not what it is about
_DECISION_NOISE = frozenset((
    "what", "did", "decide", "decided", "decision", "decisions", "about",
    "the", "and", "for", "with", "was", "were", "have", "had", "our", "you",
    "your", "his", "her", "they", "that", "this", "which", "when", "why",
    "how", "who", "go", "going", "went", "with", "settle", "settled",
    "choose", "chose", "chosen", "pick", "picked", "on",
))

class StoreUnreadable(RuntimeError):
    """A read that failed because the store is broken, not because it is empty.

    THE DIFFERENCE IS THE WHOLE POINT (a broken index must not read as "nothing
    there"). A query that raises "no such table" means this store predates the
    feature, and the empty answer is the truth. Any other OperationalError - a
    malformed image, an I/O error, a corrupt FTS index - means the answer is
    unknown, and an empty list turns "I could not look" into "I do not know",
    which the agent then tells him about a fact it holds.
    """

    def __init__(self, what: str, err: Exception):
        super().__init__(f"{what} could not be read: "
                         f"{type(err).__name__}: {err}")
        self.what = what


#: An OperationalError that says the schema this code expects is not there.
#: That is an older store, not a broken one, and the empty answer is honest.
_SCHEMA_ABSENT = ("no such table", "no such column", "no such module",
                  "no such function", "no such index")


def schema_absent(err: Exception) -> bool:
    """Whether this OperationalError means an older store rather than a broken
    one: the table or module this build expects is not there, so "nothing" is
    the honest answer and no reader should call it unreadable."""
    msg = str(err).lower()
    return any(m in msg for m in _SCHEMA_ABSENT)


def _schema_absent(err: Exception, what: str, empty):
    """The empty answer for a missing schema, a StoreUnreadable for anything
    else. One call, so every reader answers the same way."""
    if schema_absent(err):
        return empty
    raise StoreUnreadable(what, err) from err

class StoreOrphaned(RuntimeError):
    """A write that did not reach the files other processes read.

    Raised instead of returning. A store whose -wal or -shm was removed under
    it accepts every write into the inode it still holds, reports success, and
    leaves the data where nobody else can open it (live 12-18: the box kept
    writing into a deleted stick.db-wal for under thirty minutes and health
    could only say "restart it"). A write that cannot be made durable is a
    failure the caller must see, so this is an exception and not a return
    value."""


class MemoryWriteFailed(RuntimeError):
    """A memory write that did not land the way it was reported.

    Two shapes, and `saved` says which one the caller is looking at:

    - saved=False: nothing is in memory. The row and its index entry are one
      write, and a row whose index entry failed would be stored and
      unfindable, so the transaction is rolled back rather than left for the
      next commit to land.
    - saved=True: the new row is committed and the row it replaces is still
      live, so his old fact and his new one both read as true.

    Raised instead of returning None, because None already means "deduped, or
    a group turn, or a decision not to store" - a caller that reads it as
    "nothing to do" is exactly how a failed write turns into "Noted"."""

    def __init__(self, msg, saved=False):
        super().__init__(msg)
        self.saved = bool(saved)


class _GuardedDB:
    """Thread-safe wrapper around the sqlite3 connection (idea: Hermes's
    hermes_state_loop_guard). One lock serializes all access so async
    code can move DB work off the event loop with asyncio.to_thread.
    With store.loop_guard on (debug), any execute made ON the event loop
    is recorded in store.loop_warnings instead of silently blocking it,
    so tests catch regressions: warn mode, never a hard failure."""

    def __init__(self, raw, store):
        self._raw = raw
        self._store = store
        self._lock = threading.RLock()  # reentrant: a `with db:`
        # transaction block holds it across its own executes
        self.row_factory = None

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def execute(self, sql, *args):
        self._store._reconnect_if_owed()
        if self._store.loop_guard and _in_event_loop():
            self._store.loop_warnings.append(
                " ".join(str(sql).split())[:80])
        with self._lock:
            try:
                cur = self._raw.execute(sql, *args)
            except Exception as e:      # noqa: BLE001 - counted, then re-raised
                if _IS_WRITE.match(str(sql).lstrip()):
                    self._store._write_failed(e)
                raise
        if _IS_WRITE.match(str(sql).lstrip()):
            self._store._write_touched = True
            # WHAT THIS TRANSACTION WROTE, so a commit that turns out to have
            # gone into a deleted file can be replayed onto the files that are
            # there (live 12-18)
            self._store._note_write(sql, args)
        return cur

    def executemany(self, sql, *args):
        self._store._reconnect_if_owed()
        if self._store.loop_guard and _in_event_loop():
            self._store.loop_warnings.append(
                " ".join(str(sql).split())[:80])
        with self._lock:
            return self._raw.executemany(sql, *args)

    def hold(self) -> None:
        """Defer every commit until unhold(): the block owns the transaction
        (12-19). One write and the retires that belong to it either land
        together or not at all."""
        self._hold = getattr(self, "_hold", 0) + 1

    def unhold(self) -> None:
        self._hold = max(0, getattr(self, "_hold", 0) - 1)

    def commit(self):
        if getattr(self, "_hold", 0):
            # the held block commits once, on its own exit: a commit here
            # would land half of a pair the block is holding together
            return None
        self._store._reconnect_if_owed()
        with self._lock:
            try:
                out = self._raw.commit()
            except Exception as e:      # noqa: BLE001 - counted, then re-raised
                self._store._write_failed(e)
                raise
        # A COMMIT IS NOT DONE UNTIL THE DATA IS IN THE FILE OTHERS READ
        # (live 12-18). _settle reconnects and replays when it is not, and
        # raises when it cannot, so a write into a deleted file is never
        # reported as saved.
        self._store._settle()
        return out

    def rollback(self):
        with self._lock:
            out = self._raw.rollback()
        self._store._forget_writes()
        return out

    def __enter__(self):
        # one guarded transaction: the lock is held for the whole block
        # so the raw connection's commit/rollback on exit is atomic
        # against every other access too
        self._lock.acquire()
        self._raw.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        committed = False
        try:
            self._raw.__exit__(exc_type, exc, tb)
            committed = exc_type is None
        finally:
            self._lock.release()
            if not committed:
                self._store._forget_writes()
        if committed:
            # the same rule as commit(): a `with db:` block is a commit, and a
            # commit that went into a deleted file is not a success
            self._store._settle()
        return False


# a ref the FTS5 tokenizer turns into at least one token: unicode61 splits on
# everything that is not a letter or a number, the underscore included, so a
# ref without one of those has nothing a MATCH can find (12-19)
_FTS_WORD = re.compile(r"[^\W_]")


_FACT_FILLER = frozenset(
    "is are was were be been my his her its their our your the a an that "
    "this it to of please remember rememberer note so just".split())


# Turn order, not arrival order. Message ids are negated millisecond
# timestamps, so a genuinely later message is numerically smaller and every
# real correction read as out of order. The sequence is assigned when a turn
# starts and inherited by anything that turn spawns, so a write that lands
# late still carries the turn it belongs to.
TURN_SEQ = contextvars.ContextVar("stick_turn_seq", default=0)


_SUBJECT_STOP = frozenset(
    "the a an my our your his her its their this that these those is are "
    "was were be been on at in to of for and or but it me you i we they he "
    "she please just so about from with".split())


def subject_key(text: str) -> str:
    """One spelling of a subject, wherever a comparator keys on it: the
    article, the first-person possessive, case, punctuation, a plural and a
    month spelling never make two spellings of one thing look different
    ("my delhi flight" and "the delhi flight" are one subject, and treating
    them as two left two contradictory rows live). One function, so a
    comparator added later cannot key on the raw sentence again."""
    # a possessive is a spelling of the noun, not a word: "the board's
    # meeting" and "board meeting" are one subject
    t = re.sub(r"['\u2019]s\b", "", (text or "").lower())
    words = [w for w in _fact_norm(t).split() if w not in _SUBJECT_STOP]
    out = []
    for w in words:
        w = _key_token(w)
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return " ".join(out)


def _fact_norm(text: str) -> str:
    """Plain lowercase alnum shape of a fact, filler kept, spellings joined.

    A restatement differs from the original in how it is WRITTEN more often
    than in what it says (COMPARISON row 15): "2 pm" against "2pm", "rs
    40000" against "40000 rupees", "64k" against "64000". Those are joined
    here, before any comparison, so the two shapes are the same shape."""
    t = (text or "").lower()
    t = t.replace("\u20b9", " rupees ").replace("\u20ac", " rupees ")
    t = re.sub(r"(\d)\s*(am|pm)\b", r"\1\2", t)      # 2 pm -> 2pm
    t = re.sub(r"\brs\.?\b|\binr\b", "rupees", t)
    # A GROUPING COMMA IS PART OF HOW A NUMBER IS WRITTEN (12-19, row 15):
    # "25,000" fell apart into "25 000" at the punctuation strip below, so it
    # never met "25k" or "25000" and his repeat retired his own row as if the
    # amount had changed. Only well-formed groupings are joined - western
    # threes or the Indian lakh shape - so a list like "12,13" is left alone.
    t = re.sub(r"\b\d{1,3}(?:,\d{3})+\b|\b\d{1,2}(?:,\d{2})+,\d{3}\b",
               lambda m: m.group(0).replace(",", ""), t)

    def _scale(m):
        try:
            return str(int(float(m.group(1)) * {"k": 1000, "lakh": 100000,
                                                "lakhs": 100000,
                                                "cr": 10000000,
                                                "crore": 10000000}[
                                                    m.group(2)]))
        except (TypeError, ValueError):
            return m.group(0)
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s?(k|lakhs?|crores?|cr)\b", _scale, t)
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", t).split())


_MONTHS = {m[:3]: m for m in (
    "january february march april may june july august september "
    "october november december").split()}
_MONTHS["sept"] = "september"
# A LINE IS HEADED BY A PERSON OR A THING. Months, weekdays and the words a
# date is made of name no subject, so two rows that share only one of them
# are not about one thing and are served as they are.
_WEEKDAYS = {"monday", "tuesday", "wednesday", "thursday", "friday",
             "saturday", "sunday"}
_NOT_A_SUBJECT = set(_MONTHS.values()) | set(_MONTHS) | _WEEKDAYS \
    | {w[:3] for w in _WEEKDAYS} | {"today", "tomorrow", "tonight",
                                    "yesterday", "morning", "evening",
                                    "afternoon", "week", "month", "year",
                                    "next", "last", "this", "am", "pm"}


# A capitalised word that can stand for a person or a subject. A hyphenated
# name is one token: \b[A-Z][a-z]{2,}\b read "E-Cell" as the person "Cell",
# so the person hop pulled every fact LIKE '%Cell%' ("my cell phone ...") and
# the merge headed two E-Cell facts "Cell: ..." (12-19). The tail of a
# hyphenated word and the head of "Tata-Motors" are not names; "Ravi-ji"
# still reads as Ravi, since a lowercase suffix is an honorific, not a name.
_NAME_WORD = re.compile(r"(?<![\w-])[A-Z][a-z]{2,}(?!\w|-[A-Za-z]*[A-Z])")
# the kind-word of an organisation is never a person, even standing alone:
# "the Anti-Ragging Cell" and "the Placement Cell" are not one person "Cell"
_ORG_WORD = frozenset("""Cell Club Society Committee Council Team Department
Dept College Institute University School Company Ltd Inc Group Board
Association Foundation Office Ministry Chapter Forum""".split())


def _name_words(text: str) -> list:
    """The capitalised words in text that may name a person or a subject."""
    return [w for w in _NAME_WORD.findall(text) if w not in _ORG_WORD]


def _is_date_word(word: str) -> bool:
    """Whether a capitalised word is a date or a time rather than a thing."""
    return str(word or "").strip().lower().rstrip(".") in _NOT_A_SUBJECT


_KEY_DROP = _FACT_FILLER | {"on", "per", "approx"}
_CURRENCY = {"rs", "inr", "rupee", "rupees", "rupee's"}


def _key_token(w: str) -> str:
    """One word in canonical shape: 22nd -> 22, dec -> december, per and
    on dropped by the caller, rupee spellings joined (dogfood K2: the
    same fact in two messages differed only in these)."""
    m = re.fullmatch(r"(\d{1,2})(st|nd|rd|th)", w)
    if m:
        return m.group(1)
    if w in _MONTHS:
        return _MONTHS[w]
    if w in _CURRENCY:
        return "rupees"
    return _SPELLING.get(w, w)


# ONE WORD, TWO SPELLINGS (12-19, row 15): "my favourite colour is blue" and
# "my favorite color is blue" were two live rows, and so were "25000 a month"
# and "monthly rent ... 25000" - the period said as an adjective. Both are how
# a word is written, not what is said. Kept to words a fact actually carries;
# grow it from real misses, never wholesale.
_SPELLING = {
    "favourite": "favorite", "favourites": "favorites", "colour": "color",
    "colours": "colors", "centre": "center", "theatre": "theater",
    "neighbour": "neighbor", "neighbours": "neighbors", "flavour": "flavor",
    "programme": "program", "licence": "license", "grey": "gray",
    "jewellery": "jewelry", "cheque": "check", "organisation":
    "organization", "apologise": "apologize", "realise": "realize",
    "monthly": "month", "yearly": "year", "annual": "year",
    "annually": "year", "annum": "year", "weekly": "week",
}


_IMPERATIVE_CUE_S = re.compile(
    r"(?i)^(?:the\s+|my\s+|a\s+|an\s+)?(?:please\s+)?"
    r"(?:also\s+|and\s+|oh\s+|btw,?\s+)?"
    r"(?:remember|note|save|keep in mind|don'?t forget|do not forget)"
    r"\b\s*(?:that\s+)?")


# A CORRECTION'S INSTRUCTION IS NOT THE FACT EITHER (12-19, #51). "update
# that: mom's flight is now 9pm" was stored with the cue still on the front,
# so every later recall showed him the instruction instead of the fact. Only
# the forms that name what to update are cues: "update the plumber is coming
# monday" is a sentence that happens to start with the same word, and it is
# left alone.
_CORRECTION_CUE_S = re.compile(
    r"(?i)^(?:ok(?:ay)?\s*,?\s*)?"
    r"(?:update\s+(?:that|this|it|the\s+fact)\b\s*[:,]?\s*"
    r"|correction\b\s*[:,]?\s*"
    r"|correct\s+that\b\s*[:,]?\s*"
    r"|actually\b\s*[:,]?\s*)")


def strip_imperative(text: str) -> str:
    """The cue words are his request to remember, never part of the fact.
    Applied in the store so every writer is covered, not only the one
    composer that was fixed first (live 12-11: "the remember my delhi
    flight is on ..." survived three separate fixes in the agent).

    A SINGLE LETTER AFTER THE CUE IS A LABEL, NOT A SENTENCE (live 12-16):
    "note a is filed" is a note called a, and stripping the cue stored it
    as "a is filed" - the subject gone before any comparator saw it. The
    cue stays when what follows it is one letter; "note the plumber comes
    monday" still loses its cue, because nothing there is a label.

    A CORRECTION CARRIES A CUE TOO (12-19, #51): "update that:",
    "correction:", "correct that:" and a leading "actually," are the same
    kind of instruction as "remember", and the same door drops them, so a
    fact saved from a correction reads back as the fact."""
    t = (text or "").strip()
    for cue in (_IMPERATIVE_CUE_S, _CORRECTION_CUE_S):
        for _ in range(3):
            m = cue.match(t)
            if not m:
                break
            rest = t[m.end():].strip()
            if re.match(r"[a-z]\b", rest or ""):
                break
            if rest == t:
                break
            t = rest
    return t


# "speaker" is the extractor talking about him; "Owner" and "user" are
# names in his own data and are left alone
_THIRD_PERSON_LEAD_S = (
    (re.compile(r"(?i)^(?:the\s+)?speaker\s+has\b"), "I have"),
    (re.compile(r"(?i)^(?:the\s+)?speaker\s+is\b"), "I am"),
    (re.compile(r"(?i)^(?:the\s+)?speaker'?s\b"), "my"),
    (re.compile(r"(?i)^(?:the\s+)?speaker\b"), "I"),
)


def first_person_fact(text: str) -> str:
    """A row about him never talks about him in the third person."""
    t = (text or "").strip()
    for pat, rep in _THIRD_PERSON_LEAD_S:
        if pat.search(t):
            return pat.sub(rep, t, count=1)
    return t


def _currency_only_diff(ns: set, rs: set) -> bool:
    """Whether two keys differ by nothing but an unstated currency word.

    Both sides carry the same numbers, and the only token one side has and
    the other lacks is a currency word. "the deposit is 20000" and "the
    deposit is rs 20000" are one fact written twice; "the deposit is 20000
    rupees" against "... 20000 dollars" is two facts, and the key turns
    every rupee spelling into one token, so that pair still differs by a
    word this function refuses."""
    diff = ns ^ rs
    if not diff or diff - _CURRENCY:
        return False
    nums = sorted(t for t in ns if any(c.isdigit() for c in t))
    return bool(nums) and nums == sorted(
        t for t in rs if any(c.isdigit() for c in t))


def _fact_key(text: str) -> str:
    """Entity+value shape of a fact: lowercase alnum tokens, copulas and
    filler dropped, dates, months and currency words canonical, so
    wording variants of one fact compare equal.

    AN ARTICLE IS ONLY AN ARTICLE WHEN A NOUN FOLLOWS IT (live 12-16): in
    "note a is filed" nothing follows the "a" but a copula, so it labels
    the note instead of introducing one. Dropped like any other article it
    left the key "filed", which sits inside the second note's "b filed",
    and the write-side dedupe read that as one fact worded with more
    detail - so "note b is filed" retired "note a is filed"."""
    words = _fact_norm(text).split()
    out = []
    for i, w in enumerate(words):
        if w in _KEY_DROP:
            if w in ("a", "an", "the") and (
                    i + 1 == len(words) or words[i + 1] in _KEY_DROP):
                out.append(_key_token(w))
            continue
        out.append(_key_token(w))
    # A NAME IS SAID THREE WAYS (12-19, row 15): "my wife's name is Meera",
    # "my wife is called Meera" and "my dog is named Bruno" are one fact each
    # way round, and the possessive form kept a lone "s name" the other two
    # lack, so his repeat landed as a second live row. All three key as
    # "<who> called <name>"; the row he reads back keeps his words.
    j, named = 0, []
    while j < len(out):
        if out[j] == "s" and j + 1 < len(out) and out[j + 1] == "name" \
                and j > 0:
            named.append("called")
            j += 2
            continue
        named.append("called" if out[j] == "named" else out[j])
        j += 1
    return " ".join(named)


# a comparable VALUE is a bare scalar, time, amount or date - never an
# alphanumeric code (ai101, mh14ab9922) and never a number in identifier
# position (invoice 1042, order 7): those distinguish two facts, they
# don't change one (research loop, 12-08 regression)
_VALUE_TOKEN = re.compile(
    r"^([\u20b9$\u20ac\u00a3#]?\d{1,6}([.,]\d+)?(k|lakh|cr|crore)?"
    r"|\d{1,2}(:\d{2})?(am|pm)"
    r"|\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}/\d{1,2}(/\d{2,4})?)$")
_CHANGE_WORDS = {"moved", "changed", "shifted", "rescheduled",
                 "updated", "now", "actually", "instead"}
# extraction noise, never fact substance: same-message wording variants
# that differ only in these are one fact (dogfood run10 K3)
_VAGUE_WORDS = _CHANGE_WORDS | {
    "roughly", "about", "around", "approximately", "approx", "exactly",
    "circa", "just", "only", "total", "currently", "today"}

# Discourse cues: they say a fact is being CORRECTED, never what the fact
# is about. "no, mom's flight is 9pm" and "make that 9pm for mom's flight"
# are the same statement as "mom's flight is 9pm", and the words that
# carried the correction used to be read as a second subject - so the old
# row stayed live and answered (live 12-16, the superseded-fact gap).
# They are dropped when two statements are compared, never from the row
# he reads back: his words are kept as he said them.
_CUE_WORDS = frozenset(
    "no nope nah actually sorry wait correction oops make rather instead "
    "for meant mean i scratch".split())


_RULE_CHANGE_WORDS = {"anymore", "not", "never", "no", "instead",
                      "except", "unless", "but"}


def _added_words(new_text: str, owner_text: str) -> str | None:
    """Raw words of new_text outside the owner's contiguous word span
    (his wording stays verbatim in a merged row). None when his words
    are not a contiguous part of the new text."""
    otoks = re.findall(r"\w+", (owner_text or "").lower())
    pairs = [(w, "".join(re.findall(r"\w+", w.lower())))
             for w in (new_text or "").split()]
    pairs = [pp for pp in pairs if pp[1]]
    toks = [pp[1] for pp in pairs]
    if not otoks:
        return " ".join(pp[0] for pp in pairs)
    for i in range(0, len(toks) - len(otoks) + 1):
        if toks[i:i + len(otoks)] == otoks:
            rest = ([pp[0] for pp in pairs[:i]]
                    + [pp[0] for pp in pairs[i + len(otoks):]])
            return " ".join(rest).strip(" ,;.")
    return None



# A QUERY WORD THAT ONLY MEANS "AT" IS NOT A WORD TO SEARCH FOR (gate 12-18).
# The bridge fix stopped "ate" being a target; the query side has the same
# hole, because a question's words go through the same porter tokenizer:
# "where did i ate" matched every fact saying "at", dentist included. The rule
# is the one tests/test_recall_bridge.py states - a token whose porter stem is
# the stem of a preposition or an article carries no meaning of its own - so it
# is dropped from the words that are searched, and kept for the bridge, which
# is the one place "ate" IS worth something.
_STEM_LOCAL = threading.local()
_STEM_CACHE: dict = {}
_STEM_POISON = None


def _stem_db() -> sqlite3.Connection:
    """The stemmer's scratch table, ONE PER THREAD (12-19).

    IT WAS ONE CONNECTION FOR THE WHOLE PROCESS, created by whichever thread
    asked first, and a sqlite3 connection belongs to the thread that made it.
    The second thread to reach recall therefore raised "SQLite objects created
    in a thread can only be used in that same thread", and the turn that hit
    it answered "Something broke on my side." Measured on a pair of tests in
    one process: an app-only run started in a background thread after a turn
    in the main thread failed every turn this way, at
    _porter_stem -> _STEM_DB.execute("DELETE FROM stems").

    Nothing in the table is worth sharing - it holds one word for the length of
    one call - and the stems that ARE worth sharing live in _STEM_CACHE, which
    is a plain dict. A per-thread table costs one in-memory schema per thread
    and cannot be used from the wrong one.
    """
    db = getattr(_STEM_LOCAL, "db", None)
    if db is None:
        db = sqlite3.connect(":memory:")
        db.execute(
            "CREATE VIRTUAL TABLE stems USING fts5(w, tokenize='porter')")
        db.execute("CREATE VIRTUAL TABLE stems_v USING fts5vocab(stems, "
                   "'row')")
        _STEM_LOCAL.db = db
    return db


def _porter_stem(word: str) -> str:
    """What the index's own tokenizer makes of this word. One row at a time on
    purpose: fts5vocab points every term at the first row when several words
    share a table, which is how a stem test of mine passed while lying."""
    got = _STEM_CACHE.get(word)
    if got is not None:
        return got
    db = _stem_db()
    db.execute("DELETE FROM stems")
    db.execute("INSERT INTO stems(w) VALUES (?)", (word,))
    row = db.execute("SELECT term FROM stems_v").fetchone()
    _STEM_CACHE[word] = row[0] if row else word
    return _STEM_CACHE[word]


def _poison_stems() -> set:
    """The stems of the words that make a sentence say nothing: a query token
    that lands on one of these matches every fact with a time or a place."""
    global _STEM_POISON
    if _STEM_POISON is None:
        _STEM_POISON = {
            _porter_stem(w) for w in (
                "the a an at on in of to is it and or for with by as be that "
                "this from into over under after before my i we you he she "
                "they was were are do does did").split()}
    return _STEM_POISON


# THE WORDS HE TYPES ARE NOT ALWAYS THE WORDS THE FACT WAS TOLD IN, AND PORTER
# DOES NOT COVER THREE COMMON CASES (COMPARISON row 18, 12-19, measured on
# evals/recall_hard_queries.json: 13/20 at hit@1 on main, six of the seven
# misses SILENT with the answer in the store). Porter folds "expires" into
# "expire"; it does not fold an irregular past tense ("lend" never meets
# "lent"), a word he split ("wi fi", "user name", "e mail" never meet "wifi",
# "username", "email"), or a misspelling ("dentst", "convacation"). The
# allergies/allergic pair is the same gap from the stemmer's side: porter makes
# them "allergi" and "allerg", one edit apart and never equal. Each case is
# closed below without a model, a new package or a second index: a fixed table
# for the verbs, and for the other two a lookup in the porter index recall
# already queries, so the cost on a 1-core box is a handful of FTS lookups.
_IRREGULAR = (
    ("lend", "lent"), ("tell", "told"), ("buy", "bought"), ("pay", "paid"),
    ("meet", "met"), ("send", "sent"), ("spend", "spent"),
    ("give", "gave", "given"), ("take", "took", "taken"), ("get", "got"),
    ("make", "made"), ("lose", "lost"), ("find", "found"), ("keep", "kept"),
    ("sell", "sold"), ("bring", "brought"), ("think", "thought"),
    ("teach", "taught"), ("write", "wrote", "written"),
    ("drive", "drove", "driven"), ("forget", "forgot", "forgotten"),
    ("choose", "chose", "chosen"), ("win", "won"), ("hear", "heard"),
    ("build", "built"), ("go", "went", "gone"), ("feel", "felt"),
    ("sleep", "slept"), ("break", "broke", "broken"),
)
# Not leave/left: "what is left on the list" asks what remains, and searching
# "leave" for it reaches "Meera is on leave until the 20th". A form goes in
# this table only when it means the same verb in every question he asks.
_VERB_FORMS: dict = {}
for _grp in _IRREGULAR:
    for _w in _grp:
        _VERB_FORMS.setdefault(_w, set()).update(x for x in _grp if x != _w)
del _grp, _w


def _edits(a: str, b: str, most: int) -> int:
    """Edit distance with adjacent transposition (optimal string alignment),
    giving up as soon as it passes `most`: a respelling only ever wants to know
    whether two stems are within one or two edits, and a transposed pair
    ("recieve") is one slip of the fingers, not two."""
    if abs(len(a) - len(b)) > most:
        return most + 1
    prev2 = None
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            v = min(prev[j] + 1, cur[j - 1] + 1,
                    prev[j - 1] + (a[i - 1] != b[j - 1]))
            if (i > 1 and j > 1 and a[i - 1] == b[j - 2]
                    and a[i - 2] == b[j - 1]):
                v = min(v, prev2[j - 2] + 1)
            cur[j] = v
        if min(cur) > most:
            return most + 1
        prev2, prev = prev, cur
    return prev[-1]


# A question's words are rarely the words the fact was told in
# (dogfood parity K1: "where did we eat" never matches "dinner at
# Malaka Spice" in FTS). The semantic lane (B3) is the real bridge;
# while it is unavailable this small static map bridges the most
# common question shapes so FTS alone still finds the fact. Free,
# local, deterministic; grow it from real misses, never wholesale.
_QUERY_BRIDGE = {
    # NOT "ate": with tokenize='porter' it is the same token as "at", so the
    # bridge matched every fact that states a time or a place - "my dentist is
    # Dr Suresh at Deenanath" came back for "where did i eat" (gate 12-18).
    # The bridge has to stay words a fact could not contain by accident.
    "eat": ("dinner", "lunch", "breakfast", "restaurant", "food", "snack"),
    "ate": ("dinner", "lunch", "breakfast", "restaurant", "eat", "food"),
    "food": ("dinner", "lunch", "breakfast", "restaurant", "eat"),
    "restaurant": ("dinner", "lunch", "eat", "food"),
    "watch": ("movie", "film", "show", "series", "watched"),
    "watched": ("movie", "film", "show", "series", "watch"),
    "movie": ("film", "watch", "watched"),
    "buy": ("bought", "ordered", "purchased", "purchase"),
    "bought": ("buy", "ordered", "purchased", "purchase"),
    "cost": ("price", "paid", "costs", "charge", "charges", "fee"),
    "price": ("cost", "paid", "costs", "charge", "charges", "fee"),
    "pay": ("paid", "upi", "rent", "transfer", "payment"),
    "rent": ("landlord", "pay", "paid", "upi"),
    "call": ("called", "phone", "rang", "spoke"),
    "meet": ("meeting", "met", "catch"),
    "birthday": ("born", "birth"),
    "doctor": ("appointment", "dentist", "clinic", "hospital"),
    "gym": ("workout", "membership", "exercise"),
    "flight": ("lands", "departs", "fly", "flying", "airline"),
    "trip": ("travel", "itinerary", "vacation", "holiday"),
    "hotel": ("stay", "staying", "booked", "room"),
    "car": ("vehicle", "registration", "parking", "service"),
    "laptop": ("lappy", "computer", "macbook", "charger"),
    "wifi": ("wi-fi", "router", "broadband", "internet"),
}
_ID_NOUNS = {"invoice", "flight", "number", "order", "ticket",
             "booking", "ref", "id", "no", "code", "serial", "seat",
             # a number that labels an item in a series is an identifier,
             # never a changed value: "milestone 3" and "milestone 4" are
             # two facts, not a correction. Without these, storing a
             # numbered list one item at a time kept only the last item -
             # the value-change branch read the number as a new scalar
             # (parity gap list 12-13, REG-708)
             "milestone", "step", "phase", "stage", "item", "chapter",
             "part", "round", "level", "version", "episode", "lesson",
             "question", "page", "slide", "row", "line", "week", "day",
             "task", "unit", "attempt", "draft", "revision",
             # the nouns whose number was still read as a value, so two
             # different things collapsed into one (12-16): "the parcel 137"
             # and "the parcel 138" became one parcel with a new number. The
             # rule, both lists and why the default is the safe side are
             # docs/MEMORY-FACTS.md, which owns them.
             "parcel", "table", "file", "room", "flat", "gate", "bus",
             "train", "desk", "locker", "account", "card", "phone", "batch",
             "lot", "bin", "box", "container", "slot", "bay"}

# THE ONLY NOUNS WHOSE NUMBER IS A VALUE (docs/MEMORY-FACTS.md). A plain
# number is part of the subject unless a quantity word comes before it,
# because the two ways of being wrong are not equal: reading a value as part
# of the subject leaves two live rows for one fact, which he can see and
# correct, while reading part of the subject as a value RETIRES a real fact
# and nothing says so until he asks for it and gets the other one. So the
# value side has to be earned by a word on this list, never assumed.
_QUANTITY_NOUNS = {
    "rent", "fee", "price", "cost", "balance", "total", "deposit", "rate",
    "salary", "age", "weight", "temperature", "count", "quantity", "amount",
    "budget", "limit", "threshold", "score", "percentage", "distance",
    "duration"}


# words that only say HOW a dated fact is phrased: "expires 22 dec",
# "renewal due 22 dec" and "renewal is coming up dec 22" are one fact
_EVENT_SYN = {"expires", "expire", "expiry", "expiring", "expired", "due",
              "renewal", "renew", "renews", "renewing", "coming", "up",
              "upcoming", "valid", "until", "till", "ends", "end",
              "ending", "deadline", "by", "before", "scheduled",
              "falls", "reminder", "remind", "for", "s", "of", "to", "in",
              "at", "a", "an", "the", "is", "its", "it", "this", "next",
              "my", "our", "his", "her", "on", "from", "with"}


def _event_shape(words: list):
    """(entity words, date tokens) of a dated fact, phrasing words and
    months and numbers out. None when there is no date."""
    mon = set(_MONTHS.values())
    date = {w for w in words if w in mon} | _value_tokens(words)
    if not (date & mon) or not _value_tokens(words):
        return None       # a calendar date only: month and day number
    ent = {w for w in words
           if w not in date and w not in _EVENT_SYN and not
           any(c.isdigit() for c in w)}
    return ent, date


def _value_swap(a: list, b: list) -> bool:
    """One fact restated with a new value (C2: "lands 6pm" -> "lands
    7pm"): the same two or more subject words, each side holds a
    time/number/date value, and the values differ. A month with a day
    beside it is part of the date value, so "22 december" to "5 january"
    is one date corrected rather than a new subject. Times lose their am/pm.

    Two, not three (live 12-16): the shortest real subject in this store
    is two words - "mom's flight", "the plumber" - and a three-word floor
    meant the correction path could not see the very fact it was built
    for. The subset test still keeps "mom's flight 6pm" and "dad's
    flight 9pm" apart, and a bare one-word subject stays out."""
    def shape(ws):
        vals = _date_values(ws)
        ent = {w for w in ws if w not in vals and w not in ("am", "pm")
               and w not in _EVENT_SYN and w not in _VAGUE_WORDS
               and w not in _CUE_WORDS}
        return ent, {re.sub(r"(am|pm)$", "", v) for v in vals}
    ea, va = shape(a)
    eb, vb = shape(b)
    if not va or not vb or va <= vb or vb <= va:
        return False
    small, big = (ea, eb) if len(ea) <= len(eb) else (eb, ea)
    return len(small) >= 2 and small <= big


def _value_change(new_words: list, old_words: list) -> bool:
    """The same subject with a different changeable value: "mom's flight
    at 6pm" then "mom's flight 9pm". One comparator for the write-time
    dedupe and the older-row pass, so a correction cannot land through
    one and be missed by the other."""
    nset, rset = set(new_words), set(old_words)
    nnums = _date_values(new_words)
    rnums = _date_values(old_words)
    # change verbs and discourse cues say HOW it changed, never what it is
    # about: "moved to 8pm", "no, 8pm" and "is 8pm" are one correction
    n_rest = nset - rset - nnums - _CHANGE_WORDS - _CUE_WORDS - _TIME_CUES
    r_rest = rset - nset - rnums - _CHANGE_WORDS - _CUE_WORDS - _TIME_CUES
    return bool(nset & rset) and nnums != rnums and bool(nnums or rnums) \
        and (not n_rest or not r_rest)


# HIS "NOW" ON A NEW WORD IS A CHANGE HE IS TELLING US ABOUT (12-19, row 16).
# "I live in Pune" then "I live in Bangalore now" stayed two live rows unless
# the light model was reachable and agreed, because every write-side rule here
# is about numbers, times and dates. The peer (zeroclaw conflict.rs) marks a
# text conflict superseded with no model call; this is the narrow version of
# that: his own words, an explicit present-tense cue, one subject, and only
# the LAST word different - the value slot, after a copula or a preposition.
# Without the cue nothing changes here: "a flat in Pune" and "a flat in Goa"
# can both be true, and the model still decides those.
_NOW_CUES = frozenset({"now", "nowadays", "currently", "instead",
                       "switched", "changed"})
_ADDITIVE = frozenset({"also", "too", "another", "second", "both", "and",
                       "plus", "additionally", "extra"})
_SLOT_LEAD = frozenset({"is", "was", "are", "were", "be", "been", "being",
                        "becomes", "became", "equals", "in", "at", "for",
                        "with", "to", "from", "as", "called", "named", "by"})


def _slot_word(text: str, tok: str) -> bool:
    """Whether `tok` is said once and is led by a copula or a preposition,
    a cue word between them ("is now X") not counting."""
    words = re.findall(r"[a-z0-9']+", (text or "").lower())
    if words.count(tok) != 1:
        return False
    i = words.index(tok) - 1
    while i >= 0 and (words[i] in _NOW_CUES or words[i] in _CUE_WORDS):
        i -= 1
    return i >= 0 and words[i] in _SLOT_LEAD


def _cued_word_change(new_text: str, old_text: str) -> bool:
    """Whether `new_text` is his statement that the word value of
    `old_text` has changed: "I work at Infosys" -> "I work at TCS now"."""
    nraw = set(re.findall(r"[a-z0-9']+", (new_text or "").lower()))
    if not (nraw & _NOW_CUES) or (nraw & _ADDITIVE):
        return False
    ka, kb = _pair_key(old_text), _pair_key(new_text)
    if len(ka) < 2 or len(ka) != len(kb) or ka[:-1] != kb[:-1]:
        return False
    a, b = ka[-1], kb[-1]
    if a == b or any(c.isdigit() for c in a + b):
        return False        # numbers have their own rules above
    if not [w for w in ka[:-1] if w not in _SUBJECT_STOP]:
        return False        # a subject is needed, not just "i in"
    return _slot_word(old_text, a) and _slot_word(new_text, b)


def event_same(a: list, b: list) -> bool:
    """Two dated facts about one thing on one date, worded differently:
    same date tokens, and one entity set contains the other (two or more
    words). "mom's flight 6pm" vs "dad's flight 6pm" stay apart."""
    ea, eb = _event_shape(a), _event_shape(b)
    if not ea or not eb or ea[1] != eb[1]:
        return False
    x, y = ea[0], eb[0]
    small = x if len(x) <= len(y) else y
    big = y if small is x else x
    return len(small) >= 2 and small <= big


# A CLOCK TIME, AN AMOUNT OR A DATE IS NEVER AN IDENTIFIER (live 12-16).
# The identifier guard below exists for "invoice 1042" vs "invoice 1043"
# and "flight AI101", where the number names WHICH one. It swallowed
# "mom's flight 9pm" as well, because "flight" is an id noun - so a
# changed time read as a new fact instead of a correction, both rows
# stayed live, and the answer kept the old 6pm. The guard now only
# covers bare numbers and codes: a token carrying am/pm, a colon time,
# a currency sign or a full date is a value wherever it sits.
_NEVER_AN_ID = re.compile(
    r"(?i)(am|pm)$|^\d{1,2}:\d{2}$|^[\u20b9$\u20ac\u00a3#]|^\d{4}-\d{2}-\d{2}$")


def _value_tokens(words: list) -> set:
    """The digit-bearing words that can be a fact's changeable value:
    scalar/time/amount/date shapes, skipping identifier positions."""
    out = set()
    prev = ""
    for w in words:
        if _VALUE_TOKEN.match(w) and any(c.isdigit() for c in w) \
                and (prev not in _ID_NOUNS or _NEVER_AN_ID.search(w)):
            out.add(w)
        prev = w
    return out


# a word right after one of these is the VALUE of the thing the sentence is
# about: "the password is hunter2", "my manager is asha". The same word
# anywhere else names a thing: "plant asha needs water" is a plant, and a
# different name is a different plant.
_VALUE_CUE = frozenset({"is", "was", "are", "were", "be", "been", "being",
                        "becomes", "became", "equals"})


# THE CHAT HE MEANS, IN HIS WORDS: "what did I tell you on telegram about
# the flat" is the facts he said there, not every fact about the flat.
_CHAT_FILTER = re.compile(
    r"(?i)\b(?:on|in|via|from|through)\s+(telegram|the app|app|whatsapp|"
    r"imessage|the chat)\b")
_CHAT_NAMES = frozenset({"telegram", "whatsapp", "imessage", "app"})


def _chat_prefix(name: str) -> str:
    """The stored chat_id prefix a chat name means: tg:<id>, app, wa:<id>."""
    n = (name or "").lower()
    if "telegram" in n:
        return "tg:"
    if "whatsapp" in n:
        return "wa:"
    if "message" in n:
        return "imsg:"
    if "app" in n:
        return "app"
    return ""


def _chat_label(chat: str) -> str:
    """A chat in words he can act on: his Telegram chat, the app, or
    whatever name the writer gave it."""
    c = (chat or "").strip()
    if c.startswith("tg:"):
        return "your Telegram chat"
    if c in ("app", "mobile"):
        return "the app"
    return c


def _pair_key(text: str) -> list:
    """The words two statements are compared on: the fact's key with the
    discourse cues and change words taken out.

    They say a fact is being CORRECTED, never what the fact is, so "actually
    the gate code is 4418" is the same statement as "the gate code is 4418"
    and has to pair with the row it corrects. It did not: the extra word made
    the two keys different lengths, so neither row was paired, nothing was
    dropped, and the older row won the ranking on its shorter text - the
    answer led with the value he had just replaced (live 12-16). The row he
    reads back keeps his words; only the comparison drops them."""
    return [w for w in _fact_key(text).split()
            if w not in _CUE_WORDS and w not in _CHANGE_WORDS]


def _value_slot(text: str, tok: str) -> bool:
    """Whether `tok` sits in a fact's value slot: it appears once in the
    sentence, and the word before it is a copula. Declines when the sentence
    does not say, which is the direction the pairing fails in on purpose."""
    words = re.findall(r"[a-z0-9']+", (text or "").lower())
    if words.count(tok) != 1:
        return False
    i = words.index(tok)
    return i > 0 and words[i - 1] in _VALUE_CUE


# A CORRECTION THAT DOES NOT USE HIS WORDS (this row): "my flat number is
# 302" and "I moved to flat 405" are one subject with two values, and none of
# the pairing passes in _conflicts could see it - a bare integer never becomes
# a value, so the entity keeps it and no key can match. These two shapes are
# how a person actually says it, and the second is the strongest correction
# signal there is: an explicit change verb with the new value after "to".
_CHANGE_VERBS = frozenset("changed change moved move updated update switched "
                          "switch replaced replace now".split())


def _statement_value(text: str) -> tuple:
    """(subject words, value) for a statement shaped "... is V".

    Only the copula form: a word after a copula is the value of the thing the
    sentence is about, which is the distinction _value_slot already draws."""
    words = re.findall(r"[a-z0-9']+", (text or "").lower())
    for i, w in enumerate(words[:-1]):
        if w in _VALUE_CUE:
            subj = [x for x in words[:i]
                    if x not in _CUE_WORDS and x not in _CHANGE_WORDS]
            if subj:
                return subj, words[i + 1]
    return [], ""


def _change_value(text: str) -> tuple:
    """(subject words, value) for an explicit change: "... changed ... to V".

    The verb is what makes this safe: a change verb with a value after "to" is
    a deliberate statement about a change, not an inference from two numbers
    that happen to sit near each other."""
    words = re.findall(r"[a-z0-9']+", (text or "").lower())
    if not any(w in _CHANGE_VERBS for w in words):
        return [], ""
    for i, w in enumerate(words[:-1]):
        if w == "to" and i:
            subj = [x for x in words[:i]
                    if x not in _CUE_WORDS and x not in _CHANGE_WORDS]
            if subj:
                return subj, words[i + 1]
    return [], ""


def _same_value_kind(a: str, b: str) -> bool:
    """Two values of one kind and not the same one: 302 against 405, 6pm
    against 9pm. Never a number against a word."""
    if not a or not b or a == b:
        return False
    if a.isdigit() and b.isdigit():
        return True
    ka, kb = _value_class(a), _value_class(b)
    return ka is not None and ka == kb


def _singular(w: str) -> str:
    """A word with a plural's s off, so "costs" and "cost" are one noun."""
    w = (w or "").lower()
    return w[:-1] if len(w) > 3 and w.endswith("s") \
        and not w.endswith("ss") else w


# a number right after one of these is a clock time, not a quantity:
# "standup is at 6", "standup moved to 7", "the parcel comes by 5". Every one
# of them is already in _EVENT_SYN, so _value_swap leaves them out of the
# subject sets, and _value_change subtracts them below.
_TIME_CUES = {"at", "by", "before", "until", "from", "to"}


def _is_value_number(words: list, i: int) -> bool:
    """Whether the plain number at words[i] is a value of the fact or part of
    its name (docs/MEMORY-FACTS.md owns the rule and the lists).

    TWO TESTS, both needed: a time cue right before it makes it a clock time
    ("standup is at 6", "moved to 7"), and a quantity noun anywhere before it
    makes it an amount ("the rent is 40000", "the rent for the flat is
    40000"). Anything else leaves it in the subject, which is the flipped
    default: an unknown noun is treated as naming a thing, because the cost
    of that mistake is a duplicate row he can see rather than a fact he
    cannot get back.

    A first version also let the word ADJACENT to the number decide, so an
    identifier noun right before it kept the number in the subject. That
    reads well on the sentence and badly on the tokens this is given: the
    comparators receive keyed tokens with the filler already dropped, so
    "the rent for the flat is 40000" arrives as "rent flat 40000" and the
    flat sits next to a number it is nowhere near in the sentence."""
    if i and words[i - 1] in _TIME_CUES:
        return True
    # A UNIT THAT FOLLOWS THE NUMBER IS THE VALUE'S OWN (12-19). List A is
    # nouns that sit BEFORE the number, so "I owe sam 500 rupees" had no
    # quantity noun anywhere and its number stayed in the subject - the
    # restatement "I owe sam 700 rupees" then landed as a second live fact
    # about his money. A currency or unit word is not naming the thing, it is
    # the value's own unit, and it can only follow: this is not the adjacency
    # test the paragraph above rejects. "the ticket 137" and "order 500"
    # carry no unit and stay in the subject, which is the negative that
    # matters - an identifier merged into a value retires a real fact.
    if i + 1 < len(words) and words[i + 1] in _AMOUNT_WORDS:
        return True
    return any(_singular(w) in _QUANTITY_NOUNS for w in words[:i])


# a plain scalar is a bare amount: no clock, no date, no currency word
_PLAIN_SCALAR = re.compile(r"^\d{1,6}([.,]\d+)?$")
_AMOUNT_WORDS = _CURRENCY | {"dollar", "dollars", "usd", "euro", "euros",
                             "eur", "pound", "pounds", "gbp"}


def _is_date_component(words: list, i: int) -> bool:
    """A number that is part of a date: "22 december", "december 22"."""
    months = set(_MONTHS.values())
    for j in (i - 1, i + 1):
        if 0 <= j < len(words) and words[j] in months:
            return True
    return False


# A STANDING FACT STAYS TRUE (12-19, decided in docs/MEMORY-FACTS.md): a
# debt, a balance, a price he pays. It keeps full recency in recall, so it is
# still there in March when he asks - and nothing else reads the flag.
#
# NOT `pinned`, which means kept for good: a pinned row is un-forgettable,
# skipped by dream curation and EXCLUDED from the supersede query, so a pinned
# debt could never be corrected. A debt must be both forgettable and
# correctable, which is why this is its own column.
#
# Money or an obligation, and no day or clock anywhere: a balance is true
# until something changes it, while an arrangement passes on its own.
_OBLIGATION = re.compile(
    r"(?i)\b(?:owe|owes|owed|owing|borrow|borrowed|borrowing|lent|lend|"
    r"debt|debts|payable|unpaid|deposit|advance|salary|rent)\b")
_MONEY = re.compile(
    r"(?i)\b\d[\d,.]*\s*(?:rupees?|rs\b|inr|usd|eur|gbp|dollars?|"
    r"euros?|pounds?|lakhs?|crores?|thousand|hundred)\b")
_EVENT_TOKEN = re.compile(
    r"(?i)\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"today|tomorrow|tonight|yesterday)\b|\b\d{1,2}\s+(?:jan|feb|mar|apr|"
    r"may|jun|jul|aug|sep|sept|oct|nov|dec)\b|"
    r"\b\d{1,2}(?::\d{2})?\s?(?:am|pm)\b")


def _standing_fact(text: str) -> bool:
    """Whether this fact stays true until something changes it."""
    t = text or ""
    if _EVENT_TOKEN.search(t):
        return False                # an arrangement passes on its own
    return bool(_OBLIGATION.search(t) or _MONEY.search(t))


def _comparable_values(words: list) -> set:
    """The tokens of a row that may be read as its changeable value.

    Most of these say so by their shape and need no noun: a clock time
    ("standup 6pm"), a date ("22nd dec", "22/12"), an amount with its unit
    word ("40000 rupees"). Only a PLAIN number has to be earned by the
    subject, which is _is_value_number above - that is the rule that changed,
    and docs/MEMORY-FACTS.md owns it."""
    out = set()
    for i, w in enumerate(words):
        if not (_VALUE_TOKEN.match(w) and any(c.isdigit() for c in w)):
            continue
        prev = words[i - 1] if i else ""
        if _NEVER_AN_ID.search(w) or not _PLAIN_SCALAR.match(w) \
                or prev in _AMOUNT_WORDS or _is_date_component(words, i):
            out.add(w)
        elif _is_value_number(words, i):
            out.add(w)
    return out


def _value_words(text: str) -> list:
    """The token stream the VALUE comparators read.

    _fact_key's stream with the time prepositions kept, because the cue that
    makes a plain number a clock time is one of those words and _KEY_DROP
    takes it away: "standup moved to 7" keys as "standup moved 7" and the 7
    then looks like a number with no cue at all. Nothing else is kept, so a
    number with no quantity word and no cue stays in the subject, which is
    the default docs/MEMORY-FACTS.md states."""
    return [_key_token(w) for w in _fact_norm(text).split()
            if w not in _KEY_DROP or w in _TIME_CUES]


def _date_values(words: list) -> set:
    """The changeable values of a row, with a MONTH counted as a value when
    the row also carries a number.

    "passport expires 22 december" then "passport expires 5 january" is one
    expiry date corrected, but the month sat in the subject set, so the two
    rows failed the subject-subset test and both stayed live (found 12-16
    while pinning the reworded corrections). A month only counts when a
    number is there to anchor it: "goa in december" against "goa in january"
    names two things, not one date changed, and a month with no day stays
    out of the value set exactly as before."""
    vals = set(_comparable_values(words))
    if any(any(c.isdigit() for c in v) for v in vals):
        vals |= {w for w in words if w in _MONTHS or w in _MONTHS.values()}
    return vals


# WHAT KIND OF VALUE a token is: a time and a price are both numbers, but
# one changing says nothing about the other. Two rows are two values for one
# thing only when their values are the same kind.
_VALUE_CLASSES = (
    ("time", re.compile(r"^\d{1,2}(:\d{2})?(am|pm)$")),
    ("date", re.compile(r"^\d{4}-\d{2}-\d{2}$|^\d{1,2}/\d{1,2}(/\d{2,4})?$")),
    ("amount", re.compile(r"^[\u20b9$\u20ac\u00a3#]?\d")),
)


def _id_numbers(text: str) -> set:
    """The numbers in a text that label an item rather than state a value:
    "file 40", "milestone 3", "order 1042". Two rows whose identifier
    numbers differ are two facts, not one fact with a changing value."""
    out = set()
    prev = ""
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if w.isdigit() and prev in _ID_NOUNS:
            out.add(w)
        prev = w
    return out


def _value_class(tok: str):
    """'time', 'date', 'amount', or None for a word that is not a value."""
    for name, rx in _VALUE_CLASSES:
        if rx.match(tok or ""):
            return name
    return None


_DATE_TOKEN = re.compile(
    r"(?i)\b(?:\d{1,2}(?::\d{2})?\s?(?:am|pm)|(?:mon|tues|wednes|thurs|"
    r"fri|satur|sun)day|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
    r"[a-z]*|\d{4}|\d{1,2}(?:st|nd|rd|th))\b")


def has_date(text: str) -> bool:
    """Whether a fact carries a day, a date or a clock time."""
    return bool(_DATE_TOKEN.search(text or ""))


_YEAR_TOKEN = re.compile(r"\b(?:19|20)\d{2}\b")


def dates_agree(loose: str, dated: str) -> bool:
    """Whether every day, month, date or time the loose statement names is
    also in the dated row: the same fact, less resolved."""
    def _marks(row: str) -> set:
        # bare numbers count: "tuesday 16 dec" against "Tuesday 15 Dec
        # 2026" agrees on the weekday and the month and differs only in
        # the number, which is exactly the disagreement that matters
        out = {m.group(0).lower() for m in _DATE_TOKEN.finditer(row or "")}
        out |= set(re.findall(r"\d+", row or ""))
        return out

    got, have = _marks(loose), _marks(dated)
    return bool(got) and got <= have


def date_quality(text: str) -> int:
    """How resolved the date in a fact is: 2 carries a year, 1 carries a
    day or a date without one, 0 carries none. A fact that lost its year
    is the row that answered "tuesday 15 dec" with no year at all."""
    if _YEAR_TOKEN.search(text or ""):
        return 2
    return 1 if has_date(text) else 0


def split_two_facts(fact: str) -> list:
    """One fact, one row. Two dated commitments in one string is the row
    that cannot be corrected: superseding it for one of them destroys the
    other (live 12-11, the delhi and pune flights)."""
    if not fact or not re.search(r"(?i)\s+and\s+|;", fact):
        return [fact]
    parts = [p.strip(" ,.") for p in re.split(r"(?i)\s+and\s+|;", fact)]
    if len(parts) != 2 or not all(parts):
        return [fact]
    if all(has_date(p) or re.search(r"\d", p) for p in parts):
        return parts
    return [fact]


_IDENT_NUM = re.compile(r"(?i)\b(?:number|no\.?|item|step|part|page|note|"
                        r"day|week|episode|chapter|invoice|order|ticket)\s+"
                        r"(\d+)\b")


def _numbered_set(a: str, b: str) -> bool:
    """Two texts that differ only in a number in identifier position are two
    members of a set, not two values for one thing."""
    na = set(_IDENT_NUM.findall(a or ""))
    nb = set(_IDENT_NUM.findall(b or ""))
    if not na or not nb or na == nb:
        return False
    strip = lambda t: _IDENT_NUM.sub(" # ", t or "")
    return strip(a).lower() == strip(b).lower()


def _conflict_why(win_deliberate: bool, lose_deliberate: bool,
                  newer: bool) -> str:
    """Why this value won, in the terms that decided it."""
    if win_deliberate and not lose_deliberate:
        return ("a deliberate correction beats a later mention a passive "
                "writer picked up")
    if newer:
        return "the newer of the two"
    return "the one he stated himself"


def _lost_why(d: dict, top: dict | None, words: list) -> str:
    """The terms the runner-up lost on, in the ranking's own numbers."""
    if top is None:
        return "nothing ranked above it"
    parts = []
    if d["rel"] < top["rel"] - 0.001:
        parts.append(f"relevance {d['rel']:.2f} vs {top['rel']:.2f}")
    if d["rec"] < top["rec"] - 0.001:
        parts.append(f"recency {d['rec']:.2f} vs {top['rec']:.2f}")
    if d["tw"] < top["tw"] - 0.001:
        parts.append(f"trust {d['tw']:.2f} vs {top['tw']:.2f}")
    if d["lane"] != top["lane"]:
        parts.append(f"came from the {d['lane']} lane, not the "
                     f"{top['lane']} one")
    if not parts:
        parts.append(f"a hair behind on the total "
                     f"({d['score']:.3f} vs {top['score']:.3f})")
    return "; ".join(parts)


def render_recall_why(res: dict) -> str:
    """The explanation as he reads it: the memory, where it came from, and
    the numbers that put it where it is."""
    if res.get("empty"):
        s = res.get("searched") or {}
        out = [f"nothing came back for {res.get('query')!r}."]
        out.append("I looked for: " + (", ".join(s.get("words") or [])
                                       or "no usable words")
                   + (f" (and the numbers {', '.join(s['numbers'])})"
                      if s.get("numbers") else ""))
        lanes = [f"{s.get('content_match', 0)} rows matched the words"]
        lanes.append("the meaning lane ran" if s.get("meaning_match")
                     else "the meaning lane did not run")
        if s.get("window"):
            lanes.append("the time window you named was checked")
        out.append("; ".join(lanes) + ".")
        b = res.get("not_looked_at") or {}
        out.append(f"not looked at: {b.get('superseded', 0)} retired facts "
                   f"(not quoted here), your messages by content "
                   f"({'searched' if b.get('messages_by_content') else 'not searched'}), "
                   f"the meaning lane "
                   f"({'ran' if b.get('meaning_lane') else 'did not run'}"
                   + ("" if b.get("meaning_lane_available", True)
                      else ", no local embedding model") + ")")
        return "\n".join(out)
    out = [f"why these came back for {res.get('query')!r}:"]
    for i, p in enumerate(res.get("picked") or [], 1):
        where = []
        if p.get("when"):
            where.append(p["when"])
        if p.get("provenance"):
            where.append(p["provenance"])
        if p.get("from_message"):
            where.append(f"message #{p['from_message']}")
        nums = (f"score {p['score']} = relevance {p['relevance']} + recency "
                f"{p['recency']} + trust {p['trust']}"
                if p.get("score") is not None else f"came from the {p['lane']}")
        out.append(f"{i}. {p['line']}")
        out.append("   " + (", ".join(where) or "no recorded source")
                   + f"; {nums}"
                   + (f"; matched {p['matched']} of your words"
                      if p.get("matched") is not None else ""))
    for p in res.get("picked") or []:
        a = p.get("age") or {}
        if a.get("decays"):
            out.append(f"   age: {a['class']} ({a['covers']}), "
                       f"{a['days_old']} days old, holds {a['holds_days']} "
                       + ("- STALE, so the answer says to "
                          f"{a['refresh']}" if a.get("stale")
                          else "- still inside its life"))
    for c in res.get("conflicts") or []:
        out.append(f"conflict: {c['kept']} (said {c['kept_when']}) beat "
                   f"{c['older']} (said {c['older_when']}) - "
                   f"{c['why']}; the older value is not offered as current")
    r = res.get("runner_up")
    if r and r.get("also_returned"):
        out.append(f"next best (also returned): {r['line']} ({r['score']}) - "
                   f"it lost to the first on {r['why_lost']}")
    elif r:
        out.append(f"runner-up: {r['line']} ({r['score']}) - it lost on "
                   f"{r['why_lost']}")
    else:
        out.append("runner-up: none - only one row matched")
    return "\n".join(out)


def _recall_id(r) -> int:
    """A recall row's id, whether it came back as a Row or as a plain
    tuple (the LIKE fallback lane selects no bm25, so its rows are not
    Rows). One accessor, so a comparator cannot key on one shape only."""
    try:
        return int(r["id"])
    except (KeyError, IndexError, TypeError, ValueError):
        return int(r[0])


def _recall_ts(r) -> float:
    """A recall row's stored time, by name or by position (see above)."""
    try:
        return float(r["ts"] or 0)
    except (KeyError, IndexError, TypeError, ValueError):
        return float(r[3] or 0)


_KEEP = object()        # watch_update: "leave this column alone"


class _Merged(dict):
    """A row built by joining two facts: reads by name and by position, so
    the code that formats a row does not need to know which it has."""

    def __getitem__(self, k):
        if isinstance(k, int):
            return [self.get("id"), self.get("text"), self.get("status"),
                    self.get("ts"), self.get("trust")][k]
        return super().__getitem__(k)


def gap_note(gap: dict) -> str:
    """The audit line for a stated value that never landed: how many, never
    which. The values were the leak - one of them was two four-digit groups of
    a card number he typed (main 12-16) - and his own message row already
    holds what he wrote, so the count is the whole of what this row needs."""
    return f"missing={len(gap.get('missing') or [])}"


def gap_fields(gap: dict) -> dict:
    """The trace fields for the same event, on the same rule."""
    return {"missing_count": len(gap.get("missing") or [])}


#: The WAL limit, set on the connection rather than left implicit. 1000
#: pages is SQLite's own default, and at 4 KB pages that is the 4.1 MB a WAL
#: sat at on the deployed box while the checkpoint that should have moved it
#: kept failing (main 12-17). Naming it here means the log can say what the
#: limit is instead of leaving a reader to know the default.
WAL_AUTOCHECKPOINT_PAGES = 1000

#: How often the agent truncates the WAL and records what the checkpoint did.
WAL_CHECKPOINT_PERIOD_S = 300


def crash_signature(data_dir: str) -> dict:
    """The files a crash leaves, read before anything opens the database.

    Measured on the box (12-18): a clean stop leaves stick.db at 512000 with no
    -wal and no -shm at all, and all four SIGBUS core dumps left a 0-byte -wal
    beside a populated -shm (32768). That pair is the one thing the four
    crashes agree on, and it is readable from the directory before SQLite
    touches anything - opening the database can checkpoint or create the very
    files this reads, so it has to be read first (#406).

    A STATEMENT ABOUT HOW THE LAST PROCESS ENDED, NOT ABOUT THE DATA. Nothing
    here says what was lost, because nothing here can know: a 0-byte WAL is one
    that was reset, and what was in it before that is not in the file any more.
    {} when the pair is not there.
    """
    db = os.path.join(data_dir, "stick.db")
    try:
        sizes = {suf: os.path.getsize(db + suf) for suf in ("", "-wal", "-shm")}
    except OSError:
        return {}
    if sizes["-wal"] != 0 or sizes["-shm"] <= 0 or sizes[""] <= 0:
        return {}
    return {"db": sizes[""], "wal": 0, "shm": sizes["-shm"]}

#: How long a checkpoint may wait for SQLite's locks before it gives up and
#: reports busy. It runs on its own connection, so this is the whole of its
#: effect on the writers - 250 ms, not the app's 3000 ms busy timeout.
WAL_CHECKPOINT_BUSY_MS = 250

#: The quiet before the first checkpoint at boot, so the poller, the pulse
#: and the turn path are never queued behind it.
WAL_CHECKPOINT_FIRST_DELAY_S = 10

#: A checkpoint that took longer than this is traced as having waited.
WAL_CHECKPOINT_WAIT_MS = 100

#: The agent's ceiling on one checkpoint, so a wedged thread cannot wedge the
#: loop that runs it. The thread is abandoned (and traced), never waited on.
WAL_CHECKPOINT_TIMEOUT_S = 20


def _mb(n) -> int:
    return int((n or 0) // (1024 * 1024))


#: below this much free space on the data dir, every open says so
LOW_SPACE_MB = 256

#: A PASSIVE checkpoint that cannot get anywhere leaves the WAL growing. This
#: is the cap: past this size on two consecutive passes, one RESTART is run -
#: which waits for readers up to the busy timeout and then gives up honestly.
#: On a 442 KB database 8 MB is twenty times the database, so it should never
#: fire; it exists to bound a pathological case, not to run routinely.
WAL_ESCALATE_BYTES = 8 * 1024 * 1024
WAL_ESCALATE_PASSES = 2

#: THE JOURNAL MODE SWITCH (main 12-19), off by default.
#: WAL maps the wal-index from stick.db-shm, and a write to a mapped page that
#: the filesystem cannot back is a SIGBUS rather than an error - five of those
#: killed the agent on 12-19. A rollback journal has no wal-index and nothing
#: mapped, so it removes that class and turns a full filesystem into a plain
#: ENOSPC the store already handles. The cost is that readers block writers.
#: Default WAL: this lands as a switch, and turning it on is a decision made
#: with the numbers in hand rather than at four in the morning.
JOURNAL_ENV = "STICK_JOURNAL_MODE"
JOURNAL_MODES = ("WAL", "DELETE", "TRUNCATE", "PERSIST", "MEMORY")


def wanted_journal_mode(data_dir: str | None = None) -> str:
    """Which journal mode this store should be in: the env, then the kv, then
    WAL. A value that is not a real mode is ignored rather than passed to
    SQLite, because a typo must not decide how the database is written."""
    raw = str(os.environ.get(JOURNAL_ENV) or "").strip().upper()
    if raw in JOURNAL_MODES:
        return raw
    if data_dir:
        try:
            con = sqlite3.connect(
                "file:%s?mode=ro" % os.path.join(data_dir, "stick.db"),
                uri=True, timeout=1.0)
            try:
                row = con.execute(
                    "SELECT v FROM kv WHERE k='journal_mode'").fetchone()
            finally:
                con.close()
            got = str(row[0]).strip().upper() if row else ""
            if got in JOURNAL_MODES:
                return got
        except sqlite3.Error:
            pass
    return "WAL"


def _fs_type(path: str) -> str:
    """The filesystem type that holds `path`, from /proc/self/mountinfo.

    The longest mount point that prefixes the path wins, which is how the
    kernel resolves it. Never raises: an unreadable table returns "".
    """
    best, kind = "", ""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 5:
                    continue
                mnt = parts[4].replace("\\040", " ")
                sep = parts.index("-") if "-" in parts else -1
                fstype = (parts[sep + 1]
                          if sep > 0 and sep + 1 < len(parts) else "")
                if path == mnt or path.startswith(mnt.rstrip("/") + "/"):
                    if len(mnt) >= len(best):
                        best, kind = mnt, fstype
    except OSError:
        return ""
    return kind


def wal_env(data_dir: str) -> dict:
    """What this box allows the WAL to do, measured rather than assumed.

    The -wal and -shm files live beside the database, so the filesystem that
    matters is the data dir's. /dev/shm is measured too, because a container's
    shared memory is the other place a mapping like this runs out, and a line
    that cannot say which one is short is the line read after a crash instead
    of before it. Never raises: a check that cannot measure says so.
    """
    out = {"wal_bytes": 0, "shm_bytes": 0, "db_bytes": 0,
           "dir_free_mb": None, "dir_total_mb": None, "dir_error": "",
           "devshm_total_mb": None, "devshm_free_mb": None,
           "devshm_error": "", "data_fs": ""}
    for key, name in (("wal_bytes", "stick.db-wal"),
                      ("shm_bytes", "stick.db-shm"),
                      ("db_bytes", "stick.db")):
        try:
            out[key] = os.path.getsize(os.path.join(data_dir, name))
        except OSError:
            out[key] = 0
    # THE FILESYSTEM THE -shm LIVES ON (main 12-19): SQLite maps the wal-index
    # from a file in THIS directory, so this is the filesystem that decides
    # whether a mapped page can be backed. The /dev/shm figures below are a
    # different filesystem entirely, and for an hour tonight they were read as
    # if they were this one. Named from /proc/self/mountinfo: no findmnt, no
    # zfs tooling, works in a container.
    try:
        out["data_fs"] = _fs_type(os.path.abspath(data_dir))
    except Exception:       # noqa: BLE001 - a name that cannot be read says so
        out["data_fs"] = ""
    try:
        import shutil
        du = shutil.disk_usage(data_dir)
        out["dir_free_mb"] = _mb(du.free)
        out["dir_total_mb"] = _mb(du.total)
    except OSError as e:
        out["dir_error"] = f"{type(e).__name__}: {e}"[:120]
    try:
        st = os.statvfs("/dev/shm")
        out["devshm_total_mb"] = _mb(st.f_frsize * st.f_blocks)
        out["devshm_free_mb"] = _mb(st.f_frsize * st.f_bavail)
    except OSError as e:
        out["devshm_error"] = f"{type(e).__name__}: {e}"[:120]
    return out


def wal_problem(res: dict) -> str:
    """Why a checkpoint did not finish, in the numbers that explain it.

    A checkpoint that fails silently is what a WAL stuck at the threshold
    looks like, so the failure carries its own evidence: how many pages moved,
    how big the WAL still is, what the data dir's filesystem has left, and how
    much shared memory the box gives a mapping."""
    env = res.get("env") or {}
    bits = []
    if res.get("err"):
        bits.append(str(res["err"])[:160])
    if res.get("busy"):
        bits.append("a reader or writer still held the database, so the "
                    "checkpoint could not finish")
    log_pages = res.get("log_pages")
    if log_pages and log_pages > 0:
        done = res.get("checkpointed") or 0
        bits.append(f"{max(0, done)} of {log_pages} WAL pages were copied")
    after = res.get("wal_after") or 0
    if after:
        bits.append(f"the WAL is still {after / 1024:.1f} KB")
    free = env.get("dir_free_mb")
    if free is not None:
        bits.append(f"the data dir's filesystem has {free} MB free")
    if env.get("dir_error"):
        bits.append(f"the data dir cannot be measured ({env['dir_error']})")
    if env.get("devshm_total_mb") is not None:
        bits.append(f"/dev/shm is {env['devshm_total_mb']} MB "
                    f"({env.get('devshm_free_mb')} MB free)")
    if env.get("shm_error"):
        bits.append(f"/dev/shm cannot be measured ({env['shm_error']})")
    return "; ".join(bits) or "the checkpoint did not finish"


def _record_backup(data_dir: str, backup_path: str, schema: int = 0) -> None:
    """Put a backup path in .previous-version, the file --rollback reads.

    The installer writes the record when it replaces the code and fills the
    backup in after 4c migrates. A migration that happens at boot has no
    installer step to do that, so it does it here: an existing record keeps
    its version, build, revision and schema and gains the backup; with no
    record at all one is written with what this build knows.
    """
    import json as _json
    path = os.path.join(data_dir, ".previous-version")
    rec = {}
    try:
        with open(path) as f:
            rec = _json.load(f) or {}
    except (OSError, ValueError):
        rec = {}
    rec["backup"] = backup_path
    rec.setdefault("version", "")
    rec.setdefault("build", "")
    rec.setdefault("revision", "")
    rec.setdefault("schema", int(schema or 0))
    try:
        with open(path, "w") as f:
            _json.dump(rec, f, indent=2)
    except OSError:
        pass


#: The words a question is made of rather than a thing he said (#157). A
#: search that requires them matches nothing: "what did I say about the
#: plumber" is four words of frame around one word of content. Kept here
#: rather than imported from style, because store is the low layer and the
#: style module pulls the reply shaper in with it.
_SEARCH_FRAME = frozenset("""
what when where who whom whose why how which did does do doing done i me my
mine you your yours we us our said say says saying tell told telling mention
mentioned mentioning talk talked talking about the a an and or but if is was
were be been being are am have has had having to of in on at for with from by
that this these those it its again back before earlier remember recall
anything something everything please could would should can will shall
""".split())

#: What a word is compared as: no edge punctuation, lower case. A question
#: typed with a "?" is the same word as the one in the row without it.
_SEARCH_EDGE = ".,!?;:\"'()[]{}"


def _plain(word) -> str:
    return str(word).strip(_SEARCH_EDGE).lower()


def history_search_words(query: str) -> list:
    """The words a history search looks for, in the order it looks for them.

    ONE DEFINITION, TWO READERS (#341, 12-20): the clause is built from this
    list and the tool names the same list when it says where it looked. A
    sentence built from a second reading of the query can name a word the
    search never used (#243's review), and a word whose edge punctuation was
    never stripped is searched as "plumber?", which matches nothing.

    The question's frame is dropped (#157) and the first six content words are
    kept. A query made only of frame has nothing to look for: searching the
    frame itself is how "what did I say" came back with the question (#341),
    so it searches nothing and the tool says so.
    """
    words = [w for w in (_plain(raw) for raw in str(query or "").split())
             if len(w) > 2]
    return [w for w in words if w not in _SEARCH_FRAME][:6]


#: The words a line opens with when it is asking something rather than
#: saying it (#341). Read only by _is_ask, and only with the rule below: an
#: ask that carries nothing the question did not is the question coming back.
_SEARCH_ASK = frozenset("""
what when where who whom whose why how which did does do is are was were can
could would should will shall have has had
""".split())


def _search_words(text) -> set:
    """The words a stored line carries that are its own, not the question's
    frame. Read only against an ask: an ask that adds none of them is the
    question coming back (#341). A statement is never held to this."""
    return {w for w in (_plain(raw) for raw in str(text or "").split())
            if len(w) > 2 and w not in _SEARCH_FRAME}


def _is_ask(text) -> bool:
    """Whether a stored line asks something instead of saying it."""
    s = str(text or "").strip()
    if s.endswith("?"):
        return True
    for raw in s.split():
        w = _plain(raw)
        if w:
            return w in _SEARCH_ASK
    return False



def carry_old_db(data_dir: str) -> bool:
    """Rename solus.db, with its -wal and -shm, to stick.db when only the old one is there.

    The project was called solus until 12-22 and its database file with it. The
    installer renames it when it moves an old install; this covers a data dir
    the installer never touched (a checkout run by hand). It runs before the
    file is opened, never over an existing stick.db, and all three files move
    together, so the write-ahead log stays with the database it belongs to.
    Returns whether it moved anything."""
    old = os.path.join(data_dir, "solus.db")
    new = os.path.join(data_dir, "stick.db")
    if os.path.exists(new) or not os.path.exists(old):
        return False
    for suf in ("", "-wal", "-shm"):
        if os.path.exists(old + suf):
            os.replace(old + suf, new + suf)
    return True


class Store:
    def __init__(self, data_dir: str, read_only: bool = False):
        os.makedirs(data_dir, exist_ok=True)
        os.makedirs(os.path.join(data_dir, "out"), exist_ok=True)
        if not read_only:
            carry_old_db(data_dir)
        #: the last assistant line written or attempted, per session (the
        #: floor under add_message's dedupe), and the ids of his messages
        self._said_mem: dict = {}
        self.user_rows_mem: set = set()
        #: rows a store that could not save refused, newest last
        self.row_losses: list = []
        self.loop_guard = False           # debug: warn on event-loop DB hits
        self.loop_warnings: list = []
        self.recovered_from = None        # set when a damaged db was set aside
        self.restored_backup = None       # snapshot name the restore came from
        self.migration = None             # what migrations.apply did on open
        self.upgrade_notice = ""          # what a pending migration will do
        self.data_dir = data_dir
        #: the statements of the transaction in flight, kept so a commit that
        #: has to be replayed after a reconnect is not lost (live 12-18)
        self._pending = []
        self._pending_overflow = False
        self._recovering = False
        #: set when a reconnect failed: the handle is closed and the next use
        #: of the connection has to reconnect before it can do anything
        self._reconnect_needed = False
        #: True for an inspection: read-only, no migration, nothing to take
        self.read_only = bool(read_only)
        #: the (device, inode) of the database and its two sides as this
        #: connection opened them; a path whose inode is not this one is not
        #: the file this connection is writing to
        self._ids = None
        # THE CLAIM EVERY WRITER HAS TO PASS (main 12-19): a second writable
        # Store in another process is refused here, naming the holder, because
        # a lock only binds the code that takes it and the only code taking it
        # used to be `solus` itself. Released in close(), and by the kernel if
        # this process dies. A filesystem without flock opens unlocked and says
        # so rather than refusing - see stick/dirlock.py.
        from . import dirlock
        # AN INSPECTION TAKES NO EXCLUSIVE CLAIM (12-19): a read-only Store
        # cannot write, so it has nothing to protect and must never be able to
        # lock the live agent out of its own directory. It asks for a shared
        # claim, which degrades to nothing while a writer holds it - the same
        # path health's read-only probe takes.
        self._dir_lock = dirlock.claim(data_dir, exclusive=not read_only)
        #: set when this store could not claim the directory: the filesystem
        #: has no flock. It runs anyway and the fact is in the kv, where the
        #: pulse and the doctor read it (main 12-19)
        self.dir_unlocked = self._dir_lock.get("unlocked") or ""
        # READ BEFORE ANYTHING OPENS THE DATABASE (#406): the open can
        # checkpoint or create the files this reads, so it is read from the
        # directory first. An inspection is not the process that crashed, so it
        # does not claim the signature.
        self.crash_signature = {} if read_only else crash_signature(data_dir)
        if self.crash_signature:
            self._log_line("store_crash_signature", **self.crash_signature)
        path = os.path.join(data_dir, "stick.db")
        if read_only and not os.path.exists(path) \
                and os.path.exists(os.path.join(data_dir, "solus.db")):
            # an inspection renames nothing: it reads the old file where it is
            path = os.path.join(data_dir, "solus.db")
        if self.read_only:
            # AN INSPECTION IS NOT A WRITER (12-18, re-cut 12-19). --status,
            # --budget and index status only read, and each of them used to
            # open the store read-write and close it again - an open-and-close
            # by a second process is one of the ways the live agent's -wal and
            # -shm disappear. A read-only connection cannot write, checkpoint
            # or unlink, so there is nothing here to take.
            self._open_read_only(path)
            self._vec_ok = None
            self._vec_checked = True
            self._write_touched = False
            return
        if self.dir_unlocked:
            # AFTER the open, because the kv is the database. A store that
            # cannot lock must still work AND must still be findable as
            # unlocked by whoever looks next.
            try:
                self.kv_set("store_dir_unlocked", self.dir_unlocked)
            except Exception:      # noqa: BLE001 - never stops a boot
                pass
        try:
            self._open(path)
        except sqlite3.DatabaseError as e:
            # a torn write or a full disk left a file sqlite cannot read:
            # keep it aside for inspection and start clean rather than
            # crash-looping on every boot
            if "locked" in str(e).lower():
                raise
            # ONLY CORRUPTION MAY TAKE THIS BRANCH (main 12-16). A missing
            # column is a DatabaseError too, and taking this branch on one
            # renamed a healthy store aside and came up on an empty one that
            # looked healthy: an index on an unadopted column did exactly that
            # on every older store. Renaming his data is the worst available
            # answer to a schema problem, so the question asked here is the
            # file's own integrity check and nothing else - a schema error
            # goes on to the migration path, which can name the column.
            # THREE ANSWERS, NOT TWO (main 12-18). This asked "does sqlite
            # complain", and a complaint is not a verdict: "disk I/O error",
            # "unable to open database file" and "database is locked" are all
            # complaints about a file that may be perfectly good. Only
            # corruption may rename his data aside, and a check that cannot
            # reach the file is its own answer - it refuses.
            _verdict, _why = self._corrupt_verdict(path)
            if _verdict != "corrupt":
                self._log_line("store_open_not_corruption", verdict=_verdict,
                               err=str(e)[:160], why=str(_why)[:200])
                raise
            stamp = time.strftime("%Y%m%d-%H%M%S")
            try:
                self.db.close()
            except Exception:
                pass
            aside = f"{path}.corrupt-{stamp}"
            moved = []
            for suf in ("", "-wal", "-shm"):
                if os.path.exists(path + suf):
                    os.replace(path + suf, aside + suf)
                    moved.append(path + suf)
            self.recovered_from = aside
            # survey 15: a damaged store is not a clean start while a
            # weekly snapshot survives - bring back the newest good one
            self.restored_backup = self._restore_backup(path)
            self._open(path)
            # IT MUST SAY SO IN THE JOURNAL, NOT ONLY IN A BOOT LINE (12-18).
            # This is the one place in the app that moves the database and its
            # two sides out from under a running install, and it used to leave
            # no line here at all: the journal could neither confirm nor rule
            # out that it had run, and establishing that on the box took a
            # reading of event fields. A path that replaces his store has to be
            # the loudest thing in the log.
            _with = self.restored_backup or "an empty store"
            try:
                if self.db.execute("SELECT 1 FROM kv LIMIT 1").fetchone():
                    _with = self.restored_backup or "the same file, reopened"
            except sqlite3.Error:
                _with = "a store that will not answer"
            self._log_line("store_corruption_set_aside", aside=aside,
                           moved=moved, verdict="corrupt",
                           why=str(_why)[:200], err=str(e)[:160],
                           reopened_with=_with)
        self._migrate()
        # semantic recall lane (B3): sqlite-vec present + the local
        # MiniLM model loadable. Both optional; FTS stays the fallback
        # and nothing about recall changes when this is False.
        self._vec_ok = None
        self._vec_checked = False
        self._purge_trash()             # startup: expired undo data goes
        self.db.commit()
        # A DELETED ROW TAKES ITS INDEX ENTRY WITH IT (12-19). add_message,
        # /compress and a resume keep vault_fts in step by hand; the budget's
        # message cut and memory compaction, clear_session, the app's clear,
        # a side thread's delete and group_forget_all did not, so the index
        # grew without bound between boots, orphaned hits took search slots
        # from live ones, every boot after a prune rebuilt the whole index,
        # and a forgotten group's words stayed in it on disk. A trigger covers
        # every path that deletes, agent.py's and budget.py's included. The
        # MATCH finds the entry through the full-text index (a plain `ref=?`
        # on FTS5 reads every row); the equality keeps it exact. Created here
        # rather than in SCHEMA, whose tables migrations parse by regex.
        # (tests/test_vault_unindex_on_delete.py)
        for _src, _tbl in (("message", "messages"), ("memory", "memory")):
            try:
                self.db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS {_tbl}_vault_unindex"
                    f" AFTER DELETE ON {_tbl} BEGIN"
                    " DELETE FROM vault_fts WHERE vault_fts MATCH"
                    " 'ref : \"' || old.id || '\"'"
                    f" AND source='{_src}' AND ref=CAST(old.id AS TEXT);"
                    " END")
                self.db.commit()
            except sqlite3.Error as e:
                self._log_line("vault_trigger_failed", table=_tbl,
                               err=str(e)[:160])
        # the search index is derived: an empty one (fresh install, an
        # upgrade, a deleted db) re-derives from its sources once here
        try:
            has_vault = self.db.execute(
                "SELECT 1 FROM vault_fts LIMIT 1").fetchone()
            if not has_vault or not self.vault_fts_intact():
                # a non-empty index that has drifted is the case the empty
                # check never saw (12-16)
                self.rebuild_vault_fts()
                if has_vault:
                    self._log_line("vault_index_rebuilt")
        except sqlite3.Error as e:
            self._log_line("vault_index_skipped", err=str(e)[:160])
        # THE MEMORY INDEX HAS ITS OWN SOURCES AND ITS OWN FAILURE (12-16):
        # memory_fts is external-content, so it is derived from memory and
        # has to be re-derived when the two disagree. A row whose index entry
        # went missing reads as a fact he never said - it is in the table and
        # unreachable by the query that should find it. The check is FTS5's
        # own, with the argument that makes it compare against the content
        # table; without it the check only looks at the index's internal
        # structure and passes on an index that has lost rows.
        # (sqlite.org/fts5.html "the integrity-check command"; the same
        # family of commands sqlite-utils uses in rebuild_fts.)
        try:
            has_rows = self.db.execute(
                "SELECT 1 FROM memory LIMIT 1").fetchone()
            has_index = self.db.execute(
                "SELECT 1 FROM memory_fts LIMIT 1").fetchone()
            if has_rows and (not has_index or not self.memory_fts_intact()):
                self.rebuild_memory_fts()
                self._log_line("memory_index_rebuilt",
                               rows=has_rows and "present" or "none")
        except sqlite3.Error as e:
            # a broken index never blocks a boot, and it is never silent
            self._log_line("memory_rebuild_skipped", err=str(e)[:160])
        # the document index has its own sources, so it is asked separately:
        # chunks without an index is a document that was seen and reads as
        # never seen (12-16)
        try:
            has_chunks = self.db.execute(
                "SELECT 1 FROM document_chunks LIMIT 1").fetchone()
            has_index = self.db.execute(
                "SELECT 1 FROM document_fts LIMIT 1").fetchone()
            if has_chunks and (not has_index
                               or not self.document_fts_intact()):
                # FTS5's own consistency check, with the argument that makes
                # it compare the index against an external content table
                # (sqlite.org/fts5.html, "the integrity-check command")
                self.rebuild_document_fts()
                self._log_line("document_index_rebuilt",
                               chunks=has_chunks and "present" or "none")
        except sqlite3.Error as e:
            # a broken index never blocks a boot, but it is never silent
            # either: the failure is in the log with the reason (12-16)
            self._log_line("document_rebuild_skipped", err=str(e)[:160])

    def _restore_backup(self, path: str) -> str:
        """Survey 15 recovery: after a damaged stick.db is set aside, copy
        the newest good copy of the database into place, with its memory
        files.

        A copy taken before a data migration counts as a restore point: it is
        the one he needs when a migration is what went wrong, and it is the
        database alone, so only a weekly snapshot brings memory files with
        it. A copy is trusted only after its own integrity check passes; bad
        ones are skipped, at most 4 are tried, and then the boot is a clean
        start with the story in the trace. Straight-line, so it can never
        loop; internal boot code, not a worker write. Returns the copy's
        filename used, or None."""
        import shutil
        from . import backupcheck
        bdir = os.path.join(self.data_dir, "backups")
        for r in backupcheck.restore_points(self.data_dir)[:4]:
            cand = r["path"]
            try:
                probe = sqlite3.connect(cand)
                try:
                    ok = probe.execute(
                        "PRAGMA integrity_check").fetchone()[0] == "ok"
                finally:
                    probe.close()
            except sqlite3.DatabaseError:
                continue            # a bad copy is skipped, not trusted
            if not ok:
                continue
            shutil.copy2(cand, path)
            if r["kind"] == "snapshot":
                stamp = r["stamp"]
                try:
                    names = os.listdir(bdir)
                except OSError:
                    names = []
                for f in names:
                    if f.startswith(stamp + "-"):
                        shutil.copy2(os.path.join(bdir, f),
                                     os.path.join(self.data_dir,
                                                  f[len(stamp) + 1:]))
            return r["name"]
        return None

    def restore_from_point(self, name: str) -> dict:
        """Put a named copy of the database back over the live one.

        Destructive by nature - everything written since that copy is gone -
        so the live database is copied first and its name is returned, which
        makes this restore itself undoable. The copy is integrity-checked
        before anything is touched, the store is reopened and migrated
        forward afterwards, so a copy taken before a migration comes back at
        the current schema rather than refusing to open. Returns
        {ok, from, safety, error, schema, messages, facts}."""
        import shutil
        from . import backupcheck, migrations
        data = self.data_dir
        path = os.path.join(data, "stick.db")
        wanted = (name or "").strip()
        point = None
        for r in backupcheck.restore_points(data):
            if r["name"] == wanted or r["name"].lower() == wanted.lower():
                point = r
                break
        if not point:
            return {"ok": False, "error": "there is no copy by that name",
                    "from": "", "safety": ""}
        try:
            probe = sqlite3.connect(point["path"])
            try:
                ok = probe.execute(
                    "PRAGMA integrity_check").fetchone()[0] == "ok"
            finally:
                probe.close()
        except sqlite3.Error as e:
            return {"ok": False, "from": point["name"], "safety": "",
                    "error": "it will not open (" + words(e) + ")"}
        if not ok:
            return {"ok": False, "from": point["name"], "safety": "",
                    "error": "its own integrity check fails"}
        safety = migrations.backup(path, data, "before-restore")
        if not safety:
            # no way back: refusing is the only honest answer
            return {"ok": False, "from": point["name"], "safety": "",
                    "error": "I could not copy what is here now first, so "
                             "restoring would not be undoable"}
        try:
            self.db.close()
        except sqlite3.Error:
            pass
        for suf in ("-wal", "-shm"):
            if os.path.exists(path + suf):
                os.remove(path + suf)
        shutil.copy2(point["path"], path)
        if point["kind"] == "snapshot":
            bdir = os.path.dirname(point["path"])
            stamp = point["stamp"]
            for f in os.listdir(bdir):
                if f.startswith(stamp + "-"):
                    shutil.copy2(os.path.join(bdir, f),
                                 os.path.join(data, f[len(stamp) + 1:]))
        self._open(path)
        self._migrate()
        self.restored_backup = point["name"]
        try:
            messages = int(self.db.execute(
                "SELECT count(*) FROM messages").fetchone()[0])
            facts = int(self.db.execute(
                "SELECT count(*) FROM memory").fetchone()[0])
        except sqlite3.Error:
            messages, facts = 0, 0
        return {"ok": True, "from": point["name"],
                "safety": os.path.basename(safety), "error": "",
                "schema": migrations.version(self.db), "messages": messages,
                "facts": facts}

    def _log_line(self, event: str, **fields) -> None:
        """One JSON line in data/log.jsonl, the same shape the agent writes.
        The store needs this before the agent exists (a migration notice on
        open), so it is a small local writer, not a dependency on agent.py.
        A trace never breaks the thing it traces."""
        import json as _json
        from .redact import scrub_log_obj
        path = os.path.join(self.data_dir, "log.jsonl")
        try:
            try:
                if os.path.getsize(path) > 4 * 1024 * 1024:
                    os.replace(path, path + ".1")
            except OSError:
                pass
            # the same boundary the agent's trace uses: this writer had none,
            # so a store-side line held whatever it was handed (main 12-16)
            # WHICH PROCESS WROTE THIS LINE (12-21): the app and a worker
            # subprocess share this file, so two processes each reporting once
            # reads as one process reporting twice, and a fault in the worker
            # is indistinguishable from the same fault in the app. pid and
            # thread are unconditional: a line that cannot say who wrote it is
            # not evidence.
            body, _n = scrub_log_obj({"ts": time.time(), "event": event,
                                      "pid": os.getpid(),
                                      "thread": threading.current_thread().name,
                                      **fields})
            with open(path, "a", encoding="utf-8") as f:
                f.write(_json.dumps(body)[:1400] + "\n")
        except OSError:
            pass

    #: what sqlite says about a file that is damaged rather than merely
    #: unreachable. Integrity check reports corruption in these words; anything
    #: else that goes wrong on the way to the check is not a verdict about the
    #: data.
    _CORRUPT_WORDS = ("malformed", "not a database", "in the database",
                      "*** ", "integrity_check", "file is encrypted")

    @classmethod
    def _corrupt_verdict(cls, path: str) -> tuple:
        """Three answers about a file the store could not open.

        "ok"      sqlite read it and found nothing wrong
        "corrupt" sqlite read it and said it is damaged: the only answer that
                  may move his data aside
        "unknown" the check could not be made - no permission, no disk, no
                  file - and the caller must refuse to touch anything

        The middle answer used to be every answer that was not "ok" (12-17),
        and then a permission error renamed a healthy store aside. A check that
        cannot look is not a check that found something.
        """
        try:
            with open(path, "rb") as fh:
                fh.read(16)
        except PermissionError:
            return ("unknown", "this account may not read the file")
        except OSError as e:
            # THE ERROR'S OWN WORDS, NOT ITS CLASS (12-18). This reason
            # is read by him - it is the sentence beside a page or a
            # backup that will not open - so a Python class name in it
            # says machinery where the store could say what went wrong.
            # tests/test_sentences_say_why_not_what.py holds the rule
            # across solus/; this line was the one it found.
            return ("unknown", words(e)[:160])
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                                  timeout=2.0)
            try:
                row = con.execute("PRAGMA integrity_check").fetchone()
            finally:
                con.close()
        except sqlite3.Error as e:
            msg = str(e) or "it will not open"
            low = msg.lower()
            if any(w in low for w in cls._CORRUPT_WORDS):
                return ("corrupt", msg)
            return ("unknown", msg)
        said = str((row[0] if row else "") or "")
        if said.strip().lower() in ("", "ok"):
            return ("ok", said)
        return ("corrupt", said)

    @staticmethod
    def _corrupt_file(path: str) -> str:
        """What sqlite itself says about the file: "ok", or the complaint.

        Used to decide whether the corrupt-store branch may run at all. A
        DatabaseError is not evidence of a damaged file - a schema error is
        one too - so the branch asks the file directly instead of inferring
        corruption from whatever raised.

        A FILE THIS PROCESS MAY NOT OPEN IS NOT A FILE SQLITE CONDEMNED
        (12-17). sqlite answers "unable to open database file" for a
        permission problem too, and that string is not "ok", so the branch
        below would rename a healthy store aside and come up on an empty one -
        the same shape as the backup check that called a root-owned copy
        broken. The read is tried here first; a file this account cannot read
        returns "" ("not judged"), and the caller refuses to treat it as
        corruption. Renaming his data is only ever allowed on a verdict about
        the data.
        """
        try:
            with open(path, "rb") as fh:
                fh.read(16)
        except PermissionError:
            # not judged: this account may not read the file, and the caller
            # must not rename data on a permission
            return ""
        except OSError:
            return ""
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                                  timeout=2.0)
            try:
                row = con.execute("PRAGMA integrity_check").fetchone()
            finally:
                con.close()
        except sqlite3.Error as e:
            return str(e) or "it will not open"
        return str((row[0] if row else "") or "")

    def _open_read_only(self, path: str) -> None:
        """The store opened so that it cannot write, checkpoint or unlink.

        `mode=ro` from the first byte, and none of the boot work that writes:
        no pragma that changes the file, no schema, no migration, no purge, no
        index rebuild. A read-only connection cannot remove the -wal and -shm a
        live process holds, which is the whole reason this mode exists.
        """
        # MODE=RO ALONE IS NOT ENOUGH (measured 12-19): a plain read-only
        # connection to a QUIET WAL database creates stick.db-shm and
        # stick.db-wal in the data dir - the same class of file whose removal
        # costs the live agent its WAL. So the connection is chosen from what
        # is on disk:
        #   - a writer is there (-shm exists) or a WAL is sitting there: mode=ro
        #     joins it, creates nothing new, and sees the committed frames;
        #   - the store is quiet with no WAL: immutable=1 reads it with no
        #     locks and no sidecars at all.
        shm = path + "-shm"
        wal = path + "-wal"
        try:
            wal_bytes = os.path.getsize(wal)
        except OSError:
            wal_bytes = 0
        if os.path.exists(shm) or wal_bytes > 0:
            uri = "file:%s?mode=ro" % path
        else:
            uri = "file:%s?immutable=1" % path
        raw = sqlite3.connect(uri, uri=True, timeout=2.0,
                              check_same_thread=False)
        raw.row_factory = sqlite3.Row
        self.db = _GuardedDB(raw, self)
        self._ids = self._identities()

    def _open(self, path: str) -> None:
        raw = sqlite3.connect(path, check_same_thread=False)
        raw.row_factory = sqlite3.Row
        try:
            # worker subprocesses share this file: WAL so readers never
            # block the writer, a busy timeout so a locked write retries
            # instead of erroring the job
            raw.execute("PRAGMA journal_mode="
                        + wanted_journal_mode(self.data_dir))
            raw.execute("PRAGMA busy_timeout=3000")
            # THE WAL'S OWN LIMIT, SET RATHER THAN ASSUMED (main 12-17): with
            # no pragma the limit is SQLite's default of 1000 pages, which is
            # exactly the size a WAL sat at on the deployed box while the
            # checkpoint that should have moved it kept failing. The value is
            # the same; what changes is that the log says what it is.
            raw.execute(
                f"PRAGMA wal_autocheckpoint={WAL_AUTOCHECKPOINT_PAGES}")
        except sqlite3.Error:
            pass
        #: set when a write statement has run and not yet committed, so a
        #: successful commit is what resets the failure count (main 12-17)
        self._write_touched = False
        self.db = _GuardedDB(raw, self)
        # WHAT THE CONNECTION ACTUALLY GOT, not what was asked for (main
        # 12-17): a pragma that silently did not apply is the difference
        # between a WAL that truncates and one that grows, and mmap_size=0 is
        # the fact that rules out the classic truncated-mapping SIGBUS. Both
        # are written at every open, next to the sizes a checkpoint depends
        # on, so the next crash has the answer in the log before it happens.
        try:
            got = {}
            for _k in ("journal_mode", "wal_autocheckpoint", "page_size",
                       "mmap_size", "synchronous"):
                _row = raw.execute(f"PRAGMA {_k}").fetchone()
                got[_k] = (_row[0] if _row is not None else None)
            _env = wal_env(self.data_dir)
            try:
                _hold = self.other_holders()
                got["holders"] = len(_hold.get("others") or [])
                got["holder_pids"] = [h.get("pid")
                                      for h in (_hold.get("others") or [])][:6]
            except Exception:       # noqa: BLE001 - a trace never blocks
                pass
            # FREE SPACE, EVERY TIME IT OPENS (main 12-19): not a refusal - a
            # box at 71% is not broken - but a number in the log at every boot
            # and every checkpoint, so a trend is visible without anyone going
            # looking for it. A write to a mapped page that the filesystem
            # cannot back is a SIGBUS, not an error, so space is a crash
            # ingredient on a filesystem that maps.
            _free = _env.get("dir_free_mb")
            if _free is not None and _free < LOW_SPACE_MB:
                self._log_line("store_low_space", free_mb=_free,
                               data_fs=_env.get("data_fs") or "",
                               dir=self.data_dir,
                               threshold_mb=LOW_SPACE_MB)
            self._log_line("wal_config", **got,
                           wal_kb=round(_env["wal_bytes"] / 1024, 1),
                           dir_free_mb=_env["dir_free_mb"],
                           devshm_mb=_env["devshm_total_mb"],
                           devshm_free_mb=_env["devshm_free_mb"],
                           data_fs=_env.get("data_fs") or "")
        except Exception:       # noqa: BLE001 - a trace never blocks an open
            pass
        # THE VERSION IS CHECKED BEFORE ANY DDL RUNS (main 12-16). A store
        # written by a newer build has to be refused with a plain line, and
        # that refusal has to come before the schema executes: a CREATE on a
        # table a newer build changed raises a DatabaseError first, the open
        # path takes a DatabaseError for corruption, and his store is set
        # aside and replaced by an empty one that looks healthy. The order at
        # open is fixed, and stated here for the next schema change, which
        # will be tempted to do it the other way for the same reason:
        #   1. the version, and the TooNew refusal
        #   2. the numbered migrations
        #   3. the columns SCHEMA declares that the stored tables lack
        #   4. anything that depends on those columns - an index included
        from . import migrations as _mig
        _found = _mig.version(self.db)
        if _found > _mig.CURRENT:
            raise _mig.TooNew(_found)
        self.db.executescript(SCHEMA)
        # THE FILES THIS CONNECTION OPENED, recorded after the pragmas have
        # created them, so a later reading has something true to compare to
        self._ids = self._identities()

    def journal_mode(self) -> str:
        """The mode this connection is actually in, lowercased by SQLite."""
        try:
            row = self.db.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]).lower() if row is not None else ""
        except Exception:       # noqa: BLE001 - unknown means "not WAL"
            return ""

    def in_wal(self) -> bool:
        return self.journal_mode() == "wal"

    def wal_on_disk(self) -> bool:
        """Whether the database FILE is in WAL mode, without a connection.

        THE CHECKPOINT MUST NOT TOUCH THE APP'S CONNECTION (main 12-17). It
        asks this question first, and asking it through self.db put it back on
        the one lock every writer shares: with a write transaction held open
        across an await, a checkpoint waited 5,002.4 ms for that lock - the
        exact stall the separate connection was built to remove (measured
        12-19, tests test_the_checkpoint_does_not_use_the_app_connection and
        test_a_held_write_transaction_cannot_block_the_checkpoint, both red
        on main before this).

        Bytes 18 and 19 of the header are the write and read versions SQLite
        records for the mode the file is in; 2 is WAL. A file read takes no
        lock, and it is the file's own answer rather than one connection's
        memory of it. A file that cannot be read is "not WAL": the checkpoint
        then does nothing and says why.
        """
        # A DESCRIPTOR KEPT OPEN, NEVER ONE CLOSED (#282, 12-23): open() and
        # close() on stick.db released every POSIX lock this process held on
        # it, because closing any descriptor of a file drops them all. The
        # header is read from one descriptor opened once and kept for the
        # life of the store, so reading it never closes anything.
        try:
            fd = self.__dict__.get("_header_fd")
            if fd is None:
                fd = os.open(os.path.join(self.data_dir, "stick.db"),
                             os.O_RDONLY)
                self._header_fd = fd
            head = os.pread(fd, 20, 0)
        except OSError:
            return False
        return len(head) >= 20 and head[18] == 2 and head[19] == 2

    def vacuum_enabled(self) -> bool:
        """Whether this store may rewrite itself to reclaim free pages.

        Off unless something says otherwise: STICK_VACUUM=1, or the kv key
        vacuum_enabled set to 1. A store that cannot read the kv (a fresh one)
        answers no, which is the safe direction.
        """
        try:
            if str(os.environ.get("STICK_VACUUM") or "") == "1":
                return True
            row = self.db.execute(
                "SELECT v FROM kv WHERE k='vacuum_enabled'").fetchone()
            return bool(row) and str(row[0]) == "1"
        except Exception:       # noqa: BLE001 - unknown means off
            return False

    def other_holders(self) -> dict:
        """Anyone but this process with the database or its sides open.

        THE DANGEROUS OPERATIONS ASK BEFORE THEY RUN (main 12-19). VACUUM
        rewrites the whole file in place and a TRUNCATE checkpoint cuts the WAL
        down; both are safe for this connection and unsafe for any other
        process that has the file open, because SQLite memory-maps the -shm and
        a mapping whose backing goes away is a SIGBUS, not an error. The claim
        keeps other WRITERS out; readers take no claim, so the question is asked
        of the system instead: a fuser-style scan, the one health already has.
        """
        try:
            from .health import _holders
            got = _holders(self.data_dir)
        except Exception:       # noqa: BLE001 - a scan never blocks an operation
            return {"checked": False, "others": [], "own": [], "scanned": 0}
        mine = str(os.getpid())
        others = [h for h in (got.get("holders") or [])
                  if str(h.get("pid")) != mine]
        return {"checked": bool(got.get("checked")), "others": others,
                "own": got.get("own") or [], "scanned": got.get("scanned") or 0}

    def wal_checkpoint(self, mode: str = "PASSIVE",
                       busy_ms: int = WAL_CHECKPOINT_BUSY_MS) -> dict:
        """One checkpoint, on its own connection, and its own result.

        NOT ON THE APP'S CONNECTION (main 12-17, measured): every writer in
        the process shares one connection behind one lock, and a checkpoint
        on that connection held the lock for the whole busy timeout - with a
        reader holding a snapshot, an ordinary kv write waited 2,997.7 ms
        against a 0.7 ms p50 (probe: 20 writes, one 3 s stall, every time).
        On a box where the loop thread does its own DB work, that is the
        event loop frozen for the length of the wait, which is the shape of a
        bot that stops polling and stops pulsing while nothing raises.

        So this opens its own connection, waits at most busy_ms for SQLite's
        locks, and closes it. A checkpoint that cannot finish is a busy
        result in a quarter of a second, never a stall in the writer's path.

        PRAGMA wal_checkpoint returns (busy, log, checkpointed): whether
        anything stopped it, the frames in the WAL, and the frames copied.
        The outcome is written to the log either way, and a failure carries
        the sizes that explain it, so "the WAL is 4.1 MB and has not moved"
        is a fact the log holds before a crash rather than one found after it
        (main 12-17). Never raises: a checkpoint that could not run is a
        result, and the caller gets it.
        """
        out = {"ok": False, "mode": mode, "busy": None, "log_pages": None,
               "checkpointed": None, "wal_before": 0, "wal_after": 0,
               "env": {}, "err": "", "why": ""}
        # A TRUNCATE CUTS THE WAL DOWN (main 12-19): that is the mode that can
        # pull a file out from under another process's mapping of the -shm, and
        # a reader - health, the doctor, a backup - takes no claim, so the claim
        # cannot exclude it. Asked of the system instead, and a skip is a log
        # line rather than silence.
        if not self.wal_on_disk():
            # NO WAL, NO CHECKPOINT (12-19): in a rollback journal there is
            # nothing to checkpoint and nothing mapped to cut down. The loop
            # stays; it just has nothing to do, so the switch can be turned
            # back without re-wiring anything.
            out["why"] = "not in WAL mode: nothing to checkpoint"
            out["skipped"] = True
            return out
        if str(mode).upper() == "TRUNCATE":
            _hold = self.other_holders()
            if _hold.get("others"):
                out["why"] = ("another process has the store open: "
                              + ", ".join(str(h.get("pid"))
                                          for h in _hold["others"][:4]))
                out["skipped"] = True
                try:
                    self._log_line("wal_checkpoint_skipped", why=out["why"],
                                   holders=len(_hold["others"]),
                                   wal_kb=round((out["env"].get("wal_bytes")
                                                 or 0) / 1024, 1))
                except Exception:   # noqa: BLE001 - a trace never blocks
                    pass
                return out
        try:
            out["env"] = wal_env(self.data_dir)
            out["wal_before"] = out["env"].get("wal_bytes") or 0
        except Exception as e:      # noqa: BLE001 - measured, not required
            out["err"] = f"{type(e).__name__}: {e}"[:160]
        started = time.time()
        con = None
        try:
            con = sqlite3.connect(
                os.path.join(self.data_dir, "stick.db"),
                timeout=max(0, busy_ms) / 1000.0)
            con.execute(f"PRAGMA busy_timeout={int(max(0, busy_ms))}")
            row = con.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
            if row is not None:
                out["busy"] = int(row[0])
                out["log_pages"] = int(row[1])
                out["checkpointed"] = int(row[2])
        except sqlite3.Error as e:
            out["err"] = f"{type(e).__name__}: {e}"[:160]
        finally:
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass
        out["took_ms"] = round((time.time() - started) * 1000)
        try:
            out["env"] = wal_env(self.data_dir)
            out["wal_after"] = out["env"].get("wal_bytes") or 0
        except Exception:           # noqa: BLE001
            pass
        pages = out["log_pages"] if (out["log_pages"] or 0) > 0 else 0
        # A PASSIVE CHECKPOINT THAT MEETS A READER IS NOT A FAILURE (main
        # 12-19). A reader holding a read mark stops PASSIVE at that mark, and
        # on this box that is every health probe and every doctor run - so the
        # old criterion would have logged wal_checkpoint_failed several times
        # an hour and put a healthy store in the doctor's trouble column. It
        # does not always say busy either: measured 12-19, a reader at the
        # start of the WAL left busy=0 with 280 of 1,133 frames copied.
        # THE PAGES MOVED, NOT THE BUSY FLAG (main 12-19, measured): busy is
        # not the signal. A reader that took its snapshot before the writes
        # leaves PASSIVE reporting busy=0 with nothing copied (1,133 frames
        # in, 0 out), and a write transaction held open across an await leaves
        # it reporting busy=0 with the pages copied anyway. So the three facts
        # are an error, whether any page moved, and whether the pass finished:
        #   an error                 -> failure, with its numbers
        #   some pages, not all      -> an ordinary line; busy=1 if it says so
        #   no page at all, pages>0  -> its own line: a reader is holding it
        out["held"] = False
        moved = out["checkpointed"] or 0
        if out["err"]:
            out["ok"] = False
        elif str(mode).upper() == "TRUNCATE":
            # TRUNCATE is the mode that means "the WAL is empty afterwards",
            # and it is still available explicitly
            out["ok"] = out["wal_after"] == 0
        elif pages and moved == 0:
            out["ok"] = False
            out["held"] = True
        else:
            out["ok"] = True
        if not out["ok"]:
            out["why"] = wal_problem(out)
        fields = {"mode": mode, "ok": out["ok"], "busy": out["busy"],
                  "took_ms": out["took_ms"],
                  "log_pages": out["log_pages"],
                  "checkpointed": out["checkpointed"],
                  "wal_kb_before": round(out["wal_before"] / 1024, 1),
                  "wal_kb_after": round(out["wal_after"] / 1024, 1),
                  "dir_free_mb": out["env"].get("dir_free_mb"),
                  "devshm_mb": out["env"].get("devshm_total_mb"),
                  "devshm_free_mb": out["env"].get("devshm_free_mb"),
                  "data_fs": out["env"].get("data_fs")}
        # WHO ELSE HAD THE FILE OPEN, ON EVERY CHECKPOINT (main 12-19). The log
        # could not answer "what was holding the -shm at 21:49:17" because
        # nothing wrote it down, and the next crash would have had the same
        # gap. One /proc scan every five minutes, named in the line that is
        # already there.
        try:
            _hold = self.other_holders()
            fields["holders"] = len(_hold.get("others") or [])
            fields["holder_pids"] = [h.get("pid")
                                     for h in (_hold.get("others") or [])][:6]
            fields["holders_checked"] = bool(_hold.get("checked"))
        except Exception:           # noqa: BLE001 - a trace never blocks
            pass
        # TRACED BY THE STORE, NOT BY THE CALLER (main 12-17): the result
        # belongs to the thing that ran the checkpoint, so a worker process
        # that checkpoints gets the same line as the agent.
        try:
            if out["held"]:
                self._log_line("wal_checkpoint_held",
                               why="a reader is holding the database, so "
                                   "nothing could be copied this pass",
                               **fields)
            elif out["ok"]:
                self._log_line("wal_checkpoint", **fields)
            else:
                self._log_line("wal_checkpoint_failed",
                               why=out["why"][:300], **fields)
            # A CHECKPOINT THAT WAITED SAYS SO (main 12-17): the wait is the
            # thing that could reach the writer, so it gets its own line
            # rather than being inferred from a gap in the log.
            if int(out.get("took_ms") or 0) >= WAL_CHECKPOINT_WAIT_MS:
                self._log_line("wal_checkpoint_waited",
                               took_ms=out["took_ms"], busy=out["busy"],
                               ok=out["ok"])
        except Exception:           # noqa: BLE001 - a trace never breaks it
            pass
        return out

    def wal_checkpoint_tick(self) -> dict:
        """The five-minute pass: PASSIVE, and a RESTART only if it starves.

        WHY PASSIVE AND NOT TRUNCATE (main 12-19). TRUNCATE returns the WAL to
        frame 0, and after that the wal-index has to be reset and re-backfilled
        as new frames arrive - the moment of maximum churn in the mapped -shm.
        Two of the three covered crashes sat within a minute of a TRUNCATE and
        nothing else in the log correlates at all. PASSIVE writes the pages
        back and leaves the log at its size for reuse, so the index stays valid
        and only the checkpoint mark moves.

        HONEST LIMIT, in main's words: PASSIVE does not remove the mapped -shm.
        If the cause is the mapping failing to be backed rather than the
        truncation churn, this changes nothing and we learn that in a week.

        A PASSIVE checkpoint can starve: a reader holding a read mark stops it,
        and SQLite's own autocheckpoint runs the same mode, so it will not save
        us either. So past WAL_ESCALATE_BYTES on WAL_ESCALATE_PASSES
        consecutive passes, one RESTART is run - it waits for readers up to the
        busy timeout and then gives up honestly - and the escalation is logged
        with both numbers.
        """
        out = self.wal_checkpoint("PASSIVE")
        try:
            after = out.get("wal_after") or 0
            if after > WAL_ESCALATE_BYTES:
                self._wal_starved = getattr(self, "_wal_starved", 0) + 1
            else:
                self._wal_starved = 0
            if self._wal_starved >= WAL_ESCALATE_PASSES:
                self._wal_starved = 0
                esc = self.wal_checkpoint("RESTART")
                out["escalated"] = esc
                self._log_line(
                    "wal_checkpoint_escalated",
                    why="a passive checkpoint left the WAL growing for "
                        + str(WAL_ESCALATE_PASSES) + " passes",
                    wal_kb_before=round(after / 1024, 1),
                    wal_kb_after=round((esc.get("wal_after") or 0) / 1024, 1),
                    ok=bool(esc.get("ok")))
        except Exception:       # noqa: BLE001 - the tick never raises
            pass
        return out

    def _migrate(self) -> None:
        """Bring an old database forward through the numbered migrations in
        migrations.py: one at a time, in order, each in its own transaction,
        with the version recorded in the database. A migration that fails
        rolls back and leaves the store where it was; a store written by a
        newer build refuses to open (TooNew) rather than being mangled by
        this one. `self.migration` carries what happened, including the
        backup a data migration took."""
        from . import migrations, releases
        path = os.path.join(self.data_dir, "stick.db")
        # before anything runs: say which migrations are needed and what
        # they will do to his data, so the log holds the notice even when the
        # migration then fails
        found = migrations.version(self.db)
        todo = migrations.pending(found)
        # a brand-new store needs no notice: there is nothing of his in it
        if todo and (found > 0 or migrations.has_data(self.db)):
            self.upgrade_notice = releases.upgrade_notice(todo)
        if self.upgrade_notice:
            self._log_line("migration", notice=self.upgrade_notice,
                           to=[m.version for m in todo])
        # THE RECORD MUST NEVER BE EMPTY WHEN THE SCHEMA MOVED (main 8-26).
        # Two paths can move the schema: install.sh's 4c/9, and this open.
        # When 4c refuses because a live process holds the dir, the installer
        # still starts the agent, and the migration then happens here - the
        # box ends correct but the record has no backup, so rollback_plan
        # refuses with "no pre-migration backup was recorded: restore one by
        # hand" on the one day he needs to go back. So this takes the backup
        # itself, before it migrates, and writes it where the installer writes
        # it. Taken for every pending migration, not only the ones a
        # classifier called data=True: a file copy costs nothing next to the
        # moments that matter, and rollback must not depend on someone having
        # classified a migration correctly.
        # NOT FOR A BRAND-NEW STORE, WHICH IS THE SAME QUESTION THE NOTICE
        # ABOVE ASKS (gate, 8-26): `found > 0` alone is not "has something of
        # his in it" - a store with data and no recorded version is a real
        # case, and with the narrower test it got backups and no record, so
        # rollback_plan answered "no previous version recorded" while the
        # copies sat on disk. A genuinely new store has no data, so has_data
        # is False there and nothing is written.
        if todo and (found > 0 or migrations.has_data(self.db)):
            try:
                _bk = migrations.backup(
                    path, self.data_dir,
                    "v%d" % int(migrations.CURRENT))
                if _bk:
                    _record_backup(self.data_dir, _bk, found)
            except Exception:      # noqa: BLE001 - a backup that cannot be
                pass               # made must not stop the open; apply() has
                #                    its own rule for the migrations that
                #                    change data
        try:
            self.migration = migrations.apply(self.db, path, self.data_dir,
                                              SCHEMA)
        except migrations.TooNew:
            raise
        except migrations.MigrationError as e:
            self.migration = {"from": migrations.version(self.db),
                              "to": migrations.version(self.db),
                              "applied": [], "backup": "",
                              "failed": {"version": e.version,
                                         "name": e.name,
                                         "error": e.error}}
            raise
        # A COLUMN CAN ARRIVE WITHOUT A VERSION MOVING (live 12-16): SCHEMA
        # gained tasks.depth, CREATE TABLE IF NOT EXISTS left the existing
        # table alone, and because his store was already at this build's
        # version there was no migration pending to add it. Every turn then
        # died in task_create on "table tasks has no column named depth",
        # which surfaced as "Something broke on my side" and nothing else.
        # So the columns are adopted on every open, asked of the real table
        # rather than of the version, and whatever arrives is logged.
        try:
            # BOTH PATHS COUNT (gate, 12-16): a migration that ran above may
            # have adopted the column (the baseline does), in which case this
            # pass finds nothing to add - and recording only this pass left
            # the doctor unable to say what the earlier start did. The
            # migration path reports its own additions, and the two are
            # merged here so the record is complete whichever one did it.
            added = list((self.migration or {}).get("columns_added") or [])
            for c in migrations.add_missing_columns(self.db, SCHEMA):
                if c not in added:
                    added.append(c)
            if added:
                self.db.commit()
                self._log_line("schema_columns_added", columns=added)
                self.migration["columns_added"] = added
                # AND IT IS WRITTEN DOWN WHERE A LATER PROCESS CAN SEE IT
                # (12-16): the doctor runs read-only against a stopped
                # instance, so a dict in this process's memory is gone by the
                # time anyone asks. A column adopted yesterday has to still
                # be visible today.
                try:
                    self.kv_set("schema_columns_added", json.dumps(
                        {"ts": time.time(), "columns": added}))
                except Exception:   # noqa: BLE001 - a note never blocks
                    pass
        except sqlite3.Error as e:
            self._log_line("schema_columns_failed", err=str(e)[:160])
        # AN INDEX ON AN ADOPTED COLUMN IS BUILT AFTER THE COLUMN ARRIVES
        # (main 12-16). idx_messages_msg sat in SCHEMA, which runs at open
        # before the columns are adopted, so on a store whose messages table
        # predated msg_id the CREATE INDEX raised "no such column: msg_id".
        # That is a DatabaseError, which the open path took for corruption: it
        # renamed his store aside and came up on a clean one. Anything that
        # needs a column the adopt step adds belongs here, after it has run.
        try:
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_msg"
                " ON messages(session, role, msg_id)")
            self.db.commit()
        except sqlite3.Error as e:
            self._log_line("schema_index_failed", index="idx_messages_msg",
                           err=str(e)[:160])
        # THE LOOKUPS EVERY TURN MAKES HAVE AN INDEX (12-19). turns gets a
        # row per inbound message and tasks one per job, nothing deletes
        # either, and every turn asks both by columns that had no index:
        # turn_seen_answered and turns_open on turns, last_delivered_task,
        # running_tasks and open_tasks_of on tasks. Each was a scan of the
        # whole table, a cost that grows for as long as the box runs (4.4 and
        # 5.5 ms a call at 50,000 turns, measured). Built here, after the
        # adopt step, for the reason idx_messages_msg is: a store old enough
        # to lack a column must not have its open fail on the index. How the
        # rows are written and swept is unchanged; only how they are found
        # (tests/test_hot_turn_indexes.py).
        for _name, _ddl in (
                ("idx_turns_stage", "turns(stage)"),
                ("idx_turns_msg", "turns(msg_id, chat)"),
                ("idx_tasks_status", "tasks(status, finished)"),
                ("idx_tasks_origin", "tasks(origin_msg)")):
            try:
                self.db.execute(f"CREATE INDEX IF NOT EXISTS {_name} ON {_ddl}")
                self.db.commit()
            except sqlite3.Error as e:
                self._log_line("schema_index_failed", index=_name,
                               err=str(e)[:160])
        # and the store is then asked whether it can be read at all: a
        # column that is still missing is a store this build cannot run, and
        # it says so here, once, with the column named.
        gone = migrations.missing_columns(self.db, SCHEMA)
        if gone:
            self._log_line("schema_incomplete", missing=gone)
            raise migrations.SchemaError(gone)

    # ---- chat history ----

    session_gen = 0

    def last_user_row_id(self, session: str) -> int:
        """The newest stored user message in this session, as a row id.

        A turn captures this as it opens, so everything written after it -
        including the ask the turn is about to store itself - is excluded by
        id rather than by comparing words (main 12-10).
        """
        row = self.db.execute(
            "SELECT COALESCE(MAX(id), 0) AS n FROM messages"
            " WHERE session=? AND role='user'", (session,)).fetchone()
        return int(row["n"] or 0)

    def add_message(self, session: str, role: str,
                    content, msg_id: int | None = None) -> int | None:
        """One row, written through the guards that do not depend on the row.

        IN THE STORE, NOT ON ONE APP'S STORE OBJECT (12-18). This used to be
        a wrapper assigned onto the app's store, which left six modules that
        build their own Store - __main__ (three places), boxreport, budget,
        embed, index - writing unwrapped rows, with a coverage test that could
        not tell. The guard belongs where every instance gets it.

        Three things happen here that the row itself cannot do:

        - THE DEDUPE HAS A FLOOR. The store's own dedupe reads the newest
          assistant row, so a row that was never written cannot be read, and
          one lost write turns one line into two rows. The last assistant line
          this process wrote OR TRIED to write is kept per session, on the
          same five-second window, the same same-words rule AND the same
          still-the-newest-row rule: the line it remembers must still be the
          last thing in its session, or the same words are a second reply.
        - HIS MESSAGE IDS ARE REMEMBERED, so a guard asking "did he ask for
          this?" can still answer when his row was lost.
        - A LOST ROW IS NAMED, not silent: message_row_lost_assistant or
          message_row_lost_user in the store's own log, and the row count.
        """
        if role == "assistant" and isinstance(content, str) and session:
            last = self._said_mem.get(session)
            if (last and last[0] == content and time.time() - last[1] < 5
                    and self._line_is_still_on_top(last[2], session)):
                self._log_line("row_dedupe_from_memory",
                               session=str(session)[:20])
                return None
        if role == "user" and msg_id is not None:
            try:
                self.user_rows_mem.add(int(msg_id))
            except (TypeError, ValueError):
                pass
        try:
            rid = self._add_message_unguarded(session, role, content, msg_id)
        except StoreOrphaned as e:
            self.row_losses.append({"session": str(session)[:40],
                                    "role": str(role), "err": str(e)[:80]})
            del self.row_losses[:-50]
            self._log_line("message_row_lost_assistant"
                           if role == "assistant"
                           else "message_row_lost_user", err=str(e)[:80])
            rid = None
        if role == "assistant" and isinstance(content, str) and session:
            # WHAT THE ATTEMPT LEFT AT THE TOP OF THE SESSION (12-18): the row
            # it wrote, or - when the write was lost - the row that was there
            # before it, so a repeat of a line that never landed is still
            # collapsed by the floor.
            self._said_mem[session] = (content, time.time(),
                                       rid or self._top_row(session))
        return rid

    def _top_row(self, session: str) -> int:
        """The newest message row id in a session, 0 when it has none."""
        try:
            row = self.db.execute(
                "SELECT COALESCE(MAX(id), 0) AS n FROM messages"
                " WHERE session=?", (session,)).fetchone()
            return int(row["n"] or 0) if row else 0
        except Exception:       # noqa: BLE001 - a dedupe never blocks
            return 0

    def _line_is_still_on_top(self, rid: int, session: str) -> bool:
        """Is the line this process last wrote here still the newest row?

        The floor's question, and the row-reading dedupe asks the same one:
        the same words written again while they are still the last thing in
        the session are the funnel's second write of ONE line, and the same
        words written after a new turn are a SECOND thing he was shown.
        Without the second half the floor collapsed the second reply and the
        thread - and the model's next turn - lost a line he had already read
        (12-18: a side chat of three turns held one assistant row, and a fork
        of it carried that gap into a new thread).
        """
        if not rid:
            return self._top_row(session) == 0
        try:
            row = self.db.execute(
                "SELECT (SELECT COALESCE(MAX(id), 0) FROM messages m2"
                " WHERE m2.session=m.session) AS top FROM messages m"
                " WHERE m.id=?", (int(rid),)).fetchone()
            return bool(row) and int(row["top"] or 0) == int(rid)
        except Exception:       # noqa: BLE001 - a dedupe never blocks
            return False

    def _add_message_unguarded(self, session: str, role: str,
                               content, msg_id: int | None = None) -> int | None:
        # A GROUP TURN'S LINES ARE NOT HIS PRIVATE CHAT. They are kept under
        # that group's own session, so a private search or recall cannot
        # quote a group back at him, and forgetting the group takes its
        # conversation with it (stick/groups).
        try:
            from . import groups as _grp
            _g = _grp.current()
            if _g and session == "chat":     # agent.CHAT_SESSION
                session = f"group:{int(_g['chat_id'])}"
        except Exception:
            pass
        g = TURN_GEN.get()
        if g is not None and g != self.session_gen:
            return                  # straggler from before /new
        if not isinstance(content, str):
            content = json.dumps(content)
        # A SECRET HE TYPES IS REDACTED ON THE WAY IN, NOT ONLY ON THE WAY
        # OUT (12-16). redact.py ran when a message went out to a model or a
        # tool, so a card number the composer refused to store as a fact was
        # still written to messages.content in plaintext - and the message
        # FTS index built from it held it too. Six rows on disk for one
        # message that was "not stored". Redacting at this boundary keeps the
        # log and every index built from it clean, and nothing downstream has
        # to remember to.
        content = self.redact_text(content)
        # ONE LINE, ONE ROW (main 12-16): the send funnel records every line
        # that leaves, and about a hundred call sites already record theirs
        # by hand. Without this, routing the funnel through the record would
        # write each of those twice. An identical assistant line in the same
        # session, seconds apart, is the same line: the window is short
        # because "Done." twice a minute apart is two things he was told.
        if role == "assistant":
            try:
                last = self.db.execute(
                    "SELECT role, content, ts FROM messages WHERE session=?"
                    " ORDER BY id DESC LIMIT 1", (session,)).fetchone()
                if (last and last[0] == "assistant"
                        and str(last[1]) == content
                        and time.time() - float(last[2]) < 5):
                    return
            except Exception:       # noqa: BLE001 - a dedupe never blocks
                pass
        # ONE INBOUND MESSAGE, ONE USER ROW (main 12-16). A rate-limited turn
        # is parked and re-entered by the retry, and every re-entry walked
        # back through this write: one message he sent became four rows in his
        # own history, each indistinguishable from something he typed, and any
        # later count or quote of his words saw the same text four times. The
        # key is the inbound message id, not the text - "ok" twice is two
        # things he said, and only the id tells the two apart.
        # THE KEY IS COERCED ONCE, HERE, AND SAID OUT LOUD IF IT WILL NOT
        # COERCE (main 12-16). int(msg_id) used to sit inside the lookup's own
        # try/except, so a non-integer id turned the dedupe off without a word:
        # a failure inside a dedupe that silently stops deduping is the same
        # shape as the duplicate rows it was added to prevent. Every real
        # caller passes an int today; this is here so that the day one does
        # not, the log says which message lost its key instead of the history
        # quietly growing.
        if msg_id is not None:
            try:
                msg_id = int(msg_id)
            except (TypeError, ValueError):
                self._log_line("message_msg_id_uncoercible",
                               msg_id=repr(msg_id)[:40])
                msg_id = None
        if role == "user" and msg_id is not None:
            try:
                have = self.db.execute(
                    "SELECT id FROM messages WHERE session=? AND role='user'"
                    " AND msg_id=? ORDER BY id LIMIT 1",
                    (session, msg_id)).fetchone()
                if have:
                    return int(have[0])
            except sqlite3.Error as e:
                # a dedupe never blocks a row, but a broken one is not silent
                self._log_line("message_dedupe_failed", err=str(e)[:120])
                pass
        try:
            cur = self.db.execute(
                "INSERT INTO messages(session, role, content, ts, msg_id) "
                "VALUES (?,?,?,?,?)",
                (session, role, content, time.time(), msg_id),
            )
            self.db.commit()
        except sqlite3.OperationalError as e:
            # the disk is full: the transaction rolled back, so nothing is
            # half-written, and the message is held rather than lost
            from . import diskfull
            if not diskfull.is_full(e):
                raise
            diskfull.spill(self, "message",
                           {"session": session, "role": role,
                            "content": content, "ts": time.time()})
            return
        self.vault_fts_add("message", str(cur.lastrowid), content)
        if role == "user":
            self.clear_snooze(session)      # an inbound message wakes it
        # the id comes back so the funnel can say what kind of line it was:
        # a card is marked, and the inline-artefact picker skips it (12-16)
        return int(cur.lastrowid)

    def drop_message(self, row_id: int) -> bool:
        """Take a row back out of the log, with its index entry.

        A line that never went out must not stay in the record as if it had
        (main 12-17). The row and its vault_fts entry go together here rather
        than at the caller, because a message gone from the table and still
        in the index is a search hit for something he was never told."""
        try:
            rid = int(row_id)
        except (TypeError, ValueError):
            return False
        cur = self.db.execute("DELETE FROM messages WHERE id=?", (rid,))
        self._vault_unindex("message", rid)
        self.db.commit()
        return bool(cur.rowcount)

    def history(self, session: str, limit: int) -> list:
        return self.db.execute(
            "SELECT role, content FROM (SELECT * FROM messages WHERE session=? "
            "ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
            (session, limit),
        ).fetchall()

    def last_assistant(self, session: str) -> str | None:
        r = self.db.execute(
            "SELECT content FROM messages WHERE session=? AND role='assistant'"
            " ORDER BY id DESC LIMIT 1", (session,)).fetchone()
        return r[0] if r else None

    def clear_session(self, session: str) -> None:
        self.db.execute("DELETE FROM messages WHERE session=?", (session,))
        self.db.commit()
        # THE PHOTOS GO WITH THE CONVERSATION (12-17). After a clear the model
        # cannot be asked about them, so keeping them is the only wrong
        # answer: this is the one deletion that is exact rather than a policy.
        self._forget_photos(session)

    def _forget_photos(self, session: str) -> int:
        """Delete the photos kept for a cleared conversation, through the one
        module that owns the cache. Never raises: a clear must not fail
        because a file could not be removed."""
        try:
            from . import photocache
            return photocache.forget_conversation(self, self.data_dir, session)
        except Exception:                 # noqa: BLE001 - see the docstring
            return 0

    def archive_and_clear(self, session: str, key: str | None = None,
                          title: str | None = None) -> int:
        """Archive then clear in one transaction, through the single
        archive path (archive_session): a failure leaves the chat as it
        was, never cleared without an archive. Returns the number of
        messages archived (0 only for an empty chat)."""
        try:
            self.db.execute("BEGIN IMMEDIATE")
        except Exception:
            self.db.commit()
            self.db.execute("BEGIN IMMEDIATE")
        try:
            # require_owner=False: rows are deleted below, so even an
            # assistant-only chat (proactive notes, reminder replies) is
            # kept in the archive rather than lost
            n = self.archive_session(session, key=key, title=title,
                                     commit=False, require_owner=False)
            self.db.execute("DELETE FROM messages WHERE session=?",
                            (session,))
            self.db.commit()
            self._forget_photos(session)
            self.session_gen += 1
            return n
        except Exception:
            self.db.rollback()
            raise

    def replace_history(self, session: str, msgs: list) -> int:
        """Replace a session's messages with this list, archived first.

        /compress rewrites the chat's own history: the older messages become
        one summary. The originals go to the archive in the same transaction,
        so a compression never loses a message he wrote - the rule /new
        already follows (12-16)."""
        try:
            self.db.execute("BEGIN IMMEDIATE")
        except Exception:
            self.db.commit()
            self.db.execute("BEGIN IMMEDIATE")
        try:
            self.archive_session(session, commit=False, require_owner=False)
            # THE INDEX IS DERIVED, SO A REWRITE HAS TO CARRY IT (live
            # 12-16): vault_fts is the lookup for messages and add_message
            # keeps it in step, but this path deleted the rows and wrote new
            # ones without touching it. After a /compress the index still
            # held messages that no longer existed and missed the ones that
            # did, which is a search answering with something it does not
            # have. Both halves, in the same transaction: the removed rows
            # leave the index, the written rows enter it. Raw SQL rather
            # than vault_fts_add/del because those commit, and committing
            # here would end the transaction the archive and the rewrite
            # share.
            _gone = [str(r["id"]) for r in self.db.execute(
                "SELECT id FROM messages WHERE session=?",
                (session,)).fetchall()]
            self.db.execute("DELETE FROM messages WHERE session=?", (session,))
            for _i in _gone:
                self._vault_unindex("message", _i)
            for m in msgs:
                # REDACT FIRST, THEN INDEX WHAT WAS REDACTED (live 12-16):
                # a rewritten history is still a message row, and this is
                # the writer /compress uses to put the summarised history
                # back. add_message redacts on the way in; this path did
                # not, so a token or a card number masked at insert came
                # back in the compressed chat. The redaction has to happen
                # here, before the row is written, so that the index write
                # below stores the redacted text - indexing the raw text and
                # redacting afterwards would leave the secret in the search
                # index, which is the defect this fixes.
                _text = self.redact_text(str(m.get("content") or ""))
                cur = self.db.execute(
                    "INSERT INTO messages(session, role, content, ts) "
                    "VALUES (?,?,?,?)",
                    (session, str(m.get("role") or "user"),
                     _text, time.time()))
                _idx = " ".join(_text.split())[:2000]
                if _idx:
                    self.db.execute(
                        "INSERT INTO vault_fts(source, ref, text) "
                        "VALUES ('message',?,?)", (str(cur.lastrowid), _idx))
            self.db.commit()
            return len(msgs)
        except Exception:
            self.db.rollback()
            raise

    def archive_session(self, session: str, key: str | None = None,
                        title: str | None = None,
                        commit: bool = True,
                        require_owner: bool = True) -> int:
        """Copy the session's messages into the permanent archive so /new
        never loses what was said (idea: Hermes's cross-session search).
        With a key the batch becomes a named, resumable session. Only a
        session with at least one owner message is filed, a repeated call
        with the same key adds only rows it has not archived yet, and an
        owner-set title on the source session carries over."""
        # INSERTION ORDER, EXPLICITLY (12-17): this had no ORDER BY, so the
        # order of the archive was whatever plan sqlite picked - on the live
        # store it came back reversed - and delete_session writes rows_json
        # in archive order, so a restore replayed the session backwards. A
        # restore that shuffles his history is worse than one that refuses:
        # the row order is the conversation.
        rows = self.db.execute(
            "SELECT id, session, role, content, ts FROM messages "
            "WHERE session=? ORDER BY id", (session,)).fetchall()
        if not rows or (require_owner
                        and not any(r[2] == "user" for r in rows)):
            return 0                # nothing the owner said: nothing to file
        key = key or session
        self.db.execute("DELETE FROM kv WHERE k=?",
                        (self._resume_marker(key),))
        have = {(r[0], r[1], r[2]) for r in self.db.execute(
            "SELECT role, content, ts FROM history_archive "
            "WHERE session=?", (key,))}
        new_rows = [r for r in rows if (r[2], r[3], r[4]) not in have]
        # Backfill lineage when an existing archive row is encountered while
        # its original live message is still available.
        for r in rows:
            self.db.execute(
                "UPDATE history_archive SET origin_id=? WHERE id=(SELECT id "
                "FROM history_archive WHERE session=? AND role=? AND "
                "content=? AND ts=? AND origin_id IS NULL ORDER BY id LIMIT 1)",
                (r[0], key, r[2], r[3], r[4]))
        if new_rows:
            self.db.executemany(
                "INSERT INTO history_archive(session, role, content, ts, "
                "origin_id) VALUES (?,?,?,?,?)",
                [(key, r[2], r[3], r[4], r[0]) for r in new_rows])
        if key != session and (new_rows or not self.db.execute(
                "SELECT 1 FROM sessions WHERE id=?", (key,)).fetchone()):
            if title is None:
                cur = self.db.execute(
                    "SELECT title FROM sessions WHERE id=?",
                    (session,)).fetchone()
                title = cur[0] if cur else None
            self._session_meta(key,
                               [(r[1], r[2], r[3], r[4]) for r in rows],
                               title)
        if commit:
            self.db.commit()
        return len(new_rows)

    # ---- sessions (list, resume, rename, delete) ----

    @staticmethod
    def _title_from(rows) -> str:
        """First real owner line, or a dated fallback. Rows are
        (session, role, content, ts) or (role, content, ts)."""
        def parts(r):
            return (r[1], r[2], r[3]) if len(r) > 3 else (r[0], r[1], r[2])

        first_ts = None
        for r in rows:
            role, content, ts = parts(r)
            if first_ts is None:
                first_ts = ts
            if role != "user" or not isinstance(content, str):
                continue
            line = " ".join(content.split())
            if line and not line.startswith("/"):
                return line[:60]
        day = _ds.owner_str(first_ts or time.time(), "%Y-%m-%d")
        return f"Chat {day}"

    def _session_meta(self, key: str, rows, title=None,
                      keep_title: bool = False) -> None:
        if not title:
            title = self._title_from(rows)
        created = min(r[3] if len(r) > 3 else r[2] for r in rows)
        if keep_title:
            # never clobber an owner's rename
            self.db.execute(
                "INSERT OR IGNORE INTO sessions(id, title, created)"
                " VALUES (?,?,?)", (key, title, created))
        else:
            self.db.execute(
                "INSERT INTO sessions(id, title, created) VALUES (?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET title=excluded.title",
                (key, title, created))

    def _rekey_legacy_archive(self, live: str) -> None:
        """One-time: archive rows written before sessions existed all sit
        under the live key; move them to their own id, once. A kv flag
        makes sure it really is once, and an existing title (maybe an
        owner's rename) is kept."""
        if self.kv_get("legacy_rekey_done"):
            return
        n = self.db.execute(
            "UPDATE history_archive SET session=? WHERE session=?",
            (f"{live}-archive", live)).rowcount
        if n:
            rows = self.db.execute(
                "SELECT session, role, content, ts FROM history_archive"
                " WHERE session=?", (f"{live}-archive",)).fetchall()
            self._session_meta(f"{live}-archive", rows, keep_title=True)
        self.kv_set("legacy_rekey_done", "1")

    def list_sessions(self, live: str = "chat",
                      include_snoozed: bool = False) -> dict:
        """The live chat plus every archived session, newest activity
        first. Counts and last activity are read live from the tables."""
        self._rekey_legacy_archive(live)
        titles = dict(self.db.execute(
            "SELECT id, title FROM sessions").fetchall())
        out = []
        rows = self.db.execute(
            "SELECT role, content, ts FROM messages WHERE session=?"
            " ORDER BY id", (live,)).fetchall()
        if rows:
            out.append({"id": live,
                        "title": titles.get(live)
                        or self._title_from(rows),
                        "created": rows[0][2], "last_ts": rows[-1][2],
                        "message_count": len(rows), "live": True})
        for key, n, lo, hi in self.db.execute(
                "SELECT session, COUNT(*), MIN(ts), MAX(ts)"
                " FROM history_archive"
                # the wording an edit replaced (row 143) is set aside, not a
                # conversation he had
                " WHERE session NOT LIKE 'edited:%'"
                " GROUP BY session"
                " ORDER BY MAX(ts) DESC").fetchall():
            title = titles.get(key)
            if not title:
                first = self.db.execute(
                    "SELECT role, content, ts FROM history_archive"
                    " WHERE session=? ORDER BY id LIMIT 20",
                    (key,)).fetchall()
                title = self._title_from(first)
            out.append({"id": key, "title": title, "created": lo,
                        "last_ts": hi, "message_count": n, "live": False})
        snz = self.snoozed()
        for r in out:
            if r["id"] in snz:
                r["snoozed_until"] = snz[r["id"]]
        if not include_snoozed:
            out = [r for r in out if r["id"] not in snz]
        return {"ok": True, "sessions": out}

    # ---- snooze (survey 14): a wake-at per session in kv ----
    _SNOOZE = "snooze:"

    def snooze_session(self, key: str, wake_at: float, live: str = "chat"):
        """Hide a session from the recent list until wake_at (epoch).
        wake_at of 0 or less clears it. None when the session is unknown."""
        known = {k for k, in self.db.execute("SELECT id FROM sessions")}
        if key not in known and key != live and not self.db.execute(
                "SELECT 1 FROM history_archive WHERE session=? LIMIT 1",
                (key,)).fetchone():
            return None
        if wake_at <= 0:
            self.kv_del(self._SNOOZE + key)
            return {"ok": True, "id": key, "wake_at": None}
        self.kv_set(self._SNOOZE + key, str(float(wake_at)))
        return {"ok": True, "id": key, "wake_at": float(wake_at)}

    def clear_snooze(self, key: str) -> None:
        try:
            if self.kv_get(self._SNOOZE + key) is not None:
                self.kv_del(self._SNOOZE + key)
        except Exception:
            pass

    def snoozed(self) -> dict:
        """{session: wake_at} for live snoozes; expired ones are cleared
        on read."""
        out, now = {}, time.time()
        for k, v in self.db.execute(
                "SELECT k, v FROM kv WHERE k LIKE ?",
                (self._SNOOZE + "%",)).fetchall():
            key = k[len(self._SNOOZE):]
            try:
                at = float(v)
            except (TypeError, ValueError):
                at = 0.0
            if at <= now:
                self.kv_del(k)
            else:
                out[key] = at
        return out

    def rename_session(self, key: str, title: str, live: str = "chat"):
        title = " ".join((title or "").split())[:120]
        if not title:
            raise ValueError("title is required")
        known = {k for k, in self.db.execute("SELECT id FROM sessions")}
        if key not in known:
            if key == live:
                if not self.db.execute(
                        "SELECT 1 FROM messages WHERE session=? LIMIT 1",
                        (live,)).fetchone():
                    return None
            elif not self.db.execute(
                    "SELECT 1 FROM history_archive WHERE session=? LIMIT 1",
                    (key,)).fetchone():
                return None
        self.db.execute(
            "INSERT INTO sessions(id, title, created) VALUES (?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET title=excluded.title",
            (key, title, time.time()))
        self.db.commit()
        return {"ok": True, "id": key, "title": title}

    TRASH_DAYS = 7
    ARCHIVE_RETENTION_DAYS = 365
    ARCHIVE_MAX_UNPROTECTED_ROWS = 10000

    def _purge_trash(self, now: float | None = None) -> int:
        """Expired trash goes for good: session_trash holds whole chats
        as plain JSON, so it must not outlive its undo window. Runs at
        startup, in prune() and with every delete."""
        now = now or time.time()
        n = self.db.execute(
            "DELETE FROM session_trash WHERE deleted < ?",
            (now - self.TRASH_DAYS * 86400,)).rowcount
        self.db.commit()
        return n

    def delete_session(self, key: str, live: str = "chat",
                       hard: bool = False):
        """Soft-delete one archived session: its rows rest in
        session_trash for TRASH_DAYS days ("undo for 7 days") so
        restore_session can bring them back; hard=True skips the trash
        and removes everything at once. The live chat is not deletable
        here (that is /v1/chat/clear); app_history rows are the app
        log's own delete endpoints' business, not this one's."""
        if key == live:
            raise ValueError("the live session: use chat clear")
        with self.db:
            # a prior uncommitted write would make BEGIN raise
            # "cannot start a transaction within a transaction" (Q-25)
            self.db.commit()
            self.db.execute("BEGIN")
            rows = self.db.execute(
                "SELECT role, content, ts, origin_id FROM history_archive"
                " WHERE session=? ORDER BY id", (key,)).fetchall()
            title_row = self.db.execute(
                "SELECT title FROM sessions WHERE id=?", (key,)).fetchone()
            if not rows and not title_row:
                return None
            now = time.time()
            if not hard:
                if self.db.execute(
                        "SELECT 1 FROM session_trash WHERE id=?",
                        (key,)).fetchone():
                    raise ValueError(
                        "a trashed copy already exists; restore or purge"
                        " it first")
                self.db.execute(
                    "INSERT INTO session_trash"
                    "(id, title, rows_json, deleted) VALUES (?,?,?,?)",
                    (key, title_row[0] if title_row else None,
                     json.dumps([[r[0], r[1], r[2], r[3]] for r in rows],
                                ensure_ascii=False), now))
            self.db.execute(
                "DELETE FROM history_archive WHERE session=?", (key,))
            self.db.execute("DELETE FROM sessions WHERE id=?", (key,))
            if hard:
                self.db.execute(
                    "DELETE FROM session_trash WHERE id=?", (key,))
        self._purge_trash()
        out = {"ok": True, "id": key, "removed": len(rows)}
        if hard:
            out["note"] = "deleted permanently"
        else:
            out["restorable_until"] = now + self.TRASH_DAYS * 86400
            out["note"] = "undo for 7 days"
        return out

    def restore_session(self, key: str):
        """Undo a delete while the rows still rest in session_trash.
        Anything that reappeared under the key since goes first, so the
        restore lands exactly the trashed copy."""
        with self.db:
            # a prior uncommitted write would make BEGIN raise
            # "cannot start a transaction within a transaction" (Q-25)
            self.db.commit()
            self.db.execute("BEGIN")
            row = self.db.execute(
                "SELECT title, rows_json FROM session_trash WHERE id=?",
                (key,)).fetchone()
            if not row:
                return None
            rows = json.loads(row[1])
            self.db.execute(
                "DELETE FROM history_archive WHERE session=?", (key,))
            self.db.executemany(
                "INSERT INTO history_archive(session, role, content, ts, "
                "origin_id) VALUES (?,?,?,?,?)",
                [(key, r[0], r[1], r[2], r[3] if len(r) > 3 else None)
                 for r in rows])
            if row[0]:
                self.db.execute(
                    "INSERT INTO sessions(id, title, created)"
                    " VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET"
                    " title=excluded.title",
                    (key, row[0],
                     min((r[2] for r in rows), default=time.time())))
            self.db.execute("DELETE FROM session_trash WHERE id=?", (key,))
        return {"ok": True, "id": key, "restored": len(rows)}

    @staticmethod
    def _resume_marker(key: str) -> str:
        return "session_resumed:" + key

    def session_is_live(self, key: str, live: str = "chat") -> bool:
        """True only when every row from this archive is already live.

        The marker covers restored legacy rows without origin ids. When the
        archive still exists, compare its rows directly with live rows so a
        stale marker cannot bless an incomplete restore.
        """
        archived = self.db.execute(
            "SELECT role, content, ts, origin_id FROM history_archive "
            "WHERE session=? ORDER BY id", (key,)).fetchall()
        live_rows = self.db.execute(
            "SELECT id, role, content, ts FROM messages WHERE session=?",
            (live,)).fetchall()
        live_by_id = {int(r[0]): (r[1], r[2], r[3]) for r in live_rows}
        live_triplets = Counter((r[1], r[2], r[3]) for r in live_rows)
        if archived:
            for r in archived:
                if (r[3] is not None and
                        live_by_id.get(int(r[3])) == (r[0], r[1], r[2])):
                    continue
                triple = (r[0], r[1], r[2])
                if live_triplets[triple] < 1:
                    return False
                live_triplets[triple] -= 1
            return True
        try:
            marker = json.loads(self.kv_get(self._resume_marker(key), "{}"))
            ids = [int(i) for i in marker.get("live_ids", [])]
        except (ValueError, TypeError, AttributeError):
            return False
        return bool(ids) and all(i in live_by_id for i in ids)

    def resume_session(self, key: str, live: str = "chat"):
        """Make an archived session the live chat: the current chat is
        archived under its own key first, then the session's rows move
        back into messages, so the agent's next turn sees its context.
        The whole move is one transaction: a failure mid-way leaves the
        live chat and the archive exactly as they were."""
        self._rekey_legacy_archive(live)
        archived_current = None
        with self.db:                    # one atomic move, or nothing
            # a prior uncommitted write would make BEGIN raise
            self.db.commit()
            self.db.execute("BEGIN")     # reads share the write snapshot
            rows = self.db.execute(
                "SELECT role, content, ts, origin_id FROM history_archive"
                " WHERE session=? ORDER BY id", (key,)).fetchall()
            if not rows:
                if self.session_is_live(key, live):
                    marker = json.loads(self.kv_get(
                        self._resume_marker(key), "{}"))
                    return {"ok": True, "already_live": True,
                            "resumed": {"id": key,
                                        "title": marker.get("title", key),
                                        "message_count": int(
                                            marker.get("message_count", 0))},
                            "archived_current": None}
                return None
            if self.session_is_live(key, live):
                return {"ok": True, "already_live": True,
                        "resumed": {"id": key,
                                    "title": self._title_from(rows),
                                    "message_count": len(rows)},
                        "archived_current": None}
            titles = dict(self.db.execute(
                "SELECT id, title FROM sessions").fetchall())
            title = titles.get(key) or self._title_from(rows)
            current = self.db.execute(
                "SELECT id, role, content, ts FROM messages WHERE session=?"
                " ORDER BY id", (live,)).fetchall()
            if any(r[1] == "user" for r in current):
                cur_key = f"{live}-{int(time.time() * 1000)}"
                # an owner's rename of the live chat carries over (Z7)
                cur_title = titles.get(live) or self._title_from(current)
                self.db.executemany(
                    "INSERT INTO history_archive(session, role, content,"
                    " ts, origin_id) VALUES (?,?,?,?,?)",
                    [(cur_key, r[1], r[2], r[3], r[0]) for r in current])
                self._session_meta(cur_key,
                                   [(cur_key, r[1], r[2], r[3])
                                    for r in current], cur_title)
                archived_current = {"id": cur_key, "title": cur_title,
                                    "message_count": len(current)}
            # THE INDEX MOVES WITH THE ROWS (live 12-16): vault_fts is the
            # lookup for messages, and this path deletes the live chat and
            # writes the archived rows in its place. Left alone, the ids it
            # displaced kept their index rows, so a search went on answering
            # with a message that was no longer in the chat. Same
            # transaction, raw SQL, because vault_fts_add/del commit and
            # would end the atomic move this function is built around.
            for _c in current:
                self._vault_unindex("message", _c[0])
            self.db.execute("DELETE FROM messages WHERE session=?", (live,))
            restored_ids = []
            for r in rows:
                if r[3] is None:
                    cur = self.db.execute(
                        "INSERT INTO messages(session, role, content, ts) "
                        "VALUES (?,?,?,?)", (live, r[0], r[1], r[2]))
                    _mid = int(cur.lastrowid)
                else:
                    self.db.execute(
                        "INSERT INTO messages(id, session, role, content, ts) "
                        "VALUES (?,?,?,?,?)",
                        (r[3], live, r[0], r[1], r[2]))
                    _mid = int(r[3])
                restored_ids.append(_mid)
                _idx = " ".join(str(r[1] or "").split())[:2000]
                if _idx:
                    self.db.execute(
                        "INSERT INTO vault_fts(source, ref, text) "
                        "VALUES ('message',?,?)", (str(_mid), _idx))
            self.db.execute("DELETE FROM history_archive WHERE session=?",
                            (key,))
            self.db.execute("DELETE FROM sessions WHERE id=?", (key,))
            self.db.execute(
                "INSERT OR REPLACE INTO kv(k, v) VALUES (?,?)",
                (self._resume_marker(key), json.dumps({
                    "live_ids": restored_ids, "title": title,
                    "message_count": len(rows)})))
            self.db.execute(
                "INSERT INTO sessions(id, title, created) VALUES (?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET title=excluded.title",
                (live, title, rows[0][2]))
        self.session_gen += 1        # stragglers from the old chat drop
        return {"ok": True,
                "resumed": {"id": key, "title": title,
                            "message_count": len(rows)},
                "archived_current": archived_current}

    # ---- task ledger ----

    def job_upsert(self, name: str, interval_s: float | None = None,
                   cron: str | None = None, grace_s: float = 3600,
                   payload: str | None = None) -> None:
        """Register or refresh a named recurring job; last_run survives."""
        self.db.execute(
            "INSERT INTO agent_jobs(name, interval_s, cron, grace_s,"
            " payload) VALUES (?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET"
            " interval_s=excluded.interval_s, cron=excluded.cron,"
            " grace_s=excluded.grace_s, payload=excluded.payload",
            (name, interval_s, cron, grace_s, payload))
        self.db.commit()

    def jobs_all(self) -> list:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM agent_jobs")]

    def job_delete(self, name: str) -> None:
        self.db.execute("DELETE FROM agent_jobs WHERE name=?", (name,))
        self.db.commit()

    def job_mark(self, name: str, ts: float) -> None:
        self.db.execute("UPDATE agent_jobs SET last_run=? WHERE name=?",
                        (ts, name))
        self.db.commit()

    def task_create(self, title: str, brief: str, origin_msg=None,
                    depth: int = 0, parent_id: int | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO tasks(origin_msg, depth, parent_id, title, brief,"
            " created) VALUES (?,?,?,?,?,?)",
            (origin_msg, int(depth or 0), parent_id, title, brief,
             time.time()),
        )
        self.db.commit()
        return int(cur.lastrowid)

    def access_manifest(self, task_id: int) -> dict:
        try:
            man = json.loads(self.kv_get(f"access:{task_id}",
                                         '{"needs": []}'))
        except ValueError:
            man = {"needs": []}
        return man

    def access_missing(self, task_id: int, kind: str, label: str,
                       scope: str = "", why: str = "") -> None:
        """A worker names exactly what it lacks (S1): kind (login, key,
        file, network, permission), label, scope, why."""
        label = access_label_clean(label, kind) or (label or "")[:60]
        man = self.access_manifest(task_id)
        for n in man["needs"]:
            if n["label"].lower() == label.lower():
                n.update(kind=kind, scope=scope, why=why,
                         status="missing")
                break
        else:
            man["needs"].append({"kind": kind, "label": label,
                                 "scope": scope, "why": why,
                                 "status": "missing", "ts": time.time()})
        self.kv_set(f"access:{task_id}", json.dumps(man))

    def access_grant(self, task_id: int, label: str) -> bool:
        label = re.sub(
            r"(?i)\b(granted|approved|saved|added|use|the|my|it'?s)\b",
            " ", label).strip(" .")
        man = self.access_manifest(task_id)
        for n in man["needs"]:
            if n["status"] == "missing" and \
                    (label.lower() in n["label"].lower()
                     or n["label"].lower() in label.lower()):
                n["status"] = "granted"
                self.kv_set(f"access:{task_id}", json.dumps(man))
                return True
        return False

    def access_blocked_tasks(self) -> list:
        rows = self.db.execute(
            "SELECT id, title, brief, result FROM tasks"
            " WHERE status='blocked' ORDER BY id DESC LIMIT 20").fetchall()
        out = []
        for r in rows:
            man = self.access_manifest(r["id"])
            if any(n["status"] == "missing" for n in man["needs"]):
                out.append((r, man))
        return out

    # The board's columns: which stored status lands in which column. A
    # status in none of them is left off the board rather than filed under
    # the nearest one.
    BOARD_COLUMNS = (
        ("doing", "Doing", ("running",)),
        ("needs_you", "Needs you",
         ("failed", "cancelled", "interrupted", "blocked")),
        ("done", "Done", ("done",)),
    )

    def board(self, limit: int = 100) -> dict:
        """The task rows as a board: what is running, what is waiting on
        him, and what is finished, newest first in each column.

        One card per task row, nothing invented: every field comes from the
        row, and a task whose status is in no column is not on the board."""
        limit = max(1, min(int(limit), 400))
        rows = self.db.execute(
            "SELECT id, title, status, result, files, created, finished,"
            " delivered FROM tasks ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()
        columns = []
        for key, title, states in self.BOARD_COLUMNS:
            cards = []
            for r in rows:
                if str(r["status"]) not in states:
                    continue
                try:
                    n_files = len(json.loads(r["files"] or "[]"))
                except ValueError:
                    n_files = 0
                cards.append({"id": int(r["id"]), "title": str(r["title"]),
                              "status": str(r["status"]),
                              "created": float(r["created"] or 0),
                              "finished": float(r["finished"] or 0),
                              "files": n_files,
                              "delivered": bool(r["delivered"]),
                              "has_result": bool(r["result"])})
            columns.append({"key": key, "title": title, "cards": cards,
                            "count": len(cards)})
        try:
            projects = self.project_list()
        except sqlite3.OperationalError:   # a store from before projects
            projects = []
        return {"columns": columns,
                "total": sum(c["count"] for c in columns),
                "shown": len(rows),
                "projects": projects}

    def task_finish(self, task_id: int, status: str, result: str,
                    files: list, result_kind: str = "result",
                    keep_checkpoint: bool = False) -> None:
        """Finish a task. `result_kind` says what the result text is: the
        task's own record ("result"), or the worker's words ("worker_words")
        when the task's accepted rows are the record and the prose is a
        draft the worker wrote. A later reader that wants what the document
        says reads the rows, never a quotation of them (live 12-10,
        REG-161: a stored result named a flight the delivered page did not
        hold, and a revision repeated it)."""
        self.db.execute(
            "UPDATE tasks SET status=?, result=?, files=?, finished=?,"
            " result_kind=? WHERE id=?",
            (status, result, json.dumps(files), time.time(), result_kind,
             task_id),
        )
        # the parent hears about it here, from the one place every end passes
        # through, rather than from each of the dozen call sites - the split
        # Temporal uses, where the server owns child completion (row 37)
        try:
            _row = self.db.execute(
                "SELECT parent_id, title FROM tasks WHERE id=?",
                (task_id,)).fetchone()
            if _row is not None and _row["parent_id"]:
                self.note_add(int(_row["parent_id"]),
                              child_end_note(task_id, _row["title"], status,
                                             result), kind="child")
            # A STOP IS A FACT THE MODEL IS TOLD ONCE (#215, 12-20). The row
            # is cancelled and nothing was delivered, and this is the one
            # place that knows both - so the notice is recorded here rather
            # than at the four call sites that mean "he stopped it", where a
            # fifth would forget. A CHILD'S stop is its parent's business
            # (the note above): the chat's model is not told about work it
            # never started.
            if (status == "cancelled"
                    and (result or "").strip() == "stopped by owner"
                    and not (_row is not None and _row["parent_id"])):
                self.task_stop_pending_add(int(task_id))
        except Exception:          # noqa: BLE001 - a notice never blocks
            pass
        self.db.commit()
        # A FINISHED TASK NEVER RESUMES: its checkpoint dies with it. The one
        # exception is named by the caller rather than assumed - a row marked
        # failed because a claim could not be backed is retryable, and
        # task_reopen resumes it from that checkpoint (main 12-16).
        if not keep_checkpoint:
            self.db.execute("DELETE FROM kv WHERE k=?",
                            (f"task_ckpt_{task_id}",))
            self.db.commit()
        # A TASK THAT STOPS IS WHAT ENDS THE TURN IT WAS STARTED FROM (main
        # 12-16). A turn's own end is deferred while any task for its origin is
        # open, and the only thing that used to re-check was the fold path - so
        # a task that finished blocked left the turn open for ever: no app
        # turn_end, and the open-turn entry the liveness filter reads stayed
        # behind. The trigger belongs here, in the one place every end passes
        # through, rather than at the fourteen call sites that would each have
        # to remember it.
        _hook = self.__dict__.get("task_finished_hook")
        if _hook is not None:
            try:
                _hook(int(task_id))
            except Exception:   # noqa: BLE001 - a hook never blocks a finish
                pass

    def tasks(self, limit: int = 10) -> list:
        return self.db.execute(
            "SELECT id, title, status, created, finished FROM tasks "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()

    # ---- sub-agent (worker task) events for the app's report view ----

    EVENT_CAP = 200          # newest events kept per task

    def task_event_add(self, task_id: int, kind: str, name: str,
                       ok: bool, detail: str = "") -> None:
        """One redacted, truncated line of what a task did (the caller
        redacts). Capped per task so a long run can't grow the db."""
        self.task_event_add_many([(task_id, kind, name, ok, detail)])

    def task_event_add_many(self, rows: list) -> None:
        """A batch of task_event rows with one executemany and one
        commit: the event loop pays for commits, not rows. Same per-task
        cap as a single add."""
        if not rows:
            return
        now = time.time()
        self.db.executemany(
            "INSERT INTO task_events(task_id, ts, kind, name, ok, detail) "
            "VALUES (?,?,?,?,?,?)",
            [(tid, now, kind, str(name)[:60], 1 if ok else 0,
              (detail or "")[:500])
             for tid, kind, name, ok, detail in rows])
        for tid in {r[0] for r in rows}:
            self.db.execute(
                "DELETE FROM task_events WHERE task_id=? AND id <= "
                "(SELECT MAX(id) FROM task_events WHERE task_id=?) - ?",
                (tid, tid, self.EVENT_CAP))
        self.db.commit()

    def task_events(self, task_id: int, limit: int = 200,
                    since: float = 0.0) -> list:
        rows = self.db.execute(
            "SELECT ts, kind, name, ok, detail FROM task_events "
            "WHERE task_id=? AND ts>? ORDER BY id DESC LIMIT ?",
            (task_id, since, limit)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def task_event_count(self, task_id: int) -> int:
        return self.db.execute(
            "SELECT COUNT(*) c FROM task_events WHERE task_id=? "
            "AND kind='tool'", (task_id,)).fetchone()["c"]

    def task_events_prune(self, keep_days: int = 30) -> None:
        self.db.execute("DELETE FROM task_events WHERE ts < ?",
                        (time.time() - keep_days * 86400,))
        # no commit here: task_plans_prune (called right after) commits

    def task_plans_prune(self, live_ids: set) -> None:
        """Drop saved plans of tasks that are not retryable and have no
        events left (they go together with the events)."""
        have = {str(r[0]) for r in self.db.execute(
            "SELECT DISTINCT task_id FROM task_events").fetchall()}
        for (k,) in self.db.execute(
                "SELECT k FROM kv WHERE k LIKE 'task_plan:%'").fetchall():
            tid = k.split(":", 1)[1]
            if tid not in live_ids and tid not in have:
                self.db.execute("DELETE FROM kv WHERE k=?", (k,))
        self.db.commit()
        self.db.commit()

    def task_full(self, task_id: int):
        r = self.db.execute(
            "SELECT id, title, brief, status, files, result, created, "
            "finished, origin_msg FROM tasks WHERE id=?",
            (task_id,)).fetchone()
        return dict(r) if r else None

    def tasks_for_api(self, status: str = "all", limit: int = 50) -> list:
        """Newest first. status: running | finished (done, failed,
        cancelled) | all."""
        where, args = "", []
        if status == "running":
            where = "WHERE status='running'"
        elif status == "finished":
            where = "WHERE status!='running'"
        rows = self.db.execute(
            "SELECT id, title, status, files, result, created, finished, "
            f"origin_msg FROM tasks {where} ORDER BY id DESC LIMIT ?",
            args + [max(1, min(int(limit), 200))]).fetchall()
        return [dict(r) for r in rows]

    def task_reopen(self, task_id: int) -> bool:
        """Flip a finished task back to running for a retry. A running task is
        never reopened.

        DONE AND PARTIAL ARE FINISHED TOO (row 35, 12-17): the answer that
        came back thin, or the box that moved under it, is the one a person
        most often wants again, and it was the one the retry refused - the
        button said "not retryable" and did nothing. The previous status is
        kept in the trace by the caller, and the result and delivery mark are
        cleared here so the new run is not read as the old one's."""
        cur = self.db.execute(
            "UPDATE tasks SET status='running', finished=NULL, result=NULL, "
            "delivered=0 "
            "WHERE id=? AND status IN ('failed','cancelled','interrupted',"
            "'done','partial')", (task_id,))
        self.db.commit()
        if cur.rowcount > 0:
            # A RETRIED TASK IS NOT A STOPPED ONE (#215): whatever the prompt
            # was still going to say about it is no longer true.
            self.kv_del(self._stop_notice_key(task_id))
        return cur.rowcount > 0

    def recent_task_texts(self, limit: int = 10) -> list:
        """Title and brief of the latest tasks in any state."""
        return self.db.execute(
            "SELECT title, brief FROM tasks ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()

    def last_delivered_task(self):
        """The most recent task whose result reached him, with the files it
        carried: the artefact is part of the task's state, so a later turn
        answering for this task can read it instead of going back out to
        the web."""
        return self.db.execute(
            "SELECT id, title, files, result, origin_msg, finished"
            " FROM tasks WHERE delivered=1 AND status='done'"
            " ORDER BY finished DESC LIMIT 1").fetchone()

    def task_get(self, task_id: int):
        return self.db.execute(
            "SELECT id, title, brief, status, created, origin_msg, delivered,"
            " depth, parent_id FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone()

    def claim_message(self, message_id) -> bool:
        """True the first time a Telegram message id is seen, False after,
        across restarts: a re-delivered update never makes a second task."""
        if not message_id:
            return True
        cur = self.db.execute(
            "INSERT OR IGNORE INTO seen_messages(message_id, ts) VALUES(?,?)",
            (int(message_id), time.time()))
        fresh = cur.rowcount == 1
        if fresh:
            self.db.execute(
                "DELETE FROM seen_messages WHERE message_id <= "
                "(SELECT MAX(message_id) FROM seen_messages) - 5000")
        self.db.commit()
        return fresh

    TELEGRAM_RECEIPT_MAX = 4096
    TELEGRAM_RECEIPT_AGE_S = 24 * 60 * 60

    def telegram_update_handled(self, update_id, now=None) -> bool:
        """Whether a recent Telegram update was fully routed by the app."""
        if update_id is None:
            return False
        now = time.time() if now is None else float(now)
        return self.db.execute(
            "SELECT 1 FROM telegram_update_receipts "
            "WHERE update_id=? AND ts>=?",
            (int(update_id), now - self.TELEGRAM_RECEIPT_AGE_S),
        ).fetchone() is not None

    def record_telegram_update_handled(self, update_id, now=None) -> None:
        """Persist a handled update and retain only 24h / 4,096 receipts."""
        if update_id is None:
            return
        now = time.time() if now is None else float(now)
        self.db.execute(
            "INSERT INTO telegram_update_receipts(update_id, ts) VALUES (?,?) "
            "ON CONFLICT(update_id) DO UPDATE SET ts=excluded.ts",
            (int(update_id), now))
        self.db.execute(
            "DELETE FROM telegram_update_receipts WHERE ts<?",
            (now - self.TELEGRAM_RECEIPT_AGE_S,))
        self.db.execute(
            "DELETE FROM telegram_update_receipts WHERE update_id NOT IN "
            "(SELECT update_id FROM telegram_update_receipts "
            "ORDER BY ts DESC, update_id DESC LIMIT ?)",
            (self.TELEGRAM_RECEIPT_MAX,))
        self.db.commit()

    def open_tasks_of(self, origin) -> list:
        """Ids of unfinished tasks that answer one owner message."""
        if not origin:
            return []
        return [r[0] for r in self.db.execute(
            "SELECT id FROM tasks WHERE origin_msg=? AND finished IS NULL",
            (origin,)).fetchall()]

    def finished_tasks_of(self, origin) -> list:
        """(id, title, status) of finished tasks that answer one owner
        message: the read-only twin of open_tasks_of (row 143)."""
        if not origin:
            return []
        return [tuple(r) for r in self.db.execute(
            "SELECT id, title, status FROM tasks WHERE origin_msg=? AND "
            "finished IS NOT NULL ORDER BY id", (origin,)).fetchall()]

    def user_row_of(self, session: str, msg_id) -> tuple | None:
        """(id, content) of the first user row a message id wrote, or None."""
        try:
            mid = int(msg_id)
        except (TypeError, ValueError):
            return None
        r = self.db.execute(
            "SELECT id, content FROM messages WHERE session=? AND role='user'"
            " AND msg_id=? ORDER BY id LIMIT 1", (session, mid)).fetchone()
        return (int(r[0]), str(r[1])) if r else None

    def rewind_from_msg(self, session: str, msg_id) -> dict:
        """Set aside one message he edited and everything after it (row 143).

        AN EDIT REPLACES THE INPUT AND DROPS WHAT CAME AFTER IT (nanobot
        SessionState.replace_input, MIT, reimplemented): the edited message
        is the new boundary, so the old wording and the answers to it leave
        the live history. Nothing he wrote is deleted, though: the rows move
        to history_archive under "edited:<msg_id>" (Hermes rewind_user_turn,
        MIT: rewound rows are kept, and the target is re-read inside the same
        transaction). No sessions row is written, so the replaced wording is
        never listed as a past conversation.

        Only his LATEST message rewinds. An older one ("older"), one already
        folded into the summary ("folded") or one with no stored row
        ("missing") is left alone and nothing is written."""
        try:
            mid = int(msg_id)
        except (TypeError, ValueError):
            return {"status": "missing"}
        try:
            self.db.execute("BEGIN IMMEDIATE")
        except Exception:
            self.db.commit()
            self.db.execute("BEGIN IMMEDIATE")
        try:
            r = self.db.execute(
                "SELECT id, content FROM messages WHERE session=? AND "
                "role='user' AND msg_id=? ORDER BY id LIMIT 1",
                (session, mid)).fetchone()
            if not r:
                self.db.rollback()
                return {"status": "missing"}
            row_id, old = int(r[0]), str(r[1])
            try:
                upto = int(self.chat_summary(session).get("upto") or 0)
            except (TypeError, ValueError):
                upto = 0
            if upto and row_id <= upto:
                self.db.rollback()
                return {"status": "folded", "old_text": old}
            later = self.db.execute(
                "SELECT 1 FROM messages WHERE session=? AND role='user' AND "
                "id>? LIMIT 1", (session, row_id)).fetchone()
            if later:
                self.db.rollback()
                return {"status": "older", "old_text": old}
            rows = self.db.execute(
                "SELECT id, role, content, ts FROM messages WHERE session=? "
                "AND id>=? ORDER BY id", (session, row_id)).fetchall()
            for rid, role, content, ts in rows:
                self.db.execute(
                    "INSERT INTO history_archive(session, role, content, ts, "
                    "origin_id) VALUES (?,?,?,?,?)",
                    (f"edited:{mid}", role, content, ts, int(rid)))
            self.db.execute(
                "DELETE FROM messages WHERE session=? AND id>=?",
                (session, row_id))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.session_gen += 1
        return {"status": "rewound", "archived": len(rows), "old_text": old}

    def task_parent(self, task_id: int):
        """The task that started this one, or None when the owner's turn did."""
        r = self.db.execute("SELECT parent_id FROM tasks WHERE id=?",
                            (task_id,)).fetchone()
        return r[0] if r and r[0] else None

    def task_children(self, parent_id: int) -> list:
        return self.db.execute(
            "SELECT id, title, status FROM tasks WHERE parent_id=? "
            "ORDER BY id", (parent_id,)).fetchall()

    def task_origin(self, task_id: int):
        """The owner message a task answers, as recorded when it started."""
        r = self.db.execute("SELECT origin_msg FROM tasks WHERE id=?",
                            (task_id,)).fetchone()
        return r[0] if r and r[0] else None

    def similar_task_count(self, title: str) -> int:
        """Finished tasks with the same leading words: repeat work the
        worker should crystallize into a skill (Hermes closed loop)."""
        words = [w for w in re.findall(r"[a-z]{4,}", title.lower())][:2]
        if not words:
            return 0
        clause = " AND ".join("lower(title) LIKE ?" for _ in words)
        return self.db.execute(
            f"SELECT COUNT(*) c FROM tasks WHERE status='done' AND {clause}",
            [f"%{w}%" for w in words]).fetchone()["c"]

    def running_tasks(self) -> list:
        return self.db.execute(
            "SELECT id, title, brief, created FROM tasks WHERE status='running' "
            "ORDER BY id").fetchall()

    def tasks_resumable(self) -> list:
        """Tasks a restart left running: full rows so boot can rerun them."""
        return self.db.execute(
            "SELECT id, title, brief, origin_msg FROM tasks "
            "WHERE status='running' ORDER BY id").fetchall()

    # ---- a stop the model is told about, once (#215, 12-20) ----

    STOP_NOTICE_MAX = 3     # one line each; more than this is a report

    @staticmethod
    def _stop_notice_key(task_id: int) -> str:
        return f"task_stop_notice:{int(task_id)}"

    def task_stop_pending_add(self, task_id: int) -> None:
        """Remember that he stopped this task and nothing was delivered.

        THE ROW IS NOT THE NOTICE. A cancelled row stays cancelled for ever,
        so the row cannot answer "has the model been told about it" - the kv
        record is what carries that, one per task, and the reader below
        deletes it once a turn has been shown it. Written from task_finish,
        the one place every end passes through, so no stop path can forget.
        """
        self.kv_set(self._stop_notice_key(task_id),
                    json.dumps({"ts": time.time(), "turn": None}))

    def task_stop_notice(self, turn) -> list:
        """The stops this turn must be told about, marked as told.

        ONE TURN, NOT ONE PROMPT. The record is stamped with the turn it was
        rendered in rather than deleted on the first read, because one turn
        can build its message more than once (a retry, a second lane) and the
        line must not fall out between two builds of the same turn. An entry
        with no stamp is shown and stamped, an entry stamped with THIS turn is
        shown again, and an entry stamped with any other turn is dropped - so
        a stop announced once is never announced again.

        `turn` falsy means no turn is open (the window measurement, a test of
        the builder): nothing is announced and nothing is stamped, since a
        null stamp would keep the entry for ever.
        """
        if not turn:
            return []
        try:
            rows = self.db.execute(
                "SELECT k, v FROM kv WHERE k LIKE 'task_stop_notice:%'"
            ).fetchall()
        except sqlite3.OperationalError:      # a store from before this
            return []
        out, changed = [], False
        for r in rows:
            k = str(r["k"])
            try:
                tid = int(k.rsplit(":", 1)[1])
            except (IndexError, ValueError):
                self.db.execute("DELETE FROM kv WHERE k=?", (k,))
                changed = True
                continue
            try:
                rec = json.loads(r["v"] or "{}")
            except ValueError:
                rec = {}
            shown = rec.get("turn")
            if shown is not None and int(shown) != int(turn):
                self.db.execute("DELETE FROM kv WHERE k=?", (k,))
                changed = True
                continue
            t = self.db.execute(
                "SELECT id, title, status, delivered FROM tasks WHERE id=?",
                (tid,)).fetchone()
            if t is None or str(t["status"]) != "cancelled":
                # reopened for a retry, or gone: not a stopped task any more
                self.db.execute("DELETE FROM kv WHERE k=?", (k,))
                changed = True
                continue
            if shown is None:
                rec["turn"] = int(turn)
                self.db.execute("UPDATE kv SET v=? WHERE k=?",
                                (json.dumps(rec), k))
                changed = True
            out.append({"id": tid, "title": str(t["title"] or ""),
                        "delivered": bool(t["delivered"])})
        if changed:
            self.db.commit()
        out.sort(key=lambda x: -x["id"])
        return out[:self.STOP_NOTICE_MAX]

    # ---- memory ----

    _TRUST_OF = {"app": "owner", "chat": "owner", "tool": "agent",
                 "dream": "agent"}

    def remember(self, *a, **kw) -> int | None:
        """Check-then-insert is one critical section: under load the chat
        extractor, the remember tool and a worker wrote the same fact in
        parallel and each saw no duplicate (dogfood K3 under a long chat)."""
        # A GROUP TURN NEVER WRITES HIS PRIVATE MEMORY. Every path that
        # stores a fact comes through here, so this is the one place that has
        # to hold: what is learned in a group is kept for that group
        # (stick/groups) and nothing else. Returns 0 so callers read it as
        # "not stored privately" rather than as a failure.
        try:
            from . import groups as _grp
            _g = _grp.current()
            if _g:
                # nothing is stored here: the note itself was written by
                # the remember tool, and what reaches this point in a group
                # turn is a derived line (a date claim, a rewrite) - exactly
                # the copy this row keeps out of both memories
                return 0
        except Exception:
            pass
        log = kw.pop("log_action", True)
        with getattr(self.db, "_lock", threading.RLock()):
            before = self.db.execute(
                "SELECT COALESCE(MAX(id),0) FROM memory").fetchone()[0]
            rid = self._remember(*a, **kw)
        if log and rid and rid > before:
            # N10: "undo that" must be able to take back the last thing he
            # can see, so every new fact is logged as an action
            try:
                self.action_log("memory", rid)
            except Exception as e:     # noqa: BLE001 - the fact is saved
                # THE FACT IS SAVED (12-19). The undo entry is bookkeeping,
                # and a raise here reported a stored fact as a failed write -
                # the opposite lie. Traced; the row stands.
                self._log_line("memory_action_log_lost", id=rid,
                               err=type(e).__name__)
        return rid

    def _remember(self, kind: str, text: str, status: str = "confirmed",
                  source: str | None = None, trust: str | None = None,
                  source_message_id: int | None = None,
                  ts: float | None = None, chat_id: str | None = None,
                  words: str | None = None) -> int | None:
        """Store a fact with its provenance. Anything the owner did not say
        himself (trust agent or web) is never confirmed on its own."""
        text = neutralize_boundaries(text)
        # One fact, one row, enforced at the store rather than at each
        # route: the remember tool and every other writer hand over one
        # string, and two dated facts in it landed in a single row that
        # no correction could touch (live 12-11: the delhi and pune
        # flights merged into one row holding both days).
        _parts = split_two_facts(text)
        if len(_parts) > 1:
            _first = None
            for _p in _parts:
                _one_id = self._remember(
                    kind, _p, status=status, source=source, trust=trust,
                    source_message_id=source_message_id, ts=ts,
                    chat_id=chat_id, words=words)
                if _first is None:
                    _first = _one_id
            return _first
        # REG-625: one owner for the cue and the person. Every writer goes
        # through here, so a composer or route added later cannot store the
        # instruction inside the fact or the fact in the third person.
        text = first_person_fact(strip_imperative(text))
        try:        # relative dates are pinned to the day he said them
            from . import dates as _dates
            # ONE DECISION, NOT TWO (main 12-20): this read usage.TZ, whose
            # configure() runs inside the app's boot - so every writer that
            # never booted the app (an import, a script, a tool with its own
            # Store) had it as None and pinned "yesterday" to the BOX's day,
            # two days back at 01:00 his time. The day he said it is his day,
            # and dates owns that one.
            _day = _dates.owner_date(ts)
            text = _dates.annotate(text, _day)
        except Exception:
            pass
        # a loose restatement of a fact we already hold in a more resolved
        # form adds nothing the store does not have: one live row, and the
        # drop is recorded rather than invisible (main 12-11). A loose
        # statement that DISAGREES falls through to the supersede path,
        # which keeps his words and asks which day he means.
        if date_quality(text) < 2:
            _new_keys = set(_fact_key(text).split())
            for _r in self.db.execute(
                    "SELECT id, text FROM memory WHERE kind=? AND"
                    " superseded_by IS NULL ORDER BY id DESC LIMIT 100",
                    (kind,)).fetchall():
                if date_quality(_r["text"]) <= date_quality(text):
                    continue
                _old_keys = set(_fact_key(_r["text"]).split())
                if not _new_keys or not _old_keys:
                    continue
                if len(_new_keys & _old_keys) / len(_new_keys | _old_keys) < 0.8:
                    continue
                if not dates_agree(text, _r["text"]):
                    continue
                self.audit_add("model", "loose_row_dropped_agrees",
                               f"row={_r['id']} {text[:60]!r} under "
                               f"{_r['text'][:60]!r}")
                return None
        trust = trust or self._TRUST_OF.get(source or "", "agent")
        if trust not in ("owner", "agent", "web", "peer"):
            trust = "agent"
        if trust != "owner" and self._tombstoned(text):
            # a passive source may not resurrect a fact he told us to
            # forget: a summary, a consolidate pass, a worker, a web page.
            # His own statement is different - it is a new instruction and
            # it wins, so the tombstone is lifted rather than kept and the
            # fact is live again (main, 12-11: a false refusal, not a
            # privacy feature).
            return None
        if trust == "owner" and self._tombstoned(text):
            # STORING and LIFTING are two different acts (main, 12-11 and
            # again 12-11 13:24).  A restatement of the forgotten fact is
            # his instruction and wins, so the tombstone is lifted.  An
            # adjacent mention that merely shares the words is stored on its
            # own merits and lifts nothing - "saw the bike reg papers today"
            # is new information, not a restatement of the renewal date, and
            # it must not reopen the fact he asked to forget.
            if self._tombstone_restated(text):
                self._tombstone_lift(text)
        if trust != "owner" and looks_injection(text):
            # unprompted paths (auto-extract, dream, consolidate, worker)
            # never store instruction-shaped text; an owner-dictated
            # save is his own words and stays (step 8)
            self.audit_add("model", "injection_refused",
                           text[:80].replace("\n", " "))
            return None
        if trust in ("web", "peer") or source == "whatsapp_import":
            status = "tentative"       # nothing from outside is auto-confirmed
        dup = self.db.execute(
            "SELECT id, text, trust, status FROM memory WHERE kind=?"
            " AND lower(text)=lower(?) AND superseded_by IS NULL LIMIT 1",
            (kind, text.strip())).fetchone()
        if dup:
            # verbatim repeat: his restatement still confirms a tentative
            rr = self._restatement(dup, source)
            if rr:
                return rr
            return None
        # one fact, no duplicates: the same fact worded two ways by two
        # paths (tool call and chat extraction) is one row, not two.
        # Matching is on the normalized VALUE (copulas and filler
        # stripped): "registration is MH14AB9922" and "registration
        # MH14AB9922" are one fact.
        norm = _fact_key(text).split()
        if norm:
            nt = " ".join(norm)
            # the size guard measures the FULL wording: filler stripping
            # shrinks short facts ("the gate code is 4417" -> 14 chars)
            # below the floor and their elaborations would stop matching
            nt_len = len(_fact_norm(text))
            supersede_old = 0
            # A CORRECTION IS NOT BOUND TO TWO DAYS (live 12-16): the scan
            # stopped at 48 hours, so "mom's flight is now 9pm" said a week
            # after the 6pm row was never compared with it and both stayed
            # live. Rows inside the window keep every rule below; older
            # rows are compared on the narrowest one - same subject, a
            # different changeable value - and never on the looser wording
            # merges, which are what a short window is protecting against.
            _scan = self.db.execute(
                "SELECT id, text, trust, status, source_message_id, ts"
                " FROM memory WHERE"
                " kind=? AND superseded_by IS NULL AND ts > ?"
                " ORDER BY id DESC LIMIT 300",
                (kind, time.time() - 48 * 3600)).fetchall()
            _older = []
            if source in ("app", "chat"):
                _seen = {r["id"] for r in _scan}
                _older = [r for r in self.db.execute(
                    "SELECT id, text, trust, status, source_message_id, ts"
                    " FROM memory WHERE kind=? AND superseded_by IS NULL"
                    " ORDER BY id DESC LIMIT 300", (kind,)).fetchall()
                    if r["id"] not in _seen]
            for r in _scan + _older:
                rt = _fact_key(r["text"])
                rt_len = len(_fact_norm(r["text"]))
                # a row older than the window is compared on the value
                # change alone: the wording merges below are for one
                # conversation, not for a fact from months ago
                if time.time() - float(r["ts"] or 0) > 48 * 3600 \
                        and not _value_change(_value_words(text),
                                             _value_words(r["text"])) \
                        and not _cued_word_change(text, r["text"]):
                    continue
                if (source_message_id and r["source_message_id"]
                        and int(source_message_id)
                        < int(r["source_message_id"]) and rt):
                    # REG-624: a write derived from an earlier message that
                    # arrives after a newer one has no business existing.
                    # Dropped at insert rather than allowed to exist and be
                    # refused later, because two live rows for one fact is
                    # worse than the race it comes from.
                    _ns, _rs = set(nt.split()), set(rt.split())
                    if _ns and _rs and len(_ns & _rs) >= max(
                            1, min(len(_ns), len(_rs)) - 1):
                        self.audit_add(
                            "model", "late_write_dropped",
                            f"msg={source_message_id} after "
                            f"{r['source_message_id']}: {text[:60]}")
                        return None
                if source_message_id and \
                        r["source_message_id"] == source_message_id and rt:
                    # dogfood run10 K3: one message made several rows for
                    # one fact (chat extraction variants + the remember
                    # tool) because the wordings dodged every later rule.
                    # Same message, same value, high overlap, and nothing
                    # distinguishing but filler adverbs: one fact,
                    # whoever wrote it first. Distinct subjects in one
                    # message ("mom's flight 6pm, dad's flight 6pm")
                    # keep an entity word each and stay two rows.
                    ns0, rs0 = set(nt.split()), set(rt.split())
                    diff = ns0 ^ rs0
                    if ns0 and rs0 and diff and diff <= _VAGUE_WORDS \
                            and _value_tokens(nt.split()) == \
                            _value_tokens(rt.split()):
                        rr = self._restatement(r, source)
                        if rr:
                            return rr
                        return None
                if rt and source in ("app", "chat") \
                        and r["trust"] != "web" \
                        and _cued_word_change(text, r["text"]):
                    # his "now" on a new word value (row 16, 12-19): the old
                    # row is retired with valid_to, never deleted
                    supersede_old = r["id"]
                    break
                if rt and event_same(nt.split(), rt.split()) and \
                        set(nt.split()) != set(rt.split()):
                    # same thing, same date, other phrasing (K3): one row.
                    # The owner's new words replace the old row; a tool or
                    # extraction write of the same fact is the same row.
                    if source in ("app", "chat") and r["trust"] != "web":
                        supersede_old = r["id"]
                        break
                    rr = self._restatement(r, source)
                    if rr:
                        return rr
                    return None
                if rt and source in ("app", "chat") \
                        and r["trust"] != "web" \
                        and _value_swap(_value_words(text),
                                            _value_words(r["text"])):
                    supersede_old = r["id"]
                    break
                if rt and _currency_only_diff(set(nt.split()),
                                              set(rt.split())):
                    # ONE NUMBER, ONE CURRENCY WORD LEFT OUT (row 15): "rent
                    # is 40000 per month" against "rent is rs 40000 a
                    # month". The currency word names the unit of a number
                    # already in the fact, so one side spelling it and the
                    # other not is a spelling of one fact. Two different
                    # units never meet here: the key canonicalises every
                    # rupee spelling to one token, and a dollar row keeps
                    # its own word, so only an absent word is forgiven.
                    rr = self._restatement(r, source)
                    if rr:
                        return rr
                    return None
                if rt and set(nt.split()) == set(rt.split()):
                    if source in ("app", "chat") and nt != rt:
                        # SAME WORDS, OTHER ORDER, SAME FACT (COMPARISON
                        # row 15): a restatement adds no row. Retiring the
                        # old one made a duplicate out of a fact he simply
                        # said again, and the retired row then showed up as
                        # "replaced" when nothing was replaced.
                        return None
                    # pure reorder: his restatement confirms a tentative
                    rr = self._restatement(r, source)
                    if rr:
                        return rr
                    return None
                if rt and (nt in rt or rt in nt) and (
                        min(nt_len, rt_len) / max(nt_len, rt_len) > 0.6
                        or min(nt_len, rt_len) >= 15):
                    if nt == rt:
                        # exact restatement: his confirms a tentative
                        rr = self._restatement(r, source)
                        if rr:
                            return rr
                        return None
                    if len(nt) < len(rt) and nt in rt and not (
                            set(rt.split()) - set(nt.split())
                            <= _VAGUE_WORDS):
                        # a bare restatement of a fact we already hold
                        # with more detail (a date, a reason): the richer
                        # row stands, the bare one adds nothing
                        rr = self._restatement(r, source)
                        if rr:
                            return rr
                        return None
                    if source in ("app", "chat"):
                        # the owner's own words are a correction, never a
                        # duplicate: his wording supersedes the live row
                        supersede_old = r["id"]
                        break
                    if len(nt) > len(rt) and rt in nt:
                        # the longer wording carries more (a cancellation,
                        # an elaboration): it wins, the short row is
                        # superseded, never silently lost. The owner's own
                        # confirmed row is never retired by outside
                        # wording: a model elaboration that only adds a
                        # reason MERGES into one live row (his exact
                        # wording plus the reason, the old row kept as
                        # superseded history, owner ruling 12-09); one
                        # that changes the rule itself keeps both live
                        # and flags the conflict.
                        if r["trust"] == "owner" and trust not in \
                                ("web", "peer") and \
                                source != "whatsapp_import":
                            res = self._owner_merge(r, text)
                            if res == "swallow":
                                return None
                            if res:
                                text = res
                                trust = "owner"
                                supersede_old = r["id"]
                            break
                        if r["trust"] == "owner" or \
                                (status == "tentative"
                                 and r["status"] == "confirmed"):
                            break
                        supersede_old = r["id"]
                        break
                    return None
                # the same fact worded another way (shuffled order, light
                # edits): token overlap on the normalized shapes catches
                # what substring matching misses (dogfood 12-08 M2).
                # 0.8 keeps one-token swaps ("mom's flight" vs "dad's
                # flight") distinct.
                rset, nset = set(rt.split()), set(nt.split())
                if rset and nset and rset != nset:
                    ov = len(nset & rset) / len(nset | rset)
                    if ov >= 0.8:
                        nnums = _value_tokens(nt.split())
                        rnums = _value_tokens(rt.split())
                        if nnums != rnums and (nnums or rnums) and \
                                not (nset - rset - nnums - _CHANGE_WORDS) \
                                and not (rset - nset - rnums - _CHANGE_WORDS):
                            # differs only in the value: a correction,
                            # never a restatement (dogfood 12-08 T7)
                            if source in ("app", "chat"):
                                supersede_old = r["id"]
                                break
                            if r["trust"] == "owner" or \
                                    (status == "tentative"
                                     and r["status"] == "confirmed"):
                                break
                            supersede_old = r["id"]
                            break
                        if len(nt) > len(rt):
                            if source in ("app", "chat"):
                                supersede_old = r["id"]
                                break
                            if r["trust"] == "owner" or \
                                    (status == "tentative"
                                     and r["status"] == "confirmed"):
                                break
                            supersede_old = r["id"]
                            break
                        rr = self._restatement(r, source)
                        if rr:
                            return rr
                        return None
                # word-subset: one wording's content words sit entirely
                # inside the other's - cross-path near-duplicates like
                # "plumber 1800" vs "the plumber costs 1800" (dogfood
                # 12-08, agent-trust write then owner write). Two+
                # content words required so a bare keyword never merges
                # facts; the trust guards match the overlap rule.
                if rset and nset and rset != nset and \
                        (nset <= rset or rset <= nset) and \
                        min(len(nset), len(rset)) >= 2:
                    if source in ("app", "chat"):
                        supersede_old = r["id"]
                        break
                    if r["trust"] == "owner" or \
                            (status == "tentative"
                             and r["status"] == "confirmed"):
                        if nset <= rset:
                            # the agent-trust write adds nothing the
                            # owner row does not already say: swallow
                            # it, never a second live row (dogfood
                            # 12-08 K3, chat path then tool path)
                            return None
                        if r["trust"] == "owner" and trust not in \
                                ("web", "peer") and \
                                source != "whatsapp_import":
                            # more words on his own rule: same merge as
                            # the substring branch (owner ruling 12-09)
                            res = self._owner_merge(r, text)
                            if res == "swallow":
                                return None
                            if res:
                                text = res
                                trust = "owner"
                                supersede_old = r["id"]
                        # outside wording still lands alongside for the
                        # dream pass or the owner to resolve
                        break
                    supersede_old = r["id"]
                    break
                # value change: same subject (shared non-number words,
                # one side adding nothing else new) but a different
                # scalar - "mom's flight lands 6pm" then "mom's flight
                # 8pm", "standup at 6" then "standup moved to 7"
                # (dogfood T7). Both sides keeping a distinct word
                # (mom vs dad, friday vs monday) means two facts.
                # research loop 12-08: only bare scalars/times/amounts
                # count as values, and a number right after an id noun
                # (invoice 1042, flight AI101's numeric form) is an
                # identifier, never a changed value - two facts that
                # differ only in an identifier stay two facts.
                if _value_change(_value_words(text),
                                       _value_words(r["text"])):
                    if source in ("app", "chat"):
                        supersede_old = r["id"]
                        break
                    if r["trust"] == "owner" or \
                            (status == "tentative"
                             and r["status"] == "confirmed"):
                        break
                    supersede_old = r["id"]
                    break
        cur = self.db.execute(
            "INSERT INTO memory(kind, status, text, ts, source, trust,"
            " source_message_id, turn_seq, chat_id, words, standing)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (kind, status, text, ts or time.time(), source, trust,
             source_message_id, int(TURN_SEQ.get() or 0),
             (chat_id or None), (words or None),
             1 if _standing_fact(text) else 0)
        )
        try:
            self.db.execute(
                "INSERT INTO memory_fts(rowid, text) VALUES (?,?)",
                (cur.lastrowid, text)
            )
            self.db.commit()
        except StoreOrphaned:
            # the store cannot save at all: its own hook speaks for this,
            # once, and wrapping it would lose that line
            try:
                self.db.rollback()
            except Exception:      # noqa: BLE001 - the original stands
                pass
            raise
        except Exception as e:
            # A ROW IN ONE TABLE AND NOT THE OTHER IS A HALF-WRITE (12-19):
            # the row without its index entry cannot be found by recall, and
            # the open transaction would land the row on the next commit
            # anyway. Roll it back, so "not saved" is true when it is said.
            try:
                self.db.rollback()
            except Exception:      # noqa: BLE001 - the original stands
                pass
            raise MemoryWriteFailed(
                "memory row did not commit: %s" % (str(e)[:120],),
                saved=False) from e
        try:
            # dual-write: the row is the log, the vault page is the
            # readable entity (memory rebuild step 3)
            from . import vault
            vault.append_fact(self, kind, text, source_message_id,
                              ts or time.time())
        except Exception:
            pass
        if norm and supersede_old:
            _old_text = ""
            _r = self.db.execute("SELECT text FROM memory WHERE id=?",
                                 (int(supersede_old),)).fetchone()
            if _r:
                _old_text = str(_r["text"] or "")
            try:
                _retired = self.supersede(supersede_old, cur.lastrowid)
            except StoreOrphaned:
                raise
            except Exception as e:
                # THE ROW IS ALREADY COMMITTED AND THE OLD ONE IS STILL LIVE
                # (12-19): a supersede that raises here leaves both facts
                # true, and the caller must not answer "Noted" over it.
                raise MemoryWriteFailed(
                    "row %d committed, %d did not retire: %s"
                    % (int(cur.lastrowid), int(supersede_old),
                       str(e)[:120]), saved=True) from e
            if _retired:
                # THE OTHER DOOR SAYS WHY TOO (12-16): the day path records
                # the rule that retired a row, and this write-side dedupe
                # retired the same rows with nothing written down - "the
                # dinner with sam and priya" then "the dinner" left the first
                # row superseded and the audit empty. The texts go through
                # the redaction memory text gets, because an audit row is a
                # new place a card number could otherwise live.
                self.audit_add(
                    "model", "row_replaced_restatement",
                    "old=%d new=%d old_text=%r new_text=%r"
                    % (int(supersede_old), int(cur.lastrowid),
                       self.redact_text(_old_text)[:120],
                       self.redact_text(str(text))[:120]))
            try:
                # a correction is a vault commit point (memory step 4)
                from . import vault
                vault.git_commit_coalesced(self.data_dir,
                                           f"correct: {text[:60]}")
            except Exception:
                pass
        # THE WRITE HAS LANDED (12-19): these two indexes are derived, and a
        # raise from either used to report a stored fact as a failed write.
        # Telling him a fact failed when it is in memory is how a working
        # store stops being trusted, so they are traced, not raised.
        try:
            self.vault_fts_add("memory", str(cur.lastrowid), text)
        except Exception as e:         # noqa: BLE001 - derived index
            self._log_line("vault_fts_add_failed", kind="memory",
                           id=cur.lastrowid, err=type(e).__name__)
        try:
            self._vec_add(cur.lastrowid, text)
        except Exception as e:         # noqa: BLE001 - derived index
            self._log_line("vec_add_failed", id=cur.lastrowid,
                           err=type(e).__name__)
        return cur.lastrowid

    # ---- people (pass 14.1): one structured row per person ----

    def _flag(self, kind: str, detail: str) -> None:
        """A dedupe conflict the owner should see (his rule vs a model
        rewording that changes it): both rows stay live, the flag names
        them. Nothing is ever silently lost or replaced."""
        try:
            flags = json.loads(self.kv_get("dedupe_flags", "[]"))
        except ValueError:
            flags = []
        flags.append({"ts": time.time(), "kind": kind,
                      "detail": detail[:200]})
        self.kv_set("dedupe_flags", json.dumps(flags[-50:]))

    def _owner_merge(self, live_row, new_text: str):
        """The model's longer wording of the owner's own live row
        (owner ruling 12-09): only a reason added -> one merged live
        row, his exact wording first; only filler added -> "swallow";
        the rule itself changed -> flag and keep both live (None)."""
        added = _added_words(new_text, live_row["text"])
        if added is None:
            return None
        atoks = re.findall(r"\w+", added.lower())
        if not atoks:
            return "swallow"
        aset = set(atoks)
        if aset & _RULE_CHANGE_WORDS or _value_tokens(atoks):
            self._flag("rule_conflict",
                       f"kept both: {live_row['text']!r} vs {new_text!r}")
            return None
        if aset <= _VAGUE_WORDS:
            return "swallow"
        return live_row["text"].rstrip(".!,;") + ", " + added

    def _restatement(self, row, source) -> int | None:
        """An owner restating a tentative fact CONFIRMS it: no new row,
        the same id comes back with the status flipped (dogfood T4b: a
        confirmation worded like the tentative plant collapsed as a
        duplicate and the stale hedge stayed). An agent or web
        restatement collapses to nothing."""
        if source in ("app", "chat") and row["status"] == "tentative":
            self.db.execute(
                "UPDATE memory SET status='confirmed', trust='owner' "
                "WHERE id=?", (row["id"],))
            self.db.commit()
            self.vault_fts_add("memory", str(row["id"]), row["text"])
            return row["id"]
        return None

    _TRUST_RANK = {"peer": 0, "web": 0, "agent": 1, "owner": 2}

    def people_upsert(self, name: str, relation: str = "",
                      notes: str = "", trust: str = "agent",
                      source: str = "dream", wa_phone: str = "") -> int:
        """Insert a new person or merge into the existing row: a nonempty
        new relation wins, a new note is appended (never duplicated),
        and trust only upgrades. Returns the row id, 0 for no name."""
        name = " ".join((name or "").split())[:80]
        if not name:
            return 0
        row = self.db.execute(
            "SELECT * FROM people WHERE name=? COLLATE NOCASE",
            (name,)).fetchone()
        now = time.time()
        trust = trust if trust in self._TRUST_RANK else "agent"
        if row is None:
            cur = self.db.execute(
                "INSERT INTO people(name, relation, notes, trust, source,"
                " created, updated, wa_phone) VALUES (?,?,?,?,?,?,?,?)",
                (name, (relation or "")[:120], (notes or "")[:600],
                 trust, source, now, now,
                 "".join(ch for ch in str(wa_phone or "") if ch.isdigit())[:15]))
            self.db.commit()
            self._vault_route_cache = None
            try:
                from . import vault
                vault.sync_person(self, name)
            except Exception:
                pass
            return cur.lastrowid
        rel = (relation or "").strip()[:120] or row["relation"]
        old = row["notes"] or ""
        add = (notes or "").strip()[:600]
        merged = old
        if add and add.lower() not in old.lower():
            merged = (old + "; " + add).strip("; ")[:1200]
        if self._TRUST_RANK.get(row["trust"], 1) \
                >= self._TRUST_RANK[trust]:
            trust = row["trust"]            # never a downgrade
        if wa_phone:
            rel_phone = "".join(ch for ch in str(wa_phone)
                                if ch.isdigit())[:15]
        else:
            rel_phone = row["wa_phone"] if "wa_phone" in row.keys() else ""
        self.db.execute(
            "UPDATE people SET relation=?, notes=?, trust=?, updated=?,"
            " wa_phone=? WHERE id=?",
            (rel, merged, trust, now, rel_phone, row["id"]))
        self.db.commit()
        self._vault_route_cache = None
        try:
            from . import vault
            vault.sync_person(self, name)
        except Exception:
            pass
        return row["id"]

    def people_list(self, limit: int = 100) -> list:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM people ORDER BY updated DESC LIMIT ?",
            (int(limit),))]

    # words that are capitalised in his chat without being anyone: the
    # sentence openers, the greetings, the products he talks about
    _NOT_A_NAME = {"i", "okay", "ok", "yes", "no", "yeah", "bro", "dude",
                   "just", "and", "but", "the", "why", "what", "how",
                   "when", "where", "who", "give", "put", "add", "cant",
                   "can", "do", "is", "it", "that", "this", "now", "please",
                   "thanks", "hey", "hi", "hello", "so", "then", "if",
                   "make", "sure", "also", "actually", "telegram", "whatsapp",
                   "github", "gmail", "slack", "instinct", "solus", "iphone",
                   "android", "chrome", "linux", "windows", "mac", "api",
                   "pr", "app"}

    # the words that sit beside a person's name in ordinary speech: "told
    # Meera", "with Ravi", "Asha said". A capitalised word in one of these
    # places is a name; the same word anywhere else is usually a product or
    # the first word of a sentence.
    _NAME_BEFORE = {"to", "with", "from", "for", "told", "about", "called",
                    "ask", "asked", "message", "messaged", "call", "meet",
                    "ping", "text", "texted", "msg", "hey", "hi", "dear",
                    "thanks", "thank"}
    # verbs a person does: a title or a product rarely "said" or "lives"
    _NAME_AFTER = {"said", "says", "told", "called", "asked", "wants",
                   "messaged", "texted", "replied", "pinged", "works",
                   "lives", "sent", "gave", "needs", "knows", "thinks",
                   "wrote", "came", "went"}

    # the values a sentence states that a fact row must carry: a clock
    # time, a date, a weekday, or a number of two digits or more (a single
    # stray digit is an item number, not something he stated)
    _STATED_VALUE = re.compile(
        r"(?<![\w])(\d{1,2}(:\d{2})?\s?(?:am|pm)"
        r"|\d{1,2}:\d{2}"
        r"|\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep"
        r"|oct|nov|dec)[a-z]*"
        r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
        r"\s+\d{1,2}(?:st|nd|rd|th)?"
        r"|\d{1,2}/\d{1,2}(?:/\d{2,4})?"
        r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day"
        r"|\d{2,})(?![\w])", re.I)

    def intake_add(self, text: str, msg_id: int | None = None,
                   now: float | None = None) -> int:
        """A turn whose facts are about to be extracted: kept until the
        extraction succeeds, not until it starts."""
        now = time.time() if now is None else now
        cur = self.db.execute(
            "INSERT INTO memory_intake(ts, msg_id, text, state, updated) "
            "VALUES (?,?,?,'pending',?)", (now, msg_id, str(text), now))
        self.db.commit()
        return int(cur.lastrowid)

    def intake_done(self, rid: int) -> None:
        """The row is deleted only on success."""
        self.db.execute("DELETE FROM memory_intake WHERE id=?", (int(rid),))
        self.db.commit()

    def intake_fail(self, rid: int, why: str = "",
                    now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.db.execute(
            "UPDATE memory_intake SET state='failed', attempts=attempts+1, "
            "last_error=?, updated=? WHERE id=?",
            (str(why)[:200], now, int(rid)))
        self.db.commit()

    def intake_attempt(self, rid: int, why: str = "", give_up_after: int = 3,
                       now: float | None = None) -> str:
        """One failed attempt at a row that is still pending.

        Returns the state it is in afterwards: 'pending' while it is worth
        trying again, 'failed' once it has had its attempts - a terminal state
        the heartbeat reports, rather than a row that sits silent for ever.
        """
        now = time.time() if now is None else now
        self.db.execute(
            "UPDATE memory_intake SET attempts=attempts+1, last_error=?, "
            "updated=? WHERE id=?", (str(why)[:200], now, int(rid)))
        self.db.commit()
        row = self.db.execute(
            "SELECT attempts FROM memory_intake WHERE id=?",
            (int(rid),)).fetchone()
        tries = int((row["attempts"] if row else 0) or 0)
        state = "failed" if tries >= int(give_up_after) else "pending"
        if state == "failed":
            self.db.execute(
                "UPDATE memory_intake SET state='failed', updated=? "
                "WHERE id=?", (now, int(rid)))
            self.db.commit()
        return state

    def intake_rows(self, state: str = "failed", limit: int = 20) -> list:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM memory_intake WHERE state=? ORDER BY id DESC "
            "LIMIT ?", (state, int(limit))).fetchall()]

    def intake_count(self, state: str = "failed") -> int:
        """How many rows are in this state, so a caller that quotes one row
        from a short page still reports how many are waiting."""
        return int(self.db.execute(
            "SELECT COUNT(*) FROM memory_intake WHERE state=?",
            (state,)).fetchone()[0])

    def stated_not_stored(self, text: str,
                          msg_id: int | None = None) -> dict:
        """The numbers and dates he stated that no live row carries.

        PARITY K2 and COMPARISON row 17: "mom's flight lands 6pm sunday"
        was said and memory never heard it, and nothing anywhere said so.
        This is the check the turn runs after the extraction: it reads his
        words, lists what he stated, and reports the ones the store does
        not hold. A drop becomes a state that can be seen, not a bug that
        is discovered later by the wrong answer."""
        stated = []
        for m in self._STATED_VALUE.finditer(str(text or "")):
            v = " ".join(m.group(0).split()).lower()
            if v not in stated:
                stated.append(v)
        if not stated:
            return {"stated": [], "missing": []}
        # WHAT THE TURN WROTE IS NOT ONLY WHAT MEMORY KEPT (#27, 12-19). A
        # constraint he stated for work - "under 300 dollars" - lands in the
        # task row and goes to the worker, and this check read memory alone,
        # so the value it had just used came back as one it had dropped. The
        # haystack is every row the turn can still read the value from, which
        # is the list the turn itself would look in.
        rows = []
        for sql in ("SELECT text FROM memory WHERE superseded_by IS NULL",
                    "SELECT title FROM tasks ORDER BY id DESC LIMIT 20",
                    "SELECT brief FROM tasks ORDER BY id DESC LIMIT 20",
                    "SELECT text FROM task_notes ORDER BY id DESC LIMIT 20",
                    "SELECT text FROM reminders ORDER BY id DESC LIMIT 20",
                    "SELECT text FROM commitments ORDER BY id DESC LIMIT 20"):
            try:
                rows.extend(str(r[0] or "")
                            for r in self.db.execute(sql).fetchall())
            except sqlite3.OperationalError:
                continue        # an older store without that table
        norm_rows = [stated_norm(r) for r in rows]
        hay = " \n ".join(norm_rows)
        missing = [v for v in stated if not stated_held(v, norm_rows, hay)]
        return {"stated": stated, "missing": missing}

    def people_audit(self, limit: int = 1000) -> dict:
        """The people table against the chat he actually wrote.

        A join is headed by a person only when this table knows the name, so
        a name missing from it means his own words about that person are
        never joined, and a wrong entry means a line headed by something
        that is not a person. Returns the names he uses that the table does
        not know, and the entries that do not look like a person."""
        try:
            rows = self.db.execute(
                "SELECT content FROM messages WHERE role='user' "
                "ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        texts = [str(r[0] or "") for r in rows]
        known = {n.strip().lower() for n in self.people_names() if n}
        seen, lowercase, names = {}, set(), set()
        for text in texts:
            words = re.findall(r"[A-Za-z']+", text)
            for w in words:
                if w.islower():
                    lowercase.add(w)
            for i, w in enumerate(words):
                if not re.fullmatch(r"[A-Z][a-z]{2,}", w):
                    continue
                seen[w] = seen.get(w, 0) + 1
                prev = words[i - 1].lower() if i else ""
                nxt = words[i + 1].lower() if i + 1 < len(words) else ""
                if prev in self._NAME_BEFORE or nxt in self._NAME_AFTER:
                    names.add(w)
        unknown = sorted(
            w for w in names
            if w.lower() not in known
            and w.lower() not in self._NOT_A_NAME
            and w.lower() not in lowercase      # a common noun, not a name
            and not _is_date_word(w))
        suspect = []
        for n in sorted(known):
            if not n:
                continue
            why = ""
            if _is_date_word(n):
                why = "a date word, not a person"
            elif n in self._NOT_A_NAME:
                why = "a word that is not a person"
            elif n not in {w.lower() for w in seen}:
                why = "never appears in his messages"
            if why:
                suspect.append({"name": n, "why": why})
        return {"unknown": unknown, "suspect": suspect,
                "known": len(known), "messages": len(texts)}

    def people_names(self) -> list:
        """Just the names: the vault router's cheap check."""
        return [r[0] for r in self.db.execute(
            "SELECT name FROM people LIMIT 500")]

    def vault_route_data(self) -> tuple:
        """Memoised routing tables for the vault dual-write; invalidated
        by people_upsert and vault_index_upsert."""
        cache = getattr(self, "_vault_route_cache", None)
        if cache is None:
            cache = ([(n, n.lower()) for n in self.people_names()],
                     [(r["kind"], r["slug"], (r["title"] or "").lower())
                      for r in self.vault_index_list()])
            self._vault_route_cache = cache
        return cache

    def people_delete(self, pid: int) -> bool:
        cur = self.db.execute("DELETE FROM people WHERE id=?", (int(pid),))
        self.db.commit()
        return cur.rowcount > 0

    # ---- vault index (memory rebuild step 3) ----

    def vault_index_upsert(self, kind: str, slug: str, title: str,
                           rev: int) -> None:
        """The SQLite index over vault pages: the pages are the readable
        store, this table is how recall finds them without a directory
        walk."""
        self.db.execute(
            "INSERT INTO vault_pages(kind, slug, title, rev, updated) "
            "VALUES(?,?,?,?,?) ON CONFLICT(kind, slug) DO UPDATE SET "
            "title=excluded.title, rev=excluded.rev, "
            "updated=excluded.updated",
            (kind, slug, (title or "")[:120], int(rev), time.time()))
        self.db.commit()
        self._vault_route_cache = None
        try:
            from . import vault
            p = vault.read(self.data_dir, kind, slug)
            if p:
                self.vault_fts_add("page", f"{kind}/{slug}",
                                   " ".join([p["title"]] + p["facts"]
                                            + p["archived"]))
        except Exception:
            pass

    def vault_index_list(self, kind: str | None = None) -> list:
        q = "SELECT kind, slug, title, rev, updated FROM vault_pages"
        if kind:
            return [dict(r) for r in self.db.execute(
                q + " WHERE kind=? ORDER BY updated DESC", (kind,))]
        return [dict(r) for r in self.db.execute(
            q + " ORDER BY updated DESC")]

    def vault_index_drop(self, kind: str, slug: str) -> bool:
        cur = self.db.execute(
            "DELETE FROM vault_pages WHERE kind=? AND slug=?",
            (kind, slug))
        self.db.commit()
        self._vault_route_cache = None
        return cur.rowcount > 0

    # ---- derived FTS index over pages, facts, messages (step 5) ----

    def vault_fts_add(self, source: str, ref: str, text: str) -> None:
        """(Re)index one document. The index is derived: the memory row,
        the page file or the message is the truth, this is a lookup."""
        t = " ".join(str(text or "").split())[:2000]
        if not t:
            return
        self._vault_unindex(source, ref)
        self.db.execute(
            "INSERT INTO vault_fts(source, ref, text) VALUES (?,?,?)",
            (source, str(ref), t))
        self.db.commit()

    def vault_fts_del(self, source: str, ref: str) -> None:
        self._vault_unindex(source, ref)
        self.db.commit()

    def _vault_unindex(self, source: str, ref) -> None:
        """Take one document out of the vault index, without committing.

        ASK THE FULL-TEXT INDEX WHERE THE ROW IS (12-19). vault_fts is FTS5,
        and FTS5 keeps no index on its plain columns: `WHERE source=? AND
        ref=?` alone reads every row of the index, text and all, to find one.
        This ran on every add_message and memory write, so each message
        written cost a pass over the whole index (3.8 ms at 5,000 rows, 10.7
        ms at 20,000, under the store's one lock), and /compress and a resume,
        which unindex once per message, were quadratic. A phrase match on the
        ref column finds the candidates through the index; the equality on
        both columns stays, so a ref that only contains this one as a phrase
        ("people/ravi-kumar" for "people/ravi") is never taken with it. A ref
        with no letter or digit has no token to match, and only that case
        still scans (tests/test_vault_fts_delete_cost.py)."""
        ref = str(ref)
        if _FTS_WORD.search(ref):
            self.db.execute(
                "DELETE FROM vault_fts WHERE vault_fts MATCH ?"
                " AND source=? AND ref=?",
                ('ref : "' + ref.replace('"', '""') + '"', source, ref))
        else:
            self.db.execute("DELETE FROM vault_fts WHERE source=? AND ref=?",
                            (source, ref))

    def vault_fts_search(self, query: str, limit: int = 12) -> list:
        words = [w for w in re.findall(r"\w+", query or "")
                 if len(w) > 2][:6]
        if not words:
            return []
        fts_q = ftsquery.join(words)
        try:
            return [dict(r) for r in self.db.execute(
                "SELECT source, ref, text, bm25(vault_fts) AS rank FROM "
                "vault_fts WHERE vault_fts MATCH ? ORDER BY rank LIMIT ?",
                (fts_q, int(limit)))]
        except sqlite3.OperationalError as e:
            return _schema_absent(e, "the vault index", [])

    def index_chunks(self, document: str, path: str, chunks: list) -> int:
        """Replace a document's chunks in the index. One document, whole: a
        re-send replaces what was there rather than doubling it."""
        import time as _time
        # an external-content FTS5 table has to be told what is going, row by
        # row, or the index keeps entries for chunks that no longer exist
        for r in self.db.execute(
                "SELECT id, text FROM document_chunks WHERE document = ?",
                (document,)).fetchall():
            self.db.execute(
                "INSERT INTO document_fts(document_fts, rowid, text) "
                "VALUES ('delete', ?, ?)", (r["id"], r["text"]))
        self.db.execute("DELETE FROM document_chunks WHERE document = ?",
                        (document,))
        n = 0
        for row in chunks:
            cur = self.db.execute(
                "INSERT INTO document_chunks(document, path, page, idx, text, "
                "ts) VALUES (?,?,?,?,?,?)",
                (document, str(path), int(row.get("page") or 1),
                 int(row.get("idx") or n), str(row.get("text") or ""),
                 _time.time()))
            self.db.execute(
                "INSERT INTO document_fts(rowid, text) VALUES (?,?)",
                (cur.lastrowid, str(row.get("text") or "")))
            n += 1
        self.db.commit()
        return n

    def search_documents(self, query: str, limit: int = 5) -> list:
        """Chunks that match, best first, each with the document and page it
        came from. The tiebreak is the chunk id, which is stable: two chunks
        with the same score must not swap places between two identical
        questions (ported from AstrBot's rank_fusion)."""
        q = " ".join(str(query or "").split())
        if not q:
            return []
        rows = self.db.execute(
            "SELECT c.id AS chunk_id, c.document, c.path, c.page, c.idx, "
            "c.text, bm25(document_fts) AS score FROM document_fts f "
            "JOIN document_chunks c ON c.id = f.rowid "
            "WHERE document_fts MATCH ? ORDER BY score, c.id LIMIT ?",
            (q, int(limit))).fetchall()
        out = [dict(r) for r in rows]
        # A SUPERSEDED COPY IS MARKED, AND RANKED AFTER THE ONE THAT REPLACED
        # IT (12-19): the correction he sent as a second file is the answer,
        # and a citation on the version he replaced is the most convincing way
        # to quote a figure he has already changed. Stable sort, so the score
        # order inside each group is untouched.
        try:
            from . import docindex as _docindex
            sup = _docindex.superseded_map(self)
        except Exception:      # noqa: BLE001 - an index that cannot answer
            sup = {}
        if sup:
            for r in out:
                older = sup.get(r.get("document"))
                if older:
                    r["superseded_by"] = older
            out.sort(key=lambda r: bool(r.get("superseded_by")))
        return out

    def _close_fts_check(self) -> None:
        """An FTS5 integrity-check is an INSERT, so it opens a write
        transaction. Left open it holds the database's write lock for the
        life of the connection: the next writer on any other connection - a
        second Store, a worker subprocess, stick-ctl - waits busy_timeout and
        then fails "database is locked", and a wal_checkpoint cannot run
        (main 12-17; measured at cc06d04a, where a boot on a database with
        memory rows left the connection `in_transaction` and the second app
        in test_fixes.py could not open). The check writes nothing that
        should persist, so it is rolled back rather than committed, and it is
        only ever run at boot or from a test, never inside a caller's
        transaction."""
        try:
            if self.db._raw.in_transaction:
                self.db.rollback()
        except sqlite3.Error:
            pass

    def memory_fts_intact(self) -> bool:
        """Does the memory index still agree with the rows it is derived from?

        FTS5 answers this itself: `INSERT INTO fts(fts, rank) VALUES(
        'integrity-check', 1)` raises when an index row has no memory row
        behind it or a memory row has no index row. The plain form without the
        1 checks only the index's own internal structure, which is why the
        argument matters for an external content table."""
        try:
            self.db.execute(
                "INSERT INTO memory_fts(memory_fts, rank) "
                "VALUES('integrity-check', 1)")
            return True
        except sqlite3.DatabaseError:
            return False
        finally:
            self._close_fts_check()

    def vault_fts_intact(self) -> bool:
        """Does the vault index still agree with the rows it indexes?

        vault_fts is not an external-content table, so FTS5's own
        integrity-check cannot compare it to its sources - it only checks the
        index's internal structure. What can go wrong here is the pair that
        matters: a row with no index entry (invisible to search while it
        exists) and an index entry with no row (a hit that leads nowhere).
        Both are asked with a LIMIT 1, so this is cheap enough for boot."""
        # ONE SCAN PER SOURCE, compared as a count. A per-row NOT EXISTS over
        # 8,000 messages took 7.95 s at boot (3.1 s at 5,000 - quadratic),
        # because proving that nothing is missing means visiting everything
        # and CAST(f.ref AS INTEGER) = t.id defeats the index on ref. Counting
        # is O(n) and answers the same question: a row without an entry and an
        # entry without a row both move the count. What it cannot see is a
        # swap: one row missing its entry while one entry has no row leaves
        # both counts right, so the row is invisible to search and a hit
        # leads nowhere, and this returns True anyway. That blind spot is the
        # price of running the check at boot at all. Counted this way it takes
        # 0.0026 s on 8,000 messages and 0.0066 s on 20,000 (linear,
        # measured); the per-row NOT EXISTS it replaced took 7.95 s at 8,000
        # and 3.1 s at 5,000, so it could not run here.
        # A BLANK ROW IS NOT A MISSING ENTRY. vault_fts_add skips a row whose
        # text is empty or whitespace, so a check that counted every row would
        # call the index broken the moment he sends an empty line - and a
        # rebuild would re-derive the same rows, skip them again, and leave the
        # count disagreeing. Every boot would then rebuild and still be told it
        # is broken. The count asks what the indexer asks: of the rows that
        # have text, is one missing its entry?
        blank = "char(9)||char(10)||char(11)||char(12)||char(13)||' '"
        pairs = (("memory", "SELECT count(*) c FROM memory "
                  "WHERE superseded_by IS NULL "
                  f"AND trim(text, {blank}) != ''"),
                 ("message", "SELECT count(*) c FROM messages "
                  f"WHERE trim(content, {blank}) != ''"))
        for source, expected_sql in pairs:
            try:
                indexed = self.db.execute(
                    "SELECT count(*) c FROM vault_fts WHERE source = ?",
                    (source,)).fetchone()["c"]
                expected = self.db.execute(expected_sql).fetchone()["c"]
            except sqlite3.Error:
                return False
            if int(indexed) != int(expected):
                return False
        return True

    def document_fts_intact(self) -> bool:
        """Does the document index still agree with the chunks it is derived
        from?

        FTS5 answers this itself, the same way: `INSERT INTO fts(fts, rank)
        VALUES('integrity-check', 1)` raises SQLITE_CORRUPT_VTAB when an index
        row has no chunk behind it or a chunk has no index row
        (sqlite.org/fts5.html; sqlite-utils uses the same family of commands
        for rebuild in sqlite_utils/db.py, rebuild_fts)."""
        try:
            self.db.execute(
                "INSERT INTO document_fts(document_fts, rank) "
                "VALUES('integrity-check', 1)")
            return True
        except sqlite3.DatabaseError:
            return False
        finally:
            self._close_fts_check()

    def rebuild_memory_fts(self) -> int:
        """Re-derive the memory index from the memory table, which is the
        record. The external-content table re-derives itself with its own
        rebuild command; deleting rows from it by hand leaves it malformed."""
        self.db.execute(
            "INSERT INTO memory_fts(memory_fts) VALUES('rebuild')")
        n = self.db.execute(
            "SELECT count(*) c FROM memory").fetchone()["c"]
        self.db.commit()
        return n

    def rebuild_document_fts(self) -> int:
        """Re-derive the document index from document_chunks, which is the
        record; the FTS table is what is derived from it."""
        # the external-content table re-derives itself from document_chunks
        # with its own rebuild command; deleting rows from it by hand leaves
        # it malformed
        self.db.execute(
            "INSERT INTO document_fts(document_fts) VALUES('rebuild')")
        n = self.db.execute(
            "SELECT count(*) c FROM document_chunks").fetchone()["c"]
        self.db.commit()
        return n

    def rebuild_vault_fts(self) -> int:
        """Drop and re-derive the whole index from its sources. Runs when
        the index is empty (fresh or upgraded database) and on demand."""
        self.db.execute("DELETE FROM vault_fts")
        # the document index is derived too, and it used to have no rebuild
        # path at all: the chunks survived a rebuild while the index they are
        # searched through did not, so a document that was indexed read as one
        # that was never seen (12-16)
        n = self.rebuild_document_fts()
        for r in self.db.execute(
                "SELECT id, text FROM memory WHERE superseded_by IS NULL"
                ).fetchall():
            self.db.execute(
                "INSERT INTO vault_fts(source, ref, text) "
                "VALUES ('memory', ?, ?)",
                (str(r["id"]), " ".join(r["text"].split())[:2000]))
            n += 1
        for r in self.db.execute(
                "SELECT id, content FROM messages").fetchall():
            # every row, including one whose text is empty: the index and the
            # table are then countable against each other, and a row that is
            # skipped here is a store whose index can never be shown intact
            t = " ".join(str(r["content"]).split())[:2000]
            self.db.execute(
                "INSERT INTO vault_fts(source, ref, text) "
                "VALUES ('message', ?, ?)", (str(r["id"]), t))
            n += 1
        try:
            from . import vault
            for kind, slug in vault.list_pages(self.data_dir):
                p = vault.read(self.data_dir, kind, slug)
                if p:
                    body = " ".join([p["title"]] + p["facts"]
                                    + p["archived"])
                    self.db.execute(
                        "INSERT INTO vault_fts(source, ref, text) "
                        "VALUES ('page', ?, ?)",
                        (f"{kind}/{slug}", " ".join(body.split())[:2000]))
                    n += 1
        except Exception:
            pass
        self.db.commit()
        return n

    def people_render(self, limit: int = 12, chars: int = 800) -> str:
        """One line per person for the prompt, newest first, hard-capped."""
        lines = []
        for r in self.people_list(limit):
            rel = f" ({r['relation']})" if r["relation"] else ""
            note = f": {r['notes']}" if r["notes"] else ""
            lines.append(f"- {r['name']}{rel}{note}")
        out = "\n".join(lines)
        return out[:chars].rsplit("\n", 1)[0] if len(out) > chars else out

    def supersede(self, old_id: int, new_id: int = 0) -> bool:
        """Retire a fact without deleting it (0 = no successor). Pinned
        rows are the owner's and are never retired this way. valid_to
        records when it stopped being true: the successor's ts, or now
        for a plain retirement."""
        vt = time.time()
        if new_id:
            row = self.db.execute("SELECT ts FROM memory WHERE id=?",
                                  (int(new_id),)).fetchone()
            if row:
                vt = row["ts"]
            # REG-624: arrival time is not turn order. A write derived from
            # an earlier message must never retire a row derived from a
            # later one, or a memory step that lands late overturns the
            # correction he made after it.
            pair = {r["id"]: r["turn_seq"] for r in self.db.execute(
                "SELECT id, turn_seq FROM memory WHERE id IN (?,?)",
                (int(old_id), int(new_id))).fetchall()}
            _o, _n = pair.get(int(old_id)) or 0, pair.get(int(new_id)) or 0
            if _o and _n and int(_n) < int(_o):
                # turn order is the only order that means anything: a write
                # derived from an earlier turn must never retire a row from
                # a later one. Rows written before the sequence existed
                # carry 0 and are never refused on this ground.
                self.audit_add("model", "supersede_out_of_order",
                               f"old={old_id} new={new_id} "
                               f"turn={_n} after {_o}")
                return False
        old = self.db.execute("SELECT text FROM memory WHERE id=?",
                              (int(old_id),)).fetchone()
        if new_id and old:
            # Quality of the fact decides, not recency of the sentence: a
            # row carrying no date must never retire one carrying a date
            # for the same fact (live 12-11: "delhi flight moved to
            # tuesday 15 dec" retired the dated row and the answer lost
            # the date entirely).
            new = self.db.execute("SELECT text FROM memory WHERE id=?",
                                  (int(new_id),)).fetchone()
            if new and date_quality(old["text"]) > date_quality(new["text"]):
                if dates_agree(new["text"], old["text"]):
                    # the loose statement adds nothing the dated row does
                    # not already hold: retire it so one fact stays one
                    # live row, and record it so the drop is visible
                    cur = self.db.execute(
                        "UPDATE memory SET superseded_by=?, valid_to=?"
                        " WHERE id=? AND superseded_by IS NULL",
                        (int(old_id), vt, int(new_id)))
                    self.db.commit()
                    if cur.rowcount > 0:
                        self.vault_fts_del("memory", str(int(new_id)))
                    self.audit_add(
                        "model", "loose_row_dropped_agrees",
                        f"old={old_id} new={new_id} "
                        f"{new['text'][:60]!r} under {old['text'][:60]!r}")
                    return False
                # a genuine correction that arrived without a resolvable
                # date: keep his words, stop the dated row from being
                # live-and-certain, and let the reply ask which day he
                # means. Picking one silently is the failure being fixed.
                self.db.execute(
                    "UPDATE memory SET status='tentative' WHERE id=?"
                    " AND status!='tentative'", (int(old_id),))
                self.db.commit()
                self._date_conflict = {"old": old["text"],
                                       "new": new["text"],
                                       "old_id": int(old_id),
                                       "new_id": int(new_id)}
                self.audit_add("model", "date_conflict_asks",
                               f"old={old_id} new={new_id} "
                               f"{old['text'][:60]!r} vs {new['text'][:60]!r}")
                return False
        cur = self.db.execute(
            "UPDATE memory SET superseded_by=?, valid_to=? WHERE id=? "
            "AND pinned=0 AND superseded_by IS NULL",
            (int(new_id), vt, int(old_id)))
        self.db.commit()
        if cur.rowcount > 0:
            self.vault_fts_del("memory", str(int(old_id)))
            _dc = getattr(self, "_date_conflict", None)
            if _dc and _dc.get("old_id") == int(old_id):
                # a properly dated statement has settled which day it is:
                # asking now would ask about a fact the store resolved
                self._date_conflict = None
        if cur.rowcount > 0 and old:
            try:
                from . import vault
                vault.archive_fact(self, old["text"])
            except Exception:
                pass
        return cur.rowcount > 0

    @contextlib.contextmanager
    def memory_txn(self):
        """One transaction around an insert and every retire that belongs to
        it (12-19).

        The composer inserts its row and then retires the rows that row
        replaces, in a loop, with a read and a decision in between. Any raise
        in that gap used to leave the new fact and the old one both live, and
        he was told "Something broke on my side". Held here, the pair either
        lands or neither does, and MemoryWriteFailed says which: nothing
        landed, because the transaction took the row back with it.
        """
        db = self.db
        db.hold()
        try:
            with db:            # lock held, commit on exit, rollback on raise
                yield
        except MemoryWriteFailed as e:
            # the row the message promised to keep is gone with the
            # transaction, so "not saved" is the true sentence here
            if getattr(e, "saved", False):
                raise MemoryWriteFailed(str(e), saved=False) from e
            raise
        finally:
            db.unhold()

    def retired_into(self, old_id: int, new_id: int) -> bool:
        """Was old_id retired in favour of new_id?

        supersede() answers "did THIS CALL change a row", which is False for a
        row a write-time check already retired - the same False it gives for a
        refusal. One word with two meanings is what made a correction that had
        landed look refused (main 12-17), so a caller that has to tell him
        whether his correction landed asks this rather than reading the bool.
        """
        row = self.db.execute(
            "SELECT superseded_by FROM memory WHERE id=?",
            (int(old_id),)).fetchone()
        return bool(row) and row["superseded_by"] == int(new_id)

    def begin_turn(self) -> int:
        """Start a turn: one monotonic sequence number, inherited by every
        task this turn spawns, so a late write is still ordered by the turn
        it belongs to rather than by when it happened to land."""
        n = int(self.kv_get("turn_seq", "0") or 0) + 1
        self.kv_set("turn_seq", str(n))
        TURN_SEQ.set(n)
        return n

    def take_date_conflict(self) -> dict | None:
        """The last loose statement that disagreed with a dated row, cleared
        on read: the reply has to ask which day he means."""
        out = getattr(self, "_date_conflict", None)
        self._date_conflict = None
        return out

    SUPERSEDE_REL_FLOOR = 0.5

    def supersede_candidates(self, text: str, exclude_id: int | None = None,
                             limit: int = 5) -> list:
        """Top FTS matches among live rows for a write-time supersede
        check: the light model decides, this just gathers the candidates
        (idea: Nod's candidate recall + Graphiti's edge invalidation).

        A CANDIDATE HAS TO SHARE SOMETHING THAT NAMES THE FACT (COMPARISON
        row 16). The first six words over two letters used to go into the
        FTS query as they came, filler included, and FTS5 matches "the" in
        every row that has "the" in it - so a write about the wifi password
        produced the gate-code row as a candidate and the light model was
        asked whether one replaces the other. Measured on a two-row store:
        three of four unrelated writes got a candidate. Filler is now
        dropped with the same list recall uses (one definition of filler),
        and the six slots go to words that can name the fact, so a write
        with nothing in common with what is stored makes no candidate and
        never reaches the model."""
        words = [w for w in re.findall(r"\w+", text or "")
                 if len(w) > 2 and w.lower() not in self._QUERY_STOP][:6]
        if not words:
            return []
        fts_q = ftsquery.join(words)
        try:
            # A RELATIVE FLOOR, NOT JUST THE TOP FIVE (COMPARISON row 16's
            # open item). The window was the five best rows whatever their
            # score, so a write that shares one common word with a long
            # unrelated row still handed that row to the light model and
            # asked whether one replaces the other. The window is now four
            # times the limit and a row survives only if it is at least half
            # the best match in this query - bm25 is negative, so "half" is
            # best * floor and the comparison is <=.
            rows = self.db.execute(
                "SELECT m.id, m.kind, m.text, m.trust, m.status, m.ts, "
                "bm25(memory_fts) AS score FROM "
                "memory_fts f JOIN memory m ON m.id=f.rowid WHERE "
                "memory_fts MATCH ? AND m.superseded_by IS NULL "
                "AND m.pinned=0 AND m.id != ? "
                "ORDER BY bm25(memory_fts), m.id DESC LIMIT ?",
                (fts_q, int(exclude_id or 0), int(limit) * 4)).fetchall()
            if rows:
                best = min(float(r["score"]) for r in rows)
                floor = best * self.SUPERSEDE_REL_FLOOR
                rows = [r for r in rows
                        if float(r["score"]) <= floor][:int(limit)]
        except sqlite3.OperationalError:
            clause = " OR ".join("text LIKE ?" for _ in words)
            rows = self.db.execute(
                f"SELECT id, kind, text, trust, status, ts FROM memory "
                f"WHERE ({clause}) AND superseded_by IS NULL AND pinned=0 "
                f"AND id != ? ORDER BY id DESC LIMIT ?",
                [f"%{w}%" for w in words] + [int(exclude_id or 0),
                                             int(limit)]).fetchall()
        return [dict(r) for r in rows]

    _TEMPORAL = [
        (re.compile(r"\byesterday\b", re.I), 1, 1),
        (re.compile(r"\btoday\b|\bthis morning\b|\btonight\b", re.I), 0, 0),
        (re.compile(r"\blast week\b|\bthis week\b", re.I), 0, 8),
        (re.compile(r"\blast month\b|\bthis month\b", re.I), 0, 32),
        (re.compile(r"\brecently\b|\blately\b", re.I), 0, 14),
    ]

    def _time_window(self, query: str, now: float):
        m = re.search(r"\b(\d{1,3}) (day|week|month)s? ago\b", query, re.I)
        if m:
            n = int(m.group(1)) * {"day": 1, "week": 7, "month": 30}[
                m.group(2).lower()]
            return now - (n + 3) * 86400, now - max(0, n - 3) * 86400
        for rx, lo, hi in self._TEMPORAL:
            if rx.search(query):
                start = time.mktime(time.localtime(now - hi * 86400)[:3]
                                    + (0, 0, 0, 0, 0, -1))
                end = now - max(0, lo - 1) * 86400 if lo else now
                if lo == 1 and hi == 1:
                    end = start + 86400
                return start, end
        return None

    # a question that points at something without naming it
    _VAGUE = re.compile(
        r"(?i)\b(?:that thing|the thing|that one|this thing|again|"
        r"what was that|what was it|remind me what|the one i)\b")

    RECALL_LIMIT = 8

    # Words that carry no signal about WHICH fact is wanted. A question's
    # interrogatives and connectives ("which", "did", "about") match rows
    # that have nothing to do with the answer, and a fixed word COUNT was
    # never the real filter: recall used to take the first six words, so
    # "which electricity bill did I pay for the old apartment" became which,
    # electricity, bill, did, pay, for and the two words that identify the
    # flat never reached the search (main 12-13, measured).
    #
    # Dropping these instead of counting words keeps every discriminating
    # term however long the question is. The list is NOT load-bearing: a
    # second, much smaller list (articles and prepositions only) was measured
    # on the same seven cases and gave the same result, so this is the idea
    # rather than the vocabulary. Pinned by
    # test_the_recall_stoplist_is_about_signal_not_a_word_count.
    # The relevance a row gets when it carries no bm25 (the semantic lane).
    # Half the scale, so a strong semantic hit can still beat a weak lexical
    # one and a weak semantic hit still sinks below a strong one - the
    # midpoint is the only value that keeps both directions possible. Pinned
    # by test_a_semantic_row_with_no_bm25_sits_at_the_midpoint; changing it
    # reddens that test.
    _MAG_MISSING_REL = 0.5

    _QUERY_STOP = frozenset("""
        which what who when where why how did do does the a an for about
        say said tell me my your his her their our is are was were be been
        that this these those of to in on at and or but if then than there
        here it its i you we they he she them us
        kya hai hain tha thi kab kaun kahan kitna kitni kitne mera meri mere
        ka ki ke ko se mein aur bhi
        """.split())
    # The last line is his Hinglish filler (12-19): "mess kab band hota hai"
    # is a question about the mess, and "kab" and "hai" matched every Hinglish
    # fact he has ever told (the canteen one in recall_hard_queries.json), the
    # same noise "when" and "is" would be if they were searched.

    # THE THREE RESPELLINGS (row 18, 12-19; the gap is described at
    # _IRREGULAR). False searches exactly the words he typed, as before.
    RECALL_RESPELL = True
    # The stem a misspelling has to reach before it is corrected at all, and
    # the edits allowed: one below RESPELL_TWO_EDITS, two from it. A four
    # letter stem has too many one-edit neighbours ("blod" is one edit from
    # bold, blog and blot) to guess which he meant, so it is left alone.
    RESPELL_MIN_STEM = 5
    RESPELL_TWO_EDITS = 9

    def _in_memory_index(self, term: str) -> bool:
        """Does any live memory row hold this term? The porter index is shared
        with messages and pages, and his own messages carry his typos, so
        "in the vocabulary" is not "in a fact" - only a memory row counts."""
        try:
            return self.db.execute(
                "SELECT 1 FROM vault_fts WHERE vault_fts MATCH ? AND "
                "source='memory' LIMIT 1",
                (ftsquery.quote(term),)).fetchone() is not None
        except sqlite3.Error:
            return False

    def _respell(self, raw: str, searched: list) -> dict:
        """Extra terms for the words of this question that no fact holds:
        the other forms of an irregular verb, the joined form of a split
        word, and the stored stem a misspelt one is closest to. Keyed by what
        he typed, so recall_why can say what was searched in its place.

        Additive only: every word he typed is still searched, and a word
        some fact already holds is never respelled - so a question that
        matches as typed asks exactly what it asked before."""
        out: dict = {}
        if not self.RECALL_RESPELL or not searched:
            return out
        have = {w.lower() for w in searched}
        for w in searched:
            forms = sorted(_VERB_FORMS.get(w.lower(), set()) - have)
            if forms:
                out[w] = forms
        # A SPLIT WORD: two neighbours he typed, joined, that a fact holds as
        # one word. Read from the raw text, because "e" in "e mail" is a one
        # letter word the tokenizer already dropped.
        toks = re.findall(r"[A-Za-z]+", raw or "")
        for a, b in zip(toks, toks[1:]):
            joined = (a + b).lower()
            if (len(joined) >= 4 and joined not in have
                    and self._in_memory_index(joined)):
                out.setdefault(f"{a} {b}", []).append(joined)
                have.add(joined)
        # A MISSPELLING: a word no fact holds, whose stem is within an edit
        # or two of a stem some fact does hold. Candidates come from the
        # index's own vocabulary, one first letter at a time (an fts5vocab
        # range scan, not the whole table), and each one is checked against
        # the memory rows before it is used.
        try:
            self.db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS temp.solus_vault_vocab "
                "USING fts5vocab(main, vault_fts, row)")
        except sqlite3.Error:
            return out
        for w in searched:
            lw = w.lower()
            if not lw.isalpha() or lw in out:
                continue
            stem = _porter_stem(lw)
            if len(stem) < self.RESPELL_MIN_STEM or self._in_memory_index(lw):
                continue
            most = 2 if len(stem) >= self.RESPELL_TWO_EDITS else 1
            near = []
            try:
                for term, doc in self.db.execute(
                        "SELECT term, doc FROM temp.solus_vault_vocab "
                        "WHERE term >= ? AND term < ?",
                        (stem[0], chr(ord(stem[0]) + 1))):
                    if abs(len(term) - len(stem)) > most or term == stem:
                        continue
                    d = _edits(stem, term, most)
                    if d <= most:
                        near.append((d, -int(doc), term))
            except sqlite3.Error:
                continue
            near.sort()
            picked = []
            for d, _doc, term in near:
                if picked and d > near[0][0]:
                    break
                # the term goes back through porter at query time, so only a
                # stem that porter leaves as it is can be searched for
                if (_porter_stem(term) == term
                        and self._in_memory_index(term)):
                    picked.append(term)
                if len(picked) == 2:
                    break
            if picked:
                out[w] = picked
        return out

    def _vec_ready(self) -> bool:
        """True only when vec0 is reachable AND the embedding model is
        available; probed once per store."""
        if not self._vec_checked:
            self._vec_checked = True
            ok = False
            try:
                from . import embedding as embed
                if embed.available(self.data_dir):
                    ok = self._vec_ext() and self._vec_table()
            except Exception:
                ok = False
            self._vec_ok = ok
        return bool(self._vec_ok)

    def _vec_ext(self) -> bool:
        """Make vec0 reachable on this connection.

        vec0 is not part of sqlite: it is a loadable extension, and the
        `sqlite_vec` package is the way to get it on a stock build. No
        code ever loaded it, so CREATE VIRTUAL TABLE ... vec0 raised on
        every install and the lane could never engage however well the
        model was set up (measured 12-13: model present and sqlite_vec
        importable, _vec_ready() was still False until this call
        existed). A build that already has vec0 compiled in answers
        vec_version() and needs nothing; a missing package is not an
        error - FTS stays the fallback."""
        try:
            self.db.execute("SELECT vec_version()")
            return True
        except Exception:
            pass
        try:
            import sqlite_vec
        except Exception:
            return False
        try:
            self.db.enable_load_extension(True)
            sqlite_vec.load(self.db)
            return True
        except Exception:
            return False
        finally:
            try:
                self.db.enable_load_extension(False)
            except Exception:
                pass

    def _vec_table(self) -> bool:
        try:
            from . import embedding as embed
            self.db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS memory_vec USING "
                f"vec0(id INTEGER PRIMARY KEY, emb float[{embed.DIMS}])")
            return True
        except Exception:
            return False

    def _vec_add(self, mid: int, text: str) -> None:
        if not self._vec_ready():
            return
        try:
            from . import embedding as embed
            vecs = embed.embed([text], self.data_dir)
            if not vecs:
                return
            if not self._vec_table():
                return
            import struct
            packed = struct.pack("<%df" % len(vecs[0]), *vecs[0])
            self.db.execute(
                "INSERT OR REPLACE INTO memory_vec(id, emb) VALUES (?,?)",
                (mid, packed))
            self.db.commit()
        except Exception as e:                         # noqa: BLE001
            # A ROW WITH NO VECTOR IS INVISIBLE TO THE SEMANTIC LANE FOR GOOD:
            # the memory is stored, recall cannot reach it through the vector
            # path, and there is a row to look at, which is what makes this the
            # quietest of the swallowed writes. It says so instead. A repair
            # path is deliberately NOT invented here: a pending-id list nothing
            # drains would be the same defect one layer along.
            self._log_line("vec_add_failed", id=mid, err=type(e).__name__)

    def _vec_del(self, mid: int) -> None:
        if not self._vec_checked or not self._vec_ok:
            return
        try:
            self.db.execute("DELETE FROM memory_vec WHERE id=?", (mid,))
            self.db.commit()
        except Exception:
            pass

    def _vec_candidates(self, packed: bytes, k: int) -> list:
        """Nearest non-superseded memory rows for a packed query
        vector: (id, emb) pairs. Isolated so the sqlite-vec MATCH is
        the only piece the brute-force test double replaces."""
        return self.db.execute(
            "SELECT v.id, v.emb FROM memory_vec v JOIN memory m ON "
            "m.id=v.id WHERE v.emb MATCH ? AND k = ? AND "
            "m.superseded_by IS NULL",
            (packed, k)).fetchall()

    def _vec_recall(self, query: str, rows: list, limit: int) -> tuple:
        """Append semantic-lane hits the FTS lane missed. Returns the
        merged row list, capped at limit, and the cosine of every row the
        vector lane found. Superseded rows never come back; cosine floor
        keeps loose neighbours out."""
        if not self._vec_ready() or not query:
            return rows, {}
        try:
            from . import embedding as embed
            vecs = embed.embed([query], self.data_dir)
            if not vecs:
                return rows, {}
            import struct
            packed = struct.pack("<%df" % len(vecs[0]), *vecs[0])
            have = {r["id"] for r in rows}
            hits = self._vec_candidates(packed, max(limit * 2, 6))
            extra = []
            sims = {}
            for h in hits:
                if h["id"] in have:
                    continue
                stored = struct.unpack("<%df" % (len(h["emb"]) // 4),
                                       h["emb"])
                cos = embed.cosine(vecs[0], list(stored))
                if cos < 0.40:
                    continue
                row = self.db.execute(
                    "SELECT id, text, status, ts, trust FROM memory "
                    "WHERE id=?", (h["id"],)).fetchone()
                if row:
                    extra.append(row)
                    sims[int(h["id"])] = float(cos)
                    have.add(h["id"])
            if extra:
                rows = list(rows) + extra
                rows = rows[:limit]
            return rows, sims
        except Exception:
            return rows, {}

    RECALL_HALF_LIFE_DAYS = 30.0
    # A FACT HE PINNED DOES NOT AGE OUT OF RECALL (COMPARISON row 18, the
    # pin half of "mild recency/pin boost"): zeroclaw's decay.rs and
    # NullClaw's temporal_decay both exempt core entries from the half-life,
    # and a pin is the same statement in Stick - the owner marked this one as
    # always worth showing. Recency is 0.3 of the score, so a pin takes an
    # aged row up to where a fresh row of the same trust already sits and
    # stops there: it removes the age penalty and adds nothing above a
    # fresh row, so relevance still decides between them (measured: an old
    # pinned row with the better match now leads, and one with the weaker
    # match stays behind). False restores plain decay for every row.
    RECALL_PIN_FULL_RECENCY = True
    # RELEVANCE IS THE UNION OF THE TWO LANES (COMPARISON row 18, main
    # 12-16): rel = 1 - (1 - lex_share)(1 - sem_share), where each share is
    # the row's own score as a share of the best in that lane for THIS
    # query. A lane the row is absent from contributes 0, so a lexical-only
    # row keeps exactly its bm25 share and nothing changes for the common
    # case; a row BOTH lanes found scores above either alone, which is the
    # one thing rank fusion was doing right; and the result never exceeds 1,
    # so the 0.5/0.3/0.2 weights keep their meaning.
    #
    # Rank fusion itself was measured and rejected (12-15): folded through
    # 1/(k+rank), a near tie became a full gap and the exact answer ranked
    # third behind two rows that matched one word each. 1/(k+rank) is kept
    # for the case with no bm25 and no cosine anywhere in the candidate set,
    # where there is no magnitude to share.
    #
    # What the old flat 0.5 for a semantic row cost: a cosine of 0.95 and a
    # cosine of 0.41 scored identically, so the lane's own signal was
    # thrown away. A semantic row now takes its cosine share.
    #
    # THE LANE'S OWN FLOOR SCALES ITS SHARE (main 12-16). A share of the
    # best alone made a lone semantic row its own best, so one hit at the
    # 0.40 floor scored full relevance - the flat 0.5 coming back through a
    # different door. The cosine multiplies its own share, so the leader at
    # 0.95 contributes 0.95 and the lone hit at 0.40 contributes 0.40, while
    # the order inside the lane is unchanged. bm25 has no absolute scale to
    # multiply by, so lex_share stays a share of the best and nothing else.
    RECALL_LANE_SHARE = True
    _TRUST_WEIGHT = {"owner": 1.0, "agent": 0.6, "peer": 0.4, "web": 0.3}

    def _standing_ids(self, rows: list) -> set:
        """The ids among these rows whose fact is one that stays true.

        Read from the table for the same reason _pinned_ids is, and a box
        whose schema predates the column gets an empty set rather than an
        error: the arithmetic tests build rows by hand."""
        ids = []
        for r in rows:
            try:
                ids.append(int(r["id"]))
            except (KeyError, IndexError, TypeError, ValueError):
                continue
        if not ids or getattr(self, "db", None) is None:
            # A CALLER WITH NO DATABASE IS NOT AN ERROR (main 12-19). This was
            # written from _pinned_ids and left out the one line that made its
            # twin safe: the arithmetic tests build a Store with __new__ and
            # hand it rows, and the standing read raised AttributeError through
            # twelve nodes while the pinned read returned an empty set. The
            # attribute was never renamed; the second copy of the guard simply
            # forgot the case the first one had learned.
            return set()
        q = ",".join("?" for _ in ids)
        try:
            return {int(x[0]) for x in self.db.execute(
                f"SELECT id FROM memory WHERE standing=1 AND id IN ({q})",
                ids).fetchall()}
        except sqlite3.Error:
            return set()

    def _pinned_ids(self, rows: list) -> set:
        """The ids among these rows the owner pinned.

        Read from the table rather than carried in every recall SELECT:
        the row shape the rest of recall depends on (id, text, status, ts,
        trust, b) is positional in places, and a pinned flag that arrives
        on some lanes and not others is worse than one query. A caller with
        no database (the arithmetic tests build rows by hand) gets an empty
        set and plain decay."""
        ids = []
        for r in rows:
            try:
                ids.append(int(r["id"]))
            except (KeyError, IndexError, TypeError, ValueError):
                continue
        if not ids or getattr(self, "db", None) is None:
            return set()
        try:
            q = ",".join("?" * len(ids))
            return {int(x[0]) for x in self.db.execute(
                f"SELECT id FROM memory WHERE pinned=1 AND id IN ({q})",
                ids).fetchall()}
        except sqlite3.Error:
            return set()

    def _rank_recall(self, rows: list, lexical_n: int, limit: int,
                     now: float, explain: dict | None = None,
                     pinned: set | None = None,
                     sims: dict | None = None) -> list:
        """Fuse the lexical and semantic lanes (reciprocal rank, k=60) with
        recency (30 day half-life) and source trust: 0.5 relevance, 0.3
        recency, 0.2 trust (idea: zeroclaw memory rerank + Nod recall
        weights; original code). Rows 0..lexical_n are the BM25 lane in
        order, the rest the semantic lane in order. A pinned row keeps full
        recency (RECALL_PIN_FULL_RECENCY) and relevance is the union of the
        two lanes' shares (RECALL_LANE_SHARE; sims carries each semantic
        row's cosine). Stable: equal scores keep their incoming order."""
        pins = self._pinned_ids(rows) if pinned is None else set(pinned)
        # a standing fact does not fade: it is not "pinned" (see the column's
        # comment) but it keeps the same full recency
        pins = pins | self._standing_ids(rows)
        if len(rows) <= 1:
            if explain is not None and rows:
                r = rows[0]
                age = max(0.0, now - float(r["ts"] or now)) / 86400.0
                _pin = bool(self.RECALL_PIN_FULL_RECENCY
                            and int(r["id"]) in pins)
                rec = 1.0 if _pin else 0.5 ** (age
                                               / self.RECALL_HALF_LIFE_DAYS)
                tw = self._TRUST_WEIGHT.get(r["trust"] or "agent", 0.6)
                if (r["status"] or "") == "tentative":
                    tw = min(tw, 0.3)
                explain["scored"] = [{"id": r["id"], "score": 0.5 + 0.3 * rec
                                      + 0.2 * tw, "rel": 1.0, "rec": rec,
                                      "tw": tw, "pin": _pin,
                                      "lane": "lexical", "rank": 0,
                                      "row": r}]
                explain["best_mag"] = 0.0
            return list(rows)[:limit]
        k = 60.0
        top = 1.0 / (k + 1)
        # RELEVANCE IS MAGNITUDE, NOT RANK POSITION (main 12-13). Folded
        # through 1/(k+rank), adjacent ranks differ by 0.008 of score
        # whatever the bm25 gap behind them, so a row matching the words a
        # little better and a row matching them far better were
        # indistinguishable: the exact answer, 20 days old, ranked third
        # behind two rows matching one word each. bm25 comes from the same
        # statement the lane already ran, and is used as a share of the best
        # candidate IN THIS QUERY, because bm25 is corpus-relative and
        # absolute values are not comparable across queries (measured: a
        # 4-row corpus scored every candidate ~-2e-6).
        mags = {}
        for r in rows:
            try:
                mags[r["id"]] = -float(r["b"])
            except (KeyError, IndexError, TypeError, ValueError):
                continue        # a semantic-lane row carries no bm25
        # A ROW WITH NO bm25 GETS THE MIDPOINT, NOT THE WORST (main 12-13).
        # The semantic lane's rows carry no bm25 at all, and scoring them as
        # the worst magnitude made relevance 0.0 for every one of them - so a
        # pure semantic hit could never outrank any lexical row, however good
        # it was, and memory could only find what shares words with the
        # question. That is the one case the vector lane exists for. Half the
        # scale lets a strong semantic hit beat a weak lexical one and still
        # sink below a strong one.
        #
        # Measured end to end 12-13 once the lane could run at all (the
        # extension was never loaded - see _vec_ext): query "what was that
        # restaurant we went to" over a corpus whose answer shares no word
        # with it - "dinner was at Malaka Spice, the Thai place on Lane 7"
        # (cosine 0.422) - ranked THIRD, behind both lexical rows, when a
        # semantic row took the worst; at 0.5 it ranks second, above the
        # weaker lexical row and still below the stronger one, which is
        # the trade this value is for. Pinned by
        # test_a_semantic_row_with_no_bm25_sits_at_the_midpoint and by
        # _MAG_MISSING_REL below.
        # A NEAR TIE MUST STAY A NEAR TIE (main 12-15). Rescaling to the worst
        # candidate made the best row 1.0 and the worst 0.0 whatever the gap
        # between them: two rows whose bm25 differed by 8% of the best - a tie
        # to any reader - landed a full 0.5 of score apart, and the older,
        # weaker-sourced row won on relevance alone, out of reach of recency
        # and owner trust. The spread between candidates says nothing about
        # how well the best one matched, so relevance is the share of the
        # best match, not a rank position dressed as a magnitude. Pinned by
        # test_recall_rank.py::test_a_near_tie_on_match_quality_is_not_
        # rescaled_into_a_full_gap and ::test_recent_and_owner_facts_outrank_
        # old_weak_ones, which fails without this line.
        best = max(mags.values()) if mags else 0.0
        # THE OTHER LANE'S SHARE, same rule as bm25: a cosine is comparable
        # within one query and not across queries, so it is the row's share
        # of the best cosine in this candidate set.
        coss = {}
        for r in rows:
            try:
                c = (sims or {}).get(int(r["id"]))
            except (KeyError, IndexError, TypeError, ValueError):
                c = None
            if c is not None:
                coss[int(r["id"])] = float(c)
        best_cos = max(coss.values()) if coss else 0.0
        scored = []
        detail = [] if explain is not None else None
        for i, r in enumerate(rows):
            rank = i if i < lexical_n else i - lexical_n
            _m = mags.get(r["id"])
            if best > 0 and _m is not None:
                lex = min(1.0, _m / best)
            elif i < lexical_n and _m is None:
                # A LEXICAL ROW WITH NO bm25 IS NOT THE WORST MATCH (live
                # 12-16): the LIKE fallback lane carries no bm25 at all, and
                # the lane-share rewrite left every such row at relevance 0,
                # so it scored the same floor however well it matched and
                # lost to any row with even a poor bm25. The midpoint the
                # older code gave it is reachable again - for this lane only,
                # because a semantic row's cosine is what carries it. Pinned
                # by test_recall_no_bm25.py.
                #
                # WHERE THIS CAME FROM, and the assumption we had dropped
                # (12-16): the sqlite-vec hybrid example (asg017/sqlite-vec,
                # examples/nbc-headlines/3_search.ipynb) fuses two lanes with
                # coalesce(1.0/(60+rank), 0.0) per lane. Its 0.0 is correct
                # there because a scoreless row cannot exist in that model -
                # the lane IS the ranking, so a row with no rank is not in the
                # lane at all. Our lexical lane can produce a row that matched
                # with no bm25 (the LIKE fallback), so treating it as absent
                # copied the syntax without the assumption under it. A row
                # that matched is not a row that is absent.
                lex = self._MAG_MISSING_REL
            else:
                lex = 0.0
            _c = coss.get(int(r["id"]))
            # the share of the best cosine, scaled by the cosine itself: a
            # semantic row's absolute closeness is what a share of the best
            # alone cannot say (see RECALL_LANE_SHARE above)
            sem = (max(0.0, min(1.0, _c / best_cos))
                   * max(0.0, min(1.0, _c))) \
                if (best_cos > 0 and _c is not None) else 0.0
            if best <= 0 and best_cos <= 0:
                # no magnitude anywhere: the rank is all there is to use
                rel = (1.0 / (k + 1 + rank)) / top
            elif self.RECALL_LANE_SHARE:
                rel = 1.0 - (1.0 - lex) * (1.0 - sem)
            else:
                # the switch off restores the flat value for a row with no
                # bm25, which is what this code did before the union
                rel = self._MAG_MISSING_REL if _m is None else lex
            age = max(0.0, now - float(r["ts"] or now)) / 86400.0
            _pin = bool(self.RECALL_PIN_FULL_RECENCY
                        and int(r["id"]) in pins)
            rec = 1.0 if _pin else 0.5 ** (age
                                           / self.RECALL_HALF_LIFE_DAYS)
            tw = self._TRUST_WEIGHT.get(r["trust"] or "agent", 0.6)
            if (r["status"] or "") == "tentative":
                tw = min(tw, 0.3)
            # RECENCY HELPS THE ROWS THAT MATCH, IT DOES NOT RESCUE THE
            # ONES THAT BARELY DO (live 12-16): a flat 0.3 bonus let a
            # one-day-old row sharing one word with the question outrank the
            # row that answers it, six months old and sharing two. Scaled by
            # relevance, recency still decides between rows that match
            # comparably and cannot lift a row matching half as well over
            # one matching fully. Pinned by
            # test_recall_best_match.py::test_the_row_that_answers_the_
            # question_is_served_first.
            scored.append((0.5 * rel + 0.3 * rec * rel + 0.2 * tw, -i, r))
            if detail is not None:
                detail.append({"id": r["id"], "score": 0.5 * rel + 0.3 * rec
                               + 0.2 * tw, "rel": rel, "lex": lex,
                               "sem": sem, "rec": rec, "tw": tw,
                               "pin": _pin,
                               "lane": "lexical" if i < lexical_n
                               else "semantic", "rank": rank, "row": r})
        # EQUAL SCORES BREAK BY THE ORDER THE LANES DELIVERED, NEVER BY
        # dict or set iteration: the second key is the row's position in
        # the merged list, so the sort is total and two runs over the same
        # rows return the same order. A ranker whose ties fell out of
        # iteration order would flake in tests and read as a ranking bug.
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        if detail is not None:
            # the same order the return value has, with the numbers beside it
            by_id = {d["id"]: d for d in detail}
            explain["scored"] = [by_id[r["id"]] for _s, _n, r in scored]
            explain["best_mag"] = best
        return [r for _, _, r in scored][:limit]

    # WHEN NOTHING IS REMEMBERED IT SAYS SO, IN ONE LINE (register, this
    # row): a blank memory block let the answer fill the gap with general
    # knowledge, which then looked like something he had told me. The line
    # is the whole answer: no guess, no fact-shaped sentence to lean on.
    NOTHING = ("nothing remembered about that - I have nothing of yours on "
               "it, so anything I say would be general knowledge, not "
               "something you told me")

    def _sources(self, ids) -> dict:
        """id -> source for rows that carry no source column."""
        out = {}
        ids = [i for i in ids if i]
        if not ids:
            return out
        try:
            for q in self.db.execute(
                    "SELECT id, source FROM memory WHERE id IN ("
                    + ",".join(str(int(i)) for i in ids) + ")").fetchall():
                out[q[0]] = q[1]
        except sqlite3.OperationalError:
            return {}
        return out

    def _where(self, row, source, now: float) -> str:
        """Where a fact came from, and for one that decays, when he said it."""
        from . import decay as _decay
        from . import provenance as _prov
        who = _prov.words({"source": source,
                           "trust": row["trust"] if "trust" in row.keys()
                           else None})
        return (_decay.note(str(row[1]), float(row["ts"] or 0), now, who)
                if _decay.classify(str(row[1])) else who)

    def _near_miss(self, rows: list, now: float) -> str:
        """A fact that shares too little of the question is a question back,
        not an answer: he can say yes, or name the thing he meant."""
        src = self._sources([_recall_id(r) for r in rows])
        bits = []
        for r in rows:
            bits.append('"' + neutralize_boundaries(r[1]).strip() + '" ('
                        + self._where(r, src.get(_recall_id(r)), now) + ")")
        return ("nothing remembered about that - did you mean "
                + " or ".join(bits) + "?")

    def recall(self, query: str, limit: int | None = None, now: float | None = None,
               dated: bool = True, explain: dict | None = None,
               merge: bool = True, chat_id: str | None = None) -> list:
        """Facts for a prompt: FTS matches, plus (for a question about a
        time like "last week") facts stored in that window, newest first.
        Superseded facts never come back. Each line carries its date."""
        limit = limit or self.RECALL_LIMIT
        now = time.time() if now is None else now
        # WHAT HE TYPED IS TEXT (12-19): one tokenizer for every query, so a
        # hyphen, an OR, a quote or an asterisk in his words is a character and
        # not FTS5 syntax, and a two-digit code is a word rather than noise.
        # Measured before this: recall("41-17-22") and recall("41 17 22") both
        # returned nothing while the fact was in the table.
        words = ftsquery.terms(query)
        # every discriminating word, not the first six (main 12-13): filler
        # is dropped by what it MEANS, not by where it sits. A question made
        # only of filler still searches, on its first six words.
        words = [w for w in words if w.lower() not in self._QUERY_STOP] \
            or words[:6]
        # ASK BY CHAT (feature): the chat a question names is a filter on the
        # answer, not a word to search for - "on telegram" must not have to
        # appear in the fact for the fact to be found.
        _chat_want = ""
        _cm = _CHAT_FILTER.search(query or "")
        if _cm:
            _chat_want = _chat_prefix(_cm.group(1))
            _stripped = [w for w in words if w.lower() not in _CHAT_NAMES]
            if _stripped:
                words = _stripped
        # a number he typed is part of the question, not noise: with a
        # numbered set ("milestone 3", "day 3") every row shares the same
        # words, so bm25 and recency alone answer with the newest sibling.
        # The fetch is widened and the rows carrying every number he named
        # are kept, before the ranking truncates to the limit
        # (parity gap list 12-13, REG-708)
        nums = re.findall(r"\d+", query or "")

        def _carries_all(r) -> bool:
            t = str(r["text"] if "text" in r.keys() else r[1])
            return all(re.search(r"(?<!\d)%s(?!\d)" % re.escape(n), t)
                       for n in nums)

        # the words worth searching, after the filler and after anything that
        # only means a preposition once porter has folded it
        _poison = _poison_stems()
        searched = [w for w in words if _porter_stem(w.lower()) not in _poison]
        # what he typed, plus what it could have been told as (row 18, 12-19;
        # see _respell): searched after his own words, so bm25 still sees
        # every word he typed
        _respelt = self._respell(query or "", searched)
        for _extra in _respelt.values():
            searched += [t for t in _extra if t not in searched]
        if explain is not None:
            explain["words"] = list(searched)
            explain["dropped"] = [w for w in words if w not in searched]
            if _respelt:
                explain["respelled"] = dict(_respelt)
        rows = []
        if searched:
            # every term quoted so punctuation never breaks the FTS syntax.
            # ranked by the derived porter index (step 5): 'work' must
            # find 'works at Crux' (dogfood T1), which the unstemmed
            # memory_fts misses; memory rows only - messages and pages
            # never enter recall through content matching
            fts_q = ftsquery.join(searched)
            try:
                rows = self.db.execute(
                    "SELECT m.id, m.text, m.status, m.ts, m.trust, "
                    "bm25(vault_fts) AS b FROM "
                    "vault_fts f JOIN memory m ON "
                    "m.id=CAST(f.ref AS INTEGER) WHERE "
                    "vault_fts MATCH ? AND f.source='memory' AND "
                    "m.superseded_by IS NULL "
                    "ORDER BY bm25(vault_fts), m.id DESC LIMIT ?",
                    (fts_q, limit * (8 if nums else 3)),
                ).fetchall()
            except sqlite3.OperationalError:
                clause = " OR ".join("text LIKE ?" for _ in searched)
                rows = self.db.execute(
                    f"SELECT id, text, status, ts, trust FROM memory WHERE "
                    f"({clause}) AND superseded_by IS NULL "
                    "ORDER BY id DESC LIMIT ?",
                    [f"%{w}%" for w in searched] + [limit],
                ).fetchall()
            if explain is not None and rows:
                # HOW MANY THERE ARE, not just how many fit: the answer says
                # what it left out, and a number it cannot stand behind is
                # worse than no number
                try:
                    explain["total_matched"] = self.db.execute(
                        "SELECT count(*) FROM vault_fts f JOIN memory m ON "
                        "m.id=CAST(f.ref AS INTEGER) WHERE "
                        "vault_fts MATCH ? AND f.source='memory' AND "
                        "m.superseded_by IS NULL", (fts_q,)).fetchone()[0]
                except sqlite3.OperationalError:
                    pass
        if not rows and searched:
            # A SAVED FACT IS A READABLE FACT (#294, 12-21). vault_fts is a
            # derived index and its write is traced rather than raised, so a
            # row can sit in the table with no entry beside it - saved, and
            # invisible to the query that should find it. On the A34 the
            # remember tool answered "saved" for a spare-phone fact whose
            # index write had failed, and the recall 33 minutes later said
            # nothing was remembered, twice, while the row and the timeline
            # entry were both there. The index is an accelerator, not the
            # record: when it finds nothing, the table is asked, with the
            # same all-words rule FTS applies.
            try:
                rows = self.db.execute(
                    "SELECT id, text, status, ts, trust FROM memory WHERE "
                    + " AND ".join("text LIKE ?" for _ in searched)
                    + " AND superseded_by IS NULL ORDER BY id DESC LIMIT ?",
                    [f"%{w}%" for w in searched] + [limit],
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            if rows and explain is not None:
                explain["table_scan"] = True
        if not rows and words:
            # lexical bridge (parity K1): retry over the words facts are
            # usually told in - 'eat' also queries dinner/restaurant/...
            bridged = sorted({b for w in words
                              for b in _QUERY_BRIDGE.get(w.lower(), ())})
            if bridged:
                fts_b = " OR ".join(
                    '"%s"' % b.replace('"', "") for b in bridged[:8])
                try:
                    rows = self.db.execute(
                        "SELECT m.id, m.text, m.status, m.ts, m.trust "
                        "FROM vault_fts f JOIN memory m ON "
                        "m.id=CAST(f.ref AS INTEGER) WHERE "
                        "vault_fts MATCH ? AND f.source='memory' AND "
                        "m.superseded_by IS NULL "
                        "ORDER BY bm25(vault_fts), m.id DESC LIMIT ?",
                        (fts_b, limit),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
        # semantic lane beside FTS (B3): catches the paraphrase FTS
        # cannot - 'where did we eat last week' finds 'dinner at Malaka
        # Spice on Tuesday'. No-op without sqlite-vec + the model.
        if not rows and searched:
            # THE RELATION LANE (this row): a question that names a relation
            # the people table holds, and that no memory row answers, reaches
            # the people the table names and then their facts - through the
            # same join the one-hop expansion uses. Only when nothing else
            # matched: a question that already has an answer must not have
            # people pulled into it, which is the padding failure from the
            # other side.
            names = self._relation_people(searched)
            if names:
                if explain is not None:
                    explain["relation_people"] = list(names)
                seen = set()
                rows = []
                for name in names:
                    for r in self._facts_about_person(name, limit):
                        if _recall_id(r) not in seen:
                            seen.add(_recall_id(r))
                            rows.append(r)
        if nums and rows:
            carried = [r for r in rows if _carries_all(r)]
            if carried:
                rows = carried
        if _chat_want and rows:
            _cw = self.memory_provenance([str(r[1]) for r in rows])
            rows = [r for r in rows
                    if str((_cw.get(str(r[1])) or {}).get("chat") or "")
                    .startswith(_chat_want)]
        n_lex = len(rows)
        rows, sims = self._vec_recall(query or "", rows, limit * 3)
        if explain is not None:
            explain.update({"query": query, "words": list(searched),
                            "query_words": list(words),
                            "nums": list(nums), "lexical_n": n_lex,
                            "candidates": len(rows),
                            "semantic": len(rows) > n_lex})
        rows = self._rank_recall(rows, n_lex, limit, now, explain,
                                 sims=sims)
        win = self._time_window(query or "", now)
        if explain is not None:
            explain["window"] = win
        if win:
            extra = self.db.execute(
                "SELECT id, text, status, ts, trust FROM memory WHERE ts "
                ">= ? AND ts <= ? AND superseded_by IS NULL AND kind != "
                "'session' ORDER BY ts DESC LIMIT ?",
                (win[0], win[1], limit)).fetchall()
            seen = {r["id"] for r in rows}
            rows = list(extra[:max(1, limit // 2)]) + [
                r for r in rows if r["id"] not in {e["id"] for e in extra[:max(1, limit // 2)]}]
            rows = rows[:limit]
            del seen
        if not rows and not _chat_want and self._VAGUE.search(query or ""):
            # "WHEN IS THAT THING AGAIN" HAS NO CONTENT WORD IN IT (register
            # C10): nothing matches, so the answer had nothing to work from.
            # The newest live facts are what he is most likely referring to;
            # two of them, and only for a question that is a reference.
            try:
                rows = self.db.execute(
                    "SELECT id, text, status, ts, trust FROM memory WHERE "
                    "superseded_by IS NULL AND kind != 'session' "
                    "ORDER BY ts DESC, id DESC LIMIT 2").fetchall()
            except sqlite3.OperationalError:
                rows = []
            if rows and explain is not None:
                explain["vague"] = True
                # A GUESS IS OFFERED AS A QUESTION, NOT AS THE ANSWER (this
                # row): the newest facts are what he most likely means, but
                # he has to confirm it before it counts as remembered. The
                # question is built here and carried for the answer surface
                # (recall_answer), so recall() still hands callers the rows.
                explain["question"] = self._near_miss(rows, now)
        if not rows and not _chat_want:
            # derived-index fallback: name match + BM25 over pages,
            # facts and messages, one hop of [[links]] (step 5)
            try:
                from . import vault
                hits = vault.search(self, query, content_bm25=False)
                if hits:
                    return hits[:limit]
            except Exception:
                pass
            if explain is not None:
                explain["nothing"] = True
            return []
        # TWO FACTS ABOUT ONE PERSON ARE ONE LINE ABOUT THAT PERSON (register
        # C3): "Priya handles invoices" and "Priya is on leave until the 20th"
        # came back as two separate rows, and the answer never joined them.
        # They are joined here, in the block the model reads, so a question
        # that needs both ("who do I chase about the invoice before the
        # 20th") has both in one place.
        rows, _via = self._expand_people(rows, limit, query)
        # A RETRIEVED FACT OLDER THAN A NEWER ONE ON THE SAME SUBJECT IS
        # NEVER PRESENTED AS THE ANSWER (live 12-16): he asks by the value he
        # is thinking of, that word appears in the row he replaced and in no
        # other, so the search reaches the retired row and the pair never
        # meets - "gate code 4417" came back as the answer after he had
        # changed it to 4418. The numbered fetch is one way that happens
        # (it keeps only the rows carrying every number he typed, which is
        # what keeps "the meeting room is 4" and "the meeting room is 5"
        # apart); a word value is the same case with no digit in it. The
        # sibling is put back here, where the conflict pass pairs it and the
        # answer says which value he holds now. The fix is at the surface
        # that reads, not the write that stores: a code change keeps two live
        # rows on purpose.
        rows = rows + self._superseding_siblings(rows)
        # TWO VALUES FOR ONE THING ARE NOT TWO FACTS: the winner stays, the
        # other one is named by its date and not offered as current
        _conf = self._conflicts(rows)
        if _conf:
            if explain is not None:
                explain["conflicts"] = [
                    {"winner": w, "loser": l, "why": why}
                    for w, l, why in _conf.values()]
            rows = [r for r in rows if _recall_id(r) not in _conf]
            # THE VALUE HE HOLDS NOW LEADS (this row): a correction he made
            # is the answer, and the older mentions of the same thing - the
            # ones worded so differently that they were not paired with it -
            # follow with their dates rather than sitting above it
            _wins = {_recall_id(w) for w, _l, _why in _conf.values()}
            rows = ([r for r in rows if _recall_id(r) in _wins]
                    + [r for r in rows if _recall_id(r) not in _wins])
        _replaced_on = {_recall_id(w): _recall_ts(l)
                        for w, l, _why in _conf.values()}
        rows = self._link_people(rows, _via) if merge else rows
        # the rows carry no source column: one lookup gives each of them the
        # provenance the answer says out loud
        _src = self._sources([_recall_id(r) for r in rows])
        # A FACT FROM ANOTHER CHAT SAYS SO (this row): what he said on
        # Monday is here on Friday, and the answer names the chat it came
        # from rather than letting it read as if it was said in this one. A
        # row with no chat says nothing - a guess is worse than silence.
        _prov = self.memory_provenance([str(r[1]) for r in rows])
        ids = ",".join(str(int(r["id"])) for r in rows)
        # AN INSPECTION DOES NOT TOUCH WHAT IT LOOKS AT (12-19): surfacing a
        # row records that it was used, which is a write. A read-only store
        # must be able to answer the same question without one, so the
        # bookkeeping is skipped there - the answer is the same, and the live
        # agent's own recalls still record it.
        if not getattr(self, "read_only", False):
            self.db.execute(
                f"UPDATE memory SET last_used=? WHERE id IN ({ids})", (now,))
            self.db.commit()
        _older_ids = self._older_versions(rows)
        # AT MOST ONE STALE FACT IS ASKED ABOUT, AND ONLY WHEN IT IS DUE
        # (solus/memory-refresh): the bookkeeping lives in refresh.py, so a
        # fact he declined is never asked about again and one he has been
        # asked about waits REASK_DAYS.
        _ask_id = None
        try:
            from . import decay as _decay
            from . import refresh as _refresh
            _stale = [r for r in rows
                      if _decay.describe(str(r[1]), float(r["ts"] or 0),
                                         now).get("stale")]
            _pick = _refresh.pick(self, _stale, now)
            if _pick is not None:
                _ask_id = _recall_id(_pick)
        except Exception:                              # noqa: BLE001
            _ask_id = None
        out = []
        for r in rows:
            t = neutralize_boundaries(r[1])
            if dated and r["ts"]:
                t += " [" + _ds.owner_str(r["ts"], "%Y-%m-%d") + "]"
            if r[2] == "tentative":
                t += " (tentative)"
            try:
                # EVERY FACT SAYS WHERE IT CAME FROM, in words he can act on:
                # his own word, a tool, a page, something worked out
                _age = self._where(r, _src.get(_recall_id(r)), now)
            except Exception:                          # noqa: BLE001
                _age = ""
            if _age:
                # A FACT THAT DECAYS SAYS WHEN HE SAID IT, and once it is
                # past its life it says so and names what would refresh it.
                # Nothing is deleted: this is the answer's words only.
                if _recall_id(r) == _ask_id:
                    _age += (" - offer to update it once, and take the new "
                             "value if he gives one")
                t += f" ({_age})"
            _came = (_prov.get(str(r[1])) or {}).get("chat")
            if chat_id and _came and _came != chat_id:
                t += " (said in " + _chat_label(_came) + ")"
            if _recall_id(r) in _replaced_on:
                _when = _replaced_on[_recall_id(r)]
                t += (" (this replaced the other value"
                      + (" he has, from " + _ds.owner_str(_when, "%Y-%m-%d")
                         if _when else "") + ")")
            _folded = r.get("folded") if hasattr(r, "get") else None
            if _folded and _folded > 1:
                # A JOINED LINE SAYS HOW MANY FACTS IT HOLDS (this row): one
                # line about a person can be four facts, and an answer that
                # hides the count hides how much it merged. It can be listed
                # one by one on request.
                t += (f" (one line holding {_folded} facts - ask me to list "
                      f"them one by one)")
            if _recall_id(r) in _older_ids:
                # two live rows for one subject: the newer one is what he
                # holds now, the older one is not offered as an equal
                t += " (earlier value, replaced by a newer one)"
            out.append(t)
        if _ask_id is not None:
            try:
                from . import refresh as _refresh
                _refresh.mark_asked(self, _ask_id, now)
            except Exception:                          # noqa: BLE001
                pass
        if self._HISTORY_CUE.search(query or ""):
            # a question about the past gets the retired values too, so a
            # correction never erases the history he asked about
            _seen = {x.split(" [")[0] for x in out}
            for h in self.fact_history(query or "", limit=2):
                if h.split(" [")[0] not in _seen:
                    out.append(h)
        return out

    # A BOUNDED ANSWER: eight lines, then one that says what is left and how
    # to get it. An unbounded recall is how a context window gets eaten, and
    # a silently shortened one leaves him unable to tell what he is missing.
    RECALL_LINES = 8

    def recall_answer(self, query: str, limit: int | None = None,
                      now: float | None = None, full: bool = False,
                      chat_id: str | None = None) -> list:
        """What the answer is given for this question: the facts, or one
        plain line when there are none, or the nearest fact as a question
        when that is all there is. This is the surface the reply reads from;
        recall() stays the rows for everything that wants rows."""
        cap = limit or self.RECALL_LINES
        ex: dict = {}
        # one more than the cap, so "there is more" is a fact and not a guess
        # full: the same facts, one line each, for "show me the rest"
        lines = self.recall(query, limit=cap + 1, now=now, explain=ex,
                            merge=not full, chat_id=chat_id)
        if ex.get("question"):
            return [ex["question"]]
        if not lines:
            return [self.NOTHING]
        if len(lines) <= cap:
            return lines
        total = ex.get("total_matched")
        left = (int(total) - cap) if isinstance(total, int) and total > cap \
            else len(lines) - cap
        return lines[:cap] + [
            f"and {left} more about this - ask me to show the rest and I "
            f"will list them"]

    def recall_why(self, query: str, limit: int | None = None,
                   now: float | None = None) -> dict:
        """Why the answer carried these memories.

        The lines are the ones recall() returns - same call, same order - and
        the numbers beside them are the ones the ranking already computed, so
        the explanation cannot drift from the answer. The runner-up is named
        with what it lost on, and a recall that found nothing says what it
        searched and what it did not look at. A superseded row is never
        quoted: it counts as "not looked at", nothing more.
        """
        now = time.time() if now is None else now
        ex: dict = {}
        lines = self.recall(query, limit=limit, now=now, explain=ex)
        scored = ex.get("scored") or []
        words = ex.get("words") or []

        def _base(t: str) -> str:
            return neutralize_boundaries(t or "")

        by_text = {}
        for d in scored:
            by_text.setdefault(_base(d["row"]["text"]), d)

        def _detail_for(line: str):
            for base, d in by_text.items():
                if line.startswith(base):
                    return d
            return None

        def _hits(text: str) -> int:
            hay = set(re.findall(r"\w+", (text or "").lower()))
            return sum(1 for w in words if w.lower() in hay)

        # the ranking's rows carry no source columns: one small lookup gives
        # them back without changing what recall() selects
        from . import provenance as _provenance
        meta = {}
        _ids = [d["id"] for d in scored]
        if _ids:
            try:
                for r in self.db.execute(
                        "SELECT id, source, source_message_id, ts, status "
                        "FROM memory WHERE id IN ("
                        + ",".join(str(int(i)) for i in _ids) + ")").fetchall():
                    meta[r[0]] = r
            except sqlite3.OperationalError:
                meta = {}
        picked = []
        for line in lines:
            d = _detail_for(line)
            row = d["row"] if d else None
            picked.append({
                "id": (d["id"] if d else None),
                "line": line,
                "score": round(d["score"], 3) if d else None,
                "relevance": round(d["rel"], 3) if d else None,
                "recency": round(d["rec"], 3) if d else None,
                "trust": round(d["tw"], 3) if d else None,
                "lane": d["lane"] if d else ("time window"
                                             if ex.get("window")
                                             else "history"),
                "matched": _hits(row["text"]) if row else None,
                "source": (meta.get(d["id"], (0, None))[1] if d else None),
                "provenance": (_provenance.words(
                    {"source": meta.get(d["id"], (0, None))[1],
                     "trust": row["trust"] if row else None}) if d else ""),
                "from_message": (meta.get(d["id"], (0, None, None))[2]
                                 if d else None),
                "when": (_ds.owner_str(row["ts"], "%Y-%m-%d %H:%M")
                         if row and row["ts"] else None),
                "status": (row["status"] if row else None),
            })
        picked_ids = set()
        for p in picked:
            d = _detail_for(p["line"])
            if d is not None:
                picked_ids.add(d["id"])
        # a row dropped as the losing half of a conflict is not a
        # runner-up: it is reported by the conflict line instead
        _losers = {_recall_id(c["loser"]) for c in (ex.get("conflicts") or [])}
        rest = [d for d in scored
                if d["id"] not in picked_ids and d["id"] not in _losers]
        runner = None
        if rest:
            d = rest[0]
            top = scored[0] if scored else None
            runner = {"line": _base(d["row"]["text"]),
                      "score": round(d["score"], 3),
                      "why_lost": _lost_why(d, top, words),
                      "matched": _hits(d["row"]["text"]),
                      "when": (_ds.owner_str(d["row"]["ts"], "%Y-%m-%d")
                               if d["row"]["ts"] else None)}
        elif len(picked) > 1 and picked[0]["score"] is not None:
            d0 = _detail_for(picked[1]["line"])
            if d0 is not None:
                runner = {"line": picked[1]["line"],
                          "score": picked[1]["score"],
                          "why_lost": _lost_why(d0, scored[0], words),
                          "matched": picked[1]["matched"],
                          "when": picked[1]["when"], "also_returned": True}
        ages = {}
        try:
            from . import decay as _decay
            for p in picked:
                d = _detail_for(p["line"])
                if d is None:
                    continue
                ages[d["id"]] = _decay.describe(str(d["row"][1]),
                                                float(d["row"]["ts"] or 0),
                                                now)
            for p in picked:
                d = _detail_for(p["line"])
                p["age"] = ages.get(d["id"]) if d else None
        except Exception:                              # noqa: BLE001
            pass
        conflicts = []
        for c in (ex.get("conflicts") or []):
            w, l = c["winner"], c["loser"]
            conflicts.append({
                "kept": neutralize_boundaries(str(w[1])),
                "kept_when": (_ds.owner_str(_recall_ts(w), "%Y-%m-%d")
                              if _recall_ts(w) else None),
                "older": neutralize_boundaries(str(l[1])),
                "older_when": (_ds.owner_str(_recall_ts(l), "%Y-%m-%d")
                               if _recall_ts(l) else None),
                "why": c["why"]})
        out = {"query": query, "lines": lines, "picked": picked,
               "runner_up": runner,
               "nothing": bool(ex.get("nothing")),
               "empty": bool(ex.get("nothing")) or not lines,
               "conflicts": conflicts,
               "searched": {"words": words, "numbers": ex.get("nums") or [],
                            "content_match": ex.get("lexical_n", 0),
                            "meaning_match": ex.get("semantic", False),
                            "window": ex.get("window"),
                            "candidates": ex.get("candidates", 0)}}
        # the statement line is not an answer, so a recall that only says
        # "nothing remembered" still reports what it searched and skipped
        if not lines or ex.get("nothing"):
            out["not_looked_at"] = self._recall_blind_spots(ex)
        return out

    def _recall_blind_spots(self, ex: dict) -> dict:
        """What an empty recall did not look at, in counts, never in text:
        a retired fact is not quoted back at him by an explanation."""
        out = {}
        try:
            out["superseded"] = int(self.db.execute(
                "SELECT count(*) FROM memory WHERE superseded_by IS NOT "
                "NULL").fetchone()[0])
        except sqlite3.OperationalError:
            out["superseded"] = 0
        out["messages_by_content"] = False
        out["meaning_lane"] = bool(ex.get("semantic"))
        try:
            out["meaning_lane_available"] = bool(self._vec_ready())
        except Exception:                              # noqa: BLE001
            out["meaning_lane_available"] = False
        out["words_used"] = list(ex.get("words") or [])
        return out

    _HISTORY_CUE = re.compile(
        r"(?i)\b(?:was|were|used to|before|earlier|previously|originally|"
        r"original|initial|first|changed|change|no longer|anymore|"
        r"any more|old|older|updated from)\b")

    def fact_history(self, query: str, limit: int = 2) -> list:
        """Earlier values for a question about the past: the rows a
        supersede retired, with the day they stopped being true. recall()
        answers what is true now; this answers what it was before.

        Scored, not all-words-matched: a question is "what WAS mom's
        flight time before", and demanding every word of it ("what",
        "time") in a fact that says "mom's flight is at 6pm" answered
        nothing. The row with the most of his words wins, and a row needs
        at least two of them to count as the same subject."""
        words = [w for w in re.findall(r"\w+", (query or "").lower())
                 if len(w) > 2 and w not in self._QUERY_STOP][:8]
        if not words:
            return []
        try:
            rows = self.db.execute(
                "SELECT text, valid_to FROM memory WHERE superseded_by IS "
                "NOT NULL ORDER BY id DESC LIMIT 200").fetchall()
        except sqlite3.OperationalError as e:
            return _schema_absent(e, "what this fact used to say", [])
        scored = []
        for r in rows:
            hay = re.sub(r"[^a-z0-9 ]", " ",
                         (r["text"] or "").lower())
            hits = sum(1 for w in words if w in hay.split())
            if hits >= min(2, len(words)):
                scored.append((hits, r))
        scored.sort(key=lambda x: x[0], reverse=True)
        out = []
        for _hits, r in scored[:int(limit)]:
            t = neutralize_boundaries(r["text"])
            if r["valid_to"]:
                t += " [earlier value, until " + _ds.owner_str(r["valid_to"], "%Y-%m-%d") + "]"
            else:
                t += " [earlier value, replaced]"
            out.append(t)
        return out

    @staticmethod
    def _fact_shape(r) -> tuple:
        """(subject words, value words) for one row: what it is about, and
        the part that can change. Two rows with the same subject and a
        different value are two values for one thing, not two facts."""
        toks = _fact_key(str(r[1])).split()
        vals = _value_tokens(toks)
        ent = frozenset(w for w in toks if w not in vals
                        and w not in _CUE_WORDS
                        and w not in _CHANGE_WORDS
                        and w not in _EVENT_SYN)
        return ent, vals

    @staticmethod
    def _deliberate(r, source: str = "") -> bool:
        """A value he stated himself, as against one a passive writer
        inferred: his own words in the chat or the app, vouched by the
        owner. That is what a correction is."""
        src = str(source or "").lower()
        trust = str(r["trust"] or "").lower()
        return trust == "owner" and src in ("", "chat", "app", "owner")

    def _facts_about_person(self, name: str, limit: int = 4) -> list:
        """The live facts that name a person. THE ONE JOIN for this (this row):
        the relation lane and the one-hop expansion both come through here, so
        a person's facts are fetched the same way wherever they are asked for."""
        try:
            return self.db.execute(
                "SELECT id, text, status, ts, trust FROM memory WHERE "
                "superseded_by IS NULL AND text LIKE ? "
                "ORDER BY ts DESC LIMIT ?", (f"%{name}%", limit)).fetchall()
        except sqlite3.OperationalError as e:
            return _schema_absent(e, f"the facts about {name}", [])

    def _relation_people(self, words: list) -> list:
        """People whose relation or notes carry one of the question's words.

        THE ANSWER CAN LIVE IN THE PEOPLE TABLE (this row). The dream pass
        writes a relation there that the memory text need not contain - "Asha
        owns the corner shop" remembered, "shopkeeper" in her row - and recall
        searched memory only, so "who is the shopkeeper" returned nothing while
        the store held the answer. This is retrieval, not merging: it names the
        people the question is about, and their facts come back through
        _facts_about_person, the same join the expansion uses."""
        want = {_singular(w.lower()) for w in words if w}
        if not want:
            return []
        try:
            rows = self.db.execute(
                "SELECT name, relation, notes FROM people WHERE "
                "merged_into IS NULL ORDER BY id").fetchall()
        except sqlite3.OperationalError as e:
            return _schema_absent(e, "the people table", [])
        out = []
        for row in rows:
            text = " ".join(str(row[k] or "") for k in ("relation", "notes"))
            toks = {_singular(t) for t in re.findall(r"[a-z0-9']+",
                                                     text.lower())}
            if want & toks:
                name = str(row["name"] or "")
                if name:
                    out.append(name)
        return out[:3]

    def _expand_people(self, rows: list, limit: int,
                       query: str = "") -> tuple:
        """One hop: the other live facts about a person the question reached.

        A question that needs two facts about one person ("who do I chase
        about the invoice before the 20th") shares its words with only one
        of them, so the second was never retrieved and could never be
        joined. Bounded to three extra rows, newest first."""
        if not rows:
            return rows, {}
        texts = [str(r[1] or "") for r in rows]
        try:
            known = [n for n in self.people_names() if n and len(n) > 2]
        except Exception:                              # noqa: BLE001
            known = []
        # A PERSON THE QUESTION REACHED, NOT EVERY PERSON IN THE STORE
        # (main 12-18). This seeded its names with people_names() - every
        # person he has ever recorded - so any known name pulled that person's
        # facts into every answer: with a people row for Ravi, recall("dentist")
        # returned "Ravi is my landlord and he fixes the water pump" beside the
        # dentist fact, and the model has no way to tell padding from a match.
        # A person is reached when the question names them, or when a retrieved
        # fact does.
        ql = (query or "").lower()
        reached = [n for n in known
                   if re.search(r"\b" + re.escape(n.lower()) + r"\b", ql)]
        names = list(dict.fromkeys(
            reached + [w for t in texts
                       for w in _name_words(t)]))
        seen = {_recall_id(r) for r in rows}
        extra, via = [], {}
        for n in names:
            more = self._facts_about_person(n, 4)
            for r in more:
                if _recall_id(r) in seen:
                    continue
                seen.add(_recall_id(r))
                extra.append(r)
                via[_recall_id(r)] = n
                if len(extra) >= 3:
                    return list(rows) + extra, via
        return list(rows) + extra, via

    def _link_people(self, rows: list, via: dict | None = None) -> list:
        """Merge rows that are about the same person into one entry.

        A person is a name the store already holds (the people table) or a
        capitalised word that appears in two of the retrieved rows. The
        merged row keeps the first one's place and its facts keep their own
        words, so nothing is invented and nothing is dropped."""
        if len(rows) < 2:
            return rows
        try:
            names = [n for n in self.people_names() if n and len(n) > 2]
        except Exception:                              # noqa: BLE001
            names = []
        texts = [str(r[1] or "") for r in rows]
        found = {}
        via = via or {}
        for n in names:
            hit = [i for i, t in enumerate(texts) if n.lower() in t.lower()]
            # a row that came in through the person hop counts as being
            # about that person, even though it does not repeat the name
            hit += [i for i, r in enumerate(rows)
                    if via.get(_recall_id(r)) == n and i not in hit]
            if len(hit) >= 2:
                found[n] = sorted(hit)
        if not found:
            # no known person: a capitalised word shared by two rows is the
            # next best evidence that both are about the same thing
            caps = {}
            for i, t in enumerate(texts):
                for w in set(_name_words(t)):
                    caps.setdefault(w, set()).add(i)
            for w, idxs in caps.items():
                if len(idxs) >= 2 and not _is_date_word(w):
                    found[w] = sorted(idxs)
        if not found:
            return rows
        used, out = set(), []
        for i, r in enumerate(rows):
            if i in used:
                continue
            name, group = None, None
            for n, idxs in found.items():
                if i == idxs[0]:
                    name, group = n, idxs
                    break
            if name is None:
                out.append(r)
                continue
            parts, seen = [], set()
            for j in group:
                if j in used:
                    continue
                t = texts[j].strip()
                # the name leads the line once, not once per fact
                t = re.sub(rf"(?i)^{re.escape(name)}\s+", "", t).strip() \
                    or t
                if t.lower() not in seen:
                    seen.add(t.lower())
                    parts.append(t)
                used.add(j)
            if len(parts) < 2:
                out.append(r)
                continue
            merged = name + ": " + "; ".join(parts)
            out.append(_Merged(id=r["id"], text=merged,
                               status=r["status"], ts=r["ts"],
                               trust=r["trust"], b=None,
                               folded=len(parts)))
        return out

    def _conflicts(self, rows: list) -> dict:
        """-> {loser id: (winner row, loser row)} for every subject this
        recall holds two values for.

        The winner is the row he stated deliberately, and only then the
        newer one: a correction he made on Monday beats a later mention a
        passive writer picked up on Wednesday, which is the whole reason he
        corrected it."""
        # the ranked rows carry no source column: one lookup gives the
        # rows their provenance back
        src = {}
        _ids = [_recall_id(r) for r in rows]
        if _ids:
            try:
                for q in self.db.execute(
                        "SELECT id, source FROM memory WHERE id IN ("
                        + ",".join(str(int(i)) for i in _ids) + ")").fetchall():
                    src[q[0]] = q[1]
            except sqlite3.OperationalError:
                src = {}
        groups = {}
        for r in rows:
            ent, vals = self._fact_shape(r)
            if ent and vals:
                groups.setdefault(ent, []).append(r)
        # A WORD VALUE IN THE VALUE SLOT IS ONE SUBJECT: a password, a name,
        # a bare time are values too, and _value_tokens only knows numbers
        # and times. Rows not grouped above are paired here when they differ
        # by exactly one token - but only when that token sits where a value
        # sits: the word before it is a copula ("the password IS hunter2",
        # "my manager IS asha").
        #
        # ONE TOKEN EACH SIDE WAS NOT ENOUGH (live 12-16): fifteen notes
        # about fifteen different plants differ by exactly one token each,
        # the name, so the whole set paired into one subject, one line was
        # served, and it said the other fourteen were a value he replaced.
        # They were not - asha's plant is not rahul's plant - and nothing in
        # the answer said the rest existed. A word in front of a verb names
        # a thing ("plant asha NEEDS water") and tells two facts apart; a
        # word after a copula is the value of one thing. Where the shape is
        # ambiguous this declines to pair: a missed pairing shows him two
        # rows and he can see the history, a wrong pairing shows him one row
        # and tells him a fact he does not have.
        _done = {_recall_id(r) for g in groups.values() for r in g}
        keys = {_recall_id(r): _pair_key(str(r[1])) for r in rows}
        toks = {i: set(k) for i, k in keys.items()}
        for i, a in enumerate(rows):
            ia = _recall_id(a)
            if ia in _done:
                continue
            for b in rows[i + 1:]:
                ib = _recall_id(b)
                if ib in _done:
                    continue
                ka, kb = keys[ia], keys[ib]
                if len(ka) < 3 or len(ka) != len(kb):
                    continue
                diff = [j for j in range(len(ka)) if ka[j] != kb[j]]
                if len(diff) != 1:
                    continue
                j = diff[0]
                if j != len(ka) - 1:
                    continue        # a word before the last names a thing
                if not (_value_slot(str(a[1]), ka[j])
                        and _value_slot(str(b[1]), kb[j])):
                    continue
                key = ("~pair", frozenset(toks[ia] & toks[ib]))
                groups.setdefault(key, []).append(a)
                groups.setdefault(key, []).append(b)
                _done |= {ia, ib}
        # THE SAME THING SAID ANOTHER WAY IS STILL ONE SUBJECT (this row):
        # "mom's flight is now 9pm" and "mom's flight lands 6pm friday" are
        # one subject with two times, but their entity keys differ by the
        # words the second one happens to use, so neither pass above paired
        # them and the old time went on being served beside the new one.
        # They pair when one subject contains the other, they share at least
        # two words, and the values are the same KIND - a time against a
        # time, never a time against a price.
        shapes = {_recall_id(r): self._fact_shape(r) for r in rows}
        # a row alone in its own group is not paired with anything yet: only
        # a group of two or more counts as done
        _paired = {_recall_id(r) for g in groups.values() if len(g) > 1
                   for r in g}
        for i, a in enumerate(rows):
            ia = _recall_id(a)
            if ia in _paired:
                continue
            ea, va = shapes[ia]
            if len(va) != 1:
                continue
            for b in rows[i + 1:]:
                ib = _recall_id(b)
                if ib in _paired:
                    continue
                eb, vb = shapes[ib]
                if len(vb) != 1:
                    continue
                v1, v2 = next(iter(va)), next(iter(vb))
                if v1 == v2:
                    continue
                kind = _value_class(v1)
                if kind is None or kind != _value_class(v2):
                    continue
                small, big = (ea, eb) if len(ea) <= len(eb) else (eb, ea)
                if len(small) < 2 or not small <= big:
                    continue
                if _id_numbers(str(a[1])) != _id_numbers(str(b[1])):
                    # "file 39" and "file 40" are two appointments, not one
                    # appointment whose date changed
                    continue
                key = ("~subject", small)
                groups.setdefault(key, []).append(a)
                groups.setdefault(key, []).append(b)
                _paired |= {ia, ib}
        # A CORRECTION IN DIFFERENT WORDS IS STILL A CORRECTION (this row):
        # "my flat number is 302" and "I moved to flat 405" share one word,
        # neither entity contains the other, and a bare integer never becomes
        # a value - so all three passes above decline and the old row goes on
        # being served first, because it matches the question's words better.
        # Two shapes pair here, and only these two:
        #   a statement "... is V1" with a MENTION where one of the statement's
        #     own subject words is immediately followed by a different value of
        #     the same kind ("flat 405");
        #   a statement with an EXPLICIT CHANGE whose value after "to" differs
        #     and whose subject words overlap ("I changed the gate code to
        #     4418").
        # What it refuses, on purpose, because a wrong pair is worse than a
        # miss: two mentions with no copula ("file 39" and "file 40" are two
        # files), a different predicate ("the flat costs 12000" - 12000
        # follows "costs", not "flat"), and two numbers that merely sit near
        # each other in unrelated sentences.
        stated = {_recall_id(r): _statement_value(str(r[1])) for r in rows}
        for a in rows:
            ia = _recall_id(a)
            if ia in _paired:
                continue
            subj_a, v1 = stated[ia]
            if not subj_a or not v1:
                continue
            # EVERY OTHER ROW, not only the ones ranked below it (this row):
            # the statement and the mention arrive in either order - the newer
            # row often ranks first - and a forward-only scan paired them only
            # when the older one happened to be above.
            for b in rows:
                ib = _recall_id(b)
                if ib == ia or ib in _paired:
                    continue
                text_b = str(b[1])
                words_b = re.findall(r"[a-z0-9']+", text_b.lower())
                v2 = ""
                for j in range(len(words_b) - 1):
                    if words_b[j] in subj_a and _same_value_kind(
                            v1, words_b[j + 1]):
                        v2 = words_b[j + 1]
                        break
                if not v2:
                    subj_b, v2 = _change_value(text_b)
                    if not v2 or not (set(subj_a) & set(subj_b)) or \
                            not _same_value_kind(v1, v2):
                        continue
                key = ("~correction", frozenset(set(subj_a) & set(words_b)))
                groups.setdefault(key, []).append(a)
                groups.setdefault(key, []).append(b)
                _paired |= {ia, ib}
        out = {}
        for _ent, group in groups.items():
            if len(group) < 2:
                continue
            ranked = sorted(group,
                            key=lambda r: (self._deliberate(
                                r, src.get(_recall_id(r), "")),
                                _recall_ts(r), _recall_id(r)),
                            reverse=True)
            win = ranked[0]
            for lose in ranked[1:]:
                if toks.get(_recall_id(lose)) == toks.get(_recall_id(win)):
                    continue            # same words, so no different value
                if _numbered_set(str(win[1]), str(lose[1])):
                    # "note number 3" and "note number 4" are two notes, not
                    # two values of one fact: a number in identifier position
                    # tells facts apart
                    continue
                out[_recall_id(lose)] = (win, lose, _conflict_why(
                    self._deliberate(win, src.get(_recall_id(win), "")),
                    self._deliberate(lose, src.get(_recall_id(lose), "")),
                    _recall_ts(win) >= _recall_ts(lose)))
        return out

    @staticmethod
    def _value_supersedes(old, new) -> bool:
        """True when `new` states a different value for the same subject as
        `old`, and is the later of the two.

        The test is the one the conflict pass uses: the two facts share every
        word but the last, the last one differs, and in both rows that last
        word sits in a value slot - after a copula ("the gate code IS 4417")
        or a time cue, never after the noun ("milestone 3"). That is what
        makes this a replacement rather than two numbered things."""
        if _recall_id(old) == _recall_id(new):
            return False
        if (_recall_ts(new), _recall_id(new)) <= \
                (_recall_ts(old), _recall_id(old)):
            return False
        ka = _pair_key(str(old[1]))
        kb = _pair_key(str(new[1]))
        if len(ka) < 3 or len(ka) != len(kb):
            return False
        diff = [i for i in range(len(ka)) if ka[i] != kb[i]]
        if diff != [len(ka) - 1]:
            return False
        j = diff[0]
        return bool(_value_slot(str(old[1]), ka[j])
                    and _value_slot(str(new[1]), kb[j]))

    def _superseding_siblings(self, rows: list) -> list:
        """Live rows that state a newer value for a subject one of these rows
        holds an older value for.

        The question may reach the older row and not the newer one: he asks by
        the value he is thinking of, and that word appears in the row he
        replaced. The pair then never reaches the conflict pass, and the
        answer repeats the retired value as if it were current. The subject
        words of the retrieved row - its key without the value - do reach
        both, so they are searched again and a later row with the same subject
        and a different value is handed back for pairing. Only the top two
        retrieved rows are examined, and only when their last word sits in a
        value slot, so this is not a second recall."""
        out, seen = [], {_recall_id(r) for r in rows}
        checked = 0
        for a in rows:
            if checked >= 2:
                break
            ka = _pair_key(str(a[1]))
            if len(ka) < 3 or not _value_slot(str(a[1]), ka[-1]):
                continue
            checked += 1
            subject = [w for w in ka[:-1] if w not in _CUE_WORDS][:6]
            if not subject:
                continue
            fts_q = ftsquery.join(subject)
            try:
                cand = self.db.execute(
                    "SELECT m.id, m.text, m.status, m.ts, m.trust FROM "
                    "vault_fts f JOIN memory m ON m.id=CAST(f.ref AS INTEGER) "
                    "WHERE vault_fts MATCH ? AND f.source='memory' AND "
                    "m.superseded_by IS NULL ORDER BY bm25(vault_fts) LIMIT 12",
                    (fts_q,)).fetchall()
            except sqlite3.OperationalError:
                continue
            for c in cand:
                if _recall_id(c) in seen:
                    continue
                if self._value_supersedes(a, c):
                    out.append(c)
                    seen.add(_recall_id(c))
        return out

    def _older_versions(self, rows: list) -> set:
        """Live rows another live row has replaced by value. A store
        written before the write-time fix, or a passive writer that put a
        row beside the owner's, still holds two live rows for one subject;
        the newest is what he holds now, and the older one is marked as an
        earlier value rather than offered as an equal. Only an exact
        subject match with a different changeable value counts, so two
        people's facts and two identifiers never collapse into one."""
        def shape(r):
            toks = _fact_key(str(r[1])).split()
            vals = _value_tokens(toks)
            ent = frozenset(w for w in toks if w not in vals
                            and w not in _CUE_WORDS
                            and w not in _CHANGE_WORDS
                            and w not in _EVENT_SYN)
            return ent, vals
        out = set()
        for a in rows:
            ea, va = shape(a)
            if not ea or not va:
                continue
            for b in rows:
                if _recall_id(b) == _recall_id(a):
                    continue
                eb, vb = shape(b)
                if ea != eb or not vb or va == vb:
                    continue
                if (_recall_ts(b), _recall_id(b)) > \
                        (_recall_ts(a), _recall_id(a)):
                    out.add(_recall_id(a))
        return out

    # the words that say WHAT TO DO, not what to forget: "forget the
    # dentist appointment" matched nothing while every word had to appear,
    # because no fact about the dentist contains the word "forget"
    _FORGET_STOP = frozenset({
        "forget", "remove", "delete", "erase", "drop", "clear", "scrub",
        "that", "this", "the", "and", "for", "from", "about", "please",
        "memory", "fact", "facts", "thing", "stuff", "remember", "all",
        "everything", "any", "its", "his", "her", "their", "our", "you",
        "your", "mine", "was", "were", "did", "does"})

    @classmethod
    def forget_words(cls, query: str) -> list:
        """The subject words of a forget request, instruction words dropped."""
        words = [w for w in re.findall(r"\w+", (query or "").lower())
                 if len(w) > 2 and w not in cls._FORGET_STOP]
        return words[:6]

    def forget(self, query: str, include_pinned: bool = False) -> int:
        """Delete facts matching the query ('forget my old address').
        Returns how many were removed.

        Pinned rows are protected by default: a passive forget (the dream
        pass, an import, a rewrite) must not delete what the owner asked to
        keep. The owner's own instruction does reach them - the chat tool
        passes include_pinned=True, because "forget that" is him speaking and
        a pin he cannot revoke is a fact he cannot get rid of."""
        words = self.forget_words(query)
        if not words:
            return 0
        clause = " AND ".join("text LIKE ?" for _ in words)
        params = [f"%{w}%" for w in words]
        if not include_pinned:
            clause += " AND pinned=0"
        rows = self.db.execute(
            f"SELECT id FROM memory WHERE {clause}",
            params).fetchall()
        texts = []
        for r in rows:
            old = self.db.execute(
                "SELECT text FROM memory WHERE id=?", (r["id"],)).fetchone()
            texts.append(old["text"])
            # external-content FTS: remove the index entry with the
            # special delete command, never a plain DELETE
            self.db.execute(
                "INSERT INTO memory_fts(memory_fts, rowid, text) "
                "VALUES('delete', ?, ?)", (r["id"], old["text"]))
            self.db.execute("DELETE FROM memory WHERE id=?", (r["id"],))
            try:
                self.vault_fts_del("memory", str(r["id"]))
            except Exception as e:     # noqa: BLE001 - derived index
                self._log_line("vault_fts_del_failed", kind="memory",
                               id=r["id"], err=type(e).__name__)
            try:
                self._vec_del(r["id"])
            except Exception as e:     # noqa: BLE001 - derived index
                self._log_line("vec_del_failed", id=r["id"],
                               err=type(e).__name__)
        self.db.commit()
        # A FORGOTTEN FACT STAYS FORGOTTEN: the rows are gone, and a
        # tombstone keeps a passive writer (the dream pass, an import, a
        # tool) from putting the same fact back. His own words lift it.
        for t in texts:
            try:
                self._tombstone_text(t)
            except Exception:                          # noqa: BLE001
                pass
        try:
            self._tombstone_topic(query)
        except Exception:                              # noqa: BLE001
            pass
        if texts:
            try:
                from . import vault
                vault.scrub(self, texts=texts)
            except Exception:
                pass
        return len(rows)

    def forget_report(self, query: str) -> dict:
        """What a forget actually did, checked against the store afterwards.

        A reply that says "cleared" while the row is still there is worse
        than a refusal: this re-reads the store and names anything that
        still matches, so the answer can be true."""
        words = self.forget_words(query)
        left = []
        if words:
            clause = " AND ".join("text LIKE ?" for _ in words)
            try:
                rows = self.db.execute(
                    f"SELECT id, text, pinned FROM memory WHERE {clause}",
                    [f"%{w}%" for w in words]).fetchall()
            except sqlite3.OperationalError:
                rows = []
            for r in rows:
                left.append({"id": r["id"], "text": r["text"],
                             "pinned": bool(r["pinned"])})
        return {"words": words, "left": left,
                "tombstoned": bool(self._tombstones_load())}

    # ---- scrub derived copies: summaries, their versions, memory files ----

    def _scrub_text(self, text: str, words: list) -> tuple:
        """Drop every sentence or line that mentions all topic words
        (whole words). Returns (new_text, pieces_removed)."""
        if not text or not words:
            return text, 0
        out, gone = [], 0
        for line in text.split("\n"):
            parts = re.split(r"(?<=[.!?])\s+", line)
            keep = []
            for p in parts:
                if p and self._has_words(p, words):
                    gone += 1
                else:
                    keep.append(p)
            out.append(" ".join(keep))
        return "\n".join(out).strip(), gone

    def scrub_derived(self, topic: str) -> dict:
        """Remove the topic from every derived copy of the chat: the live
        summary of each session, all saved summary versions, the summary
        log, and the memory files with their backups. Deterministic, no
        model call, so nothing can re-learn it."""
        words = self._topic_words(topic)
        rep = {"summaries": 0, "summary_versions": 0, "memory_files": 0,
               "memory_file_backups": 0}
        if not words:
            return rep
        for r in self.db.execute(
                "SELECT k, v FROM kv WHERE k='chat_summary' "
                "OR k LIKE 'chat_summary:%'").fetchall():
            try:
                d = json.loads(r["v"] or "{}")
            except ValueError:
                continue
            if not isinstance(d, dict) or not d.get("text"):
                continue
            t, n = self._scrub_text(d["text"], words)
            if n:
                d["text"] = t
                self.kv_set(r["k"], json.dumps(d))
                rep["summaries"] += n
        for r in self.db.execute(
                "SELECT id, text FROM summary_versions").fetchall():
            t, n = self._scrub_text(r["text"], words)
            if n:
                self.db.execute(
                    "UPDATE summary_versions SET text=? WHERE id=?",
                    (t, r["id"]))
                rep["summary_versions"] += 1
        self.db.commit()
        try:
            log = json.loads(self.kv_get("chat_summary_log", "[]"))
            ch = False
            for e in log:
                t, n = self._scrub_text(e.get("text", ""), words)
                if n:
                    e["text"] = t
                    ch = True
            if ch:
                self.kv_set("chat_summary_log", json.dumps(log))
        except (ValueError, AttributeError, TypeError) as e:
            # THE ONE PLACE A SECRET IS MOST LIKELY TO OUTLIVE ITS REMOVAL. A
            # scrub that cannot run leaves the words in the summary log with no
            # trace and no retry, so it is said twice: a line in the log, and a
            # field in the report the caller reads back to him.
            self._log_line("scrub_summary_log_failed", err=type(e).__name__,
                           why=str(e)[:160])
            rep["summary_log_error"] = (
                f"the summary log could not be scrubbed: {type(e).__name__}")
        try:
            from . import memfiles
            d = self.data_dir
            for key in ("user", "memory", "people", "projects"):
                body = memfiles.read(d, key)
                t, n = self._scrub_text(body, words)
                if n:
                    memfiles.write(d, key, t)
                    rep["memory_files"] += n
            hd = memfiles._hist_dir(d)
            if os.path.isdir(hd):
                for f in os.listdir(hd):
                    fp = os.path.join(hd, f)
                    try:
                        old = open(fp, encoding="utf-8").read()
                        t, n = self._scrub_text(old, words)
                        if n:
                            with open(fp, "w", encoding="utf-8") as fh:
                                fh.write(t)
                            rep["memory_file_backups"] += 1
                    except OSError:
                        pass
        except Exception:
            pass
        try:
            from . import vault
            rep["vault_pages"] = vault.scrub(self, words=words)
        except Exception:
            pass
        return rep

    def _partial_mentions(self, words: list) -> int:
        """Rows (facts, notes, chat history) that still mention at least
        two of a wordy topic's words without matching all of them. The
        scrub only removes whole-topic matches, so these are reported."""
        if len(words) < 3:
            return 0
        n = 0
        srcs = [("memory", "text"), ("daily_notes", "text")] + [
            (t, e) for t, e in self._HIST_TABLES.items()]
        for tbl, expr in srcs:
            try:
                rows = self.db.execute(
                    f"SELECT {expr} AS body FROM {tbl}").fetchall()
            except sqlite3.OperationalError:
                continue
            for r in rows:
                body = r["body"] or ""
                hit = sum(1 for w in words if self._has_words(body, [w]))
                if 2 <= hit < len(words):
                    n += 1
        # derived copies: live summaries, saved versions, memory files
        texts = [r["text"] for r in self.db.execute(
            "SELECT text FROM summary_versions")]
        for r in self.db.execute(
                "SELECT v FROM kv WHERE k='chat_summary' "
                "OR k LIKE 'chat_summary:%'").fetchall():
            try:
                texts.append(json.loads(r["v"] or "{}").get("text", ""))
            except (ValueError, AttributeError):
                pass
        try:
            from . import memfiles
            texts += [memfiles.read(self.data_dir, k) or ""
                      for k in ("user", "memory", "people", "projects")]
        except Exception:
            pass
        for t in texts:
            for piece in re.split(r"(?<=[.!?])\s+|\n", t or ""):
                hit = sum(1 for w in words if self._has_words(piece, [w]))
                if 2 <= hit < len(words):
                    n += 1
        return n

    def pinned_facts(self, limit: int = 40) -> list[str]:
        """The facts he told me to keep for good: live, pinned, newest first.

        Read at prompt build, so they are in front of the model every turn
        and never compete with a recall result for room."""
        try:
            rows = self.db.execute(
                "SELECT text FROM memory WHERE superseded_by IS NULL "
                "AND pinned=1 ORDER BY id DESC LIMIT ?",
                (int(limit),)).fetchall()
        except sqlite3.OperationalError as e:
            return _schema_absent(e, "his kept-for-good facts", [])
        out: list[str] = []
        for r in rows:
            t = (r["text"] or "").strip()
            if t and t not in out:
                out.append(t)
        return out

    def instructions(self, count_only: bool = False, limit: int = 12,
                     now: float | None = None):
        """What he has told me to do, and never to do, that is in force now.

        In force means three things at once: nothing replaced the row (a rule
        he narrowed must not read as in force beside the narrowing), it has
        not expired, and it was not revoked. A list that showed an expired or
        revoked rule with a note saying so would be a list of instructions
        that are not in force, which is worse than no list - he would read
        the rule and not the note.

        `count_only` returns just how many are in force, counted over the
        whole store rather than the page that is shown, so the number and the
        list can never disagree."""
        now = time.time() if now is None else now
        # BOTH HOMES, ONE SET (main 12-17). A rule stated in chat lives in the
        # constraints table now; this reader still looked only at memory rows
        # of kind 'preference', which nothing writes a rule to any more, so
        # the door that answers "what have I told you to always do" said
        # "Nothing is in force" over two rules in force. The old rows are
        # still read: a rule stated before the move is in force until he
        # revokes it. The prompt block and this reader use this function, so
        # the number he hears and the rules the turn obeys are one set.
        items = []
        for c in self.constraints():
            items.append({"text": c["text"], "ts": float(c["created_at"] or 0),
                          "chat": None, "source": "rule"})
        try:
            rows = self.db.execute(
                "SELECT text, ts, chat_id FROM memory WHERE "
                "kind='preference' AND superseded_by IS NULL "
                "AND (valid_to IS NULL OR valid_to > ?) "
                "ORDER BY ts DESC, id DESC", (now,)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for r in rows:
            items.append({"text": r["text"], "ts": float(r["ts"] or 0),
                          "chat": r["chat_id"], "source": "memory"})
        seen, out = set(), []
        for it in sorted(items, key=lambda x: -(x["ts"] or 0)):
            key = " ".join(str(it["text"]).lower().split())
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(it)
        if count_only:
            return {"count": len(out)}
        return out[:int(limit)]

    def corrections(self, limit: int = 8) -> list:
        """What he has changed his mind about, newest first.

        Two kinds of pair count, because the store holds corrections two
        ways: rows it retired at write time (superseded_by names the row that
        replaced them) and pairs the recall pass recognises as two values for
        one subject, which is how a plain restatement lands - "the gate code
        is 4417" then "the gate code is 4418" leaves both rows live and the
        answer serves the newer one. He has only ever seen these one at a
        time; this is the set, so "where have I corrected you" can be
        answered rather than guessed at."""
        out = []
        try:
            rows = self.db.execute(
                "SELECT old.text AS was, old.ts AS was_ts, "
                "new.text AS now, new.ts AS now_ts "
                "FROM memory old JOIN memory new "
                "ON new.id = old.superseded_by "
                "WHERE old.superseded_by IS NOT NULL "
                "AND old.superseded_by != 0 "
                "ORDER BY new.ts DESC, new.id DESC LIMIT ?",
                (int(limit),)).fetchall()
            out.extend({"was": r["was"], "now": r["now"],
                        "was_ts": r["was_ts"], "now_ts": r["now_ts"]}
                       for r in rows)
        except sqlite3.OperationalError:
            pass
        try:
            live = self.db.execute(
                "SELECT id, text, status, ts, trust FROM memory WHERE "
                "superseded_by IS NULL ORDER BY ts DESC, id DESC LIMIT 200"
            ).fetchall()
            for _loser, pair in self._conflicts(live).items():
                win, old_row = pair[0], pair[1]
                out.append({"was": str(old_row[1]), "now": str(win[1]),
                            "was_ts": _recall_ts(old_row),
                            "now_ts": _recall_ts(win)})
        except Exception:                              # noqa: BLE001
            pass
        seen, uniq = set(), []
        for c in sorted(out, key=lambda c: (c["now_ts"] or 0), reverse=True):
            key = (c["was"], c["now"])
            if key in seen:
                continue
            seen.add(key)
            uniq.append(c)
        return uniq[:int(limit)]

    def pin_subject(self, topic: str, pinned: bool = True) -> dict:
        """Keep everything he has said about one subject, or let it go.

        The app can pin the row it is showing; he cannot say it in chat, which
        is where he thinks of it ("keep the flat deposit forever"). The
        subject match is the forget path's, so the two agree about what
        belongs to a subject: pinning the flat pins what forgetting the flat
        would have taken, and a pinned fact is reported rather than deleted
        when he does forget the topic."""
        words = self._topic_words(topic)
        if not words:
            return {"ok": False, "topic": topic, "pinned": [], "count": 0}
        ids, _notes = self._topic_match(topic)
        done = []
        for i in ids:
            got = self.memory_pin(int(i), pinned)
            if got:
                done.append(got.get("text") or "")
        self.audit_add("owner",
                       "pin_subject" if pinned else "unpin_subject",
                       f"n={len(done)} topic={topic[:40]}")
        return {"ok": True, "topic": topic, "pinned": done,
                "count": len(done)}

    def forget_now(self, topic: str, purge_history: bool = True,
                   include_pinned: bool = False) -> dict:
        """Forget a topic everywhere in one step (the model's forget tool
        and the owner's confirm flow share this): facts, daily notes,
        archived chat lines (blanked, search index too), summaries and
        their versions, memory files. Pinned facts stay and are reported.
        Returns what was removed and what remains."""
        words = self._topic_words(topic)
        if not words:
            return {"ok": False, "removed": {}, "remaining": {}}
        mem_ids, note_ids = self._topic_match(topic)
        pinned = [i for i in mem_ids if self.db.execute(
            "SELECT pinned FROM memory WHERE id=?", (i,)).fetchone()[0]]
        # PINNED FACTS STAY UNLESS HIS OWN WORDS ASK FOR THEM (main 12-17):
        # the default protects what he asked to keep from a passive writer or
        # a model that misread the turn; the owner's own message passes
        # include_pinned=True, because a pin he cannot revoke is a fact he
        # cannot get rid of.
        del_ids = list(mem_ids) if include_pinned \
            else [i for i in mem_ids if i not in pinned]
        removed = {"memories": self._memory_delete_ids(del_ids), "notes": 0,
                   "rules": self.constraint_remove_matching(topic)}
        for nid in note_ids:
            removed["notes"] += 1 if self.notes_delete(nid) else 0
        self._tombstone_topic(topic)
        if purge_history:
            removed["history"] = sum(self._history_purge(
                words, self._hist_marks()).values())
        removed.update(self.scrub_derived(topic))
        counts, _ = self._history_match(words, self._hist_marks())
        remaining = {"pinned_memories": len(pinned),
                     "history": sum(counts.values()),
                     "partial_mentions": self._partial_mentions(words)}
        self.audit_add("model", "forget_now",
                       f"mem={removed['memories']} hist="
                       f"{removed.get('history', 0)}")
        return {"ok": True, "topic": topic, "removed": removed,
                "remaining": remaining}

    # ---- the turn ledger: an ask survives the box ----

    def turn_begin(self, chat: str, text: str, msg_id=None) -> int:
        """His message, written down before any work starts on it. One
        insert and one commit: the same cost as the chat row the turn writes
        anyway, so an ordinary turn does not wait on it."""
        # HIS WORDS, REDACTED AT THE BOUNDARY LIKE EVERY OTHER ROW (main
        # 12-16): add_message redacts on the way in, and this table was added
        # without it, so a card number the composer refused to store as a fact
        # sat on disk in turns.text - and in the retry list the boot notice
        # keeps. What a turn loses is the digits in the two places the ledger
        # is READ: the "I restarted while I was working on ..." line and the
        # replay match both see "[card number]" instead. That is the trade, and
        # it is the right way round: the notice names the ask, not the secret.
        since = self.db.execute(
            "SELECT COALESCE(MAX(id),0) FROM messages").fetchone()[0]
        cur = self.db.execute(
            "INSERT INTO turns(msg_id, chat, text, ts, stage, since_msg)"
            " VALUES (?,?,?,?,'running',?)",
            (msg_id, chat, self.redact_text(text or ""), time.time(), since))
        self.db.commit()
        return cur.lastrowid

    # ---- what left, and what it came from ----

    def file_sent(self, name: str, path: str, mid=None, task_id=None,
                  kind: str = "document", now: float | None = None) -> int:
        """One row for a file the transport took, naming what he read.

        Written only after the transport took it: a refused file has no row,
        so the record can never claim something he never received."""
        cur = self.db.execute(
            "INSERT INTO sent_files(ts, kind, name, path, mid, task_id)"
            " VALUES (?,?,?,?,?,?)",
            (float(now if now is not None else time.time()),
             str(kind or "document"), str(name or ""), str(path or ""),
             None if mid in (None, "") else str(mid),
             int(task_id) if task_id else None))
        self.db.commit()
        return int(cur.lastrowid or 0)

    def files_sent(self, mid=None, limit: int = 20) -> list:
        """What went out, newest first - and for one message when mid is
        given. This is what "what did you send me" reads."""
        if mid in (None, ""):
            return self.db.execute(
                "SELECT * FROM sent_files ORDER BY id DESC LIMIT ?",
                (int(limit),)).fetchall()
        return self.db.execute(
            "SELECT * FROM sent_files WHERE mid=? ORDER BY id ASC",
            (str(mid),)).fetchall()

    def file_was_sent(self, path: str, task_id=None) -> bool:
        """Whether this exact file already went out for this task.

        The read side of sent_files (main 12-18): the record was written since
        12-17 and nothing ever consulted it, so the same file could go out
        twice - once relayed from the worker's own send_document, once from
        the delivery of the task's files. Path, not name: the same file under
        another name is the same file, and two different files with the same
        name are not. Scoped by task when one is known, so asking again for a
        file in a later turn is still a send and not a skip."""
        p = str(path or "").strip()
        if not p:
            return False
        try:
            if task_id:
                row = self.db.execute(
                    "SELECT 1 FROM sent_files WHERE path=? AND task_id=?"
                    " LIMIT 1", (p, int(task_id))).fetchone()
            else:
                row = self.db.execute(
                    "SELECT 1 FROM sent_files WHERE path=? LIMIT 1",
                    (p,)).fetchone()
        except Exception:            # noqa: BLE001 - never block a send
            return False
        return bool(row)

    def said_add(self, mid, row_id, turn_id, text: str,
                 now: float | None = None) -> int:
        """One row per line that went to him. mid is the transport's id, which
        is what a reply points at; it can be missing (a proactive line, a
        transport that returned nothing) and the row is still worth keeping,
        because /why reads the newest one."""
        cur = self.db.execute(
            "INSERT INTO said(mid, row_id, turn_id, text, ts)"
            " VALUES (?,?,?,?,?)",
            (None if mid in (None, "") else str(mid),
             int(row_id) if row_id else None,
             int(turn_id) if turn_id else None,
             str(text or "")[:2000],
             time.time() if now is None else float(now)))
        self.db.commit()
        return int(cur.lastrowid)

    def said_for_turn(self, turn_id: int):
        """The line this turn sent, if the ledger has one.

        One row per line that went to him (mid, the message row it made, the
        turn that produced it). It is what answers "did the reply a restart cut
        in half actually leave", instead of a comment assuming it did."""
        if not turn_id:
            return None
        r = self.db.execute(
            "SELECT mid, row_id, text, ts FROM said WHERE turn_id=?"
            " ORDER BY id DESC LIMIT 1", (int(turn_id),)).fetchone()
        return dict(r) if r else None

    def said_by_mid(self, mid):
        if mid in (None, ""):
            return None
        return self.db.execute(
            "SELECT id, mid, row_id, turn_id, text, ts FROM said"
            " WHERE mid=? ORDER BY id DESC LIMIT 1", (str(mid),)).fetchone()

    def said_last(self):
        return self.db.execute(
            "SELECT id, mid, row_id, turn_id, text, ts FROM said"
            " ORDER BY id DESC LIMIT 1").fetchone()

    def turn_get(self, tid):
        if not tid:
            return None
        return self.db.execute(
            "SELECT id, msg_id, chat, text, ts, stage FROM turns WHERE id=?",
            (int(tid),)).fetchone()

    def outbound_by_mid(self, mid):
        """The delivery ledger row for a transport message id: the send to
        another person, which is the one case where "why did you say that"
        has a recipient to name."""
        if mid in (None, ""):
            return None
        return self.db.execute(
            "SELECT id, person_id, name, channel, address, words, added,"
            " status, error, ts FROM outbound WHERE message_id=? ORDER BY id"
            " DESC LIMIT 1", (str(mid),)).fetchone()

    def turn_close(self, tid: int, stage: str = "answered") -> None:
        """Move an open turn along: running -> sending -> answered, or
        running -> interrupted at boot. A row may go back from sending to
        running when the send refused, which is why the guard allows both."""
        if not tid:
            return
        self.db.execute(
            "UPDATE turns SET stage=? WHERE id=?"
            " AND stage IN ('running','sending')", (stage, tid))
        self.db.commit()

    def turns_open(self) -> list:
        """Turns that are not finished: still running, or caught mid-send by
        a restart. The stage comes back because the two are not the same
        thing to the sweep."""
        return self.db.execute(
            "SELECT id, msg_id, chat, text, ts, since_msg, stage FROM turns"
            " WHERE stage IN ('running','sending') ORDER BY id").fetchall()

    def turn_seen_answered(self, chat: str, msg_id) -> bool:
        """A message already answered is never answered twice: a restart (or
        a replayed outbox) that hands the same id in again finds the closed
        turn and stands down."""
        if msg_id in (None, ""):
            return False
        r = self.db.execute(
            "SELECT stage FROM turns WHERE chat=? AND msg_id=?"
            " ORDER BY id DESC LIMIT 1", (chat, msg_id)).fetchone()
        return bool(r and r["stage"] == "answered")

    def turn_newest_for_text(self, text: str, without_id: bool = False):
        """The newest turn row for these words, whatever its stage.

        A turn that answered a line and was then cut mid-reply is closed as
        `answered`, so `turns_open` does not know it - but its row is still
        the record that this message had a turn, and `ts` is when that turn
        began. The boot reads it to tell "never began" from "began, and did
        something" (issue #79)."""
        t = " ".join(str(text or "").split())
        if not t:
            return None
        # THE SAME WORDS ARE NOT THE SAME MESSAGE (12-20, #79 review): this
        # lookup is a fallback for a turn row written before the message id
        # was carried, so it only ever matches rows with no id. A row that
        # has an id belongs to that message and to no other.
        _only = " AND msg_id IS NULL" if without_id else ""
        r = self.db.execute(
            "SELECT id, msg_id, chat, text, ts, stage FROM turns"
            " WHERE text=?" + _only + " ORDER BY id DESC LIMIT 1",
            (t,)).fetchone()
        if r is None:
            # the in-flight record keeps 300 characters of his message, so a
            # long one does not compare equal to the turn's own row. The
            # opening of the message is enough to find it, and finding it is
            # the safe direction: a turn that is not found reads as "never
            # began", which is the offer to run it again.
            r = self.db.execute(
                "SELECT id, msg_id, chat, text, ts, stage FROM turns"
                " WHERE substr(text,1,80)=?" + _only +
                " ORDER BY id DESC LIMIT 1", (t[:80],)).fetchone()
        return dict(r) if r else None

    def turn_for_msg(self, msg_id):
        """The newest turn row for this message id.

        THE ID, NOT THE WORDS (12-20, #79 review): a message id is what the
        in-flight record is keyed by, and it is the only key that cannot
        collide with another message. The same words sent twice are two
        messages with two turns, and a lookup by text hands the second one
        the first one's work."""
        if msg_id in (None, ""):
            return None
        try:
            mid = int(msg_id)
        except (TypeError, ValueError):
            return None
        r = self.db.execute(
            "SELECT id, msg_id, chat, text, ts, stage FROM turns"
            " WHERE msg_id=? ORDER BY id DESC LIMIT 1", (mid,)).fetchone()
        return dict(r) if r else None

    def actions_since(self, ts: float, limit: int = 5) -> list:
        """What the action log recorded at or after `ts`, newest first.

        The action log is written by the stores that leave a row - a
        reminder, a memory write, a schedule, a rule - so it answers "did
        this turn do something that will happen twice if it runs again"
        without asking each store in turn (issue #79)."""
        try:
            since = float(ts)
        except (TypeError, ValueError):
            return []
        return [dict(r) for r in self.db.execute(
            "SELECT id, ts, kind, ref_id, note FROM actions WHERE ts >= ?"
            " ORDER BY id DESC LIMIT ?", (since, int(limit))).fetchall()]

    def reminder_get(self, rid):
        try:
            r = self.db.execute(
                "SELECT id, due, text, fired, msg_id FROM reminders"
                " WHERE id=?", (int(rid),)).fetchone()
        except (TypeError, ValueError):
            return None
        return dict(r) if r else None

    def memory_dump(self, limit: int = 40, now: float | None = None) -> list:
        """What he holds NOW: live rows only, newest first. A superseded
        row is history, not a current fact - offering it beside its
        replacement is how the old value got answered (live 12-16: the
        6pm row sat in the prompt as an equal of "mom's flight is now
        9pm"). The retired rows stay in the store and in the vault's
        archived list for a history question.

        A fact whose shelf life has passed is not current either: it is
        served with its age and the offer to check it, the same words the
        answer gives, because this block is what the reply reads."""
        now = time.time() if now is None else now
        rows = self.db.execute(
            "SELECT text, status, ts, source, trust FROM memory WHERE "
            "superseded_by IS NULL ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        out = []
        for r in rows:
            t = r[0] + (" (tentative)" if r[1] == "tentative" else "")
            try:
                from . import decay, provenance
                d = decay.describe(str(r[0]), float(r[2] or 0), now,
                                   provenance.words({"source": r[3],
                                                     "trust": r[4]}))
            except Exception:                          # noqa: BLE001
                d = {}
            if d.get("stale"):
                t += (f" (out of date - {d.get('said', 'said a while ago')}, "
                      f"and this kind of thing holds "
                      f"{d.get('holds_days')} days; {d.get('refresh')})")
            out.append(t)
        return out

    # ---- memory UI: list / edit / pin / delete / forget / export ----

    @staticmethod
    def _memory_row(r) -> dict:
        return {"id": r["id"], "kind": r["kind"], "status": r["status"],
                "text": r["text"], "source": r["source"],
                "created": r["ts"], "last_used": r["last_used"],
                "pinned": bool(r["pinned"]), "trust": r["trust"],
                "source_message_id": r["source_message_id"],
                "chat_id": r["chat_id"], "words": r["words"]}

    MEMORY_KINDS = ("fact", "preference", "project", "note", "lesson")
    MAX_MEMORY_TEXT = 500

    # words that name nothing on their own: a topic keeps its content
    # words, so "forget the dentist appointment" matches a row that says
    # "my dentist appointment is monday" (REG-620: the article made the
    # topic match nothing, so the forget was a silent no-op)
    TOPIC_STOPWORDS = frozenset(
        "the a an my his her our their its that this these those of for "
        "and or but is are was were be been to in on at with about from "
        "it me you i we they he she".split())

    @staticmethod
    def _topic_words(text: str) -> list:
        """The subject words of a topic, through the one subject normalizer:
        a forget of "the boiler service" must match "my boiler service", or
        the tombstone misses and the fact comes back."""
        return sorted({w for w in subject_key(text).split() if len(w) > 2})

    TOMBSTONE_DAYS = 90
    TOMBSTONE_CAP = 300

    @staticmethod
    def _norm_text(text: str) -> str:
        return " ".join(re.findall(r"\w+", (text or "").lower()))

    def _tombstones_load(self) -> list:
        try:
            raw = json.loads(self.kv_get("forget_tombstones", "[]"))
        except ValueError:
            return []
        now = time.time()
        keep = [t for t in raw if isinstance(t, dict)
                and now - t.get("ts", 0) < self.TOMBSTONE_DAYS * 86400]
        return keep

    def _tombstones_save(self, items: list) -> None:
        self.kv_set("forget_tombstones", json.dumps(items[-self.TOMBSTONE_CAP:]))

    def _tombstone_text(self, text: str) -> None:
        norm = self._norm_text(text)
        if not norm:
            return
        items = self._tombstones_load()
        if any(t.get("text") == norm for t in items):
            return
        import secrets as _sec
        items.append({"id": _sec.token_hex(4), "text": norm,
                      "label": (text or "")[:60], "ts": time.time()})
        self._tombstones_save(items)

    def _tombstone_topic(self, topic: str) -> None:
        """A topic tombstone needs >= 2 distinct words: one common word
        must never block a whole subject."""
        words = self._topic_words(topic)
        if len(words) < 2:
            return
        items = self._tombstones_load()
        if any(t.get("words") == words for t in items):
            return
        import secrets as _sec
        items.append({"id": _sec.token_hex(4), "words": words,
                      "label": (topic or "")[:60], "ts": time.time()})
        self._tombstones_save(items)

    def _tombstone_lift(self, text: str) -> int:
        """Lift the tombstones a statement covers: his own words bring a
        forgotten fact back, so a later passive learn of it is not refused
        by a tombstone he has already overridden."""
        norm = self._norm_text(text)
        have = set(norm.split())
        items = self._tombstones_load()
        keep, lifted = [], 0
        for t in items:
            if t.get("text") is not None and t["text"] == norm:
                lifted += 1
                continue
            w = t.get("words")
            if w and all(x in have for x in w):
                lifted += 1
                continue
            keep.append(t)
        if lifted:
            self._tombstones_save(keep)
            self.audit_add("owner", "tombstone_lift", text[:80])
        return lifted

    def _tombstone_restated(self, text: str) -> bool:
        """True when this text states the fact he asked to forget, not merely
        a sentence that shares its words: same subject AND the same fact."""
        norm = self._norm_text(text)
        key = _fact_key(text)
        words = set(self._topic_words(text))
        for t in self._tombstones_load():
            if t.get("text") is not None:
                if t["text"] == norm:
                    return True
                if key and _fact_key(t["text"]) == key:
                    return True
            w = t.get("words")
            if w and words and set(w) == words:
                return True
        return False

    def _tombstoned(self, text: str) -> bool:
        norm = self._norm_text(text)
        have = set(norm.split())
        for t in self._tombstones_load():
            if t.get("text") is not None and t["text"] == norm:
                return True
            w = t.get("words")
            if w and all(x in have for x in w):
                return True
        return False

    def tombstones_list(self) -> list:
        return [{"id": t["id"], "label": t.get("label", ""),
                 "kind": "text" if t.get("text") is not None else "topic",
                 "created": t.get("ts")} for t in self._tombstones_load()]

    def tombstone_delete(self, tid: str) -> bool:
        items = self._tombstones_load()
        keep = [t for t in items if t.get("id") != tid]
        if len(keep) == len(items):
            return False
        self._tombstones_save(keep)
        return True

    _MEM_COLS = ("m.id, m.kind, m.status, m.text, m.source, m.ts, "
                 "m.last_used, m.pinned, m.trust, m.source_message_id, "
                 "m.chat_id, m.words")

    def memory_list(self, kind: str | None = None, query: str | None = None,
                    limit: int = 50, before: int | None = None) -> list:
        """Memory rows for the app: pinned first, then newest. query is an
        OR word match over the FTS index (same recipe as recall)."""
        limit = max(1, min(int(limit), 200))
        cond, params = ["m.superseded_by IS NULL"], []   # retired stay hidden
        if kind:
            cond.append("m.kind=?")
            params.append(kind)
        if before:
            cond.append("m.id<?")
            params.append(before)
        where = ("WHERE " + " AND ".join(cond)) if cond else ""
        if query:
            # WHAT HE TYPED IS TEXT (12-19): the shared tokenizer, so a hyphen,
            # an OR, a quote or an asterisk in his words is a character and not
            # FTS5 syntax, and a two-digit code is a word rather than noise.
            words = ftsquery.terms(query, most=6)
            if words:
                fts_q = ftsquery.join(words)
                fts_where = ("WHERE memory_fts MATCH ?" +
                             (" AND " + " AND ".join(cond) if cond else ""))
                try:
                    rows = self.db.execute(
                        f"SELECT {self._MEM_COLS} FROM memory_fts f "
                        f"JOIN memory m ON m.id=f.rowid {fts_where} "
                        "ORDER BY m.pinned DESC, m.id DESC LIMIT ?",
                        [fts_q] + params + [limit]).fetchall()
                    return [self._memory_row(r) for r in rows]
                except sqlite3.OperationalError:
                    like = " OR ".join("lower(m.text) LIKE ?" for _ in words)
                    cond2 = cond + [f"({like})"]
                    rows = self.db.execute(
                        f"SELECT {self._MEM_COLS} FROM memory m WHERE "
                        + " AND ".join(cond2) +
                        " ORDER BY m.pinned DESC, m.id DESC LIMIT ?",
                        params + [f"%{w.lower()}%" for w in words]
                        + [limit]).fetchall()
                    return [self._memory_row(r) for r in rows]
        rows = self.db.execute(
            f"SELECT {self._MEM_COLS} FROM memory m {where} "
            "ORDER BY m.pinned DESC, m.id DESC LIMIT ?",
            params + [limit]).fetchall()
        return [self._memory_row(r) for r in rows]

    def memory_provenance(self, texts) -> dict:
        """Where each recalled row came from: the chat it was said in and
        when. Recall returns text, and a fact he stated on Monday has to be
        able to say that on Friday - a row with no chat (an older row, a
        summary, a worker note) carries none rather than a guess."""
        want = [t for t in dict.fromkeys(texts or []) if t]
        if not want:
            return {}
        out = {}
        chunk = 200
        for i in range(0, len(want), chunk):
            part = want[i:i + chunk]
            marks = ",".join("?" for _ in part)
            try:
                rows = self.db.execute(
                    f"SELECT text, chat_id, ts FROM memory WHERE text IN "
                    f"({marks}) AND superseded_by IS NULL ORDER BY id DESC",
                    part).fetchall()
            except sqlite3.OperationalError:
                return out
            for r in rows:
                out.setdefault(r["text"], {"chat": r["chat_id"],
                                           "ts": r["ts"]})
        return out

    def memory_get(self, mid: int) -> dict | None:
        r = self.db.execute(
            f"SELECT {self._MEM_COLS} FROM memory m WHERE m.id=? "
            "AND m.superseded_by IS NULL",
            (mid,)).fetchone()
        return self._memory_row(r) if r else None

    def memory_can_find(self, text: str, limit: int = 3) -> bool:
        """Can recall find this fact? A save that cannot be read back is not
        a save, so the remember tool asks the read path instead of assuming
        it (#294). The rows are compared on the fact's own key words, so an
        answer about something else - the newest facts a vague question
        reaches, a page that shares one word - is not read as "it is kept".
        """
        t = " ".join(str(text or "").split())
        keys = set(_fact_key(t).split())
        if not keys:
            return False
        try:
            lines = self.recall(t, limit=limit)
        except Exception:                              # noqa: BLE001
            return False
        for line in lines:
            got = set(_fact_key(str(line)).split())
            if got and len(keys & got) / len(keys) >= 0.6:
                return True
        return False

    def memory_edit(self, mid: int, text: str | None = None,
                    kind: str | None = None,
                    status: str | None = None) -> dict | None:
        row = self.memory_get(mid)
        if row is None:
            return None
        new_text = row["text"] if text is None else text.strip()
        if not new_text:
            raise ValueError("empty text")
        if len(new_text) > self.MAX_MEMORY_TEXT:
            raise ValueError(
                f"text over {self.MAX_MEMORY_TEXT} chars")
        new_kind = row["kind"] if kind is None else kind.strip().lower()
        if not new_kind:
            raise ValueError("empty kind")
        if kind is not None and new_kind not in self.MEMORY_KINDS:
            raise ValueError("kind must be one of: "
                             + ", ".join(self.MEMORY_KINDS))
        new_status = row["status"] if status is None else status
        if new_status not in ("confirmed", "tentative"):
            raise ValueError("bad status")
        self.db.execute(
            "INSERT INTO memory_fts(memory_fts, rowid, text) "
            "VALUES('delete', ?, ?)", (mid, row["text"]))
        self.db.execute(
            "UPDATE memory SET text=?, kind=?, status=?, source='app'"
            " WHERE id=?", (new_text, new_kind, new_status, mid))
        self.db.execute(
            "INSERT INTO memory_fts(rowid, text) VALUES (?,?)",
            (mid, new_text))
        self.db.commit()
        # the edit has landed: the indexes are derived (12-19)
        try:
            self.vault_fts_add("memory", str(mid), new_text)
        except Exception as e:         # noqa: BLE001 - derived index
            self._log_line("vault_fts_add_failed", kind="memory", id=mid,
                           err=type(e).__name__)
        try:
            self._vec_add(mid, new_text)
        except Exception as e:         # noqa: BLE001 - derived index
            self._log_line("vec_add_failed", id=mid, err=type(e).__name__)
        return self.memory_get(mid)

    def memory_pin(self, mid: int, pinned: bool) -> dict | None:
        cur = self.db.execute(
            "UPDATE memory SET pinned=? WHERE id=?",
            (1 if pinned else 0, mid))
        self.db.commit()
        return self.memory_get(mid) if cur.rowcount else None

    def _memory_delete_ids(self, ids: list) -> int:
        n = 0
        for mid in ids:
            old = self.db.execute(
                "SELECT text FROM memory WHERE id=?", (mid,)).fetchone()
            if not old:
                continue
            self._tombstone_text(old["text"])   # owner removed this exact fact
            # external-content FTS: special delete command, never plain DELETE
            self.db.execute(
                "INSERT INTO memory_fts(memory_fts, rowid, text) "
                "VALUES('delete', ?, ?)", (mid, old["text"]))
            self.db.execute("DELETE FROM memory WHERE id=?", (mid,))
            # THE DELETE IS THE WRITE (12-19): an index delete that raises
            # here left the transaction open, and the next commit landed the
            # delete with the index entry still there - search returning a
            # fact that is gone. Traced, and the delete still commits.
            try:
                self.vault_fts_del("memory", str(mid))
            except Exception as e:     # noqa: BLE001 - derived index
                self._log_line("vault_fts_del_failed", kind="memory",
                               id=mid, err=type(e).__name__)
            n += 1
        self.db.commit()
        return n

    def memory_delete(self, mid: int) -> bool:
        return self._memory_delete_ids([mid]) == 1

    def notes_list(self, days: int = 30, query: str | None = None,
                   limit: int = 100, tz: str | None = None) -> list:
        """Daily notes, newest first. query is a substring match; the
        day window is cut in the owner's timezone."""
        import datetime as _dt
        try:
            from zoneinfo import ZoneInfo
            now = _dt.datetime.now(ZoneInfo(tz)) if tz else \
                _dt.datetime.now()
        except Exception:
            now = _dt.datetime.now()
        since = (now - _dt.timedelta(days=max(0, int(days)))
                 ).strftime("%Y-%m-%d")
        cond, params = ["day>=?"], [since]
        if query:
            cond.append("text LIKE ?")
            params.append(f"%{query}%")
        rows = self.db.execute(
            f"SELECT id, day, text, ts FROM daily_notes "
            f"WHERE {' AND '.join(cond)} ORDER BY id DESC LIMIT ?",
            params + [max(1, min(int(limit), 500))]).fetchall()
        return [{"id": r["id"], "day": r["day"], "text": r["text"],
                 "created": r["ts"]} for r in rows]

    def notes_edit(self, nid: int, text: str) -> dict | None:
        text = text.strip()
        if not text:
            raise ValueError("empty text")
        cur = self.db.execute(
            "UPDATE daily_notes SET text=? WHERE id=?", (text[:300], nid))
        self.db.commit()
        if not cur.rowcount:
            return None
        r = self.db.execute(
            "SELECT id, day, text, ts FROM daily_notes WHERE id=?",
            (nid,)).fetchone()
        return {"id": r["id"], "day": r["day"], "text": r["text"],
                "created": r["ts"]}

    def notes_delete(self, nid: int) -> bool:
        cur = self.db.execute("DELETE FROM daily_notes WHERE id=?", (nid,))
        self.db.commit()
        return cur.rowcount == 1

    # ---- forget everything about X: preview, then confirm by token ----

    @staticmethod
    def _has_words(text: str, words: list) -> bool:
        """Every topic word appears as a whole word, compared through the
        same subject normaliser that produced the words ("john" is not
        "johnson").

        Comparing the raw text was a second normaliser: _topic_words runs
        subject_key, which turns "likes" into "like", so a forget of "john
        likes" looked for the whole word "like" in "john likes coffee", found
        none, and reported zero matches for a fact it should have found."""
        have = set(subject_key(text).split())
        return all(w in have for w in words)

    def _topic_match(self, topic: str) -> tuple:
        """Memory ids and daily-note ids whose text mentions every word
        of the topic (whole words)."""
        words = self._topic_words(topic)
        if not words:
            return [], []
        clause = " AND ".join("lower(text) LIKE ?" for _ in words)
        params = [f"%{w}%" for w in words]
        mem = [r["id"] for r in self.db.execute(
            f"SELECT id, text FROM memory WHERE {clause}", params)
            if self._has_words(r["text"], words)]
        notes = [r["id"] for r in self.db.execute(
            f"SELECT id, text FROM daily_notes WHERE {clause}", params)
            if self._has_words(r["text"], words)]
        return mem, notes

    def forget_preview(self, topic: str) -> dict:
        """What 'forget everything about X' would remove, plus a token that
        confirms exactly this removal set for five minutes, used once."""
        import secrets as _sec
        self._purge_forget_tokens()
        words = self._topic_words(topic)
        if len(words) > 6:
            raise ValueError("topic has more than 6 words; shorten it")
        mem_ids, note_ids = self._topic_match(topic)
        marks = self._hist_marks()
        hist, snippets = self._history_match(words, marks)
        token = _sec.token_hex(8)
        self.kv_set(f"forget:{token}", json.dumps(
            {"mem": mem_ids, "notes": note_ids, "marks": marks,
             "exp": time.time() + 300, "topic": topic[:80]}))
        cap = 100
        return {"topic": topic, "token": token, "expires_in": 300,
                "matches": len(mem_ids) + len(note_ids),
                "memories": [self.memory_get(i) for i in mem_ids[:cap]],
                "notes": [self.notes_get(i) for i in note_ids[:cap]],
                "history_matches": sum(hist.values()),
                "history_detail": hist,
                "history_snippets": snippets,
                "history_note": (
                    "By default only memories and daily notes are erased. "
                    "Past chat messages, archived sessions, task briefs, "
                    "task results and notes, the app chat log "
                    "(app_history, search index included), task event "
                    "details and trashed sessions that mention this topic "
                    "stay (they remain searchable). Confirm with "
                    "purge_history=true to blank those (content becomes "
                    "[removed], the rows stay so tool and assistant "
                    "messages keep their pairing). Never erased: files "
                    "already exported, files the agent wrote under out/, "
                    "and anything copied outside this device. Rows added "
                    "after this preview are kept."),
                "truncated": (len(mem_ids) > cap or len(note_ids) > cap)}

    def _purge_forget_tokens(self) -> None:
        now = time.time()
        for r in self.db.execute(
                "SELECT k, v FROM kv WHERE k LIKE 'forget:%'"
        ).fetchall():
            try:
                exp = json.loads(r[1] or "{}").get("exp", 0) \
                    if r[1] else 0
            except ValueError:
                exp = 0
            if not r[1] or exp < now:
                self.db.execute("DELETE FROM kv WHERE k=?", (r[0],))
        self.db.commit()

    _HIST_TABLES = {"messages": "content", "history_archive": "content",
                    "tasks": "brief || ' ' || coalesce(result,'')",
                    "task_notes": "text",
                    "app_history": "coalesce(text,'')",
                    "task_events": "coalesce(detail,'')",
                    "session_trash": "coalesce(title,'') || ' ' || rows_json",
                    "import_msgs": "text"}
    # session_trash is keyed by a text id: its watermark is the time deleted
    _HIST_KEY = {"session_trash": "deleted", "import_msgs": "rowid"}

    def _hist_marks(self) -> dict:
        out = {}
        for tbl in self._HIST_TABLES:
            try:
                key = self._HIST_KEY.get(tbl, "id")
                out[tbl] = self.db.execute(
                    f"SELECT coalesce(max({key}),0) FROM {tbl}").fetchone()[0]
            except sqlite3.OperationalError:
                pass
        return out

    def _history_rows(self, tbl: str, words: list, marks: dict) -> list:
        expr = self._HIST_TABLES[tbl]
        clause = " AND ".join(f"lower({expr}) LIKE ?" for _ in words)
        key = self._HIST_KEY.get(tbl, "id")
        rows = self.db.execute(
            f"SELECT rowid AS id, {expr} AS body FROM {tbl}"
            f" WHERE {key}<=? AND {clause}",
            [marks[tbl]] + [f"%{w}%" for w in words]).fetchall()
        return [r for r in rows if self._has_words(r["body"], words)]

    def _history_match(self, words: list, marks: dict) -> tuple:
        """Per table: match counts and up to 20 snippets, whole words,
        rows up to the preview watermark. Re-run at confirm, never stored
        as an id list."""
        counts, snippets = {}, {}
        if not words:
            return counts, snippets
        for tbl in self._HIST_TABLES:
            if tbl not in marks:
                continue
            rows = self._history_rows(tbl, words, marks)
            if rows:
                counts[tbl] = len(rows)
                snippets[tbl] = [
                    {"id": r["id"], "snippet": (r["body"] or "")[:120]}
                    for r in rows[:20]]
        return counts, snippets

    def _history_purge(self, words: list, marks: dict) -> dict:
        """Blank matching content to [removed]; rows stay so tool and
        assistant messages keep their pairing."""
        done = {}
        for tbl in self._HIST_TABLES:
            if tbl not in marks or not words:
                continue
            ids = [r["id"] for r in self._history_rows(tbl, words, marks)]
            for i in ids:
                if tbl == "tasks":
                    self.db.execute(
                        "UPDATE tasks SET brief='[removed]',"
                        " result='[removed]' WHERE id=?", (i,))
                elif tbl == "task_notes":
                    self.db.execute(
                        "UPDATE task_notes SET text='[removed]' WHERE id=?",
                        (i,))
                elif tbl == "import_msgs":
                    self.db.execute(
                        "UPDATE import_msgs SET text='[removed]' "
                        "WHERE rowid=?", (i,))
                elif tbl == "task_events":
                    self.db.execute(
                        "UPDATE task_events SET detail='[removed]'"
                        " WHERE id=?", (i,))
                elif tbl == "app_history":
                    # the FTS index is external-content with no update
                    # trigger: drop the old entry, blank, re-add
                    r = self.db.execute(
                        "SELECT text FROM app_history WHERE id=?",
                        (i,)).fetchone()
                    if r is not None:
                        try:
                            self.db.execute(
                                "INSERT INTO app_history_fts("
                                "app_history_fts, rowid, text)"
                                " VALUES ('delete', ?, ?)", (i, r[0]))
                        except sqlite3.OperationalError:
                            pass
                        self.db.execute(
                            "UPDATE app_history SET text='[removed]',"
                            " extra=NULL WHERE id=?", (i,))
                        try:
                            self.db.execute(
                                "INSERT INTO app_history_fts(rowid, text)"
                                " VALUES (?, '[removed]')", (i,))
                        except sqlite3.OperationalError:
                            pass
                elif tbl == "session_trash":
                    r = self.db.execute(
                        "SELECT title, rows_json FROM session_trash"
                        " WHERE rowid=?", (i,)).fetchone()
                    if r is not None:
                        try:
                            rows = json.loads(r["rows_json"])
                            rows = [[x[0], "[removed]", *x[2:]]
                                    if self._has_words(str(x[1]), words)
                                    else x for x in rows]
                        except (ValueError, TypeError, IndexError):
                            rows = []
                        title = r["title"]
                        if title and self._has_words(title, words):
                            title = "[removed]"
                        self.db.execute(
                            "UPDATE session_trash SET title=?, rows_json=?"
                            " WHERE rowid=?",
                            (title, json.dumps(rows, ensure_ascii=False),
                             i))
                else:
                    self.db.execute(
                        f"UPDATE {tbl} SET content='[removed]' WHERE id=?",
                        (i,))
            if ids:
                done[tbl] = len(ids)
        self.db.commit()
        return done

    def notes_get(self, nid: int) -> dict | None:
        r = self.db.execute(
            "SELECT id, day, text, ts FROM daily_notes WHERE id=?",
            (nid,)).fetchone()
        if not r:
            return None
        return {"id": r["id"], "day": r["day"], "text": r["text"],
                "created": r["ts"]}

    def forget_confirm(self, token: str,
                       purge_history: bool = False) -> dict | None:
        raw = self.kv_get(f"forget:{token}")
        self.kv_set(f"forget:{token}", "")   # single use, whatever it was
        if not raw:
            return None
        try:
            pend = json.loads(raw)
        except ValueError:
            return None
        if pend.get("exp", 0) < time.time():
            return None
        topic = pend.get("topic", "")
        # tombstone first: a crash half way can only over-forget, never
        # leave the topic free to be re-learned
        self._tombstone_topic(topic)          # needs >= 2 words
        mem_ids = [int(i) for i in pend.get("mem", [])]
        note_ids = [int(i) for i in pend.get("notes", [])]
        removed_mem = self._memory_delete_ids(mem_ids)
        removed_notes = 0
        for nid in note_ids:
            removed_notes += 1 if self.notes_delete(nid) else 0
        purged = {}
        marks = pend.get("marks") or {}
        counts, _ = self._history_match(self._topic_words(topic), marks)
        if purge_history:
            purged = self._history_purge(self._topic_words(topic), marks)
        derived = self.scrub_derived(topic) if purge_history else {}
        return {"ok": True, "topic": topic, "derived_scrubbed": derived,
                "removed_memories": removed_mem,
                "removed_notes": removed_notes,
                "purged_history": sum(purged.values()),
                "purged_detail": purged,
                "history_kept": 0 if purge_history else sum(counts.values())}

    def memory_export(self) -> str:
        """Everything stored, as markdown: pinned first inside each kind,
        then daily notes by day."""
        lines = ["# Stick memory export", ""]
        rows = self.db.execute(
            f"SELECT {self._MEM_COLS} FROM memory m "
            "ORDER BY m.kind, m.pinned DESC, m.id").fetchall()
        cur_kind = None
        for r in rows:
            if r["kind"] != cur_kind:
                cur_kind = r["kind"]
                lines += ["", f"## {cur_kind}s" if not cur_kind.endswith("s")
                          else f"## {cur_kind}", ""]
            meta = []
            if r["source"]:
                meta.append(f"source: {r['source']}")
            meta.append("created: " + _ds.owner_str(r["ts"], "%Y-%m-%d"))
            if r["last_used"]:
                meta.append("last used: " + _ds.owner_str(r["last_used"], "%Y-%m-%d"))
            if r["pinned"]:
                meta.append("pinned")
            if r["status"] == "tentative":
                meta.append("tentative")
            lines.append(f"- {r['text']}  ")
            lines.append(f"  <{' | '.join(meta)}>")
        notes = self.db.execute(
            "SELECT day, text FROM daily_notes ORDER BY id").fetchall()
        if notes:
            lines += ["", "## daily notes", ""]
            for r in notes:
                lines.append(f"- {r['day']}: {r['text']}")
        return "\n".join(lines) + "\n"

    def memory_import(self, markdown: str) -> dict:
        """Survey 13: the export's own format comes back in - every fact
        line as a tentative fact (source 'import'), deduped by normalized
        text, so import(export()) is a no-op on the same install and a
        full rebuild on an empty one. Daily notes restore as daily notes.
        Returns staged/skipped/notes counts."""
        existing = {(r["kind"], " ".join(r["text"].lower().split()))
                    for r in self.db.execute(
                        "SELECT kind, text FROM memory"
                        " WHERE superseded_by IS NULL")}
        staged = skipped = notes = 0
        kind = None
        lines = markdown.splitlines()
        i = 0
        while i < len(lines):
            line = lines[i].rstrip()
            i += 1
            if line.startswith("## "):
                name = line[3:].strip().lower()
                kind = ("_notes" if name == "daily notes"
                        else name[:-1] if name.endswith("s") else name)
                continue
            if not line.startswith("- "):
                continue
            if kind == "_notes":
                m = re.match(r"- (\d{4}-\d{2}-\d{2}): (.*)", line)
                if m:
                    dup = self.db.execute(
                        "SELECT 1 FROM daily_notes WHERE day=? AND text=?",
                        (m.group(1), m.group(2))).fetchone()
                    if not dup:
                        self.db.execute(
                            "INSERT INTO daily_notes(day, text, ts)"
                            " VALUES (?,?,?)",
                            (m.group(1), m.group(2), time.time()))
                        notes += 1
                continue
            if kind is None:
                continue
            text = line[2:].rstrip()
            # the metadata line trails the fact: pinned/last-used flags
            # and the created date are export garnish, never re-applied
            if i < len(lines) and lines[i].startswith("  <"):
                i += 1
            norm = " ".join(text.lower().split())
            if (kind, norm) in existing:
                skipped += 1
                continue
            mid = self.remember(kind, text, status="tentative",
                                source="import", trust="web")
            if mid is None:
                skipped += 1
                continue
            existing.add((kind, norm))
            staged += 1
        self.db.commit()
        return {"staged": staged, "skipped": skipped, "notes": notes}

    # ---- standing rules (approve once, never asked again) ----

    def rule_grant(self, action_key: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO rules(action_key, granted) VALUES (?,?)",
            (action_key, time.time()))
        self.db.commit()

    def rule_allows(self, action_key: str) -> bool:
        return self.db.execute(
            "SELECT 1 FROM rules WHERE action_key=?", (action_key,)
        ).fetchone() is not None

    def rules(self) -> list:
        return [r[0] for r in self.db.execute(
            "SELECT action_key FROM rules ORDER BY action_key").fetchall()]

    def rule_revoke(self, action_key: str) -> bool:
        """Take a standing approval back: the same table the grant wrote, so
        no reader keeps a copy (Goose update_user_permission and OpenMausBot
        dropRemovedGrants, Apache-2.0, the design). True when a rule went."""
        cur = self.db.execute("DELETE FROM rules WHERE action_key=?",
                              (str(action_key),))
        self.db.commit()
        return (cur.rowcount or 0) > 0

    # ---- schedules ----

    def schedule_add(self, every_seconds, next_due: float, text: str,
                     cron: str | None = None,
                     delete_after_run: bool = False,
                     creator: str = "owner",
                     full_tools: bool = False,
                     time_from: str = "model") -> int:
        cur = self.db.execute(
            "INSERT INTO schedules(every_seconds, next_due, text, cron,"
            " delete_after_run, creator, full_tools, time_from)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (every_seconds, next_due, text, cron,
             1 if delete_after_run else 0, creator,
             1 if full_tools else 0, str(time_from or "model")))
        self.db.commit()
        sid = int(cur.lastrowid)
        self.action_log("schedule", sid)
        return sid

    def schedule_replace(self, every_seconds, next_due: float, text: str,
                         cron: str | None = None, creator: str = "owner",
                         full_tools: bool = False,
                         time_from: str = "model"):
        """Insert a schedule that CORRECTS an existing one: any live
        one-shot whose subject words contain (or are contained in) the
        new text's is the same reminder moved - cancel it in the same
        commit. A correction never leaves both rows live. Recurring rows
        are never auto-cancelled. Returns (sid, cancelled_rows)."""
        def words(t: str) -> set:
            return {w for w in re.findall(r"[a-z0-9]+", (t or "").lower())
                    if len(w) > 2}
        new_w = words(text)
        cancelled = []
        if every_seconds is None and cron is None and new_w:
            for r in self.db.execute(
                    "SELECT id, text, next_due FROM schedules"
                    " WHERE active=1 AND every_seconds IS NULL"
                    " AND cron IS NULL"):
                old_w = words(r["text"])
                if old_w and (old_w <= new_w or new_w <= old_w):
                    cancelled.append(dict(r))
        cur = self.db.execute(
            "INSERT INTO schedules(every_seconds, next_due, text, cron,"
            " delete_after_run, creator, full_tools, time_from)"
            " VALUES (?,?,?,?,0,?,?,?)",
            (every_seconds, next_due, text, cron, creator,
             1 if full_tools else 0, str(time_from or "model")))
        sid = int(cur.lastrowid)
        for r in cancelled:
            self.db.execute("UPDATE schedules SET active=0 WHERE id=?",
                            (r["id"],))
        self.db.commit()
        # N10: undo must see this one; schedule_replace is the path every
        # model-created reminder takes, and it was never logged, so "undo
        # that" took an older memory row instead (live 12-09)
        self.action_log("schedule", sid)
        return sid, cancelled

    def schedule_get(self, sid: int):
        return self.db.execute(
            "SELECT id, every_seconds, next_due, last_run_at, last_status,"
            " cron, delete_after_run, text, active, creator, full_tools,"
            " fired_pending, precheck, deliver, time_from FROM schedules"
            " WHERE id=?", (sid,)).fetchone()

    def schedule_count_active(self) -> int:
        return self.db.execute(
            "SELECT COUNT(*) AS n FROM schedules WHERE active=1"
        ).fetchone()["n"]

    # ---- memory periods: the day fold (row 111) ----

    def memory_period_get(self, kind: str, key: str):
        """One rollup row, or None."""
        return self.db.execute(
            "SELECT * FROM memory_periods WHERE kind=? AND key=?",
            (kind, key)).fetchone()

    def memory_period_put(self, kind: str, key: str, body: str,
                          source_ids: list, input_hash: str,
                          tokens: int = 0, model: str = "") -> int:
        """Write a rollup, replacing an older one for the same period.

        The caller has already checked the hash: this only stores. Replacing
        is safe because the row it replaces was built from the same source
        rows, and the days themselves are untouched either way."""
        import json as _json
        cur = self.db.execute(
            "INSERT INTO memory_periods(kind, key, body, source_ids,"
            " input_hash, tokens, model, created) VALUES (?,?,?,?,?,?,?,?)"
            " ON CONFLICT(kind, key) DO UPDATE SET body=excluded.body,"
            " source_ids=excluded.source_ids, input_hash=excluded.input_hash,"
            " tokens=excluded.tokens, model=excluded.model,"
            " created=excluded.created",
            (kind, key, body, _json.dumps(list(source_ids)), input_hash,
             int(tokens), model or "", time.time()))
        self.db.commit()
        return int(cur.lastrowid or 0)

    def memory_day_rows(self, start: float, end: float, session: str):
        """The rows a day fold reads: that day's messages in one chat, in
        order, with their ids - the ids are what the rollup cites."""
        return self.db.execute(
            "SELECT id, role, content, ts FROM messages"
            " WHERE session=? AND ts>=? AND ts<? ORDER BY ts, id",
            (session, start, end)).fetchall()

    def schedule_set_cadence(self, sid: int, every_seconds,
                             cron: str | None, next_due: float) -> None:
        """Change a job's REPEAT IN PLACE (main 12-17): same id, same run
        history, and active is left exactly as it was - a cadence change is
        not a resume, so a paused job stays paused and a running one keeps
        running. next_due is the caller's: computed from HIS clock, never
        from the moment of the edit, so "every day at 8" is 8 o'clock and
        not eight hours after he changed it."""
        self.db.execute(
            "UPDATE schedules SET every_seconds=?, cron=?, next_due=?"
            " WHERE id=?", (every_seconds, cron, next_due, sid))
        self.db.commit()
        self.action_log("schedule", sid)

    def schedule_live_recurring_by_text(self, text: str):
        """The live recurring job with exactly this text, if there is one.

        Used to make a second ask about the same thing a CHANGE rather than
        a second job: the text is the thing he names, so the same words are
        the same job (12-17). Exact, after trim and case fold - a substring
        match would catch "check the boiler pressure" as the boiler job."""
        rows = self.db.execute(
            "SELECT * FROM schedules WHERE active=1"
            " AND (every_seconds IS NOT NULL OR cron IS NOT NULL)"
            " AND lower(trim(text))=?", ((text or "").strip().lower(),)
        ).fetchall()
        return rows[0] if rows else None

    def schedule_defer(self, sid: int, when: float) -> None:
        """Push a job's next run (quiet hours hold job starts)."""
        self.db.execute("UPDATE schedules SET next_due=? WHERE id=?",
                        (when, sid))
        self.db.commit()

    def schedule_mark_time_from(self, sid: int, who: str) -> bool:
        """Say whose clock phrase a job now carries (owner decision 12-21).

        Written when the time changes by HIS instruction - a move in chat -
        because the column is about the phrase on the row, not about who
        first created it."""
        cur = self.db.execute(
            "UPDATE schedules SET time_from=? WHERE id=?",
            ("owner" if str(who) == "owner" else "model", int(sid)))
        self.db.commit()
        return cur.rowcount > 0

    def schedule_mark_full_tools(self, sid: int, full: bool) -> bool:
        cur = self.db.execute(
            "UPDATE schedules SET full_tools=? WHERE id=?",
            (1 if full else 0, sid))
        self.db.commit()
        return cur.rowcount > 0

    DAILY_FIRE_CAP = 100

    def schedules_due(self, now: float) -> list:
        return self.db.execute(
            "SELECT id, every_seconds, cron, delete_after_run, text,"
            " full_tools, next_due, precheck, deliver, time_from"
            " FROM schedules"
            " WHERE active=1 AND fired_pending=0 AND next_due<=?",
            (now,)).fetchall()

    def schedule_fired(self, sid: int, every_seconds,
                       cron: str | None = None, tz=None,
                       skip_day: bool = False) -> bool:
        """Advance a fired job: delete_after_run deletes, cron recomputes
        from its expression, every-N slides, one-shot deactivates. Returns
        False when the job hit the daily fire cap: it is paused instead of
        firing again."""
        from .cron import cron_next
        row = self.db.execute(
            "SELECT delete_after_run, fires_today, fires_day"
            " FROM schedules WHERE id=?", (sid,)).fetchone()
        now = time.time()
        # HIS DAY, NOT THE BOX'S (main 12-16): this key decides when the daily
        # fire cap resets, and built with time.localtime it reset at the box's
        # midnight - 05:30 for him - so a job could fire twice in one of his
        # days, or be paused early in the next.
        from .dates import day_in
        day = day_in(tz, now)
        if row:
            count = row["fires_today"] + 1 if row["fires_day"] == day else 1
            if count > self.DAILY_FIRE_CAP:
                self.db.execute(
                    "UPDATE schedules SET active=0, last_status=?,"
                    " fires_today=?, fires_day=? WHERE id=?",
                    (f"paused: daily fire cap ({self.DAILY_FIRE_CAP}/day)",
                     count, day, sid))
                self.db.commit()
                return False
            self.db.execute(
                "UPDATE schedules SET fires_today=?, fires_day=? WHERE id=?",
                (count, day, sid))
        if row and row["delete_after_run"]:
            self.db.execute("DELETE FROM schedules WHERE id=?", (sid,))
        elif cron:
            nxt = cron_next(cron, now, tz=tz)
            if skip_day:
                # A HELD FIRE STANDS IN FOR THAT DAY'S ONE SLOT (owner call
                # 12-17). A daily 23:30 held to 07:00 ran that morning, and
                # the next natural fire was 23:30 the same day: the day
                # would run twice, and only the quiet window stopped it.
                # Exactly one slot is skipped, and only when the job has
                # one fire that day - a twice-daily job held out of quiet
                # hours keeps its second run, because that is a run he
                # scheduled and did not get, not a slot delivered twice.
                from .dates import day_in
                today = day_in(tz, now)
                if day_in(tz, nxt) == today:
                    if self._cron_fires_in_day(cron, now, tz) <= 1:
                        nxt = cron_next(cron, nxt, tz=tz)
            self.db.execute(
                "UPDATE schedules SET next_due=?, last_run_at=? WHERE id=?",
                (nxt, now, sid))
        elif every_seconds:
            self.db.execute(
                "UPDATE schedules SET next_due=?, last_run_at=? WHERE id=?",
                (now + every_seconds, now, sid))
        else:
            self.db.execute(
                "UPDATE schedules SET fired_pending=1, last_run_at=?"
                " WHERE id=?", (now, sid))
        self.db.commit()
        return True

    @staticmethod
    def _cron_fires_in_day(cron: str, now: float, tz) -> int:
        """How many times this cron fires on the local day `now` is in.
        Capped, because an every-minute expression does not need counting
        past the second one: only "more than one" changes the answer."""
        from datetime import datetime, time as _time
        from zoneinfo import ZoneInfo
        from .cron import cron_next
        try:
            zone = ZoneInfo(str(tz)) if tz else None
        except Exception:          # noqa: BLE001 - an unknown zone is local
            zone = None
        day = datetime.fromtimestamp(now, zone).date()
        start = datetime.combine(day, _time(0, 0),
                                 tzinfo=zone).timestamp()
        end = start + 86400
        n, t = 0, start - 1
        for _ in range(64):
            try:
                t = cron_next(cron, t, tz=tz)
            except (ValueError, KeyError):
                return n
            if t >= end:
                break
            n += 1
        return n

    def schedule_finish_one_shot(self, sid: int, status: str) -> None:
        """A one-shot's run completed: deactivate it for good."""
        self.db.execute(
            "UPDATE schedules SET active=0, fired_pending=0,"
            " last_status=? WHERE id=?", (status, sid))
        self.db.commit()

    def schedule_refire_pending(self, now: float) -> int:
        """One-shots that fired but never finished (restart mid-run):
        refire them once."""
        n = self.db.execute(
            "UPDATE schedules SET fired_pending=0, next_due=?,"
            " last_status=? WHERE fired_pending=1 AND active=1",
            (now, "refired after restart")).rowcount
        self.db.commit()
        return n

    def schedule_late_pending(self, sid: int, missed_hhmm: str,
                              how: str) -> None:
        """A slot missed while down, inside the catch-up window: the run is
        still coming, so the row says what is happening to it and never
        "missed".

        The catch-up branch used to call schedule_missed(), the writer for a
        slot given up on, so a job it was about to run carried "missed 23:18
        (down)" as its status - a record contradicting its own run row - and
        in quiet hours that status outlived the whole hold (main 12-18).
        "how" is the state, e.g. "running now" or "held to 07:00"."""
        self.db.execute(
            "UPDATE schedules SET last_status=? WHERE id=?",
            (f"late (missed {missed_hhmm}, {how})", sid))
        self.db.commit()

    def schedule_missed(self, sid: int, next_due: float,
                        missed_hhmm: str) -> None:
        """A recurring slot missed beyond the catch-up grace: skip ahead,
        no run, one status note."""
        self.db.execute(
            "UPDATE schedules SET next_due=?, last_status=? WHERE id=?",
            (next_due, f"missed {missed_hhmm} (down)", sid))
        self.db.commit()

    # ---- the skip notices that have not been said yet (#286) ----
    #
    # THE ADVANCE AND THE NOTICE ARE ONE ACT. The skip branch spends the slot
    # and moves next_due before it attempts the sentence, so a delivery that
    # never landed left a job that had been skipped with nobody told: the
    # record said "missed 08:00 (down)" and he never saw it. The notice is
    # written here, with the advance, and stays until it is known to have
    # been said.
    SKIP_NOTICE_KV = "skip_notices"
    SKIP_NOTICES_KEPT = 50

    def skip_notice_record(self, schedule_id: int, slot: float, text: str,
                           next_due: float) -> str:
        """Record one skip notice, keyed by the job and the slot it is about.

        The key is what makes it idempotent: the same slot recorded twice -
        a restart, a second pass, a retried boot - is one notice, not two."""
        key = f"{int(schedule_id)}:{int(float(slot))}"
        rows = self.skip_notices()
        for r in rows:
            if str(r.get("key")) == key:
                return key
        rows.append({"key": key, "schedule_id": int(schedule_id),
                     "slot": float(slot), "next_due": float(next_due),
                     "text": str(text), "state": "pending", "tries": 0,
                     "ts": time.time()})
        self.kv_set(self.SKIP_NOTICE_KV, json.dumps(self._skip_trim(rows)))
        return key

    def schedule_skip_with_notice(self, schedule_id: int, next_due: float,
                                  missed_hhmm: str, slot: float,
                                  text: str, status: str | None = None,
                                  say_after: float = 0.0) -> str:
        """Spend the slot AND record its notice in one transaction (#286).

        THE TWO WRITES ARE ONE ACT, and the plan says so because the failure
        is silent: with the advance committed first, a crash or a failed kv
        write between them spends the slot, moves next_due and leaves nothing
        owed - a job skipped with nobody told, which is the defect this
        record exists to fix. Both writes go through this connection and one
        commit, so either both are on disk or neither is; a failure rolls the
        advance back and the next pass sees the slot still due.

        A QUIET HOURS HOLD IS THE SAME SHAPE (owner decision 12-21): the row
        moves to the quiet end and the sentence is owed, so it comes through
        here too rather than through a second writer. `status` is the words
        the row carries (the skip's own when omitted), and `say_after` is the
        moment the sentence may be said - the quiet end for a hold, so it is
        not said inside the window it is about."""
        key = f"{int(schedule_id)}:{int(float(slot))}"
        words = status or f"missed {missed_hhmm} (down)"
        rows = self.skip_notices()
        have = any(str(r.get("key")) == key for r in rows)
        try:
            self.db.execute(
                "UPDATE schedules SET next_due=?, last_status=? WHERE id=?",
                (next_due, words, int(schedule_id)))
            if not have:
                row = {"key": key, "schedule_id": int(schedule_id),
                       "slot": float(slot), "next_due": float(next_due),
                       "text": str(text), "state": "pending",
                       "tries": 0, "ts": time.time()}
                if say_after:
                    row["say_after"] = float(say_after)
                rows.append(row)
                self.db.execute(
                    "INSERT OR REPLACE INTO kv(k, v) VALUES (?,?)",
                    (self.SKIP_NOTICE_KV, json.dumps(self._skip_trim(rows))))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return key

    def skip_notice_claim(self, key: str) -> bool:
        """Mark one notice as being sent, BEFORE the send is awaited (#286).

        THE WINDOW THE RESTART FALLS IN IS THE ONE BETWEEN ACCEPTANCE AND THE
        RECEIPT. If the state only moved after the await, a restart in that
        window found it still pending and sent it again - a notice he may
        already have seen. The claim is written and committed first, so a
        process that dies mid-send leaves `sending`, which recovery turns
        into `uncertain` and never repeats blindly."""
        rows = self.skip_notices()
        hit = False
        for r in rows:
            if str(r.get("key")) == str(key) and \
                    str(r.get("state") or "") == "pending":
                r["state"] = "sending"
                r["tries"] = int(r.get("tries") or 0) + 1
                r["tried"] = time.time()
                hit = True
        if hit:
            self.kv_set(self.SKIP_NOTICE_KV, json.dumps(self._skip_trim(rows)))
        return hit

    def skip_notice_recover(self) -> int:
        """A claim that outlived its process is an unknown, not a retry.

        Anything still `sending` at boot was in flight when the box stopped,
        so whether he saw it is not known. It is marked `uncertain` - which
        the delivery walk does not repeat - rather than being sent twice."""
        rows = self.skip_notices()
        n = 0
        for r in rows:
            if str(r.get("state") or "") == "sending":
                r["state"] = "uncertain"
                r["recovered"] = time.time()
                n += 1
        if n:
            self.kv_set(self.SKIP_NOTICE_KV, json.dumps(self._skip_trim(rows)))
        return n

    def _skip_trim(self, rows: list) -> list:
        """The rows to keep: every owed notice, and the newest deliveries.

        AN OWED NOTICE IS NEVER EVICTED (#286 review). The bound exists to
        stop the record growing forever, and it was trimming the oldest rows
        whether or not they had been said - so a transport that was down for
        long enough could evict a notice that was still owed, which is the
        silence this whole record exists to prevent. Only delivered rows are
        candidates for the trim."""
        owed = sum(1 for r in rows if str(r.get("state")) != "delivered")
        keep = max(0, self.SKIP_NOTICES_KEPT - owed)
        seen = 0
        out = []
        for r in reversed(rows):
            if str(r.get("state")) == "delivered":
                if seen >= keep:
                    continue
                seen += 1
            out.append(r)
        return list(reversed(out))

    def skip_notices(self) -> list:
        """Every skip notice still on record, oldest first. A record whose
        state is not "delivered" is one he has not been told."""
        try:
            rows = json.loads(self.kv_get(self.SKIP_NOTICE_KV, "[]"))
        except (TypeError, ValueError):
            return []
        return [r for r in rows if isinstance(r, dict)]

    def skip_notice_state(self, key: str, state: str) -> bool:
        """Move one notice's state and count the attempt. True when the
        notice was there to move."""
        rows = self.skip_notices()
        hit = False
        for r in rows:
            if str(r.get("key")) == str(key):
                r["state"] = str(state)
                r["tries"] = int(r.get("tries") or 0) + 1
                r["tried"] = time.time()
                hit = True
        if hit:
            self.kv_set(self.SKIP_NOTICE_KV, json.dumps(self._skip_trim(rows)))
        return hit

    SCHEDULE_RUNS_KEPT = 50      # newest rows kept per schedule
    SCHEDULE_RUNS_TOTAL = 500    # newest rows kept across every schedule
    SCHEDULE_RUNS_DAYS = 90      # and no row older than this (prune())

    def _prune_runs(self, sid: int | None = None) -> None:
        """Retention for the run log: the newest SCHEDULE_RUNS_KEPT per
        schedule and SCHEDULE_RUNS_TOTAL overall, so a job that fires
        every five minutes can never grow the database."""
        if sid is not None:
            self.db.execute(
                "DELETE FROM schedule_runs WHERE schedule_id=? AND id NOT IN"
                " (SELECT id FROM schedule_runs WHERE schedule_id=?"
                " ORDER BY id DESC LIMIT ?)",
                (sid, sid, self.SCHEDULE_RUNS_KEPT))
        self.db.execute(
            "DELETE FROM schedule_runs WHERE id NOT IN"
            " (SELECT id FROM schedule_runs ORDER BY id DESC LIMIT ?)",
            (self.SCHEDULE_RUNS_TOTAL,))

    # ---- schedule incidents (row 41) ----

    INCIDENT_STATES = ("detected", "resolved", "closed")

    @staticmethod
    def _incident_sig(sid: int, error: str) -> str:
        """Same job + same error, with measured durations masked out.

        "timed out after 12s" and "timed out after 30s" are one incident; a
        different error is a different one. Hermes masks the same way
        (cron/incidents.py _DURATION_RE) and for the same reason: the number
        changes every run, the failure does not."""
        import hashlib
        import re as _re
        text = _re.sub(r"\s+", " ", str(error or "")).strip().lower()
        text = _re.sub(r"\b\d+(?:\.\d+)?\s*(?:ms|s|secs?|seconds?|m|mins?|"
                       r"minutes?|h|hrs?|hours?)\b", "#s", text)[:200]
        return hashlib.sha256(
            f"{sid}:{text}".encode()).hexdigest()[:12]

    @staticmethod
    def incident_type(error: str) -> str:
        """Classified from the words, `unknown` when nothing matches."""
        t = str(error or "").lower()
        for kind, needles in (
                ("rate_limit", ("429", "rate limit", "quota", "usage limit")),
                ("timeout", ("timeout", "timed out")),
                ("auth", ("401", "403", "unauthorized", "authentication")),
                ("delivery", ("delivery", "deliver", "sending")),
                ("config", ("config", "validation", "missing key")),
                ("agent", ("model", "provider", "inference"))):
            if any(n in t for n in needles):
                return kind
        return "unknown"

    def incident_open(self, sid: int, error: str) -> tuple:
        """Record or refresh the incident for this job + error.

        -> (id, is_new). A resolved incident re-opens on the same error so he
        is told again; a closed one (he acknowledged it) stays quiet, which is
        what makes acknowledging worth doing."""
        from .redact import redact
        text = str(redact(error or ""))[:500]
        sig = self._incident_sig(sid, text)
        now = time.time()
        row = self.db.execute(
            "SELECT id, state FROM schedule_incidents"
            " WHERE schedule_id=? AND sig=?", (sid, sig)).fetchone()
        if row is not None:
            reopened = row["state"] == "resolved"
            self.db.execute(
                "UPDATE schedule_incidents SET last_seen=?, count=count+1,"
                " error=?, state=CASE WHEN state='resolved' THEN 'detected'"
                " ELSE state END, closed=CASE WHEN state='resolved' THEN NULL"
                " ELSE closed END WHERE id=?",
                (now, text, row["id"]))
            self.db.commit()
            return int(row["id"]), reopened
        cur = self.db.execute(
            "INSERT INTO schedule_incidents(schedule_id, sig, state,"
            " failure_type, first_seen, last_seen, error)"
            " VALUES (?,?,'detected',?,?,?,?)",
            (sid, sig, self.incident_type(text), now, now, text))
        self.db.commit()
        return int(cur.lastrowid or 0), True

    def incident_resolve(self, sid: int) -> int:
        """A good run closes what was open for this job. Returns how many."""
        n = self.db.execute(
            "UPDATE schedule_incidents SET state='resolved', closed=?"
            " WHERE schedule_id=? AND state='detected'",
            (time.time(), sid)).rowcount
        self.db.commit()
        return int(n or 0)

    def incident_ack(self, iid: int) -> bool:
        """He has seen it: closed, and that signature stays quiet."""
        n = self.db.execute(
            "UPDATE schedule_incidents SET state='closed', acked=?"
            " WHERE id=? AND state!='closed'",
            (time.time(), iid)).rowcount
        self.db.commit()
        return bool(n)

    def incidents(self, state: str | None = "detected") -> list:
        q = "SELECT * FROM schedule_incidents"
        args: tuple = ()
        if state:
            q += " WHERE state=?"
            args = (state,)
        return self.db.execute(q + " ORDER BY last_seen DESC", args).fetchall()

    def incident_count_open(self, sid: int) -> int:
        return int(self.db.execute(
            "SELECT COUNT(*) AS n FROM schedule_incidents"
            " WHERE schedule_id=? AND state='detected'", (sid,)
        ).fetchone()["n"] or 0)

    def schedule_run_add(self, sid: int, status: str, note: str = "",
                         ms: int = 0) -> int:
        """One row per fire that is over when it is written (a skip, a
        missed slot, a reminder). ts is now. Returns the row id."""
        cur = self.db.execute(
            "INSERT INTO schedule_runs(schedule_id, ts, status, ms, note)"
            " VALUES (?,?,?,?,?)", (sid, time.time(), status, ms,
                                    (note or "")[:300]))
        self._prune_runs(sid)
        self.db.commit()
        return int(cur.lastrowid)

    def schedule_run_start(self, sid: int) -> int:
        """A fire, recorded the moment it starts, so ts is the fire time
        even when the run takes ten minutes. schedule_run_finish closes
        it; a row still 'running' after a restart is turned into
        'interrupted' by schedule_run_sweep."""
        cur = self.db.execute(
            "INSERT INTO schedule_runs(schedule_id, ts, status, ms, note)"
            " VALUES (?,?,'running',0,'')", (sid, time.time()))
        run_id = int(cur.lastrowid)
        self._prune_runs(sid)
        self.db.commit()
        return run_id

    def schedule_run_finish(self, run_id: int, status: str, note: str = "",
                            ms: int = 0) -> None:
        """Close a fire's row: whether it worked, why not, and how long
        it took."""
        if not run_id:
            return
        self.db.execute(
            "UPDATE schedule_runs SET status=?, ms=?, note=? WHERE id=?",
            (status, int(ms), (note or "")[:300], run_id))
        self.db.commit()

    def schedule_run_sweep(self) -> int:
        """A row still 'running' at boot belongs to a process that died
        mid-run: say that instead of leaving a run that never ends."""
        n = self.db.execute(
            "UPDATE schedule_runs SET status='interrupted',"
            " note='restart during the run' WHERE status='running'").rowcount
        self.db.commit()
        return n

    def schedule_runs(self, sid: int, n: int = 5) -> list:
        return [dict(r) for r in self.db.execute(
            "SELECT ts, status, ms, note FROM schedule_runs"
            " WHERE schedule_id=? ORDER BY id DESC LIMIT ?", (sid, n))]

    def schedule_set_options(self, sid: int, precheck: str = "",
                             deliver: str = "chat") -> None:
        self.db.execute(
            "UPDATE schedules SET precheck=?, deliver=? WHERE id=?",
            (precheck, deliver, sid))
        self.db.commit()

    def schedule_status(self, sid: int, status: str) -> None:
        self.db.execute("UPDATE schedules SET last_status=? WHERE id=?",
                        (status, sid))
        self.db.commit()

    def next_job_in(self, now: float, cap: float = 30.0) -> float:
        """Seconds until the nearest reminder or schedule is due; the cap
        keeps the loop responsive to jobs added while it sleeps."""
        r = self.db.execute(
            "SELECT MIN(due) AS d FROM reminders WHERE fired=0").fetchone()
        sch = self.db.execute(
            "SELECT MIN(next_due) AS d FROM schedules WHERE active=1"
        ).fetchone()
        dues = [x["d"] for x in (r, sch) if x and x["d"] is not None]
        if not dues:
            return cap
        return min(max(min(dues) - now, 0.5), cap)

    def schedules(self) -> list:
        return self.db.execute(
            "SELECT id, every_seconds, next_due, last_run_at, last_status,"
            " cron, delete_after_run, text FROM schedules "
            "WHERE active=1 ORDER BY next_due").fetchall()

    def schedules_all(self) -> list:
        """Every job, paused included, with its active flag: the view the
        management tools and the /v1/cron API need."""
        return self.db.execute(
            "SELECT id, every_seconds, next_due, last_run_at, last_status,"
            " cron, delete_after_run, text, active, creator, full_tools,"
            " precheck, deliver FROM schedules ORDER BY next_due").fetchall()

    def schedule_set_active(self, sid: int, active: bool, tz=None) -> bool:
        """Pause or resume a job. next_due is NEVER rewritten: a pause and
        its resume put back the same fire, not one shifted by how long it
        was paused (owner 12-16: "resume puts back the same next fire").
        A fire whose time passed while paused is the scheduler's business,
        exactly as after downtime: it runs late inside the catch-up grace
        and is skipped with one line past it. Overdue one-shots are
        refused by the callers (tool and API) before this."""
        row = self.db.execute(
            "SELECT next_due, active FROM schedules WHERE id=?",
            (sid,)).fetchone()
        if row is None:
            return False
        if active == bool(row["active"]):
            return True             # no state change, next_due untouched
        cur = self.db.execute(
            "UPDATE schedules SET active=? WHERE id=?",
            (1 if active else 0, sid))
        self.db.commit()
        return cur.rowcount > 0

    def schedule_mark_done(self, sid: int) -> bool:
        """He handled it: the job ends where it stands, without being
        deleted. It stays in the list (so he can still see it, resume it
        or delete it), which is what "mark it done" means for a reminder
        he has already acted on."""
        cur = self.db.execute(
            "UPDATE schedules SET active=0, last_status=? WHERE id=?",
            ("done (marked by you)", sid))
        self.db.commit()
        return cur.rowcount > 0

    def schedule_delete(self, sid: int) -> bool:
        """Remove a job entirely (unlike schedule_cancel, which pauses)."""
        cur = self.db.execute("DELETE FROM schedules WHERE id=?", (sid,))
        self.db.commit()
        return cur.rowcount > 0

    def schedule_cancel(self, sid: int) -> bool:
        """Stop a job. False when there was nothing to stop: SQLite counts a
        row the UPDATE matched even when the value did not change, so
        without the `active=1` guard an already-stopped job reported a
        cancellation that never happened (12-16)."""
        cur = self.db.execute(
            "UPDATE schedules SET active=0 WHERE id=? AND active=1", (sid,))
        self.db.commit()
        return cur.rowcount > 0

    # ---- kv (persisted telegram offset etc.) ----

    def prune(self, days: int = 365,
              out_dir: str | None = None) -> dict:
        """Z: nightly retention - history and tool output older than
        `days` go; memory, tasks, summaries stay. Orphan PDFs (no task
        row references them, older than a day) are removed. VACUUM only
        when the freelist exceeds 25% of pages."""
        cutoff = time.time() - days * 86400
        # A message is eligible only after a rolling summary checkpoint has
        # covered its row id. Otherwise it may be the sole surviving copy of
        # something said in that chat, so retention fails closed.
        old_messages = self.db.execute(
            "SELECT id, session FROM messages WHERE ts < ?", (cutoff,)
        ).fetchall()
        eligible_messages = []
        protected_sources = {int(r[0]) for r in self.db.execute(
            "SELECT source_message_id FROM memory WHERE source_message_id "
            "IS NOT NULL AND (superseded_by IS NULL OR pinned=1)")}
        uncheckpointed_ids = []
        for row in old_messages:
            mid = int(row["id"])
            if mid in protected_sources:
                continue
            summary = self.chat_summary(row["session"])
            try:
                upto = int(summary.get("upto", 0))
            except (TypeError, ValueError):
                upto = 0
            if mid <= upto:
                eligible_messages.append(mid)
            else:
                uncheckpointed_ids.append(mid)

        # A live, non-superseded fact keeps its source line, as does a fact
        # the owner pinned. The archive records the pre-archive message id,
        # so the same protection follows it through /new and later pruning.
        n_msg = 0
        for offset in range(0, len(eligible_messages), 500):
            batch = eligible_messages[offset:offset + 500]
            marks = ",".join("?" for _ in batch)
            n_msg += self.db.execute(
                f"DELETE FROM messages WHERE id IN ({marks}) AND NOT EXISTS "
                "(SELECT 1 FROM memory m WHERE "
                "m.source_message_id=messages.id AND "
                "(m.superseded_by IS NULL OR m.pinned=1))",
                batch).rowcount

        # Raw archives have a stated age limit and row cap. Current/pinned
        # fact sources are outside that quota. Everything else, including
        # legacy rows without origin ids, is eligible; pruning is oldest-first
        # and the newest unprotected rows are always retained.
        archive_filter = (
            "NOT EXISTS (SELECT 1 FROM memory m WHERE "
            "m.source_message_id=history_archive.origin_id AND "
            "(m.superseded_by IS NULL OR m.pinned=1))")
        archive_params = []
        archive_cutoff = time.time() - self.ARCHIVE_RETENTION_DAYS * 86400
        n_arc_age = self.db.execute(
            "DELETE FROM history_archive WHERE ts < ? AND " + archive_filter,
            [archive_cutoff] + archive_params).rowcount
        max_rows = max(1, int(self.ARCHIVE_MAX_UNPROTECTED_ROWS))
        overflow_ids = [int(r[0]) for r in self.db.execute(
            "SELECT id FROM history_archive WHERE " + archive_filter +
            " ORDER BY ts DESC, id DESC LIMIT -1 OFFSET ?",
            archive_params + [max_rows]).fetchall()]
        n_arc_cap = 0
        for offset in range(0, len(overflow_ids), 500):
            batch = overflow_ids[offset:offset + 500]
            marks = ",".join("?" for _ in batch)
            n_arc_cap += self.db.execute(
                f"DELETE FROM history_archive WHERE id IN ({marks})", batch
            ).rowcount
        n_arc = n_arc_age + n_arc_cap
        n_seen = self.db.execute(
            "DELETE FROM seen_messages WHERE ts < ?", (cutoff,)).rowcount
        n_audit = self.db.execute(
            "DELETE FROM audit WHERE ts < ?", (cutoff,)).rowcount
        n_runs = self.db.execute(
            "DELETE FROM schedule_runs WHERE ts < ?",
            (time.time() - self.SCHEDULE_RUNS_DAYS * 86400,)).rowcount
        self._prune_runs()
        n_trash = self._purge_trash()
        self.db.commit()
        pages = self.db.execute("PRAGMA page_count").fetchone()[0]
        free = self.db.execute("PRAGMA freelist_count").fetchone()[0]
        # VACUUM IS OPT-IN AND OFF BY DEFAULT (main 12-19). It rewrites the
        # whole database in place for the sake of free pages - on this store
        # that is tens of kilobytes - and it is the most dangerous operation
        # here for anyone else who has the file mapped. Pruning already frees
        # the pages for reuse; the freelist only costs bytes.
        vacuumed = bool(pages) and free / pages > 0.25
        if vacuumed and not self.vacuum_enabled():
            self._log_line("vacuum_skipped", why="not enabled",
                           free_pages=free, pages=pages)
            vacuumed = False
        elif vacuumed:
            _hold = self.other_holders()
            if _hold.get("others"):
                self._log_line("vacuum_skipped",
                               why="another process has the store open",
                               holders=len(_hold["others"]),
                               free_pages=free, pages=pages)
                vacuumed = False
            else:
                self.db.execute("VACUUM")
        orphans = 0
        if out_dir and os.path.isdir(out_dir):
            refs = set()
            for (fj,) in self.db.execute("SELECT files FROM tasks"):
                try:
                    refs.update(p for p in json.loads(fj or "[]")
                                if isinstance(p, str))
                except ValueError:
                    pass
            import glob
            for f in glob.glob(os.path.join(out_dir, "*.pdf")):
                try:
                    old_enough = time.time() - os.path.getmtime(f) > 86400
                    if f not in refs and old_enough:
                        os.remove(f)
                        orphans += 1
                except OSError:
                    pass
        kept_uncheckpointed = 0
        for offset in range(0, len(uncheckpointed_ids), 500):
            batch = uncheckpointed_ids[offset:offset + 500]
            marks = ",".join("?" for _ in batch)
            kept_uncheckpointed += self.db.execute(
                f"SELECT COUNT(*) FROM messages WHERE id IN ({marks})",
                batch).fetchone()[0]
        kept_fact_live = self.db.execute(
            "SELECT COUNT(*) FROM messages m WHERE m.ts < ? AND EXISTS "
            "(SELECT 1 FROM memory f WHERE f.source_message_id=m.id AND "
            "(f.superseded_by IS NULL OR f.pinned=1))",
            (cutoff,)).fetchone()[0]
        kept_fact_archive = self.db.execute(
            "SELECT COUNT(*) FROM history_archive a WHERE a.ts < ? AND EXISTS "
            "(SELECT 1 FROM memory f WHERE f.source_message_id=a.origin_id AND "
            "(f.superseded_by IS NULL OR f.pinned=1))",
            (archive_cutoff,)).fetchone()[0]
        kept_recent_archive = self.db.execute(
            "SELECT COUNT(*) FROM history_archive WHERE " + archive_filter,
            archive_params).fetchone()[0]
        result = {"messages": n_msg, "archive": n_arc, "seen": n_seen,
                  "audit": n_audit, "schedule_runs": n_runs,
                  "session_trash": n_trash, "orphan_pdfs": orphans,
                  "vacuumed": vacuumed,
                  "kept_uncheckpointed_messages": kept_uncheckpointed,
                  "kept_current_fact_sources":
                      kept_fact_live + kept_fact_archive,
                  "kept_recent_archive_rows": kept_recent_archive,
                  "archive_retention_days": self.ARCHIVE_RETENTION_DAYS,
                  "archive_max_unprotected_rows": max_rows}
        self.kv_set("last_prune_report", json.dumps(result))
        return result

    # ---- outbound delivery ledger ----
    def delivery_add(self, transport: str, kind: str, summary: str,
                     next_at: float | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO delivery(ts, transport, kind, summary, state,"
            " attempts, next_at) VALUES (?,?,?,?, 'pending', 0, ?)",
            (time.time(), transport, kind, summary[:200], next_at))
        self.db.commit()
        return int(cur.lastrowid)

    def delivery_attempt(self, did: int, error: str = "",
                         next_at: float | None = None, kind: str = "",
                         wait: float = 0.0,
                         now: float | None = None) -> int:
        """One failed attempt: the error, the moment it may be tried again,
        and the two facts that moment is derived from (kind, wait) so the
        row alone is enough to recompute it after a restart."""
        self.db.execute(
            "UPDATE delivery SET attempts = attempts + 1, error = ?,"
            " next_at = ?, error_kind = ?, wait_s = ?, last_try = ?"
            " WHERE id = ?",
            (str(error or "")[:300], next_at, str(kind or "")[:40],
             float(wait or 0.0),
             float(now if now is not None else time.time()), did))
        self.db.commit()
        row = self.db.execute("SELECT attempts FROM delivery WHERE id=?",
                              (did,)).fetchone()
        return int(row[0]) if row else 0

    def delivery_sent(self, did: int) -> None:
        self.db.execute(
            "UPDATE delivery SET state='sent', done_ts=?, error='',"
            " next_at=NULL WHERE id=?", (time.time(), did))
        self.db.commit()

    def delivery_stale(self, did: int, error: str = "") -> None:
        """Kept, not killed: an item too old to send is stale, and a stale
        row stays recoverable. Only the boot sweep may abandon it (12-16)."""
        self.db.execute(
            "UPDATE delivery SET state='stale', error=?, next_at=NULL"
            " WHERE id=?", (str(error or "")[:300], did))
        self.db.commit()

    def delivery_unconfirmed(self, did: int, error: str = "") -> None:
        """It left and nothing said it landed. Not sent, not known to have
        failed, and never retried automatically: a duplicate to a real
        person is worse than a delay (12-16)."""
        self.db.execute(
            "UPDATE delivery SET state='unconfirmed', error=?, next_at=NULL"
            " WHERE id=?", (str(error or "")[:300], did))
        self.db.commit()

    def delivery_told(self, did: int) -> None:
        """The doubt about this row has been said. Recorded, not remembered:
        a restart must not say it again (main 12-17)."""
        self.db.execute(
            "UPDATE delivery SET told_at=? WHERE id=?", (time.time(), did))
        self.db.commit()

    def delivery_untold(self, limit: int = 200) -> list:
        """Doubts he has not been told about yet, oldest first.

        A row in 'unconfirmed' says it left and nothing said it landed. If
        told_at is empty, nobody has said so out loud, and a restart is
        exactly when that is most likely to be forgotten."""
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM delivery WHERE state='unconfirmed'"
            " AND told_at IS NULL ORDER BY id LIMIT ?", (int(limit),))]


    def delivery_dup_risk(self, did: int, error: str = "",
                          attempt: int = 0) -> None:
        """Attempt `attempt` may have landed and the words were sent again.

        The state does not move: a marked row is not unconfirmed (that one is
        never sent again) and not sent (nothing proved it arrived). It is the
        same row, saying on its face which attempt is in doubt and what it
        said, so a reader can tell a timeout at attempt two from a 500 at
        attempt one. The FIRST doubt is the one recorded: a later one adds no
        information about the copy that may already be with him (12-17)."""
        try:
            n = int(attempt or 0)
        except (TypeError, ValueError):
            n = 0
        self.db.execute(
            "UPDATE delivery SET dup_risk=?, dup_error=?"
            " WHERE id=? AND dup_risk=0",
            (max(n, 1), str(error or "")[:300], did))
        self.db.commit()

    def delivery_ack(self, did: int) -> None:
        """He has seen that this one never arrived. The record stays; the
        reminder stops (12-16)."""
        self.db.execute(
            "UPDATE delivery SET state='ack', done_ts=? WHERE id=?",
            (time.time(), did))
        self.db.commit()

    def delivery_dead(self, did: int, error: str = "") -> None:
        self.db.execute(
            "UPDATE delivery SET state='dead', done_ts=?, error=?,"
            " next_at=NULL WHERE id=?",
            (time.time(), str(error or "")[:300], did))
        self.db.commit()

    def delivery_rows(self, state: str | None = None,
                      limit: int = 50) -> list:
        """What was sent, what is pending and what failed: newest first."""
        sql = "SELECT * FROM delivery"
        args: tuple = ()
        if state:
            sql += " WHERE state=?"
            args = (state,)
        sql += " ORDER BY id DESC LIMIT ?"
        return [dict(r) for r in self.db.execute(sql, args + (int(limit),))]

    def delivery_pending(self, now: float | None = None) -> list:
        """Rows still owed to him, oldest first."""
        now = time.time() if now is None else now
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM delivery WHERE state='pending' AND"
            " (next_at IS NULL OR next_at <= ?) ORDER BY id", (now,))]

    def kv_get(self, k: str, default=None):
        r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return r[0] if r else default

    def held_add(self, text: str, reply_to=None, kind: str = "") -> int:
        """Hold a message for the start of his day (quiet hours)."""
        cur = self.db.execute(
            "INSERT INTO held_messages(ts, text, reply_to, kind)"
            " VALUES (?,?,?,?)", (time.time(), text, reply_to, kind or ""))
        self.db.commit()
        return int(cur.lastrowid)

    def held_all(self) -> list:
        """Everything held, oldest first: the order he would have got it."""
        return [dict(r) for r in self.db.execute(
            "SELECT id, ts, text, reply_to, kind FROM held_messages"
            " ORDER BY id").fetchall()]

    def held_drop(self, ids) -> None:
        ids = [int(i) for i in (ids or ())]
        if not ids:
            return
        self.db.execute(
            "DELETE FROM held_messages WHERE id IN (%s)"
            % ",".join("?" * len(ids)), ids)
        self.db.commit()

    # ---- skills: one row per run, so a skill's use is durable ----

    def skill_used(self, name: str, source: str = "read",
                   ts: float | None = None) -> int:
        """One use of a skill. The curator's meta file counts uses too, but a
        file rewrite loses them and nothing else can query them; this row is
        the record that survives."""
        name = " ".join(str(name or "").split())[:80]
        if not name:
            return 0
        cur = self.db.execute(
            "INSERT INTO skill_usage(name, source, ts) VALUES (?,?,?)",
            (name, str(source or "read")[:20], ts or time.time()))
        self.db.commit()
        return int(cur.lastrowid)

    def skill_usage_rows(self, name: str = "", limit: int = 50) -> list:
        """Newest first: every use, or the uses of one skill."""
        limit = max(1, min(int(limit), 500))
        if name:
            rows = self.db.execute(
                "SELECT id, name, source, ts FROM skill_usage WHERE name=?"
                " ORDER BY id DESC LIMIT ?", (str(name), limit)).fetchall()
        else:
            rows = self.db.execute(
                "SELECT id, name, source, ts FROM skill_usage"
                " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def skill_usage_summary(self, limit: int = 20) -> list:
        """Which skills actually get used, most used first."""
        rows = self.db.execute(
            "SELECT name, COUNT(*) AS uses, MAX(ts) AS last_used"
            " FROM skill_usage GROUP BY name ORDER BY uses DESC, last_used DESC"
            " LIMIT ?", (max(1, min(int(limit), 200)),)).fetchall()
        return [dict(r) for r in rows]

    # ---- a write that fails must be visible (main 12-17) ----
    # His box went deaf for 34 minutes: a write to the live sqlite stopped
    # working, every writer was wrapped in `except Exception: pass`, and the
    # only sign was two kv ages frozen in a health line nobody was watching.
    # A store that cannot be written breaks reminders, schedules, memory and
    # replies at once, so a failed write is now a state, not a pass.
    #: called with (exc, consecutive_failures) on every failed write
    write_fail_hook = None
    #: called with no arguments when a write succeeds after a failure
    write_ok_hook = None

    def _write_failed(self, exc: BaseException) -> None:
        self._write_fails = int(getattr(self, "_write_fails", 0) or 0) + 1
        hook = getattr(self, "write_fail_hook", None)
        if hook is not None:
            try:
                hook(exc, self._write_fails)
            except Exception:       # noqa: BLE001 - a hook never breaks a write
                pass

    def _write_ok(self) -> None:
        """A write landed: the run of failures is over.

        TWO THINGS THAT ARE TRUE AND NOT OBVIOUS, both driven at runtime
        (main 12-17):

        - the run is cleared by ANY successful commit, not by the commit of
          the write that failed. A failure leaves `_write_touched` set, so the
          next commit of anything at all clears it - which is what makes a
          store that fails once and then works look healthy again.
        - a commit inside a savepoint that is later rolled back clears the run
          too. This is the one case where "cleared" does not mean the data is
          there: the counter says the store is writable again, and the row the
          caller thought it saved may have gone with the rollback. The line he
          reads is about writability, not about that row.
        """
        if not int(getattr(self, "_write_fails", 0) or 0):
            return
        self._write_fails = 0
        hook = getattr(self, "write_ok_hook", None)
        if hook is not None:
            try:
                hook()
            except Exception:       # noqa: BLE001
                pass

    def kv_set(self, k: str, v: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?,?)", (k, v))
        self.db.commit()

    def kv_del(self, k: str) -> None:
        self.db.execute("DELETE FROM kv WHERE k=?", (k,))
        self.db.commit()

    def writable(self) -> bool:
        """Can the store be WRITTEN right now, not merely read?

        Every health check this app had only ever read, which is why a box that
        could not write a single row reported healthy for half an hour while
        the bot was deaf (live 12-17). This is the probe: one tiny row, written
        and removed through the same path every other write takes."""
        try:
            self.kv_set("write_probe", str(time.time()))
            self.kv_del("write_probe")
        except Exception:           # noqa: BLE001 - the answer is the return
            return False
        return True

    #: the files whose replacement orphans this connection: the database and
    #: its two sides
    #: the database and every side a mode can create. -journal is there for
    #: the rollback modes: the check that caught a replaced file once must not
    #: go blind just because the side is called something else (12-19).
    _DB_FILES = ("", "-wal", "-shm", "-journal")

    #: how many statements of one transaction are kept for a replay. A
    #: transaction is committed every few statements in this codebase, so this
    #: is a ceiling on a runaway, not a working limit.
    PENDING_MAX = 500

    def _identities(self, path: str | None = None) -> dict:
        """The (device, inode) of the database and its two sides, now."""
        path = path or os.path.join(self.data_dir, "stick.db")
        out = {}
        for suf in self._DB_FILES:
            try:
                s = os.stat(path + suf)
                out[suf] = [s.st_dev, s.st_ino]
            except OSError:
                out[suf] = None
        return out

    def sides_moved(self) -> bool:
        """Cheap: is a file this connection opened still the file at its path?

        Three stats, no descriptor scan. A file that did not exist when the
        connection opened and appears later is not a move - SQLite creates the
        -wal on the first write - so those are adopted instead of reported.
        This is the first question on the write path, not the verdict: the
        verdict is `orphaned()`, which reads this process's descriptors.
        """
        now = self._identities()
        was = self._ids
        if was is None:
            self._ids = now
            return False
        for suf, ident in was.items():
            if ident is not None and now.get(suf) != ident:
                return True
        self._ids = now
        return False

    def orphaned(self) -> dict:
        """Is this connection still writing to the files that are on disk?

        The -wal and -shm this process is holding were removed by name while
        it was running. WHO DOES IT IS NOT NAMED HERE (main 12-17): a second
        process opening this store read-write and closing was the first
        explanation, and it was measured on the box's own interpreter (py3.12,
        sqlite 3.45.1) and locally (3.37.2) and does NOT unlink anything - the
        live connection holds the lock, and a journal-mode change is refused
        with "database is locked". So the cause is still open, and the code
        that reports this fault must not name one.

        What is certain is the effect. Live 12-17 on his box: /proc/<pid>/fd
        showed stick.db-wal (deleted), 362 KB and still being committed to
        every 20 s, while the file on disk was a new, empty one created 3
        minutes earlier. Every write this process made from then on SUCCEEDED
        and was invisible to every other process - health, the doctor, the box
        report - and was lost when the process exited. Nothing raised, so
        nothing said anything, and health reported the alive loop and the poll
        loop as stopped.

        Two readings, both from this process's own descriptors, and both are
        the same fault: a descriptor whose target ends " (deleted)" (the file
        was unlinked under it), and a descriptor whose inode is not the inode
        at its path (the file was replaced, or the path recreated).

        Returns {} when the files are the ones on disk, or {"path", "targets",
        "deleted", "replaced"} when they are not.
        """
        want = os.path.join(self.data_dir, "stick.db")
        hits, replaced = [], []
        try:
            fds = os.listdir("/proc/self/fd")
        except OSError:
            return {}
        for fd in fds:
            link = os.path.join("/proc/self/fd", fd)
            try:
                tgt = os.readlink(link)
            except OSError:
                continue
            deleted = tgt.endswith(" (deleted)")
            base = tgt[:-len(" (deleted)")] if deleted else tgt
            if base != want and not base.startswith(want + "-"):
                continue
            if deleted:
                hits.append(base)
                continue
            try:
                if os.fstat(int(fd)).st_ino != os.stat(base).st_ino:
                    replaced.append(base)
            except (OSError, ValueError):
                continue
        # A RENAMED FILE KEEPS ITS DESCRIPTOR (12-19): the loop above matches
        # descriptors whose TARGET still has the right name, so a file that was
        # renamed and replaced - mv stick.db aside, copy another into its place
        # - is invisible to it, and that is one of the two shapes the check
        # exists to catch. So when the name-matched pass finds nothing, the
        # descriptor is matched by identity instead: an open descriptor whose
        # (device, inode) is the one this connection recorded, while the path
        # now holds a different inode, is a replaced file whatever it is called.
        if not hits and not replaced and self._ids:
            for fd in fds:
                try:
                    st = os.fstat(int(fd))
                except (OSError, ValueError):
                    continue
                for suf, ident in (self._ids or {}).items():
                    if not ident or list(ident) != [st.st_dev, st.st_ino]:
                        continue
                    p = want + suf
                    try:
                        if os.stat(p).st_ino != st.st_ino:
                            replaced.append(p)
                    except OSError:
                        hits.append(p)
        if not hits and not replaced:
            return {}
        return {"path": want, "targets": sorted(set(hits + replaced)),
                "deleted": sorted(set(hits)),
                "replaced": sorted(set(replaced))}

    #: the side whose loss needs no repair: SQLite rebuilds the wal-index from
    #: the -wal, which is the file the frames are actually in
    _REBUILT_SIDE = "-shm"

    def lost_sides(self, orph: dict | None = None) -> list:
        """Which sides of the database a verdict says are lost, as suffixes.

        Read from `targets`, which is the one field every producer of a verdict
        sets. `deleted` and `replaced` say HOW a side was lost, and they are
        not always there: a caller that only knows what moved - the alive
        loop's verdict, a test's - must get the same answer as one holding the
        full scan, or the two paths disagree about the same files (#406).
        """
        orph = self.orphaned() if orph is None else (orph or {})
        path = os.path.join(self.data_dir, "stick.db")
        out = set()
        for t in (orph or {}).get("targets") or []:
            t = str(t)
            if t.endswith(" (deleted)"):
                t = t[:-len(" (deleted)")]
            if t == path or t.startswith(path + "-"):
                out.add(t[len(path):])
        return sorted(out)

    def wal_index_only(self, orph: dict | None = None) -> bool:
        """Is the only thing lost the wal-index, which SQLite rebuilds?

        A -shm removed under this connection is not a lost write: the frames
        are in the -wal, which is untouched, and the next opener recovers the
        index from them. On the box it was reported as a lost WAL all the same,
        and the price was a reopen and a replay per worker exit - a row written
        twice (12-20) and the window the crash came through (#406).
        """
        sides = self.lost_sides(orph)
        return bool(sides) and all(s == self._REBUILT_SIDE for s in sides)

    def adopt_rebuilt_wal_index(self, orph: dict | None = None) -> bool:
        """Carry on when the only side lost is a rebuilt wal-index.

        The files on disk are this connection's from here on, so they are
        adopted as its own and `sides_moved()` stops asking about a -shm that
        is already gone. True means the verdict was adopted and there is
        nothing to repair; False means a real orphan, and the caller repairs it
        exactly as before.

        THE DECISION IS ONE FUNCTION, NOT ONE PER CALLER (#406): the write path
        and the alive loop both ask here, so a verdict cannot be an orphan on
        one and nothing on the other.
        """
        if not self.wal_index_only(orph):
            return False
        self._ids = self._identities()
        self._log_line("store_wal_index_rebuilt",
                       targets=list((orph or {}).get("targets") or []),
                       sides=self.lost_sides(orph))
        return True

    def _connection_is_orphaned(self) -> dict:
        """The write-path question, cheap first: the stats decide whether the
        descriptor scan is worth running."""
        if not self.sides_moved():
            return {}
        orph = self.orphaned()
        if orph and self.adopt_rebuilt_wal_index(orph):
            return {}
        return orph

    def _note_write(self, sql, args) -> None:
        """Remember what the transaction in flight wrote, so a commit that has
        to be replayed onto the reconnected store is not lost."""
        pend = getattr(self, "_pending", None)
        if pend is None:
            return
        if len(pend) >= self.PENDING_MAX:
            self._pending_overflow = True
            return
        pend.append((str(sql), tuple(args or ())))

    def _forget_writes(self) -> None:
        self._pending = []
        self._pending_overflow = False
        self._write_touched = False

    def _reconnect_if_owed(self) -> None:
        """Reconnect first, when the last attempt failed and left a closed
        handle behind. Raises StoreOrphaned if it cannot: the caller must not
        go on to write into a handle that is not there."""
        if not getattr(self, "_reconnect_needed", False):
            return
        res = self.reopen("the reconnect after a failed one")
        if not res.get("ok"):
            err = StoreOrphaned(
                "the store could not be reconnected: "
                + (res.get("err") or "the reopen failed"))
            self._write_failed(err)
            raise err

    def _settle(self) -> None:
        """A commit is not done until the data is in the file others read.

        Called by the guarded connection after every commit, inside a `with
        db:` block or not. When the connection turns out to be orphaned it
        reconnects, replays the transaction that found it, and reads it back
        through a second, read-only connection. When it cannot, it raises
        StoreOrphaned: the caller's write did not land and must not be told
        that it did.
        """
        touched = getattr(self, "_write_touched", False)
        self._write_touched = False
        if not touched:
            return
        pending = self._pending
        overflow = self._pending_overflow
        self._pending = []
        self._pending_overflow = False
        orph = self._connection_is_orphaned()
        if not orph:
            self._write_ok()
            return
        if getattr(self, "_recovering", False):
            err = StoreOrphaned("the store's files were removed again while it "
                                "was reconnecting, so this write did not "
                                "land")
            self._write_failed(err)
            raise err
        self._recover(orph, [] if overflow else pending)
        self._write_ok()

    def _recover(self, orph: dict, pending: list) -> dict:
        """Reconnect, replay what the lost transaction wrote, and say what
        happened. Raises StoreOrphaned when the write could not be made to
        land."""
        if getattr(self, "_recovering", False):
            return {}
        self._recovering = True
        try:
            res = self.reopen("its files were replaced under it")
            if not res.get("ok"):
                err = StoreOrphaned(
                    "the store could not be reconnected to the files on disk, "
                    "so this write did not land: "
                    + (res.get("err") or "the reopen failed"))
                self._write_failed(err)
                raise err
            if pending:
                self._replay(pending)
            return res
        finally:
            self._recovering = False

    #: the one INSERT shape the replay can check before running: an explicit
    #: column list and a plain VALUES list. Anything else (a subquery, a
    #: SELECT form) replays as it always did.
    _SIMPLE_INSERT = re.compile(
        r"^\s*INSERT(?:\s+OR\s+(?:REPLACE|IGNORE))?\s+INTO\s+"
        r"([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*VALUES\s*"
        r"\(([^)]*)\)\s*;?\s*$", re.I)

    def _already_landed(self, sql: str, args) -> bool:
        """Whether this INSERT's row is already in the store.

        A REPLAYED WRITE THAT ALREADY LANDED IS WRITTEN TWICE (main 12-20).
        The replay exists for a transaction that went into a connection whose
        files had moved: those writes are invisible and would be lost. But a
        connection can be reported orphaned while its write DID land - the
        -shm is unlinked and the data is in an intact -wal, or sqlite
        checkpoints the -wal into the database when the old connection closes
        before the replay runs. Replaying then inserts the same row a second
        time, with the same timestamp and the same values, and the record says
        a document reached him twice when it reached him once (the red on
        tests/test_e2e.py::test_delegate_worker_file_delivery: two rows, one
        send, one timestamp).

        Only an INSERT can double a row this way - UPDATE and DELETE are
        idempotent - and only the plain shape can be asked about without
        guessing, so that is the shape checked. A row already there means the
        write landed, and the replay skips it.
        """
        m = self._SIMPLE_INSERT.match(str(sql or ""))
        if not m:
            return False
        table, cols, marks = m.group(1), m.group(2), m.group(3)
        col_names = [c.strip() for c in cols.split(",") if c.strip()]
        n_marks = marks.count("?")
        args = tuple(args or ())
        # a caller may hand sqlite the parameters as one tuple
        # (execute(sql, (a, b))) or as separate arguments (execute(sql, a, b)),
        # and _note_write keeps whichever it was handed
        if len(args) == 1 and isinstance(args[0], (tuple, list)):
            args = tuple(args[0])
        if not col_names or n_marks != len(col_names) or len(args) != n_marks:
            return False
        where = " AND ".join(f"{c} IS ?" for c in col_names)
        # ASKED THROUGH A CONNECTION OF ITS OWN, not self.db: the reconnected
        # connection can be reading a snapshot taken before the old one closed
        # and checkpointed, so the row another process can already see is not
        # in its view yet - the check would answer "not there" about a write
        # that landed, which is the duplication this exists to stop.
        path = os.path.join(self.data_dir, "stick.db")
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                                  timeout=2.0)
            try:
                row = con.execute(
                    f"SELECT 1 FROM {table} WHERE {where} LIMIT 1",
                    args).fetchone()
            finally:
                con.close()
        except sqlite3.Error:
            return False            # cannot ask: replay it as before
        return row is not None

    def _replay(self, pending: list) -> None:
        """Write the lost transaction again, onto the connection that is on
        the files now, and prove another process can read it.

        The read-back is the point: this whole failure is a write that the
        connection could make and nobody else could see, so a replay that only
        the replaying connection can see is the same fault with more steps.

        A write that is already there is not replayed (_already_landed): the
        reconnect is what proves where the files are, not that the transaction
        was lost.
        """
        try:
            for sql, args in pending:
                if self._already_landed(sql, args):
                    self._log_line("store_replay_skipped", sql=str(sql)[:60])
                    continue
                self.db.execute(sql, *args)
            self.db.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?,?)",
                            ("store_reopen_probe", str(time.time())))
            self.db.commit()
        except Exception as e:      # noqa: BLE001 - said, then raised
            err = StoreOrphaned(
                "the store reconnected but the write could not be replayed: "
                f"{type(e).__name__}: {e}")
            self._write_failed(err)
            raise err
        path = os.path.join(self.data_dir, "stick.db")
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                                  timeout=2.0)
            try:
                row = con.execute("SELECT v FROM kv WHERE "
                                  "k='store_reopen_probe'").fetchone()
            finally:
                con.close()
        except sqlite3.Error as e:
            err = StoreOrphaned(
                "the store reconnected and another process still cannot read "
                f"what it wrote: {type(e).__name__}: {e}")
            self._write_failed(err)
            raise err
        if row is None:
            err = StoreOrphaned(
                "the store reconnected and the write is not in the file "
                "another process reads")
            self._write_failed(err)
            raise err

    def _keep_orphaned_wal(self) -> dict:
        """Copy the bytes of the WAL nobody can see into a file a person can.

        The frames in it are writes this process committed and no other
        process ever saw. They cannot be replayed automatically - the database
        they belong to may have moved on - so they are kept under
        data/orphans/, named in the log and named in the record. What cannot be
        recovered is still findable, which is the difference between lost and
        thrown away.

        THE LIMIT, STATED RATHER THAN DISCOVERED LATER (12-18): this reads the
        bytes through the descriptor the process still holds on the unlinked
        file, so it can only keep what that descriptor can still reach. If
        SQLite has already closed the -wal (a connection that errored out, a
        mode change), there is nothing to read and nothing is kept - the
        frames are unreachable from here and no later step can bring them
        back. Frames already checkpointed into stick.db are in the database
        and were never at risk; only what was in the WAL is.
        """
        # ZERO BYTES IS THREE DIFFERENT FACTS (main 12-18): the WAL held
        # nothing, the keep ran and could not write, or the frames were there
        # and this process can no longer reach them. One value for three
        # states cannot tell a healthy empty case from a loss, which is the
        # shape of every silent failure this night produced. `why` says which.
        out = {"path": "", "bytes": 0, "why": "unreachable", "words": ""}
        src = self._orphan_wal_fd()
        if not src:
            out["words"] = ("frames may have been there and this process can "
                            "no longer reach them")
            return out
        try:
            with open(src, "rb") as fh:
                blob = fh.read()
        except OSError as e:
            out["why"] = "failed"
            out["words"] = ("the WAL could not be read back: "
                            f"{type(e).__name__}: {e}")[:200]
            return out
        if not blob:
            out["why"] = "empty"
            out["words"] = "nothing to keep, the WAL was empty"
            return out
        d = os.path.join(self.data_dir, "orphans")
        try:
            os.makedirs(d, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            path = os.path.join(d, f"stick.db-wal.{stamp}-{os.getpid()}")
            tmp = path + ".part"
            with open(tmp, "wb") as fh:
                fh.write(blob)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except OSError as e:
            out["why"] = "failed"
            out["words"] = ("the bytes were there and could not be written "
                            f"beside the store: {type(e).__name__}: {e}")[:200]
            return out
        out.update(path=path, bytes=len(blob), why="kept",
                   words=f"kept {len(blob)} bytes that were never checkpointed")
        # THE KEEP ANNOUNCES ITSELF, IN THE SAME STEP (12-19). On the box an
        # orphan file was created at 20:14:07 and nothing anywhere said so: no
        # store_orphaned, no store_orphan_recorded, store_orphan_last never
        # moved. Whatever killed that process between the copy and the record,
        # the lesson is the same - the announcement cannot be a later step that
        # something else has to survive to reach. So the record is written
        # beside the file, by the code that wrote the file, before it returns.
        out["sidecar"] = self._orphan_sidecar(path, out)
        return out

    def _orphan_sidecar(self, path: str, out: dict) -> str:
        """One small JSON file next to the kept WAL: what it is, when, by
        which process, and how many bytes.

        Written before the reconnect, so an orphan can never exist without a
        record of itself. Returns its path, or "" if even that could not be
        written (which health then reports as an orphan with no record).
        """
        side = path + ".json"
        rec = {"ts": round(time.time(), 3),
               "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "pid": os.getpid(),
               "bytes": int(out.get("bytes") or 0),
               "why": out.get("why") or "",
               "wal": path,
               "data_dir": self.data_dir}
        try:
            tmp = side + ".part"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(rec, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, side)
        except OSError:
            return ""
        return side

    def _orphan_wal_fd(self) -> str:
        """The descriptor this process still holds on the unlinked -wal.

        "" when it holds none, which is its own answer: the frames are then
        out of reach, not absent.
        """
        want = os.path.join(self.data_dir, "stick.db") + "-wal"
        try:
            fds = os.listdir("/proc/self/fd")
        except OSError:
            return ""
        for fd in fds:
            try:
                tgt = os.readlink(os.path.join("/proc/self/fd", fd))
            except OSError:
                continue
            if tgt.endswith(" (deleted)") \
                    and tgt[:-len(" (deleted)")] == want:
                return os.path.join("/proc/self/fd", fd)
        return ""

    def _record_incident(self, orph: dict, kept: dict, ok: bool) -> None:
        """One record of the incident, where health and the doctor can read
        it: when, what was orphaned, what was kept, whether it reconnected."""
        rec = {"ts": round(time.time(), 3),
               "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "targets": list((orph or {}).get("targets") or []),
               "kept": kept or {}, "reopened": bool(ok),
               "pid": os.getpid()}
        try:
            self.kv_set("store_orphan_last", json.dumps(rec))
        except Exception:           # noqa: BLE001 - the log line still lands
            pass
        try:
            self._log_line("store_orphan_recorded",
                           targets=rec["targets"],
                           kept_bytes=(kept or {}).get("bytes") or 0,
                           kept_path=(kept or {}).get("path") or "",
                           kept_why=(kept or {}).get("why") or "",
                           kept_words=(kept or {}).get("words") or "",
                           reopened=bool(ok))
        except Exception:           # noqa: BLE001
            pass

    def reopen(self, why: str = "") -> dict:
        """Reconnect, with the recovery flag held for the whole of it.

        THE FLAG IS WHAT STOPS THE NESTING (12-18). The loop's path calls this
        directly, so the incident was written with no recovery in flight; a
        re-unlink inside that write sent the commit back through the settle
        path and into another reopen, one nesting per re-unlink. Unreachable at
        the box's 25 minute rhythm, reachable by anything that unlinks in a
        tight loop, and this box has found two tight loops tonight.
        """
        was = getattr(self, "_recovering", False)
        self._recovering = True
        try:
            return self._reopen(why)
        finally:
            self._recovering = was

    def _reopen(self, why: str = "") -> dict:
        """Close this connection and open the files that are actually there.

        The old handle is on an inode nobody else can see, so its writes are
        invisible and will be lost; there is no repair except reconnecting by
        path. Before it is closed, the bytes of the WAL it holds are copied to
        data/orphans/ - they are the only copy of what was written since the
        last checkpoint - and the whole event is recorded, so the next
        occurrence is named rather than inferred (main 12-17: a silent
        reconnect would still cost a night).
        """
        path = os.path.join(self.data_dir, "stick.db")
        out = {"ok": False, "why": str(why)[:120], "kept": {}}
        orph = self.orphaned()
        if orph:
            # the fault itself, in its own line, before anything is repaired:
            # what was orphaned, and which way it was orphaned
            self._log_line("store_orphaned", why=out["why"],
                           targets=orph.get("targets") or [],
                           deleted=orph.get("deleted") or [],
                           replaced=orph.get("replaced") or [])
        try:
            out["kept"] = self._keep_orphaned_wal()
        except Exception:           # noqa: BLE001 - keeping is best effort
            out["kept"] = {}
        old = getattr(self, "db", None)
        try:
            if old is not None:
                # closed BEFORE the new connection, and it has to be in this
                # order: two connections to the same database file with
                # different WALs is the state that produces "disk I/O error"
                # on the new one (measured here 12-18). What a failed connect
                # must not do is leave this store pointing at a closed handle
                # with nothing to retry - that is `_reconnect_needed`, below.
                old.close()
        except Exception:           # noqa: BLE001
            pass
        try:
            raw = sqlite3.connect(path, check_same_thread=False)
            raw.row_factory = sqlite3.Row
            try:
                raw.execute("PRAGMA journal_mode="
                            + wanted_journal_mode(self.data_dir))
                raw.execute("PRAGMA busy_timeout=3000")
                raw.execute(
                    f"PRAGMA wal_autocheckpoint={WAL_AUTOCHECKPOINT_PAGES}")
            except sqlite3.Error:
                pass
            self.db = _GuardedDB(raw, self)
            self._ids = self._identities()
            out["ok"] = True
        except sqlite3.Error as e:
            # the old handle is left in place: a broken store is better than
            # no store, and the caller has the error to say out loud
            out["err"] = f"{type(e).__name__}: {e}"[:160]
        # A FAILED RECONNECT IS AN OWED RECONNECT, NOT A DEAD END (12-18):
        # the old handle is closed by now, so self.db points at a closed
        # connection. Without this flag every later write raised "Cannot
        # operate on a closed database", the settle path never ran again, and
        # nothing retried until a restart. The flag makes the next use of the
        # connection try again first.
        self._reconnect_needed = not out["ok"]
        self._log_line("store_reopened", ok=out["ok"], why=out["why"],
                       kept_bytes=(out["kept"] or {}).get("bytes") or 0,
                       kept_why=(out["kept"] or {}).get("why") or "",
                       **({"err": out["err"]} if out.get("err") else {}))
        self._record_incident(orph, out["kept"], out["ok"])
        return out

    def search_cache_get(self, qkey: str, ttl: float) -> str:
        r = self.db.execute("SELECT ts, body FROM search_cache"
                            " WHERE qkey=?", (qkey,)).fetchone()
        if not r or time.time() - r["ts"] > ttl:
            return ""
        return r["body"]

    def search_cache_set(self, qkey: str, body: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO search_cache(qkey, ts, body)"
            " VALUES (?,?,?)", (qkey, time.time(), body))
        # bound the table: drop stale rows past 10x the TTL window
        self.db.execute("DELETE FROM search_cache WHERE ts < ?",
                        (time.time() - 7 * 24 * 3600,))
        self.db.commit()

    # ---- history search (owner's own past messages) ----

    # ---- rolling chat summary (one chat forever) ----

    @staticmethod
    def _sum_key(session: str) -> str:
        return "chat_summary" if session == "chat" else f"chat_summary:{session}"

    def chat_summary(self, session: str = "chat") -> dict:
        try:
            d = json.loads(self.kv_get(self._sum_key(session), "{}"))
            return d if isinstance(d, dict) else {}
        except ValueError:
            return {}

    def _sum_version(self, session, text, upto_id, kind="roll") -> None:
        """Every summary is kept as its own row, so one bad roll can be
        undone and the live row is never the only copy."""
        self.db.execute(
            "INSERT INTO summary_versions(session, text, upto, ts, kind) "
            "VALUES (?,?,?,?,?)", (session, text, int(upto_id),
                                   time.time(), kind))
        self.db.execute(
            "DELETE FROM summary_versions WHERE session=? AND id NOT IN "
            "(SELECT id FROM summary_versions WHERE session=? "
            "ORDER BY id DESC LIMIT 200)", (session, session))
        self.db.commit()

    def summary_versions(self, session: str = "chat", limit: int = 20) -> list:
        return [dict(r) for r in self.db.execute(
            "SELECT id, upto, ts, kind, length(text) AS chars FROM "
            "summary_versions WHERE session=? ORDER BY id DESC LIMIT ?",
            (session, limit)).fetchall()]

    def summary_restore(self, version_id: int, session: str = "chat") -> bool:
        r = self.db.execute(
            "SELECT text, upto FROM summary_versions WHERE id=? AND "
            "session=?", (int(version_id), session)).fetchone()
        if not r:
            return False
        self.chat_summary_set(r["text"], r["upto"], session, kind="restore")
        return True

    def chat_summary_set(self, text: str, upto_id: int,
                         session: str = "chat", kind: str = "roll") -> None:
        # a rolled summary is derived chat text: redact at write time so
        # a secret mentioned once never sits in plaintext in every
        # summary_versions row (dogfood 12-08 M3); boundary tags and
        # label brackets are escaped too (dogfood F5)
        text = neutralize_boundaries(self.redact_text(text))
        self.kv_set(self._sum_key(session), json.dumps(
            {"text": text, "upto": int(upto_id), "ts": time.time()}))
        self._sum_version(session, text, upto_id, kind)
        if session != "chat":
            return          # side chats stay out of the main recall log
        try:
            log = json.loads(self.kv_get("chat_summary_log", "[]"))
        except ValueError:
            log = []
        log.append({"ts": time.time(), "text": text})
        self.kv_set("chat_summary_log", json.dumps(log[-80:]))

    def chat_summary_reset(self, session: str = "chat",
                           drop_versions: bool = False) -> None:
        """Forget this chat's live summary. drop_versions also drops its
        saved versions, so a wiped chat has no summary left to list or
        restore; a caller that keeps the thread keeps them."""
        self.kv_set(self._sum_key(session), "{}")
        if not drop_versions:
            return
        self.db.execute("DELETE FROM summary_versions WHERE session=?",
                        (session,))
        self.db.commit()

    # ---- side chats: separate threads, own messages and own summary ----

    SIDE_PRE = "side:"

    def _side_all(self) -> dict:
        try:
            d = json.loads(self.kv_get("side_threads", "{}"))
            return d if isinstance(d, dict) else {}
        except ValueError:
            return {}

    _TITLE_RANK = {"derived": 0, "llm": 1, "user": 2}

    def side_create(self, title: str = "") -> dict:
        import secrets
        d = self._side_all()
        sid = "s" + secrets.token_hex(5)
        t = " ".join(str(title or "").split())[:80]
        d[sid] = {"title": t or "New chat", "created": time.time(),
                  "source": "user" if t else "derived", "placeholder": not t}
        self.kv_set("side_threads", json.dumps(d))
        return {"id": sid, "title": d[sid]["title"],
                "title_source": d[sid]["source"], "created": d[sid]["created"]}

    @staticmethod
    def derive_title(text: str) -> str:
        """First line of the owner's message, without @file refs and
        attached-context footers, at most 48 chars."""
        import re as _re
        t = _re.sub(r"(?is)\n?\s*(\[|---)\s*(attached|attachment|file|context)"
                    r"[^\n]*.*$", "", text or "")
        t = _re.sub(r"(?<!\w)@\S+", " ", t)
        t = " ".join(t.split())
        if len(t) > 48:
            t = t[:48].rsplit(" ", 1)[0] if " " in t[:48] and len(
                t[:48].rsplit(" ", 1)[0]) >= 20 else t[:48]
        return t.rstrip(" ,.;:-")

    def side_set_title(self, sid: str, title: str, source: str,
                       force: bool = False) -> bool:
        """derived < llm < user: a lower source never replaces a higher
        one. Returns whether the title changed."""
        d = self._side_all()
        m = d.get(sid)
        t = " ".join(str(title or "").split())[:80]
        if m is None or not t or source not in self._TITLE_RANK:
            return False
        cur = m.get("source", "derived")
        if (m.get("placeholder") or force) and source == "derived":
            pass
        elif self._TITLE_RANK[source] < self._TITLE_RANK.get(cur, 0) or (
                source == "derived" and not m.get("placeholder")):
            return False
        m["title"], m["source"], m["placeholder"] = t, source, False
        self.kv_set("side_threads", json.dumps(d))
        return True

    def side_exists(self, sid: str) -> bool:
        return sid in self._side_all()

    SIDE_MAX = 500          # threads kept; past it, create is refused

    def _side_stats(self) -> dict:
        return {r[0][len(self.SIDE_PRE):]: (r[1], r[2]) for r in
                self.db.execute(
                    "SELECT session, COUNT(*), MAX(ts) FROM messages "
                    "WHERE session LIKE 'side:%' GROUP BY session")}

    def side_page(self, limit: int = 50, before: str = "",
                  q: str = "") -> dict:
        """Threads newest activity first, one page. `before` is the
        next_before of the previous page; `q` filters titles."""
        stats = self._side_stats()
        rows = []
        for sid, m in self._side_all().items():
            n, last = stats.get(sid, (0, None))
            rows.append({"id": sid, "title": m.get("title", ""),
                         "title_source": m.get("source", "derived"),
                         "created": m.get("created", 0),
                         "updated": last or m.get("created", 0),
                         "message_count": n})
        ql = " ".join((q or "").lower().split())
        if ql:
            rows = [r for r in rows if ql in r["title"].lower()]
        rows.sort(key=lambda r: (-r["updated"], r["id"]))
        total = len(rows)
        if before:
            try:
                bu, _, bid = before.partition(":")
                key = (-float(bu), bid)
                rows = [r for r in rows if (-r["updated"], r["id"]) > key]
            except ValueError:
                pass
        page = rows[:max(1, int(limit))]
        nxt = None
        if len(rows) > len(page):
            nxt = f"{page[-1]['updated']!r}:{page[-1]['id']}"
        return {"threads": page, "next_before": nxt, "total": total}

    def side_list(self) -> list:
        return self.side_page(limit=10 ** 6)["threads"]

    def side_cleanup(self, min_age: float = 600.0) -> list:
        """Delete threads with no messages that are older than min_age
        seconds. Returns the removed ids."""
        stats = self._side_stats()
        now = time.time()
        gone = [sid for sid, m in self._side_all().items()
                if sid not in stats
                and now - float(m.get("created", 0)) > min_age]
        for sid in gone:
            self.side_delete(sid)
        return gone

    def side_rename(self, sid: str, title: str) -> dict | None:
        if sid not in self._side_all():
            return None
        t = " ".join(str(title or "").split())[:80]
        if not t:
            raise ValueError("missing title")
        self.side_set_title(sid, t, "user")
        return {"id": sid, "title": t, "title_source": "user"}

    def side_delete(self, sid: str) -> bool:
        d = self._side_all()
        if sid not in d:
            return False
        del d[sid]
        self.kv_set("side_threads", json.dumps(d))
        self.db.execute("DELETE FROM messages WHERE session=?",
                        (self.SIDE_PRE + sid,))
        self.db.execute("DELETE FROM kv WHERE k=?",
                        (self._sum_key(self.SIDE_PRE + sid),))
        # the summary is kept in kv and in its own version rows; the versions
        # hold the same text, so a delete that skipped them kept the chat
        self.db.execute("DELETE FROM summary_versions WHERE session=?",
                        (self.SIDE_PRE + sid,))
        self.db.commit()
        return True

    def side_messages(self, sid: str, limit: int = 100) -> list:
        rows = self.db.execute(
            "SELECT role, content, ts FROM (SELECT * FROM messages WHERE "
            "session=? AND role IN ('user','assistant') ORDER BY id DESC "
            "LIMIT ?) ORDER BY id", (self.SIDE_PRE + sid, limit)).fetchall()
        return [{"role": r[0], "text": r[1], "ts": r[2]} for r in rows]

    def side_auto_title(self, sid: str, text: str) -> None:
        t = self.derive_title(text)
        if t:
            self.side_set_title(sid, t, "derived")

    def chat_last(self, session: str = "chat") -> tuple | None:
        """(id, ts) of the newest row in a chat, or None when it is empty."""
        r = self.db.execute(
            "SELECT id, ts FROM messages WHERE session=? ORDER BY id DESC "
            "LIMIT 1", (session,)).fetchone()
        return (int(r[0]), float(r[1])) if r else None

    def chat_rows_after(self, upto_id: int, session: str = "chat") -> list:
        return self.db.execute(
            "SELECT id, role, content FROM messages WHERE session=? "
            "AND id>? ORDER BY id", (session, int(upto_id))).fetchall()

    def chat_row(self, row_id, session: str = "chat") -> dict | None:
        """One stored message by id, exactly as it was written.

        The record, not a reading of it: nothing on this path regenerates
        text, so a caller paging a turn back gets the turn. None for an id
        that is not a message in this session, which is what keeps a miss a
        miss instead of a near miss."""
        try:
            rid = int(row_id)
        except (TypeError, ValueError):
            return None
        if rid <= 0:
            return None
        r = self.db.execute(
            "SELECT id, role, content, ts FROM messages WHERE session=? "
            "AND id=?", (session, rid)).fetchone()
        return dict(r) if r else None

    def history_row_for_ask(self, text: str):
        """The live row of the message just written for this ask, by its
        newest verbatim match: the id a history search excludes (#341).
        None when there is no ask or it was not stored, so the caller can
        say it has no id rather than guess one."""
        want = " ".join(str(text or "").split())
        if not want:
            return None
        r = self.db.execute(
            "SELECT id FROM messages WHERE session='chat' AND role='user' "
            "AND content=? ORDER BY id DESC LIMIT 1", (want,)).fetchone()
        return int(r["id"]) if r else None

    @staticmethod
    def history_words(query: str) -> list:
        """The words `history_search` will look for, for the sentence that
        names them: one definition, two readers (#341)."""
        return history_search_words(query)

    def history_search(self, query: str, limit: int = 6,
                       days: int = 365, *, include_metadata: bool = False,
                       archived_only: bool = False,
                       exclude: str = "", exclude_id=None,
                       excerpt: bool = False) -> list:
        """Search live/archive chat and summary notes through one policy.

        `include_metadata` adds source/session/role/timestamp fields while
        preserving the same match, age, excerpt and redaction rules.
        `archived_only` narrows message rows for the archive command; summary
        notes remain part of the search in either mode.
        `exclude_id` is the live row of the ask this search answers, and
        `exclude` its text for a caller that has no id: the message that
        prompted the search is never one of its own results (#341). The id is
        the exact form - the text matches an older verbatim repeat too.

        `excerpt` is for the reader that puts these lines in front of the
        model as evidence rather than showing him his own history: each one
        is named a past conversation excerpt with its authorship unverified
        (#294 review). `role=user` is an attribution field, not proof of who
        typed the row - an import can set it, and neither table keeps a
        verified sender binding - so the line says what it is worth instead
        of implying whose it is. The default output, the escaping and the
        metadata form are unchanged.
        """
        # THE QUESTION'S FRAME IS NOT A WORD HE SAID (#157, 12-19). This
        # clause ANDed the first four words of the question, so "what did I
        # say about the plumber" required all four of them and the row that
        # carries "plumber" could not match - the tool told him he had never
        # said it. The frame is dropped before the match, and what is left is
        # ranked by how many of its words a row carries, so one word a row
        # does not have no longer hides the words it does. The cap is applied
        # after the frame is gone, or a subject at the end of a question is
        # the first thing the cap throws away.
        #
        # THE QUESTION THAT PROMPTED THE SEARCH IS NOT A HIT (#341, 12-20).
        # Matching any one word made the search find something for a question
        # whose subject he never mentioned: "boat insurance premium" came
        # back with "what did I say about the boat" - the question that asked
        # for the search - in the same framing as a hit, and nothing said the
        # other two words appear nowhere. The relevance rule is: a row is a
        # hit when it carries at least one of the words searched, unless it
        # is an ask that carries nothing the query did not - the question
        # coming back, not an answer to it. A hit that carries only some of
        # the words is named as such by the tool (#341's other half).
        content = history_search_words(query)
        if not content:
            return []
        wanted = set(content)

        def esc(w):  # LIKE escaping with "!" so no backslash games
            return w.replace("!", "!!").replace("%", "!%").replace(
                "_", "!_")

        like = "content LIKE ? ESCAPE '!'"
        clause = " OR ".join(like for _ in content)
        score = " + ".join(f"({like})" for _ in content)
        cutoff = time.time() - days * 86400
        params = ([f"%{esc(w)}%" for w in content]        # the rank
                  + [f"%{esc(w)}%" for w in content]      # the filter
                  + [cutoff, limit])
        # NOTHING SAID IN A SIDE CHAT ENTERS THE MAIN CHAT'S HISTORY SEARCH
        # (main 12-17; docs/APP_INTERFACE.md, "Side chats": "Nothing said in
        # a side chat enters the main chat's context, summary, history search
        # or /v1/history"). A side thread is its own room with its own
        # messages and summary, and recall is shared through long-term
        # memory, not by handing the main chat another thread's raw text.
        # 8df15053 widened this to 'side:%' for a day, to stop a "nothing
        # remembered" about a side message; that cost is real but it breaks
        # the documented contract, so the contract wins and the recall path
        # for a side thread is the thread itself.
        live_own = "session='chat'"
        # an archive batch carries the name it was filed under, which is
        # "chat" or a name he gave a resumable session, so the archive is
        # kept except for a group's thread rather than matched by prefix -
        # and except a side thread's, for the same reason as above.
        # an edited message's old wording (row 143) is not his words any more
        arch_own = ("session NOT LIKE 'group:%' AND session NOT LIKE 'side:%'"
                    " AND session NOT LIKE 'edited:%'")
        if archived_only:
            message_rows = (
                "SELECT 'archive' AS source, id, session, role, content, ts "
                f"FROM history_archive WHERE {arch_own}")
        else:
            message_rows = (
                "SELECT 'live' AS source, id, session, role, content, ts "
                f"FROM messages WHERE {live_own} UNION ALL "
                "SELECT 'archive' AS source, id, session, role, content, ts "
                f"FROM history_archive WHERE {arch_own}")
        # The SQL keeps rows that carry any one word; the rule above is
        # applied below, so the fetch is wider than the answer it has to
        # fill - a page of candidates that the rule then narrows.
        rows = self.db.execute(
            f"SELECT source, id, session, role, content, ts, ({score}) AS hits "
            f"FROM ({message_rows}) "
            f"WHERE ({clause}) AND ts >= ? "
            f"ORDER BY hits DESC, ts DESC LIMIT ?",
            params[:-1] + [max(1, int(limit)) * 4]).fetchall()
        out = []
        kept = 0
        for r in rows:
            if kept >= limit:
                break
            day = _ds.owner_str(r["ts"], "%Y-%m-%d")
            text = r["content"] if isinstance(r["content"], str) else ""
            # THE QUESTION THAT PROMPTED THE SEARCH IS NOT AN ANSWER (#341).
            # An ask that carries every one of its words from the query adds
            # nothing he did not just say, and as the newest match it was
            # ranking above the row the question is about. A statement is not
            # held to this: "100% sure about this" is the row he wants even
            # though every word in it came from the query.
            if not (_search_words(text) - wanted) and _is_ask(text):
                continue
            # THE ASK ITSELF IS NOT A RESULT (#341). A question carrying the
            # whole ask - "what did I say about the boat insurance premium" -
            # carries words the query did not, so the rule above keeps it; it
            # is still the question, handed back as evidence.
            if exclude_id is not None and r["source"] == "live":
                if int(r["id"]) == int(exclude_id):
                    continue
            elif exclude and (" ".join(text.split()).casefold()
                              == " ".join(exclude.split()).casefold()):
                continue
            kept += 1
            quote = neutralize_boundaries(self.redact_text(text[:300]))
            if include_metadata:
                out.append({"source": ("archived conversation"
                                        if r["source"] == "archive"
                                        else "live conversation"),
                            "session": str(r["session"]),
                            "role": str(r["role"]),
                            "ts": float(r["ts"]), "quote": quote})
            else:
                # A LIVE ROW CARRIES ITS ID (row 1): the id is what opens the
                # message word for word with history_search ids=[...], and
                # only a live row has one that resolves - the archive is a
                # separate table with its own ids.
                tag = f" #{int(r['id'])}" if r["source"] == "live" else ""
                body = f"[{day}] {r['role']}{tag}: " + quote
                # HIS OWN CHAT HAS ONE LABEL ON EVERY PATH (#294 follow-up):
                # `excerpt` is kept for its callers but no longer changes what
                # the line is called; a chat row was never external content
                out.append(_label_for(_PAST_CHAT) + body)
        # The rolling summaries outlive the raw messages: search them too,
        # words in any order, best match first. These logs belong to `chat`.
        try:
            log = json.loads(self.kv_get("chat_summary_log", "[]"))
        except ValueError:
            log = []
        low = [w.lower() for w in content]
        scored = []
        for e in log:
            t = str(e.get("text", ""))
            n = sum(1 for w in low if w in t.lower())
            if n:
                scored.append((n, e.get("ts", 0), t))
        for n, ts, t in sorted(scored, reverse=True)[:3]:
            day = _ds.owner_str(ts, "%Y-%m-%d")
            quote = self.redact_text(t[:600])
            if include_metadata:
                out.append({"source": "archived note", "session": "chat",
                            "role": "note", "ts": float(ts or 0),
                            "quote": quote})
            else:
                out.append(_label_for(_PAST_CHAT) + f"[summary {day}] "
                           + quote)
        return out[:limit + 3]


    @staticmethod
    def redact_text(text: str) -> str:
        """Read-time scrub: a secret typed once in chat must never come
        back raw through history recall (security survey 11). Lazy
        import: store is low-level and redact pulls the secrets registry
        at call time."""
        try:
            from . import redact as _r
            return _r.redact(text)
        except Exception:
            return text

    # ---- commitments ledger: promises made, due dates, done or not ----

    COMMIT_STATUS = ("open", "done", "cancelled")
    MAX_COMMIT_TEXT = 300

    def commitment_add(self, text: str, due: float | None = None,
                       source_message_id: int | None = None,
                       origin: str = "chat") -> dict:
        text = " ".join(str(text or "").split())
        if not text:
            raise ValueError("empty text")
        text = text[:self.MAX_COMMIT_TEXT]
        if due is not None:
            due = float(due)
            if due != due or due in (float("inf"), float("-inf")):
                raise ValueError("bad due")
        dup = self.db.execute(
            "SELECT id FROM commitments WHERE status='open' AND "
            "lower(text)=lower(?)", (text,)).fetchone()
        if dup:                       # the same promise is one row
            return self.commitment_get(dup["id"])
        cur = self.db.execute(
            "INSERT INTO commitments(text, due, source_message_id, status,"
            " created_at, origin) VALUES (?,?,?,'open',?,?)",
            (text, due, source_message_id, time.time(), origin))
        self.db.commit()
        return self.commitment_get(cur.lastrowid)

    # ---- decisions (VISION rule 44) ----

    def decision_add(self, decision: str, why: str = "",
                     source_message_id: int | None = None,
                     task_id: int | None = None, origin: str = "chat",
                     about: str = "") -> int:
        """Record a decision he made. A live decision on the same subject is
        superseded by this one and kept. The same decision on the same
        subject twice is one row."""
        decision = " ".join(str(decision or "").split())[:400]
        if not decision:
            raise ValueError("empty decision")
        why = " ".join(str(why or "").split())[:400]
        about = " ".join(str(about or "").lower().split())[:80]
        decision = self.redact_text(decision)
        why = self.redact_text(why) if why else ""
        if about:
            same = self.db.execute(
                "SELECT id FROM decisions WHERE about=? AND superseded_by IS "
                "NULL AND lower(decision)=lower(?)", (about, decision)
            ).fetchone()
            if same:
                return int(same[0])
        cur = self.db.execute(
            "INSERT INTO decisions(decision, why, about, made_at, "
            "source_message_id, task_id, origin) VALUES (?,?,?,?,?,?,?)",
            (decision, why or None, about or None, time.time(),
             source_message_id, task_id, origin))
        new_id = int(cur.lastrowid)
        self.db.commit()
        if about:
            for (old_id,) in self.db.execute(
                    "SELECT id FROM decisions WHERE about=? AND superseded_by"
                    " IS NULL AND id<>?", (about, new_id)).fetchall():
                self.decision_supersede(int(old_id), new_id)
        return new_id

    def decision_supersede(self, old_id: int, new_id: int) -> bool:
        """Mark one decision replaced by another; the old row stays."""
        cur = self.db.execute(
            "UPDATE decisions SET superseded_by=? WHERE id=? AND id<>?",
            (int(new_id), int(old_id), int(new_id)))
        self.db.commit()
        return (cur.rowcount or 0) > 0

    def decisions(self, about: str = "", limit: int = 50) -> list:
        """Decisions, newest first. `about` narrows them to rows that share a
        word of three letters or more with the decision, its reason or its
        subject; superseded rows are included and say what replaced them."""
        rows = [dict(r) for r in self.db.execute(
            "SELECT * FROM decisions ORDER BY id DESC LIMIT ?",
            (int(limit) * 4,)).fetchall()]
        words = {w for w in re.findall(r"[a-z0-9]+", str(about).lower())
                 if len(w) > 2} - _DECISION_NOISE
        if words:
            def hit(r):
                have = set(re.findall(r"[a-z0-9]+", " ".join(
                    str(r.get(k) or "") for k in ("decision", "why", "about")
                ).lower()))
                return bool(words & have)
            rows = [r for r in rows if hit(r)]
        return rows[:int(limit)]

    def commitment_get(self, cid: int) -> dict | None:
        r = self.db.execute("SELECT * FROM commitments WHERE id=?",
                            (cid,)).fetchone()
        return self._commit_row(r) if r else None

    @staticmethod
    def _commit_row(r) -> dict:
        return {"id": r["id"], "text": r["text"], "due": r["due"],
                "source_message_id": r["source_message_id"],
                "status": r["status"], "created_at": r["created_at"]}

    def commitments(self, status: str = "open", limit: int = 200) -> list:
        if status == "all":
            rows = self.db.execute(
                "SELECT * FROM commitments ORDER BY id DESC LIMIT ?",
                (limit,)).fetchall()
        else:
            if status not in self.COMMIT_STATUS:
                raise ValueError("bad status")
            rows = self.db.execute(
                "SELECT * FROM commitments WHERE status=? "
                "ORDER BY (due IS NULL), due, id LIMIT ?",
                (status, limit)).fetchall()
        return [self._commit_row(r) for r in rows]

    def commitment_set(self, cid: int, status: str) -> dict | None:
        if status not in self.COMMIT_STATUS:
            raise ValueError("bad status")
        cur = self.db.execute(
            "UPDATE commitments SET status=? WHERE id=?", (status, cid))
        self.db.commit()
        return self.commitment_get(cid) if cur.rowcount else None

    def commitments_due(self, now: float | None = None) -> list:
        now = time.time() if now is None else now
        rows = self.db.execute(
            "SELECT * FROM commitments WHERE status='open' AND due IS NOT "
            "NULL AND due <= ? ORDER BY due", (now,)).fetchall()
        return [self._commit_row(r) for r in rows]

    # ---- action log: the last thing the owner can undo ----

    def action_log(self, kind: str, ref_id: int | None = None,
                   note: str = "") -> int:
        cur = self.db.execute(
            "INSERT INTO actions(ts, kind, ref_id, note) VALUES (?,?,?,?)",
            (time.time(), kind, ref_id, str(note)[:200]))
        self.db.commit()
        return int(cur.lastrowid)

    def action_last(self, within: float = 86400.0) -> dict | None:
        """The newest action he could still mean. A day, not minutes: he
        comes back to things later, and the reply says how old it is."""
        r = self.db.execute(
            "SELECT * FROM actions WHERE undone=0 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not r:
            return None
        if time.time() - float(r["ts"] or 0) > within:
            return None
        return dict(r)

    def action_done(self, aid: int) -> None:
        self.db.execute("UPDATE actions SET undone=1 WHERE id=?", (aid,))
        self.db.commit()

    # ---- standing constraints: the owner's own words, never summarised ----

    MAX_CONSTRAINT_TEXT = 300
    MAX_CONSTRAINTS = 50

    # A RULE THAT NARROWS AN OLDER ONE REPLACES IT (main 12-17). Two rules
    # about the same subject both live meant the old width still applied:
    # "always answer prices in rupees" stayed in force after "only answer
    # prices in rupees for flights, dollars otherwise". Two content words in
    # common is the same rule restated or narrowed; one is a coincidence
    # ("prices" is in a rule about fuel and in one about rent).
    _RULE_STOP = frozenset({
        "the", "and", "for", "with", "without", "always", "never", "only",
        "ever", "from", "now", "on", "about", "that", "this", "his", "her",
        "you", "your", "me", "my", "i", "a", "an", "to", "of", "in", "is",
        "it", "be", "do", "does", "not", "but", "otherwise", "use", "using"})

    # THE SHARED WORDS HAVE TO BE THE SUBJECT, NOT THE SHAPE (main 12-17).
    # "always send invoices on fridays" and "always send photos to mum on
    # fridays" share "send" and "fridays" - a verb and a day - and counting
    # them retired a rule he stated with nothing said. So verbs (including
    # every rule verb), day and time words, and the function words above are
    # not subject words: two rules of different subjects share none.
    _RULE_VERBS = frozenset({
        "send", "sends", "sending", "sent", "use", "uses", "using", "give",
        "gives", "giving", "keep", "keeps", "keeping", "answer", "answers",
        "answering", "reply", "replies", "replying", "tell", "tells",
        "telling", "write", "writes", "writing", "call", "calls", "calling",
        "put", "puts", "putting", "show", "shows", "showing", "book", "books",
        "booking", "buy", "buys", "buying", "order", "orders", "ordering",
        "check", "checks", "checking", "ask", "asks", "asking", "add", "adds",
        "adding", "make", "makes", "making", "say", "says", "saying", "take",
        "takes", "taking", "share", "shares", "sharing", "mention",
        "mentions", "claim", "claims", "guess", "guesses", "assume",
        "assumes", "promise", "promises", "start", "starts", "stop", "stops",
        "wait", "waits", "confirm", "confirms", "remind", "reminds", "note",
        "notes", "include", "includes", "contain", "contains", "attach",
        "attaches"})
    _RULE_TIME = frozenset({
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
        "sunday", "mondays", "tuesdays", "wednesdays", "thursdays", "fridays",
        "saturdays", "sundays", "daily", "weekly", "monthly", "yearly",
        "today", "tomorrow", "yesterday", "morning", "afternoon", "evening",
        "night", "week", "weeks", "month", "months", "year", "years", "hour",
        "hours", "minute", "minutes", "am", "pm", "oclock"})

    def _rule_words(self, text: str) -> set:
        return {w for w in re.findall(r"[a-z0-9']+", str(text or "").lower())
                if len(w) > 2 and w not in self._RULE_STOP}

    def _subject_words(self, text: str) -> set:
        """The words that name what a rule is about: no verbs, no days."""
        return self._rule_words(text) - self._RULE_VERBS - self._RULE_TIME

    def _retire_narrowed(self, text: str) -> list:
        """Deactivate the active rules this one restates or narrows.

        Two shared subject words, and only then. A restatement that shares one
        noun keeps both rules and is reported instead (see _related_rules):
        losing a rule he stated is worse than keeping a stale one."""
        want = self._subject_words(text)
        if len(want) < 2:
            return []
        gone = []
        for row in self.db.execute(
                "SELECT id, text FROM constraints WHERE active=1").fetchall():
            if len(want & self._subject_words(row["text"])) >= 2:
                self.db.execute(
                    "UPDATE constraints SET active=0 WHERE id=?",
                    (row["id"],))
                gone.append(int(row["id"]))
        if gone:
            self.db.commit()
        return gone

    def _related_rules(self, text: str) -> list:
        """Active rules that look like the same subject but were not retired:
        one shared subject word. Said out loud rather than resolved by guess."""
        want = self._subject_words(text)
        out = []
        for row in self.db.execute(
                "SELECT id, text FROM constraints WHERE active=1").fetchall():
            if len(want & self._subject_words(row["text"])) == 1:
                out.append(int(row["id"]))
        return out

    def constraint_revoke_matching(self, topic: str) -> list:
        """The texts of the active rules a revocation names, deactivated.

        "stop sending me invoices on fridays" is a revocation wearing the
        clothes of a rule: storing it as a new rule left the original in force
        and recorded an instruction to stop as an instruction to keep going.
        Returns what it stopped, so the reply can name it."""
        # SUBJECT words only: "stop sending me invoices on fridays" and
        # "always send invoices on fridays" share "invoices"; "send" and
        # "sending" are the same verb in two forms and "fridays" is a day, so
        # neither may be what decides it.
        words = {w for w in self._subject_words(topic)}
        words -= {"rule", "rules", "standing", "instruction", "instructions",
                  "stop", "stopped", "stopping", "longer"}
        if not words:
            return []
        gone = []
        for row in self.db.execute(
                "SELECT id, text FROM constraints WHERE active=1").fetchall():
            have = self._subject_words(row["text"])
            if words <= have or len(words & have) >= 2:
                self.db.execute(
                    "UPDATE constraints SET active=0 WHERE id=?",
                    (row["id"],))
                gone.append(str(row["text"]))
        if gone:
            self.db.commit()
        return gone

    def constraint_remove_matching(self, topic: str) -> int:
        """Deactivate the rules a forget names: "forget the rule about prices
        in rupees" removes the rule, not just the fact."""
        words = {w for w in self._rule_words(topic)}
        words -= {"rule", "rules", "standing", "instruction", "instructions"}
        if not words:
            return 0
        gone = 0
        for row in self.db.execute(
                "SELECT id, text FROM constraints WHERE active=1").fetchall():
            have = self._rule_words(row["text"])
            if words <= have or len(words & have) >= max(2, len(words)):
                self.db.execute(
                    "UPDATE constraints SET active=0 WHERE id=?",
                    (row["id"],))
                gone += 1
        if gone:
            self.db.commit()
        return gone

    def constraint_add(self, text: str, origin: str = "owner",
                       max_rows: int | None = None) -> dict:
        text = " ".join(str(text or "").split())
        if not text:
            raise ValueError("empty text")
        text = text[:self.MAX_CONSTRAINT_TEXT]
        dup = self.db.execute(
            "SELECT id FROM constraints WHERE active=1 AND "
            "lower(text)=lower(?)", (text,)).fetchone()
        if dup:
            return self.constraint_get(dup["id"])
        cap = max_rows or self.MAX_CONSTRAINTS
        n = self.db.execute(
            "SELECT count(*) FROM constraints WHERE active=1").fetchone()[0]
        if n >= cap:
            raise ValueError("too many constraints; remove one first")
        # ONLY THE OWNER'S RULE RETIRES HIS OLDER ONE (main 12-17): the tool
        # path is the model imposing a constraint on itself, and a model that
        # can retire the owner's rule by sharing two words with it has been
        # handed the pen. The app and the chat both arrive as origin owner.
        replaced = (self._retire_narrowed(text)
                    if str(origin or "").lower() == "owner" else [])
        cur = self.db.execute(
            "INSERT INTO constraints(text, origin, created_at) "
            "VALUES (?,?,?)", (text, origin, time.time()))
        self.db.commit()
        self.action_log("constraint", cur.lastrowid)
        out = self.constraint_get(cur.lastrowid) or {}
        out["replaced"] = replaced
        out["related"] = (self._related_rules(text)
                          if str(origin or "").lower() == "owner" else [])
        return out

    def constraint_get(self, cid: int) -> dict | None:
        r = self.db.execute("SELECT * FROM constraints WHERE id=?",
                            (cid,)).fetchone()
        return ({"id": r["id"], "text": r["text"], "origin": r["origin"],
                 "created_at": r["created_at"], "active": bool(r["active"])}
                if r else None)

    def constraints(self) -> list:
        return [self.constraint_get(r["id"]) for r in self.db.execute(
            "SELECT id FROM constraints WHERE active=1 ORDER BY id")]

    def constraint_remove(self, cid: int, owner: bool = True) -> bool:
        """The owner (app) removes any; the model only the ones it added."""
        q = "UPDATE constraints SET active=0 WHERE id=? AND active=1"
        if not owner:
            q += " AND origin='tool'"
        cur = self.db.execute(q, (cid,))
        self.db.commit()
        return cur.rowcount > 0

    # ---- audit trail (idea: zeroclaw's tool receipts) ----

    def audit_add(self, actor: str, action: str, detail: str = "",
                  ok: bool = True) -> None:
        self.db.execute(
            "INSERT INTO audit(ts, actor, action, detail, ok)"
            " VALUES (?,?,?,?,?)",
            (time.time(), actor, action, detail[:500], 1 if ok else 0))
        self.db.commit()

    def audit_list(self, limit: int = 15) -> list:
        return self.db.execute(
            "SELECT ts, actor, action, detail, ok FROM audit"
            " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    # ---- task notes (owner steering a running task) ----

    def note_add(self, task_id: int, text: str, kind: str = "owner") -> None:
        self.db.execute(
            "INSERT INTO task_notes(task_id, text, ts, kind) VALUES (?,?,?,?)",
            (task_id, text[:500], time.time(), kind))
        self.db.commit()

    def daily_note_add(self, text: str, day: str | None = None) -> None:
        """H: one dated line per closed session (memory/YYYY-MM-DD).

        THE DEFAULT IS HIS DAY (12-21). It used to be `time.strftime`, the
        PROCESS's date, while the reader (`daily_notes_recent`) loads today and
        yesterday in HIS zone - so a note written at 00:11 his time on a UTC box
        was filed under yesterday and vanished from "today and yesterday".
        Reproduced on f6333559: process on UTC at 19:41:37, his day the 21st,
        `daily_note_add("bought the standing desk")` -> `day = 2026-12-20`.

        Both callers in `agent.py` now pass his day explicitly as well, which is
        belt and braces: the point of fixing the default is that the NEXT caller
        cannot inherit the trap. A default that is wrong for anything with a
        clock to ask is not a default, it is a bug with a signature.
        """
        from .dates import owner_day
        self.db.execute(
            "INSERT INTO daily_notes(day, text, ts) VALUES (?,?,?)",
            (day or owner_day(), text[:300], time.time()))
        self.db.commit()

    def daily_notes_recent(self) -> list:
        """Today's and yesterday's notes, oldest first."""
        # HIS DAYS (main 12-16): "today and yesterday" read the box's
        # calendar, so near midnight his time he read the wrong day's notes
        from .dates import owner_day
        days = [owner_day(), owner_day(time.time() - 86400)]
        rows = self.db.execute(
            "SELECT day, text FROM daily_notes WHERE day IN (?,?) "
            "ORDER BY id", days).fetchall()
        return [f"{r['day']}: {r['text']}" for r in rows][-12:]

    def notes_clear(self, task_id: int) -> int:
        """G: /stop drains a task's unconsumed steer notes."""
        n = self.db.execute(
            "UPDATE task_notes SET consumed=1 WHERE task_id=? AND "
            "consumed=0", (task_id,)).rowcount
        self.db.commit()
        return n

    def notes_of(self, task_id: int, kind: str) -> list:
        """Every note of one kind on a task, oldest first, consumed or not:
        the record of a run (a hand-back note says who did which piece)."""
        return [r[0] for r in self.db.execute(
            "SELECT text FROM task_notes WHERE task_id=? AND kind=? "
            "ORDER BY id", (task_id, kind)).fetchall()]

    def notes_take(self, task_id: int, kind: str = "owner") -> list:
        rows = self.db.execute(
            "SELECT id, text FROM task_notes WHERE task_id=? AND consumed=0 "
            "AND kind=? ORDER BY id", (task_id, kind)).fetchall()
        if rows:
            ids = ",".join(str(r["id"]) for r in rows)
            self.db.execute(
                f"UPDATE task_notes SET consumed=1 WHERE id IN ({ids})")
            self.db.commit()
        return [r["text"] for r in rows]

    # ---- reminders ----

    def task_set_result(self, task_id: int, result: str,
                        result_kind: str = "result") -> None:
        """Rewrite a finished task's result from the document it delivered.

        A result that names a field the document does not hold is a claim
        about a thing that does not exist, and patching the sentence has
        failed three times in one night (live 12-10). The description is
        derived from the finished document's own rows, so it can only
        describe what exists; the worker's words are kept separately.
        """
        self.db.execute(
            "UPDATE tasks SET result=?, result_kind=? WHERE id=?",
            (result, result_kind, task_id))
        self.db.commit()

    # -- approvals: one row per card, so the card outlives the process that
    # asked for it (live 12-11: a worker child parked the card in its own
    # dict and the app's endpoint, on another object over this same store,
    # listed nothing and answered 404).

    def approval_open(self, aid: str, task: int, card: dict) -> None:
        self.db.execute(
            "INSERT INTO approvals(id, task, card, status, created) "
            "VALUES(?,?,?,'pending',?) ON CONFLICT(id) DO UPDATE SET "
            # A REUSED ID IS A NEW CARD. Task ids are reused across runs, so
            # a row left 'approved' would hand the next ask its own answer
            # before the owner said anything (gate 12-11: the eval harness's
            # shell_risk_tiers ran "git push --force" before the answer).
            "task=excluded.task, card=excluded.card, status='pending', "
            "choice=NULL, reason=NULL, answered=NULL, created=excluded.created",
            (str(aid), int(task or 0), json.dumps(card or {}), time.time()))
        self.db.commit()

    def approval_get(self, aid: str):
        r = self.db.execute("SELECT * FROM approvals WHERE id=?",
                            (str(aid),)).fetchone()
        return dict(r) if r else None

    def outbound_add(self, person_id: int, name: str, channel: str,
                     address: str, words: str, added: str, status: str,
                     error: str = "", card_id: str = "",
                     message_id: str = "") -> int:
        """One attempt at reaching another person, whatever came of it."""
        cur = self.db.execute(
            "INSERT INTO outbound(person_id, name, channel, address, words,"
            " added, status, error, card_id, message_id, ts)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (int(person_id or 0), str(name or ""), str(channel or ""),
             str(address or ""), str(words or ""), str(added or ""),
             str(status or ""), str(error or ""), str(card_id or ""),
             str(message_id or ""), time.time()))
        self.db.commit()
        return int(cur.lastrowid)

    def outbound_last(self, person_id: int):
        r = self.db.execute(
            "SELECT * FROM outbound WHERE person_id = ?"
            " ORDER BY ts DESC LIMIT 1", (int(person_id or 0),)).fetchone()
        return dict(r) if r else None

    def outbound_for(self, person_id: int, limit: int = 20) -> list:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM outbound WHERE person_id = ? ORDER BY ts DESC"
            " LIMIT ?", (int(person_id or 0), int(limit))).fetchall()]

    def group_get(self, chat_id: int):
        r = self.db.execute("SELECT * FROM groups WHERE chat_id = ?",
                            (int(chat_id),)).fetchone()
        return dict(r) if r else None

    def group_invited(self, chat_id: int, by_id=None, by_name: str = "",
                      owner_present: bool = False) -> None:
        """The bot was added to a group: who added it, and whether that was
        him (which is the only proof it has that he is in it)."""
        self.db.execute(
            "UPDATE groups SET invited_by = ?, invited_by_name = ?,"
            " owner_present = MAX(owner_present, ?), updated = ?"
            " WHERE chat_id = ?",
            (int(by_id or 0), str(by_name or ""), 1 if owner_present else 0,
             time.time(), int(chat_id)))
        self.db.commit()

    def group_owner_here(self, chat_id: int) -> None:
        """He spoke here: the group is his, whatever it was before."""
        self.db.execute(
            "UPDATE groups SET owner_present = 1, updated = ?"
            " WHERE chat_id = ?", (time.time(), int(chat_id)))
        self.db.commit()

    def group_set_voice(self, chat_id: int, on: bool) -> None:
        self.db.execute(
            "UPDATE groups SET voice_replies = ?, updated = ?"
            " WHERE chat_id = ?", (1 if on else 0, time.time(),
                                   int(chat_id)))
        self.db.commit()

    def group_mark_left(self, chat_id: int) -> None:
        self.db.execute(
            "UPDATE groups SET left_at = ?, enabled = 0, updated = ?"
            " WHERE chat_id = ?", (time.time(), time.time(), int(chat_id)))
        self.db.commit()

    def group_told(self, chat_id: int) -> None:
        self.db.execute("UPDATE groups SET told_at = ? WHERE chat_id = ?",
                        (time.time(), int(chat_id)))
        self.db.commit()

    def group_set_act(self, chat_id: int, granted: str) -> None:
        """The named list of members he has allowed to change state here."""
        self.db.execute(
            "UPDATE groups SET act_granted = ?, updated = ? WHERE chat_id = ?",
            (str(granted or ""), time.time(), int(chat_id)))
        self.db.commit()

    def group_upsert(self, chat_id: int, title: str | None = None,
                     enabled=None, triggers: str | None = None) -> None:
        now = time.time()
        row = self.group_get(int(chat_id))
        if row is None:
            self.db.execute(
                "INSERT INTO groups(chat_id, title, enabled, triggers,"
                " created, updated) VALUES(?,?,?,?,?,?)",
                (int(chat_id), str(title or ""),
                 1 if enabled else 0, str(triggers or ""), now, now))
        else:
            self.db.execute(
                "UPDATE groups SET title = ?, enabled = ?, triggers = ?,"
                " updated = ? WHERE chat_id = ?",
                (str(title if title is not None else row["title"]),
                 1 if (enabled if enabled is not None
                       else row["enabled"]) else 0,
                 str(triggers if triggers is not None else row["triggers"]),
                 now, int(chat_id)))
        self.db.commit()

    def groups_all(self) -> list:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM groups ORDER BY title, chat_id").fetchall()]

    def group_log_add(self, chat_id: int, message_id, from_id, from_name: str,
                      text: str, ts: float | None = None) -> int:
        """One message it was present for, so "what did I miss" is a record
        and not a guess."""
        now = float(ts or time.time())
        cid = int(chat_id)
        if self.group_get(cid) is None:
            self.group_upsert(cid, enabled=False)
        cur = self.db.execute(
            "INSERT INTO group_log(chat_id, message_id, from_id, from_name,"
            " text, ts) VALUES(?,?,?,?,?,?)",
            (cid, int(message_id or 0), int(from_id or 0),
             str(from_name or ""), str(text or ""), now))
        row = self.group_get(cid) or {}
        self.db.execute(
            "UPDATE groups SET first_seen = ?, last_seen = ?, updated = ?"
            " WHERE chat_id = ?",
            (min(float(row.get("first_seen") or now), now), now, now, cid))
        self.db.commit()
        return int(cur.lastrowid)

    def group_log_since(self, chat_id: int, since: float = 0.0,
                        until: float | None = None) -> list:
        end = float(until or time.time() + 1)
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM group_log WHERE chat_id = ? AND ts >= ?"
            " AND ts <= ? ORDER BY ts, id",
            (int(chat_id), float(since or 0), end)).fetchall()]

    def presence_add(self, ts: float | None = None) -> None:
        self.db.execute("INSERT INTO presence(ts) VALUES(?)",
                        (float(ts or time.time()),))
        # a week of heartbeats is plenty to name a gap inside any window
        self.db.execute("DELETE FROM presence WHERE ts < ?",
                        (time.time() - 7 * 86400,))
        self.db.commit()

    def presence_between(self, since: float, until: float | None = None,
                         limit: int = 5000) -> list:
        end = float(until or time.time() + 1)
        return [float(r["ts"]) for r in self.db.execute(
            "SELECT ts FROM presence WHERE ts >= ? AND ts <= ?"
            " ORDER BY ts LIMIT ?",
            (float(since or 0), end, int(limit))).fetchall()]

    def group_memory_add(self, chat_id: int, text: str, source: str = "",
                         from_id=None, from_name: str = "",
                         message_id=None, ts: float | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO group_memory(chat_id, text, source, from_id,"
            " from_name, message_id, ts) VALUES(?,?,?,?,?,?,?)",
            (int(chat_id), str(text or ""), str(source or ""),
             int(from_id or 0), str(from_name or ""),
             int(message_id or 0), float(ts or time.time())))
        self.db.commit()
        return int(cur.lastrowid)

    def group_memory_all(self, chat_id: int) -> list:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM group_memory WHERE chat_id = ? ORDER BY ts DESC",
            (int(chat_id),)).fetchall()]

    def group_memory_get(self, entry_id: int):
        r = self.db.execute("SELECT * FROM group_memory WHERE id = ?",
                            (int(entry_id),)).fetchone()
        return dict(r) if r else None

    def group_memory_delete(self, entry_id: int) -> int:
        cur = self.db.execute("DELETE FROM group_memory WHERE id = ?",
                              (int(entry_id),))
        self.db.commit()
        return int(cur.rowcount or 0)

    def group_forget_all(self, chat_id: int) -> dict:
        """Everything kept from one group: its notes and the log behind
        them, so nothing is rebuilt from what is left."""
        mem = self.db.execute(
            "DELETE FROM group_memory WHERE chat_id = ?", (int(chat_id),))
        log = self.db.execute(
            "DELETE FROM group_log WHERE chat_id = ?", (int(chat_id),))
        hist = self.db.execute(
            "DELETE FROM messages WHERE session = ?",
            (f"group:{int(chat_id)}",))
        self.db.execute(
            "UPDATE groups SET first_seen = NULL, last_seen = NULL"
            " WHERE chat_id = ?", (int(chat_id),))
        self.db.commit()
        return {"memory": int(mem.rowcount or 0),
                "log": int(log.rowcount or 0),
                "chat": int(hist.rowcount or 0)}

    def group_log_delete_text(self, chat_id: int, text: str,
                              message_id=None) -> int:
        if message_id:
            cur = self.db.execute(
                "DELETE FROM group_log WHERE chat_id = ? AND message_id = ?",
                (int(chat_id), int(message_id)))
        else:
            cur = self.db.execute(
                "DELETE FROM group_log WHERE chat_id = ? AND text LIKE ?",
                (int(chat_id), f"%{text}%"))
        self.db.commit()
        return int(cur.rowcount or 0)

    def group_memory_search(self, chat_id: int, query: str = "",
                            limit: int = 5) -> list:
        q = str(query or "").strip()
        if q:
            rows = self.db.execute(
                "SELECT * FROM group_memory WHERE chat_id = ? AND text LIKE ?"
                " ORDER BY ts DESC LIMIT ?",
                (int(chat_id), f"%{q}%", int(limit))).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM group_memory WHERE chat_id = ?"
                " ORDER BY ts DESC LIMIT ?", (int(chat_id),
                                              int(limit))).fetchall()
        return [dict(r) for r in rows]

    def approval_pending(self) -> list:
        rows = self.db.execute(
            "SELECT * FROM approvals WHERE status='pending' ORDER BY id"
        ).fetchall()
        out = []
        for r in rows:
            try:
                card = json.loads(r["card"])
            except Exception:
                continue
            card["status"] = "pending"
            out.append(card)
        return out

    def approval_answer(self, aid: str, granted: bool,
                        choice: str | None = None,
                        reason: str | None = None) -> bool:
        """Answer a card by id. True when this call decided it; False when
        it was already answered or does not exist (first answer is final)."""
        row = self.approval_get(aid)
        if not row or row["status"] != "pending":
            return False
        status = "approved" if granted else "denied"
        self.db.execute(
            "UPDATE approvals SET status=?, choice=?, reason=?, answered=? "
            "WHERE id=? AND status='pending'",
            (status, choice, (reason or None), time.time(), str(aid)))
        self.db.commit()
        return True

    def approval_close(self, aid: str, status: str) -> None:
        self.db.execute(
            "UPDATE approvals SET status=?, answered=? "
            "WHERE id=? AND status='pending'",
            (status, time.time(), str(aid)))
        self.db.commit()

    def task_mark_delivered(self, task_id: int,
                            files: list | None = None, *,
                            index_files: bool = False) -> None:
        """Mark a task delivered, and write the files that actually went out
        in the same statement.

        The row and the delivery diverged: a run delivered a file while the
        row said failed with an empty file list, so every later reading of
        that run was wrong (live 12-10). One write, from the place that
        delivers, is the only version of this that cannot drift.
        """
        if files is None:
            self.db.execute("UPDATE tasks SET delivered=1 WHERE id=?",
                            (task_id,))
        else:
            self.db.execute(
                "UPDATE tasks SET delivered=1, files=? WHERE id=?",
                (json.dumps(list(files)), task_id))
        if index_files and files:
            by_name = {}
            for path in files:
                name = os.path.basename(path)
                by_name[name] = "" if name in by_name else path
            self.db.executemany(
                "INSERT INTO kv(k,v) VALUES(?,?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                [(f"last_sent_file:{name}", json.dumps([task_id, path]))
                 for name, path in by_name.items()],
            )
        self.db.commit()

    def task_mark_acked(self, task_id: int) -> None:
        """The owner has been told this task started.

        Written only after the line was sent, so the record means what it
        says: a restart between the ack and the result neither repeats the
        ack nor loses it (main 12-16)."""
        self.db.execute("UPDATE tasks SET ack_sent=1 WHERE id=?", (task_id,))
        self.db.commit()

    def task_acked(self, task_id: int) -> bool:
        r = self.db.execute("SELECT ack_sent FROM tasks WHERE id=?",
                            (task_id,)).fetchone()
        return bool(r and r["ack_sent"])

    def tasks_unacked(self, now: float, window: float = 86400) -> list:
        """Owner tasks he has never been told about: the row exists and no
        word has gone out. A crash between the row and the line, or a
        restart in that gap, used to leave the ask in silence."""
        # A START LINE FOR A TASK THAT HAS ENDED IS NOT AN ACK (main 12-19).
        # This asked only for "never acked", so a task that finished before
        # its ack went out - a fast one, or one whose ack was refused - was
        # still owed a "Working on <its title> now." later, and the sweep
        # sent it into whatever conversation was current. Live, two of those
        # arrived ahead of an unrelated answer, from tasks that had been
        # finished for minutes. The line says the work has started; a row
        # that is not running and not undelivered has nothing to say it
        # about, and an undelivered result is the delivery sweep's job.
        return self.db.execute(
            "SELECT id, title, brief, origin_msg, status, created FROM tasks"
            " WHERE ack_sent = 0 AND origin_msg IS NOT NULL"
            " AND status = 'running' AND delivered = 0"
            " AND created > ? ORDER BY id", (now - window,)).fetchall()

    def tasks_undelivered(self, now: float) -> list:
        """Finished, never delivered, recent: a crash between done and
        the send must not lose the result (boot sweep re-delivers).

        A PARTIAL IS A RESULT TOO (12-18). Live on the box, task 22 sat in
        'partial' for hours: the worker had reported part of the work, the
        result was in the row, delivered stayed 0, and nothing ever spoke for
        it - 'partial' was in neither this list nor the stuck list, which
        selects only 'running'. A task that reached a terminal state holding a
        result and never delivered it is silence, whatever the state is
        called."""
        return self.db.execute(
            "SELECT id, origin_msg, title, result, files, status, finished"
            " FROM tasks"
            " WHERE status IN ('done', 'blocked', 'partial') AND delivered=0"
            " AND finished > ?", (now - 86400,)).fetchall()

    def tasks_silent(self, now: float, window: float = 86400,
                     stale_running: float = 180) -> list:
        """Finished without a reply, or running with nothing left to run:
        an owner task that ended interrupted, failed or done and never had
        a result delivered, plus a row left 'running' whose worker is gone
        (a cancel or a kill that wrote nothing). The app speaks for these
        itself, so no ask ends in silence (REG-177)."""
        return self.db.execute(
            "SELECT id, title, brief, origin_msg, status, result, finished,"
            " created FROM tasks"
            " WHERE delivered = 0 AND origin_msg IS NOT NULL"
            " AND ( (status IN ('interrupted', 'failed')"
            "        AND finished IS NOT NULL AND finished > ?"
            "        AND finished < ?)"
            "    OR (status = 'running' AND created < ?)"
            # a done row whose message never went out: the delivery raised
            # after the row was written and nothing retries it, so the ask
            # ended in silence with its answer sitting in the row
            "    OR (status = 'done' AND finished IS NOT NULL"
            "        AND finished < ? AND finished > ?) )"
            " ORDER BY id",
            (now - window, now - 20, now - stale_running,
             now - 180, now - window)).fetchall()

    def tasks_lost_at_boot(self) -> list:
        """Tasks a restart cut off that the owner has not been told about:
        still running (hard crash) or parked 'interrupted' by a clean
        shutdown. Each task id is announced exactly once, ever."""
        try:
            told = set(json.loads(self.kv_get("boot_announced_ids", "[]")))
        except ValueError:
            told = set()
        rows = [r for r in self.db.execute(
            "SELECT id, title, brief, origin_msg FROM tasks "
            "WHERE status IN ('running', 'interrupted') ORDER BY id"
        ).fetchall() if r["id"] not in told]
        if rows:
            told |= {r["id"] for r in rows}
            self.kv_set("boot_announced_ids",
                        json.dumps(sorted(told)[-300:]))
        return rows

    def tasks_interrupted(self) -> list:
        """Crash recovery: tasks left 'running' by a restart are interrupted.

        A parent is told here as well as in task_finish: this path does not
        go through task_finish, so without this the "KILLED (interrupted)"
        wording was unreachable exactly where a crash makes it true (gate,
        row 37)."""
        rows = self.db.execute(
            "SELECT id, title, parent_id FROM tasks "
            "WHERE status = 'running'").fetchall()
        self.db.execute(
            "UPDATE tasks SET status = 'interrupted',"
            " result='interrupted by restart', finished=?"
            " WHERE status = 'running'", (time.time(),))
        self.db.commit()
        for r in rows:
            if r["parent_id"]:
                self.note_add(int(r["parent_id"]),
                              child_end_note(int(r["id"]), r["title"],
                                             "interrupted"), kind="child")
        return [dict(r) for r in rows]

    # ---- watches ----

    # ---- outcomes: the request a piece of work came from ----

    def outcome_add(self, request: str, origin_msg=None,
                    task_id=None) -> int:
        """Record what this work was for, in the owner's own words.

        ADDITIVE BY RULING (12-19, #313 option A): a row beside the task, no
        change to how a task closes. The request is copied at creation rather
        than joined at read time, so an outcome still says what it was for
        after the chat that asked has been folded.
        """
        cur = self.db.execute(
            "INSERT INTO outcomes(request, origin_msg, task_id, created)"
            " VALUES (?,?,?,?)",
            (str(request or "").strip(), origin_msg, task_id, time.time()))
        self.db.commit()
        return int(cur.lastrowid)

    def outcome_get(self, outcome_id: int):
        row = self.db.execute("SELECT * FROM outcomes WHERE id=?",
                              (outcome_id,)).fetchone()
        return dict(row) if row is not None else None

    def outcomes_open(self) -> list:
        rows = self.db.execute(
            "SELECT * FROM outcomes WHERE status='open' ORDER BY id"
        ).fetchall()
        return [dict(r) for r in rows]

    def watch_add(self, url: str, mode: str, pattern, every_seconds: int,
                  next_due: float, action=None, cooldown_seconds: int = 0,
                  fire_each: bool = False, kind: str = "url",
                  topic=None, ignore_text=None, focus_text=None,
                  created: float | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO watches"
            " (url, mode, pattern, every_seconds, next_due, action,"
            "  cooldown_seconds, fire_each, kind, topic, ignore_text,"
            "  focus_text, created)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (url, mode, pattern, every_seconds, next_due, action,
             int(cooldown_seconds), 1 if fire_each else 0, kind, topic,
             ignore_text, focus_text,
             time.time() if created is None else float(created)))
        self.db.commit()
        return cur.lastrowid

    #: How long a watch may be quiet before it ends. A watch is a promise
    #: ("I'll keep an eye on it"); a promise with no end is a row that checks
    #: for ever and something he was told that quietly stopped being true.
    QUIET_DAYS = 14

    def watch_expire_quiet(self, now: float,
                           quiet_days: int = QUIET_DAYS) -> list:
        """End every watch that has been quiet for `quiet_days` (12-19).

        The clock is the watch's own: the last time it fired, or when it was
        armed if it never has. A watch created before the column existed
        carries 0 and is left alone rather than expired on sight - an unknown
        age is not evidence of staleness.
        """
        cutoff = float(now) - int(quiet_days) * 86400
        rows = self.db.execute(
            "SELECT * FROM watches WHERE active = 1 AND created > 0"
            " AND COALESCE(NULLIF(last_fired, 0), created) <= ?",
            (cutoff,)).fetchall()
        out = [dict(r) for r in rows]
        for r in out:
            self.db.execute("UPDATE watches SET active = 0 WHERE id = ?",
                            (r["id"],))
        if out:
            self.db.commit()
        return out

    def watches_due(self, now: float) -> list:
        rows = self.db.execute(
            "SELECT * FROM watches WHERE active = 1 AND next_due <= ?",
            (now,)).fetchall()
        return [dict(r) for r in rows]

    def watch_update(self, wid: int, state=None, failures: int = 0,
                     next_due: float = 0, active: int = 1,
                     last_text=_KEEP, last_status=None) -> None:
        """Write the watch's own state. last_text and last_status are only
        touched when given: a failure must not erase the baseline a later
        change is measured against."""
        if last_text is _KEEP and last_status is None:
            self.db.execute(
                "UPDATE watches SET state = ?, failures = ?, next_due = ?,"
                " active = ? WHERE id = ?",
                (state, failures, next_due, active, wid))
        elif last_status is None:
            self.db.execute(
                "UPDATE watches SET state = ?, failures = ?, next_due = ?,"
                " active = ?, last_text = ? WHERE id = ?",
                (state, failures, next_due, active, last_text, wid))
        elif last_text is _KEEP:
            self.db.execute(
                "UPDATE watches SET state = ?, failures = ?, next_due = ?,"
                " active = ?, last_status = ? WHERE id = ?",
                (state, failures, next_due, active, int(last_status), wid))
        else:
            self.db.execute(
                "UPDATE watches SET state = ?, failures = ?, next_due = ?,"
                " active = ?, last_text = ?, last_status = ? WHERE id = ?",
                (state, failures, next_due, active, last_text,
                 int(last_status), wid))
        self.db.commit()

    def watch_fired(self, wid: int, when: float) -> None:
        self.db.execute("UPDATE watches SET last_fired = ? WHERE id = ?",
                        (when, wid))
        self.db.commit()

    def watch_list(self) -> list:
        rows = self.db.execute(
            "SELECT * FROM watches WHERE active = 1 ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def watch_cancel(self, wid: int) -> bool:
        cur = self.db.execute(
            "UPDATE watches SET active = 0 WHERE id = ? AND active = 1", (wid,))
        self.db.commit()
        return cur.rowcount > 0

    # ---- todos: a line to check off, which can become work ----

    # ---- pending work: an ask that could not be answered yet ----

    PENDING_MAX_TRIES = 8

    def pending_work_add(self, text: str, msg_id=None, next_at: float = 0.0,
                         why: str = "") -> int:
        """Record an ask that no model could answer, so it is worked later
        instead of only acknowledged (COMPARISON copy candidates: Palui
        docs/rfc/flows.md keeps a run queue with wake_at, a leased claim and a
        recover-on-start; a held ask that is never re-run is the failure their
        queue exists to prevent). Deduped on the text, because a turn that
        fails twice is one ask."""
        norm = " ".join(str(text or "").split())[:1500]
        if not norm:
            return 0
        row = self.db.execute(
            "SELECT id FROM pending_work WHERE text=? AND status='queued'",
            (norm,)).fetchone()
        if row:
            return int(row["id"])
        cur = self.db.execute(
            "INSERT INTO pending_work(text, msg_id, created, next_at,"
            " last_error) VALUES (?,?,?,?,?)",
            (norm, int(msg_id) if msg_id else None, time.time(),
             float(next_at or 0.0), (why or "")[:200]))
        self.db.commit()
        return int(cur.lastrowid or 0)

    def pending_work_claim(self, now: float, lease: float = 120.0):
        """Claim the oldest due row, atomically: the update is the guard, so
        two heartbeats cannot both take it."""
        for _ in range(4):
            row = self.db.execute(
                "SELECT id, text, msg_id, tries FROM pending_work"
                " WHERE status='queued' AND next_at<=? AND lease_until<=?"
                " ORDER BY next_at, id LIMIT 1", (now, now)).fetchone()
            if row is None:
                return None
            cur = self.db.execute(
                "UPDATE pending_work SET lease_until=?, tries=tries+1"
                " WHERE id=? AND lease_until<=?",
                (now + lease, row["id"], now))
            self.db.commit()
            if cur.rowcount:
                return dict(row)
        return None

    def pending_work_done(self, wid: int) -> None:
        self.db.execute(
            "UPDATE pending_work SET status='done', lease_until=0 WHERE id=?",
            (int(wid),))
        self.db.commit()

    def pending_work_fail(self, wid: int, error: str = "",
                          next_at: float | None = None) -> str:
        """Back off and requeue, or give up. Returns the new status."""
        row = self.db.execute(
            "SELECT tries FROM pending_work WHERE id=?", (int(wid),)).fetchone()
        tries = int((row["tries"] if row else 0) or 0)
        if tries >= self.PENDING_MAX_TRIES:
            self.db.execute(
                "UPDATE pending_work SET status='failed', lease_until=0,"
                " last_error=? WHERE id=?", ((error or "")[:200], int(wid)))
            self.db.commit()
            return "failed"
        wait = (next_at if next_at is not None
                else min(30 * (2 ** max(0, tries - 1)), 1800))
        self.db.execute(
            "UPDATE pending_work SET status='queued', lease_until=0,"
            " next_at=?, last_error=? WHERE id=?",
            (time.time() + float(wait), (error or "")[:200], int(wid)))
        self.db.commit()
        return "queued"

    def pending_work_recover(self, now: float) -> int:
        """A lease that expired belongs to a process that is gone: put it
        back in the queue. Returns how many were recovered."""
        cur = self.db.execute(
            "UPDATE pending_work SET lease_until=0"
            " WHERE status='queued' AND lease_until>0 AND lease_until<=?",
            (float(now),))
        self.db.commit()
        return int(cur.rowcount or 0)

    def pending_work_count(self) -> int:
        row = self.db.execute(
            "SELECT count(*) AS n FROM pending_work WHERE status='queued'"
        ).fetchone()
        return int(row["n"] if row else 0)

    TODO_PRIORITIES = ("low", "med", "high")

    def todo_add(self, text: str, project_id: int | None = None,
                 priority: str = "med") -> int:
        text = " ".join(str(text or "").split())
        if not text:
            raise ValueError("a todo needs words")
        pr = str(priority or "med").strip().lower()
        if pr not in self.TODO_PRIORITIES:
            pr = "med"
        cur = self.db.execute(
            "INSERT INTO todos(text, created, project_id, priority) "
            "VALUES (?,?,?,?)",
            (text[:500], time.time(),
             int(project_id) if project_id else None, pr))
        self.db.commit()
        return int(cur.lastrowid)

    def todo_get(self, tid: int):
        return self.db.execute(
            "SELECT id, text, done, created, done_at, task_id, project_id,"
            " priority FROM todos WHERE id=?", (int(tid),)).fetchone()

    def todo_list(self, include_done: bool = False, limit: int = 50,
                  project_id: int | None = None) -> list:
        """Open todos only by default. A promoted todo is not open: it is a
        task now, and showing it in both places is the failure promotion
        invites. A project_id narrows the list to one project."""
        sql = ("SELECT id, text, done, created, done_at, task_id, project_id,"
               " priority FROM todos")
        where, args = [], []
        if not include_done:
            where.append("done=0 AND task_id IS NULL")
        if project_id is not None:
            where.append("project_id=?")
            args.append(int(project_id))
        if where:
            sql += " WHERE " + " AND ".join(where)
        # high first, then med, then low; newest first inside a band, so a
        # line he just added is not buried under older ones of the same
        # weight (row 121: the peer's tasks carry priority, ours ordered by
        # what was due and had nowhere to put "this one matters")
        band = ("CASE priority WHEN 'high' THEN 0 WHEN 'med' THEN 1 "
                "ELSE 2 END")
        sql += (f" ORDER BY done, {band}, id DESC LIMIT ?" if include_done
                else f" ORDER BY {band}, id DESC LIMIT ?")
        args.append(int(limit))
        return self.db.execute(sql, tuple(args)).fetchall()

    # ---- projects: a name, and the todos filed under it ----

    def project_add(self, name: str) -> int:
        """A project by name. The same name twice returns the one that is
        there: a second "kitchen" would split the list he is trying to
        gather, and the name is the only handle he types."""
        name = " ".join(str(name or "").split())
        if not name:
            raise ValueError("a project needs a name")
        name = name[:80]
        row = self.db.execute(
            "SELECT id FROM projects WHERE name = ? COLLATE NOCASE",
            (name,)).fetchone()
        if row is not None:
            return int(row["id"])
        cur = self.db.execute(
            "INSERT INTO projects(name, created) VALUES (?,?)",
            (name, time.time()))
        self.db.commit()
        return int(cur.lastrowid)

    def project_get(self, ref):
        """A project by id, or by the name he typed.

        An exact name wins; a prefix is taken only when it names exactly one
        project, because "k" is a guess and "kit" is the only one. None when
        nothing matches, which the caller says out loud rather than filing a
        todo under a project that does not exist."""
        s = str(ref or "").strip()
        if not s:
            return None
        if s.isdigit():
            row = self.db.execute(
                "SELECT id, name, created FROM projects WHERE id=?",
                (int(s),)).fetchone()
            if row is not None:
                return row
        row = self.db.execute(
            "SELECT id, name, created FROM projects"
            " WHERE name = ? COLLATE NOCASE", (s,)).fetchone()
        if row is not None:
            return row
        rows = self.db.execute(
            "SELECT id, name, created FROM projects"
            " WHERE name LIKE ? COLLATE NOCASE ORDER BY id LIMIT 2",
            (s + "%",)).fetchall()
        return rows[0] if len(rows) == 1 else None

    def project_list(self) -> list:
        """Every project with what is filed under it: open todos, and the
        tasks those todos became. A count that skipped the promoted ones
        would call a project empty while its work is on the board."""
        out = []
        for r in self.db.execute(
                "SELECT id, name, created FROM projects ORDER BY id"):
            d = dict(r)
            d["open"] = int(self.db.execute(
                "SELECT COUNT(*) AS n FROM todos WHERE project_id=? AND done=0"
                " AND task_id IS NULL", (d["id"],)).fetchone()["n"])
            d["tasks"] = int(self.db.execute(
                "SELECT COUNT(*) AS n FROM todos WHERE project_id=?"
                " AND task_id IS NOT NULL", (d["id"],)).fetchone()["n"])
            out.append(d)
        return out

    def project_todos(self, project_id: int, include_done: bool = False,
                      limit: int = 100) -> list:
        """What is on a project. Open todos by default; a promoted one is a
        task and is counted, not listed twice."""
        sql = ("SELECT id, text, done, created, done_at, task_id, project_id"
               " FROM todos WHERE project_id=?")
        if not include_done:
            sql += " AND done=0 AND task_id IS NULL"
        sql += " ORDER BY id LIMIT ?"
        return self.db.execute(sql, (int(project_id), int(limit))).fetchall()

    def todo_done(self, tid: int) -> bool:
        cur = self.db.execute(
            "UPDATE todos SET done=1, done_at=? WHERE id=? AND done=0",
            (time.time(), int(tid)))
        self.db.commit()
        return cur.rowcount > 0

    def todo_promote(self, tid: int, task_id: int):
        """Link a todo to the task that now carries it: the one place the two
        objects meet.

        The caller starts the work and passes its task id. This method never
        creates a task row itself: a row with no worker behind it shows on the
        board as running forever, which is the lie the todo/task split exists
        to avoid, and a fallback nothing calls is a trap for the next caller
        (12-16).

        One-way and explicit. Returns the task id, or None when the todo is
        missing, already done, or already promoted - promoting twice would put
        two workers on one line."""
        if not task_id:
            raise ValueError("todo_promote needs the task the caller started")
        row = self.todo_get(tid)
        if row is None or row["done"] or row["task_id"]:
            return None
        cur = self.db.execute(
            "UPDATE todos SET task_id=?, done=1, done_at=?"
            " WHERE id=? AND task_id IS NULL AND done=0",
            (task_id, time.time(), int(tid)))
        self.db.commit()
        if cur.rowcount == 0:      # lost a race: do not leave a stray task
            self.db.execute("DELETE FROM tasks WHERE id=?", (task_id,))
            self.db.commit()
            return None
        return task_id

    def reminder_add(self, due: float, text: str, msg_id=None) -> int:
        cur = self.db.execute(
            "INSERT INTO reminders(due, text, msg_id) VALUES (?,?,?)",
            (due, text, msg_id))
        self.db.commit()
        rid = int(cur.lastrowid)
        self.action_log("reminder", rid)
        return rid

    def reminders_find(self, query: str) -> list:
        words = [w for w in query.split() if len(w) > 2][:3]
        if not words:
            return []
        clause = " AND ".join("text LIKE ?" for _ in words)
        rows = self.db.execute(
            f"SELECT text, fired FROM reminders WHERE {clause} LIMIT 5",
            tuple(f"%{w}%" for w in words)).fetchall()
        out = [f"{r['text']} ({'done' if r['fired'] else 'pending'})"
               for r in rows]
        for sch in self.schedules():
            text = sch["text"] if hasattr(sch, "__getitem__") else str(sch)
            if all(w.lower() in text.lower() for w in words):
                out.append(f"{text} (recurring)")
        return out[:6]

    def reminders_upcoming(self, limit: int = 5) -> list:
        return self.db.execute(
            "SELECT id, text, due FROM reminders WHERE fired=0 "
            "ORDER BY due LIMIT ?", (limit,),
        ).fetchall()

    # ---- people: when he last spoke to them, and what has come due ----

    def _people_chain(self, person_id: int) -> list:
        """This record, everything merged into it, and everything it was
        merged into: a merge runs either way, so both are the same person."""
        out, frontier, seen = [], [int(person_id)], set()
        for _ in range(8):
            step = [p for p in frontier if p not in seen]
            if not step:
                break
            marks = ",".join("?" for _ in step)
            rows = self.db.execute(
                f"SELECT id, last_spoke, merged_into FROM people"
                f" WHERE id IN ({marks}) OR merged_into IN ({marks})",
                tuple(step) + tuple(step)).fetchall()
            nxt = []
            for r in rows:
                pid = int(r["id"])
                if pid in seen:
                    continue
                seen.add(pid)
                out.append(dict(r))
                nxt.append(pid)
                if r["merged_into"]:
                    nxt.append(int(r["merged_into"]))
            frontier = nxt
        return out

    def last_contact(self, person_id: int) -> float:
        """When he last had contact with this person: the newest clock on the
        record or on anything merged into it. 0.0 when nothing is recorded.

        A merge folds two names into one person; the folded record keeps its
        own clock, so the answer is the newest of them, not the keeper's."""
        best = 0.0
        for r in self._people_chain(person_id):
            best = max(best, float(r.get("last_spoke") or 0))
        return best

    def people_set_phone(self, person_id: int, wa_phone: str) -> bool:
        """The WhatsApp number for one person, digits only. A number he gives
        for someone is his record of that person, so it is stored, never
        guessed at, and an empty string clears it."""
        digits = "".join(ch for ch in str(wa_phone or "") if ch.isdigit())
        cur = self.db.execute(
            "UPDATE people SET wa_phone=?, updated=? WHERE id=?",
            (digits[:15], time.time(), int(person_id)))
        self.db.commit()
        return bool(cur.rowcount)

    def person_due(self, now: float, limit: int = 50) -> list:
        """Person follow-ups whose day has come, oldest first, each with the
        last time he was in contact with them. A closed one is not due."""
        rows = self.db.execute(
            "SELECT id, person_id, text, source, due FROM person_facts"
            " WHERE due > 0 AND done = 0 AND due <= ?"
            " ORDER BY due LIMIT ?", (float(now), int(limit))).fetchall()
        out = []
        for r in rows:
            pid = int(r["person_id"])
            out.append({"id": int(r["id"]), "person_id": pid,
                        "text": str(r["text"] or ""),
                        "source": str(r["source"] or ""),
                        "due": float(r["due"] or 0),
                        "last_contact": self.last_contact(pid)})
        return out

    def reminders_due(self, now: float) -> list:
        """Unfired reminders whose time has come. After a failed send the
        reminder waits 30s, 60s, ... up to 10 min before the next try; it
        is never dropped."""
        rows = self.db.execute(
            "SELECT * FROM reminders WHERE fired=0 AND due<=? ORDER BY due",
            (now,)).fetchall()
        return [r for r in rows
                if r["attempts"] == 0
                or now >= r["last_try"] + min(30.0 * 2 ** (r["attempts"] - 1),
                                              600.0)]

    def reminder_failed(self, rid: int, now: float) -> None:
        self.db.execute(
            "UPDATE reminders SET attempts=attempts+1, last_try=? WHERE id=?",
            (now, rid))
        self.db.commit()

    def reminder_fire(self, rid: int) -> None:
        self.db.execute("UPDATE reminders SET fired=1 WHERE id=?", (rid,))
        self.db.commit()

    def close(self) -> None:
        self.db.close()
        # the header descriptor goes after the connection: closing it while
        # the connection is open would drop that connection's locks (#282)
        fd = self.__dict__.pop("_header_fd", None)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        # the claim is dropped last, so nothing can take the directory while
        # this connection is still writing to it
        try:
            from . import dirlock
            dirlock.release(getattr(self, "_dir_lock", None))
        except Exception:      # noqa: BLE001 - a close never raises
            pass
        self._dir_lock = None
