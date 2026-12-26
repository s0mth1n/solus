//! Owner-facing memory and knowledge modules ported from `backend/stick`.
//!
//! Each module is a direct port of the Python source of truth for the parts
//! the running single-owner agent needs. Developer-only tooling (CLI entry
//! points, network embedding, git vault history) is skipped and named in
//! `NOTES.md`.

pub mod curator;
pub mod dream;
pub mod groups;
pub mod index;
pub mod memfiles;
pub mod pageparse;
pub mod people;
pub mod periods;
pub mod prompts;
pub mod style;
pub mod sysprompt;
pub mod timeline;
pub mod vault;
pub mod waimport;

use rusqlite::Connection;
use stick_core::Store;

/// Open a side connection to the store's SQLite file. The store trait keeps
/// `db_path()` so knowledge modules share the same database while keeping
/// `stick-store` out of their public API.
pub(crate) fn open_db(store: &dyn Store) -> Result<Connection, String> {
    let path = store
        .db_path()
        .ok_or_else(|| "store has no sqlite file".to_string())?;
    let conn = Connection::open(path).map_err(|e| e.to_string())?;
    let _ = conn.busy_timeout(std::time::Duration::from_secs(5));
    Ok(conn)
}

/// Today's owner-local date as YYYY-MM-DD.
pub fn owner_day(ts: f64, tz: &str) -> String {
    stick_core::tz::day_in(tz, ts).unwrap_or_else(|_| "1970-01-01".to_string())
}

/// True when the text looks like a credential; used to refuse skill/memfile
/// bodies and rendered work.
pub fn looks_secret(text: &str) -> bool {
    let redacted = stick_safety::redact::redact(text);
    redacted != text
}
