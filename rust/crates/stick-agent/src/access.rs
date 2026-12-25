//! Missing-access manifest, isolation, and automatic grant-resume support
//! (VISION V77, V78, V79).
//!
//! Records exactly what is missing, what is already done and waiting, and what
//! unblocks the job. Other jobs are never halted when one job is locked out, and
//! granting the missing access returns matching tasks with their full original
//! brief so the resumed result covers the whole original ask.

use stick_core::{AccessRecord, Store};

pub const MANIFEST_KV: &str = "access_manifest";

pub fn list(store: &dyn Store) -> Vec<AccessRecord> {
    store
        .kv_get(MANIFEST_KV)
        .ok()
        .flatten()
        .and_then(|raw| serde_json::from_str::<Vec<AccessRecord>>(&raw).ok())
        .unwrap_or_default()
}

fn save(store: &dyn Store, rows: &[AccessRecord]) {
    if let Ok(raw) = serde_json::to_string(rows) {
        let _ = store.kv_set(MANIFEST_KV, &raw);
    }
}

#[allow(clippy::too_many_arguments)]
pub fn record_block(
    store: &dyn Store,
    task_id: i64,
    title: &str,
    kind: &str,
    label: &str,
    why: &str,
    done_so_far: &str,
    unblock_hint: &str,
    original_brief: &str,
    now: f64,
) -> AccessRecord {
    let mut rows = list(store);
    rows.retain(|r| !(r.task_id == task_id && !r.granted));
    let rec = AccessRecord {
        task_id,
        title: title.to_string(),
        kind: kind.to_string(),
        label: label.to_string(),
        why: why.to_string(),
        done_so_far: done_so_far.to_string(),
        unblock_hint: if unblock_hint.trim().is_empty() {
            format!("Grant {kind} access for {label}")
        } else {
            unblock_hint.to_string()
        },
        original_brief: original_brief.to_string(),
        created: now,
        granted: false,
    };
    rows.push(rec.clone());
    save(store, &rows);
    rec
}

/// Format the precise owner-facing report for a blocked job (VISION V77).
pub fn format_blocker(rec: &AccessRecord) -> String {
    let mut parts = vec![format!(
        "\"{}\" is blocked waiting on {} access ({}).",
        rec.title, rec.kind, rec.label
    )];
    if !rec.why.trim().is_empty() {
        parts.push(format!("Why: {}.", rec.why.trim().trim_end_matches('.')));
    }
    if !rec.done_so_far.trim().is_empty() {
        parts.push(format!(
            "Already done and waiting: {}.",
            rec.done_so_far.trim().trim_end_matches('.')
        ));
    }
    parts.push(format!(
        "To unblock: {}.",
        rec.unblock_hint.trim().trim_end_matches('.')
    ));
    parts.join(" ")
}

/// Mark matching access records granted and return the tasks to resume with
/// their full original briefs (VISION V78).
pub fn mark_granted(store: &dyn Store, target_label: &str) -> Vec<AccessRecord> {
    let needle = target_label.trim().to_ascii_lowercase();
    if needle.is_empty() {
        return Vec::new();
    }
    let mut rows = list(store);
    let mut resumed = Vec::new();
    for r in &mut rows {
        if r.granted {
            continue;
        }
        let lbl = r.label.to_ascii_lowercase();
        let kind = r.kind.to_ascii_lowercase();
        if lbl == needle || lbl.contains(&needle) || needle.contains(&lbl) || kind == needle {
            r.granted = true;
            resumed.push(r.clone());
        }
    }
    if !resumed.is_empty() {
        save(store, &rows);
    }
    resumed
}

pub fn pending(store: &dyn Store) -> Vec<AccessRecord> {
    list(store).into_iter().filter(|r| !r.granted).collect()
}
