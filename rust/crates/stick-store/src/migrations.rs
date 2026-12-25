//! Numbered SQLite schema migrations (`1..=7`) matching
//! `backend/stick/migrations.py`.

use crate::schema::{PHOTO_CACHE_DDL, SCHEMA};
use rusqlite::{backup::Backup, Connection, OpenFlags};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use stick_core::log::stamp_utc;
use stick_core::StoreError;

pub const CURRENT: i64 = 7;

#[derive(Debug, Clone, Default)]
pub struct MigrationReport {
    pub from: i64,
    pub to: i64,
    pub applied: Vec<(i64, &'static str)>,
    pub backup: String,
    pub columns_added: Vec<String>,
}

struct MigrationSpec {
    version: i64,
    name: &'static str,
    data: bool,
    up: fn(&Connection, &str) -> Result<Vec<String>, StoreError>,
    down: Option<fn(&Connection) -> Result<(), StoreError>>,
}

const MIGRATIONS: &[MigrationSpec] = &[
    MigrationSpec {
        version: 1,
        name: "baseline",
        data: false,
        up: mig_baseline,
        down: None,
    },
    MigrationSpec {
        version: 2,
        name: "tasks.delivered",
        data: true,
        up: mig_delivered,
        down: None,
    },
    MigrationSpec {
        version: 3,
        name: "tasks.ack_sent",
        data: true,
        up: mig_ack_sent,
        down: Some(mig_ack_sent_down),
    },
    MigrationSpec {
        version: 4,
        name: "memory.chat_id",
        data: false,
        up: mig_memory_chat,
        down: Some(mig_memory_chat_down),
    },
    MigrationSpec {
        version: 5,
        name: "photo_cache",
        data: false,
        up: mig_photo_cache,
        down: Some(mig_photo_cache_down),
    },
    MigrationSpec {
        version: 6,
        name: "memory.standing",
        data: false,
        up: mig_memory_standing,
        down: Some(mig_memory_standing_down),
    },
    MigrationSpec {
        version: 7,
        name: "watches.created",
        data: true,
        up: mig_watches_created,
        down: Some(mig_watches_created_down),
    },
];

pub fn version(conn: &Connection) -> Result<i64, StoreError> {
    conn.query_row("PRAGMA user_version", [], |row| row.get(0))
        .map_err(|e| StoreError::Sqlite(e.to_string()))
}

fn set_version(conn: &Connection, v: i64) -> Result<(), StoreError> {
    conn.execute_batch(&format!("PRAGMA user_version={v}"))
        .map_err(|e| StoreError::Sqlite(e.to_string()))
}

pub fn table_columns(conn: &Connection, table: &str) -> Result<HashSet<String>, StoreError> {
    let mut stmt = conn
        .prepare(&format!("PRAGMA table_info({table})"))
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    let rows = stmt
        .query_map([], |row| row.get::<_, String>(1))
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    let mut cols = HashSet::new();
    for r in rows {
        cols.insert(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
    }
    Ok(cols)
}

#[derive(Debug, Clone)]
pub struct SchemaColumn {
    pub table: String,
    pub column: String,
    pub ddl: String,
}

/// Parse `(table, column, ddl)` triples from every regular `CREATE TABLE IF NOT EXISTS`
/// block in `SCHEMA` (ignoring virtual tables, comments, and table-level constraints).
pub fn schema_columns(schema: &str) -> Vec<SchemaColumn> {
    let mut out = Vec::new();
    let prefix = "CREATE TABLE IF NOT EXISTS ";
    let mut rest = schema;
    while let Some(pos) = rest.find(prefix) {
        let after_prefix = &rest[pos + prefix.len()..];
        let Some(open_idx) = after_prefix.find('(') else {
            break;
        };
        let table = after_prefix[..open_idx].trim().to_string();
        let body_start = &after_prefix[open_idx + 1..];
        let Some(close_idx) = body_start.find(");") else {
            break;
        };
        let body = &body_start[..close_idx];
        for raw_line in body.lines() {
            let no_comment = raw_line.split("--").next().unwrap_or("");
            let ddl = no_comment.trim().trim_end_matches(',').trim();
            if ddl.is_empty() {
                continue;
            }
            let Some(col) = ddl.split_whitespace().next() else {
                continue;
            };
            let upper = col.to_ascii_uppercase();
            if matches!(upper.as_str(), "PRIMARY" | "FOREIGN" | "UNIQUE" | "CHECK") {
                continue;
            }
            out.push(SchemaColumn {
                table: table.clone(),
                column: col.to_string(),
                ddl: ddl.to_string(),
            });
        }
        rest = &body_start[close_idx + 2..];
    }
    out
}

/// Idempotently add every column declared in `schema` missing from existing tables.
pub fn add_missing_columns(conn: &Connection, schema: &str) -> Result<Vec<String>, StoreError> {
    let mut added = Vec::new();
    let mut seen: HashMap<String, HashSet<String>> = HashMap::new();
    for sc in schema_columns(schema) {
        let have = match seen.get(&sc.table) {
            Some(c) => c,
            None => {
                let c = table_columns(conn, &sc.table)?;
                seen.entry(sc.table.clone()).or_insert(c)
            }
        };
        if have.is_empty() || have.contains(&sc.column) {
            continue;
        }
        let sql = format!("ALTER TABLE {} ADD COLUMN {}", sc.table, sc.ddl);
        if let Err(first) = conn.execute_batch(&sql) {
            let upper = sc.ddl.to_ascii_uppercase();
            if !upper.contains("NOT NULL") || upper.contains("DEFAULT") {
                return Err(StoreError::Sqlite(first.to_string()));
            }
            let fallback = format!("ALTER TABLE {} ADD COLUMN {} DEFAULT ''", sc.table, sc.ddl);
            conn.execute_batch(&fallback)
                .map_err(|_| StoreError::Sqlite(first.to_string()))?;
        }
        added.push(format!("{}.{}", sc.table, sc.column));
    }
    Ok(added)
}

pub fn missing_columns(conn: &Connection, schema: &str) -> Result<Vec<String>, StoreError> {
    let mut out = Vec::new();
    let mut seen: HashMap<String, HashSet<String>> = HashMap::new();
    for sc in schema_columns(schema) {
        let have = match seen.get(&sc.table) {
            Some(c) => c,
            None => {
                let c = table_columns(conn, &sc.table)?;
                seen.entry(sc.table.clone()).or_insert(c)
            }
        };
        if !have.is_empty() && !have.contains(&sc.column) {
            out.push(format!("{}.{}", sc.table, sc.column));
        }
    }
    Ok(out)
}

/// True when any non-shadow table contains at least one row.
pub fn has_data(conn: &Connection) -> bool {
    let Ok(mut stmt) = conn.prepare(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'",
    ) else {
        return false;
    };
    let Ok(names) = stmt.query_map([], |row| row.get::<_, String>(0)) else {
        return false;
    };
    for name in names.flatten() {
        if name.contains("_fts_") {
            continue;
        }
        let q = format!("SELECT 1 FROM \"{name}\" LIMIT 1");
        if conn.query_row(&q, [], |_| Ok(())).is_ok() {
            return true;
        }
    }
    false
}

/// Take an integrity-checked backup via SQLite's online backup API.
pub fn backup(db_path: &Path, data_dir: &Path, tag: &str) -> Result<Option<PathBuf>, StoreError> {
    let bdir = data_dir.join("backups");
    fs::create_dir_all(&bdir).map_err(|e| StoreError::Io(e.to_string()))?;
    let now_secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let stamp = stamp_utc(now_secs);
    let dst = bdir.join(format!("pre-migration-{tag}-{stamp}.db"));
    let src = Connection::open_with_flags(db_path, OpenFlags::SQLITE_OPEN_READ_ONLY)
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    let mut out = Connection::open(&dst).map_err(|e| StoreError::Sqlite(e.to_string()))?;
    {
        let b = Backup::new(&src, &mut out).map_err(|e| StoreError::Sqlite(e.to_string()))?;
        b.run_to_completion(100, Duration::from_millis(5), None::<fn(rusqlite::backup::Progress)>)
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    }
    drop(out);
    drop(src);

    let probe = Connection::open_with_flags(&dst, OpenFlags::SQLITE_OPEN_READ_ONLY)
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    let ok: String = probe
        .query_row("PRAGMA integrity_check", [], |row| row.get(0))
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    if ok.eq_ignore_ascii_case("ok") {
        Ok(Some(dst))
    } else {
        Ok(None)
    }
}

pub fn newest_backup(data_dir: &Path) -> String {
    let bdir = data_dir.join("backups");
    let Ok(rd) = fs::read_dir(&bdir) else {
        return String::new();
    };
    let mut names: Vec<String> = rd
        .flatten()
        .filter_map(|e| e.file_name().into_string().ok())
        .filter(|n| n.starts_with("pre-migration-") && n.ends_with(".db"))
        .collect();
    names.sort();
    names
        .pop()
        .map(|n| bdir.join(n).display().to_string())
        .unwrap_or_default()
}

pub fn apply(
    conn: &Connection,
    db_path: &Path,
    data_dir: &Path,
    schema: &str,
) -> Result<MigrationReport, StoreError> {
    let found = version(conn)?;
    if found > CURRENT {
        return Err(StoreError::TooNew {
            found,
            known: CURRENT,
        });
    }
    let mut report = MigrationReport {
        from: found,
        to: found,
        ..Default::default()
    };
    let todo: Vec<&MigrationSpec> = MIGRATIONS.iter().filter(|m| m.version > found).collect();
    if todo.is_empty() {
        return Ok(report);
    }
    for m in todo {
        if m.data && has_data(conn) {
            let bk = backup(db_path, data_dir, &format!("v{}", m.version))?;
            match bk {
                Some(path) => report.backup = path.display().to_string(),
                None => {
                    return Err(StoreError::MigrationFailed {
                        version: m.version,
                        name: m.name.to_string(),
                        error: "a backup could not be taken".to_string(),
                    });
                }
            }
        }
        conn.execute_batch("BEGIN IMMEDIATE")
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
        let res = (m.up)(conn, schema).and_then(|cols| {
            set_version(conn, m.version)?;
            Ok(cols)
        });
        match res {
            Ok(cols) => {
                conn.execute_batch("COMMIT")
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
                for c in cols {
                    if !report.columns_added.contains(&c) {
                        report.columns_added.push(c);
                    }
                }
                report.applied.push((m.version, m.name));
                report.to = m.version;
            }
            Err(err) => {
                let _ = conn.execute_batch("ROLLBACK");
                return Err(StoreError::MigrationFailed {
                    version: m.version,
                    name: m.name.to_string(),
                    error: err.to_string(),
                });
            }
        }
    }
    Ok(report)
}

/// Undo only the newest migration (matching Python `migrations.downgrade`).
pub fn downgrade(
    conn: &Connection,
    db_path: &Path,
    data_dir: &Path,
) -> Result<(i64, i64, String, String), StoreError> {
    let found = version(conn)?;
    if found == 0 || found < CURRENT {
        return Err(StoreError::NeedRestore {
            to: found.saturating_sub(1),
            backup: newest_backup(data_dir),
        });
    }
    let Some(m) = MIGRATIONS.iter().find(|m| m.version == found) else {
        return Err(StoreError::NeedRestore {
            to: found - 1,
            backup: newest_backup(data_dir),
        });
    };
    let Some(down) = m.down else {
        return Err(StoreError::NeedRestore {
            to: found - 1,
            backup: newest_backup(data_dir),
        });
    };
    let bk = backup(db_path, data_dir, &format!("down-v{found}"))?.ok_or_else(|| {
        StoreError::MigrationFailed {
            version: found,
            name: m.name.to_string(),
            error: "a backup could not be taken".to_string(),
        }
    })?;
    conn.execute_batch("BEGIN IMMEDIATE")
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    match down(conn).and_then(|()| set_version(conn, found - 1)) {
        Ok(()) => {
            conn.execute_batch("COMMIT")
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok((
                found,
                found - 1,
                bk.display().to_string(),
                m.name.to_string(),
            ))
        }
        Err(err) => {
            let _ = conn.execute_batch("ROLLBACK");
            Err(StoreError::MigrationFailed {
                version: found,
                name: m.name.to_string(),
                error: err.to_string(),
            })
        }
    }
}

fn mig_baseline(conn: &Connection, schema: &str) -> Result<Vec<String>, StoreError> {
    let added = add_missing_columns(conn, schema)?;
    let _ = conn.execute_batch("INSERT INTO memory_fts(memory_fts) VALUES('rebuild')");
    Ok(added)
}

fn mig_delivered(conn: &Connection, _schema: &str) -> Result<Vec<String>, StoreError> {
    if table_columns(conn, "tasks")?.contains("delivered") {
        conn.execute("UPDATE tasks SET delivered=1 WHERE status='done'", [])
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    }
    Ok(Vec::new())
}

fn mig_ack_sent(conn: &Connection, _schema: &str) -> Result<Vec<String>, StoreError> {
    if table_columns(conn, "tasks")?.contains("ack_sent") {
        conn.execute("UPDATE tasks SET ack_sent=1", [])
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    }
    Ok(Vec::new())
}

fn mig_ack_sent_down(conn: &Connection) -> Result<(), StoreError> {
    if table_columns(conn, "tasks")?.contains("ack_sent") {
        conn.execute("UPDATE tasks SET ack_sent=0", [])
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    }
    Ok(())
}

fn mig_memory_chat(conn: &Connection, _schema: &str) -> Result<Vec<String>, StoreError> {
    let have = table_columns(conn, "memory")?;
    if have.is_empty() {
        return Ok(Vec::new());
    }
    let mut added = Vec::new();
    for (col, ddl) in [("chat_id", "chat_id TEXT"), ("words", "words TEXT")] {
        if !have.contains(col) {
            conn.execute_batch(&format!("ALTER TABLE memory ADD COLUMN {ddl}"))
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            added.push(format!("memory.{col}"));
        }
    }
    Ok(added)
}

fn mig_memory_chat_down(conn: &Connection) -> Result<(), StoreError> {
    let have = table_columns(conn, "memory")?;
    for col in ["words", "chat_id"] {
        if have.contains(col) {
            let _ = conn.execute_batch(&format!("ALTER TABLE memory DROP COLUMN {col}"));
        }
    }
    Ok(())
}

fn mig_photo_cache(conn: &Connection, _schema: &str) -> Result<Vec<String>, StoreError> {
    conn.execute_batch(PHOTO_CACHE_DDL)
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    conn.execute_batch(
        "CREATE INDEX IF NOT EXISTS idx_photo_cache_conv ON photo_cache(conversation)",
    )
    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    Ok(Vec::new())
}

fn mig_photo_cache_down(conn: &Connection) -> Result<(), StoreError> {
    conn.execute_batch("DROP TABLE IF EXISTS photo_cache")
        .map_err(|e| StoreError::Sqlite(e.to_string()))
}

fn mig_memory_standing(conn: &Connection, _schema: &str) -> Result<Vec<String>, StoreError> {
    let have = table_columns(conn, "memory")?;
    if have.is_empty() || have.contains("standing") {
        return Ok(Vec::new());
    }
    conn.execute_batch("ALTER TABLE memory ADD COLUMN standing INTEGER NOT NULL DEFAULT 0")
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    Ok(vec!["memory.standing".to_string()])
}

fn mig_memory_standing_down(conn: &Connection) -> Result<(), StoreError> {
    if table_columns(conn, "memory")?.contains("standing") {
        let _ = conn.execute_batch("ALTER TABLE memory DROP COLUMN standing");
    }
    Ok(())
}

fn mig_watches_created(conn: &Connection, _schema: &str) -> Result<Vec<String>, StoreError> {
    let have = table_columns(conn, "watches")?;
    if have.is_empty() {
        return Ok(Vec::new());
    }
    let mut added = Vec::new();
    if !have.contains("created") {
        conn.execute_batch("ALTER TABLE watches ADD COLUMN created REAL NOT NULL DEFAULT 0")
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
        added.push("watches.created".to_string());
    }
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0);
    conn.execute(
        "UPDATE watches SET created = COALESCE(NULLIF(last_fired, 0), ?) WHERE created = 0",
        [now],
    )
    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    Ok(added)
}

fn mig_watches_created_down(conn: &Connection) -> Result<(), StoreError> {
    if table_columns(conn, "watches")?.contains("created") {
        let _ = conn.execute_batch("ALTER TABLE watches DROP COLUMN created");
    }
    Ok(())
}

pub fn ensure_post_adoption_indexes(conn: &Connection) -> Result<(), StoreError> {
    for (name, target) in crate::schema::POST_ADOPTION_INDEXES {
        let sql = format!("CREATE INDEX IF NOT EXISTS {name} ON {target}");
        conn.execute_batch(&sql)
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    }
    Ok(())
}

pub fn ensure_vault_triggers(conn: &Connection) -> Result<(), StoreError> {
    for (src, tbl) in [("message", "messages"), ("memory", "memory")] {
        let sql = format!(
            "CREATE TRIGGER IF NOT EXISTS {tbl}_vault_unindex \
             AFTER DELETE ON {tbl} BEGIN \
             DELETE FROM vault_fts WHERE vault_fts MATCH 'ref : \"' || old.id || '\"' \
             AND source='{src}' AND ref=CAST(old.id AS TEXT); \
             END"
        );
        conn.execute_batch(&sql)
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    }
    Ok(())
}

/// Helper used by `SqliteStore::open` for tests checking `SCHEMA` integrity.
pub fn default_schema() -> &'static str {
    SCHEMA
}
