//! Persistent photo cache mirroring `backend/stick/photocache.py`.
//! Never deletes a photo whose message is still live in `messages`; caps apply
//! only to unreferenced backlog.

use std::fs;
use std::path::{Path, PathBuf};
use stick_core::Store;

pub const MAX_AGE_S: f64 = 7.0 * 86_400.0;
pub const MAX_PHOTOS_PER_CONV: usize = 40;
pub const MAX_BYTES_PER_CONV: i64 = 40 * 1024 * 1024;

pub fn root(data_dir: &Path) -> PathBuf {
    data_dir.join("photos")
}

pub fn keep(
    store: &dyn Store,
    path: &Path,
    conversation: &str,
    message_id: Option<&str>,
    now: f64,
) -> Result<i64, String> {
    let bytes = fs::metadata(path).map(|m| m.len() as i64).unwrap_or(0);
    store
        .photo_cache_keep(&path.to_string_lossy(), conversation, message_id, bytes, now)
        .map_err(|e| e.to_string())
}

pub fn kept(store: &dyn Store, conversation: &str) -> Vec<stick_core::PhotoCacheRow> {
    store
        .photo_cache_list(Some(conversation))
        .unwrap_or_default()
}

pub fn missing_line(path: &Path) -> String {
    format!(
        "The saved photo ({}) is no longer on disk.",
        path.file_name().and_then(|s| s.to_str()).unwrap_or("photo")
    )
}

pub fn still_referenced(store: &dyn Store, row: &stick_core::PhotoCacheRow) -> bool {
    match row.message_id.as_deref() {
        Some(mid) if !mid.trim().is_empty() => store.photo_message_live(mid).unwrap_or(false),
        _ => false,
    }
}

/// Remove every cached photo belonging to one exact cleared conversation.
pub fn forget_conversation(store: &dyn Store, conversation: &str) -> usize {
    let rows = store
        .photo_cache_list(Some(conversation))
        .unwrap_or_default();
    let mut removed = 0usize;
    for r in rows {
        let _ = fs::remove_file(&r.path);
        if store.photo_cache_delete(&r.path).unwrap_or(false) {
            removed += 1;
        }
    }
    removed
}

/// Sweep unreferenced backlog older than 7 days or beyond 40 photos / 40 MB per
/// conversation. Live-referenced photos are NEVER deleted.
pub fn sweep(store: &dyn Store, now: f64) -> usize {
    let all = store.photo_cache_list(None).unwrap_or_default();
    let mut by_conv: std::collections::BTreeMap<String, Vec<stick_core::PhotoCacheRow>> =
        std::collections::BTreeMap::new();
    for r in all {
        by_conv.entry(r.conversation.clone()).or_default().push(r);
    }
    let mut removed = 0usize;
    for (_conv, rows) in by_conv {
        let mut live_count = 0usize;
        let mut live_bytes = 0i64;
        let mut unref = Vec::new();
        for r in rows {
            if still_referenced(store, &r) {
                live_count += 1;
                live_bytes += r.bytes;
            } else {
                unref.push(r);
            }
        }
        // Oldest first for unreferenced entries.
        unref.sort_by(|a, b| a.added.partial_cmp(&b.added).unwrap_or(std::cmp::Ordering::Equal));
        let mut kept_count = live_count;
        let mut kept_bytes = live_bytes;
        let mut keep_rev = Vec::new();
        // Decide from newest to oldest so newest unreferenced photos survive caps.
        for r in unref.into_iter().rev() {
            let too_old = (now - r.added) > MAX_AGE_S;
            let over_count = kept_count + 1 > MAX_PHOTOS_PER_CONV;
            let over_bytes = kept_bytes + r.bytes > MAX_BYTES_PER_CONV;
            if too_old || over_count || over_bytes {
                let _ = fs::remove_file(&r.path);
                if store.photo_cache_delete(&r.path).unwrap_or(false) {
                    removed += 1;
                }
            } else {
                kept_count += 1;
                kept_bytes += r.bytes;
                keep_rev.push(r);
            }
        }
    }
    removed
}
