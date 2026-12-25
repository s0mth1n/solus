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

/// What his reply to a blocked report comes to.
#[derive(Debug, PartialEq)]
pub enum GrantReply {
    /// Not about a waiting access.
    NotOne,
    /// Several jobs wait and the reply names none: ask, never guess.
    Which(String),
    /// Grant these labels and resume their jobs.
    Grant(Vec<String>),
}

/// The grant is said in his own words: "it is in place, carry on". A refusal
/// uses some of the same words and is never a grant (VISION V78, V79).
pub fn read_grant(store: &dyn Store, text: &str) -> GrantReply {
    static CUE: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    static DECLINE: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let cue = CUE.get_or_init(|| {
        regex::Regex::new(r"(?i)\b(granted|approved|it'?s saved|i saved|i'?ve added|added the|in place|go ahead|use it|done,? use|it'?s there|it is there|i'?ve put it|put it in|it'?s set up|you can carry on with that|try again|have another go|signed in now|logged in now)\b").unwrap()
    });
    let decline = DECLINE.get_or_init(|| {
        regex::Regex::new(r"(?i)(?:^\s*(?:no|nope|nah|not now)\b|\b(?:don'?t (?:bother|grant|use|resume|start)|do not (?:bother|grant|use|resume)|never ?mind|leave it|forget it|cancel that|hand over what)\b)").unwrap()
    });
    let t = text.trim();
    if t.is_empty() || t.chars().count() > 300 || !cue.is_match(t) || decline.is_match(t) {
        return GrantReply::NotOne;
    }
    let needs = pending(store);
    if needs.is_empty() {
        return GrantReply::NotOne;
    }
    let words = |s: &str| -> std::collections::HashSet<String> {
        s.to_lowercase()
            .split(|c: char| !c.is_alphanumeric())
            .filter(|w| w.chars().count() >= 4)
            .map(str::to_string)
            .collect()
    };
    let said = words(t);
    let low = t.to_lowercase();
    let named: Vec<&AccessRecord> = needs
        .iter()
        .filter(|r| {
            low.contains(&r.label.to_lowercase())
                || words(&r.title).iter().any(|w| said.contains(w))
                || words(&r.label).iter().any(|w| said.contains(w))
        })
        .collect();
    let picked: Vec<&AccessRecord> = if needs.len() == 1 {
        needs.iter().collect()
    } else if !named.is_empty() {
        named
    } else {
        let jobs: Vec<String> = needs
            .iter()
            .take(3)
            .map(|r| format!("{} ({})", r.title, r.label))
            .collect();
        return GrantReply::Which(format!(
            "More than one job is waiting on me: {}. Which one is in place?",
            jobs.join("; ")
        ));
    };
    GrantReply::Grant(picked.iter().map(|r| r.label.clone()).collect())
}

#[cfg(test)]
mod grant_tests {
    use super::*;
    use stick_store::SqliteStore;

    #[test]
    fn a_grant_is_read_from_his_words_and_a_refusal_is_not() {
        let dir = std::env::temp_dir().join(format!("stick-grant-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let store = SqliteStore::open(&dir).unwrap();
        assert_eq!(read_grant(&store, "go ahead"), GrantReply::NotOne, "nothing waits");
        let block = |id, title: &str, label: &str| {
            record_block(&store, id, title, "login", label, "", "", "", "brief", 1.0);
        };
        block(1, "Download the bank statement", "HDFC netbanking");
        assert_eq!(read_grant(&store, "no, don't bother, leave it"), GrantReply::NotOne);
        assert_eq!(read_grant(&store, "what's the weather"), GrantReply::NotOne);
        assert_eq!(
            read_grant(&store, "ok it's in place now"),
            GrantReply::Grant(vec!["HDFC netbanking".to_string()])
        );
        block(2, "Post the newsletter", "mail password");
        assert!(matches!(read_grant(&store, "go ahead"), GrantReply::Which(_)));
        assert_eq!(
            read_grant(&store, "the newsletter one is in place"),
            GrantReply::Grant(vec!["mail password".to_string()])
        );
        let _ = std::fs::remove_dir_all(&dir);
    }
}
