//! Exact Python `SCHEMA` from `backend/stick/store.py` (56 tables + 3 FTS5
//! virtual tables). Column definitions, defaults, and names match verbatim so
//! Python and Rust can open the exact same `stick.db`.

pub const SCHEMA: &str = r#"
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  ts REAL NOT NULL,
  msg_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session, id);

CREATE TABLE IF NOT EXISTS history_archive (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  ts REAL NOT NULL,
  origin_id INTEGER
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

CREATE TABLE IF NOT EXISTS memory_periods (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  key TEXT NOT NULL,
  body TEXT NOT NULL,
  source_ids TEXT NOT NULL,
  input_hash TEXT NOT NULL,
  tokens INTEGER NOT NULL DEFAULT 0,
  model TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL
);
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
  due REAL NOT NULL DEFAULT 0,
  done REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS held_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  text TEXT NOT NULL,
  reply_to INTEGER,
  kind TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS said (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  mid TEXT,
  row_id INTEGER,
  turn_id INTEGER,
  text TEXT NOT NULL,
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_said_mid ON said(mid);

CREATE TABLE IF NOT EXISTS sent_files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  kind TEXT NOT NULL DEFAULT 'document',
  name TEXT NOT NULL,
  path TEXT NOT NULL,
  mid TEXT,
  task_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_sent_files_ts ON sent_files(ts);

CREATE TABLE IF NOT EXISTS photo_cache (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  path TEXT NOT NULL UNIQUE,
  conversation TEXT NOT NULL,
  message_id TEXT,
  bytes INTEGER NOT NULL DEFAULT 0,
  added REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_photo_cache_conv ON photo_cache(conversation);

CREATE TABLE IF NOT EXISTS delivery (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  transport TEXT NOT NULL,
  kind TEXT NOT NULL,
  summary TEXT NOT NULL,
  state TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  next_at REAL,
  error TEXT NOT NULL DEFAULT '',
  error_kind TEXT NOT NULL DEFAULT '',
  wait_s REAL,
  last_try REAL,
  done_ts REAL,
  told_at REAL,
  dup_risk INTEGER NOT NULL DEFAULT 0,
  dup_error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_delivery_state ON delivery(state, id);

CREATE TABLE IF NOT EXISTS skill_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'read',
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_usage_name ON skill_usage(name);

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
  depth INTEGER NOT NULL DEFAULT 0,
  parent_id INTEGER,
  title TEXT NOT NULL,
  brief TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'running',
  files TEXT NOT NULL DEFAULT '[]',
  result TEXT,
  result_kind TEXT NOT NULL DEFAULT 'result',
  created REAL NOT NULL,
  finished REAL,
  delivered INTEGER NOT NULL DEFAULT 0,
  ack_sent INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  msg_id INTEGER,
  chat TEXT NOT NULL,
  text TEXT NOT NULL,
  ts REAL NOT NULL,
  stage TEXT NOT NULL DEFAULT 'running',
  since_msg INTEGER
);

CREATE TABLE IF NOT EXISTS task_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL,
  ts REAL NOT NULL,
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  ok INTEGER NOT NULL DEFAULT 1,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_task_events ON task_events(task_id, id);

CREATE TABLE IF NOT EXISTS memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'confirmed',
  text TEXT NOT NULL,
  ts REAL NOT NULL,
  source TEXT,
  last_used REAL,
  pinned INTEGER NOT NULL DEFAULT 0,
  trust TEXT,
  source_message_id INTEGER,
  chat_id TEXT,
  words TEXT,
  superseded_by INTEGER,
  valid_to REAL,
  turn_seq INTEGER,
  standing INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  kind TEXT NOT NULL,
  ref_id INTEGER,
  note TEXT,
  undone INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS people (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  relation TEXT,
  notes TEXT,
  trust TEXT,
  source TEXT,
  last_spoke REAL,
  merged_into INTEGER,
  merged_at REAL,
  tg_chat_id INTEGER,
  wa_phone TEXT,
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
  address TEXT,
  words TEXT NOT NULL,
  added TEXT,
  status TEXT NOT NULL,
  error TEXT,
  card_id TEXT,
  message_id TEXT,
  ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS groups (
  chat_id INTEGER PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 0,
  triggers TEXT NOT NULL DEFAULT '',
  act_granted TEXT NOT NULL DEFAULT '',
  invited_by INTEGER,
  invited_by_name TEXT NOT NULL DEFAULT '',
  owner_present INTEGER NOT NULL DEFAULT 0,
  told_at REAL,
  voice_replies INTEGER NOT NULL DEFAULT 0,
  left_at REAL,
  first_seen REAL,
  last_seen REAL,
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
  from_id INTEGER,
  from_name TEXT NOT NULL DEFAULT '',
  message_id INTEGER,
  ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS vault_pages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  slug TEXT NOT NULL,
  title TEXT,
  rev INTEGER,
  updated REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_vault_pages
  ON vault_pages(kind, slug);

CREATE TABLE IF NOT EXISTS summary_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session TEXT NOT NULL,
  text TEXT NOT NULL,
  upto INTEGER NOT NULL,
  ts REAL NOT NULL,
  kind TEXT
);
CREATE INDEX IF NOT EXISTS idx_sumver ON summary_versions(session, id);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(text, content='memory', content_rowid='id');
CREATE VIRTUAL TABLE IF NOT EXISTS vault_fts USING fts5(source, ref, text, tokenize='porter');

CREATE TABLE IF NOT EXISTS document_chunks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document TEXT NOT NULL,
  path TEXT NOT NULL,
  page INTEGER NOT NULL,
  idx INTEGER NOT NULL,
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
  kind TEXT NOT NULL DEFAULT 'owner'
);

CREATE TABLE IF NOT EXISTS commitments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  due REAL,
  source_message_id INTEGER,
  status TEXT NOT NULL DEFAULT 'open',
  created_at REAL NOT NULL,
  origin TEXT
);
CREATE INDEX IF NOT EXISTS idx_commit_status ON commitments(status, due);

CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  decision TEXT NOT NULL,
  why TEXT,
  about TEXT,
  made_at REAL NOT NULL,
  source_message_id INTEGER,
  task_id INTEGER,
  superseded_by INTEGER,
  origin TEXT
);
CREATE INDEX IF NOT EXISTS idx_decisions_about ON decisions(about);

CREATE TABLE IF NOT EXISTS constraints (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  origin TEXT NOT NULL DEFAULT 'owner',
  created_at REAL NOT NULL,
  active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS imports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL DEFAULT 'whatsapp',
  name TEXT,
  owner_name TEXT,
  status TEXT NOT NULL,
  total INTEGER NOT NULL DEFAULT 0,
  cursor INTEGER NOT NULL DEFAULT 0,
  facts INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  date_order TEXT,
  order_certain INTEGER NOT NULL DEFAULT 1,
  tz TEXT NOT NULL DEFAULT '',
  receipt TEXT,
  first_ts REAL,
  last_ts REAL,
  created REAL NOT NULL,
  updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS import_msgs (
  import_id INTEGER NOT NULL,
  idx INTEGER NOT NULL,
  ts REAL,
  sender TEXT NOT NULL,
  text TEXT NOT NULL,
  raw_date TEXT,
  h TEXT,
  PRIMARY KEY (import_id, idx)
);
CREATE TABLE IF NOT EXISTS import_seen (h TEXT PRIMARY KEY);

CREATE TABLE IF NOT EXISTS rules (
  action_key TEXT PRIMARY KEY,
  granted REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_jobs (
  name TEXT PRIMARY KEY,
  interval_s REAL,
  cron TEXT,
  grace_s REAL NOT NULL DEFAULT 3600,
  last_run REAL,
  payload TEXT
);

CREATE TABLE IF NOT EXISTS schedules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  every_seconds INTEGER,
  next_due REAL NOT NULL,
  last_run_at REAL,
  last_status TEXT,
  delete_after_run INTEGER NOT NULL DEFAULT 0,
  cron TEXT,
  text TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  creator TEXT NOT NULL DEFAULT 'owner',
  time_from TEXT NOT NULL DEFAULT 'model',
  full_tools INTEGER NOT NULL DEFAULT 0,
  fires_today INTEGER NOT NULL DEFAULT 0,
  fires_day TEXT NOT NULL DEFAULT '',
  fired_pending INTEGER NOT NULL DEFAULT 0,
  precheck TEXT NOT NULL DEFAULT '',
  deliver TEXT NOT NULL DEFAULT 'chat'
);

CREATE TABLE IF NOT EXISTS schedule_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  schedule_id INTEGER NOT NULL,
  ts REAL NOT NULL,
  status TEXT NOT NULL,
  ms INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS schedule_incidents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  schedule_id INTEGER NOT NULL,
  sig TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'detected',
  failure_type TEXT NOT NULL DEFAULT 'unknown',
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  count INTEGER NOT NULL DEFAULT 1,
  acked REAL,
  closed REAL,
  error TEXT NOT NULL DEFAULT ''
);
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

CREATE TABLE IF NOT EXISTS recipes (
  name TEXT PRIMARY KEY,
  argument TEXT NOT NULL DEFAULT '',
  steps TEXT NOT NULL,
  created REAL NOT NULL,
  updated REAL NOT NULL,
  uses INTEGER NOT NULL DEFAULT 0,
  last_status TEXT NOT NULL DEFAULT ''
);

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

CREATE TABLE IF NOT EXISTS todos (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  done INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL,
  done_at REAL,
  task_id INTEGER,
  project_id INTEGER,
  priority TEXT NOT NULL DEFAULT 'med'
);

CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  created REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS watches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  action TEXT,
  url TEXT NOT NULL,
  mode TEXT NOT NULL,
  pattern TEXT,
  state TEXT,
  failures INTEGER NOT NULL DEFAULT 0,
  every_seconds INTEGER NOT NULL,
  next_due REAL NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  cooldown_seconds INTEGER NOT NULL DEFAULT 0,
  last_fired REAL NOT NULL DEFAULT 0,
  fire_each INTEGER NOT NULL DEFAULT 0,
  kind TEXT NOT NULL DEFAULT 'url',
  topic TEXT,
  last_text TEXT,
  last_status INTEGER NOT NULL DEFAULT 0,
  ignore_text TEXT,
  focus_text TEXT,
  created REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS outcomes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request TEXT NOT NULL,
  origin_msg INTEGER,
  task_id INTEGER,
  status TEXT NOT NULL DEFAULT 'open',
  created REAL NOT NULL DEFAULT 0,
  closed REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS search_cache (
  qkey TEXT PRIMARY KEY,
  ts REAL,
  body TEXT
);

CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY,
  task INTEGER,
  card TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  choice TEXT,
  reason TEXT,
  created REAL NOT NULL,
  answered REAL
);
"#;

pub const PHOTO_CACHE_DDL: &str = r#"CREATE TABLE IF NOT EXISTS photo_cache (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  path TEXT NOT NULL UNIQUE,
  conversation TEXT NOT NULL,
  message_id TEXT,
  bytes INTEGER NOT NULL DEFAULT 0,
  added REAL NOT NULL
)"#;

/// Indexes built after `add_missing_columns` so old stores lacking columns
/// never fail during initial `SCHEMA` execution.
pub const POST_ADOPTION_INDEXES: &[(&str, &str)] = &[
    ("idx_messages_msg", "messages(session, role, msg_id)"),
    ("idx_turns_stage", "turns(stage)"),
    ("idx_turns_msg", "turns(msg_id, chat)"),
    ("idx_tasks_status", "tasks(status, finished)"),
    ("idx_tasks_origin", "tasks(origin_msg)"),
];
