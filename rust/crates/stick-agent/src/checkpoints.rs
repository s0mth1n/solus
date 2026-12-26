//! Content-addressed file checkpoints, write ledger, and per-task undo.
//! Ported from `backend/stick/checkpoints.py` (validators originally from
//! Hermes `agent/checkpoints/manager.py`, MIT).

use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::{SystemTime, UNIX_EPOCH};

use regex::Regex;
use serde::{Deserialize, Serialize};
use stick_safety::crypto::{hex_encode, sha256};
use stick_safety::privatefs;

pub const VERSIONS_KEPT: usize = 50;
pub const BUDGET_BYTES: u64 = 200 * 1024 * 1024;
pub const LEDGER_KEPT: usize = 500;
pub const TASK_FILE_MAX_BYTES: u64 = 8 * 1024 * 1024;
pub const TASK_BYTES_MAX: u64 = 32 * 1024 * 1024;
pub const TASK_FILES_MAX: usize = 300;
pub const TASKS_KEPT: usize = 20;

const WHY_TOO_BIG: &str = "it was over the 8 MB a single copy may take";
const WHY_BUDGET: &str = "the task had used its 32 MB of copies";
const WHY_UNSEEN: &str = "no copy was taken before it changed";
const WHY_GIVEN_BACK: &str =
    "its copy was given back to keep the checkpoint store under its budget";

pub fn validate_ref(r: &str) -> Result<(), String> {
    static REF_RE: OnceLock<Regex> = OnceLock::new();
    let s = r.trim();
    if s.is_empty() {
        return Err("Empty reference".to_string());
    }
    if s.starts_with('-') {
        return Err(format!("Invalid reference (must not start with '-'): {s:?}"));
    }
    if !REF_RE
        .get_or_init(|| Regex::new(r"^[0-9a-fA-F]{4,64}$").unwrap())
        .is_match(s)
    {
        return Err(format!(
            "Invalid reference (expected 4-64 hex characters): {s:?}"
        ));
    }
    Ok(())
}

pub fn validate_rel_path(rel: &str, root: &Path) -> Result<(), String> {
    let s = rel.trim();
    if s.is_empty() {
        return Err("Empty file path".to_string());
    }
    if Path::new(s).is_absolute() {
        return Err(format!(
            "File path must be relative, got absolute path: {s:?}"
        ));
    }
    let base = fs::canonicalize(root).unwrap_or_else(|_| root.to_path_buf());
    let joined = base.join(s);
    let got = canonical_with_tail(&joined);
    if got != base && !got.starts_with(&base) {
        return Err(format!(
            "File path escapes the working directory via traversal: {s:?}"
        ));
    }
    Ok(())
}

fn canonical_with_tail(p: &Path) -> PathBuf {
    let mut clean = PathBuf::new();
    for c in p.components() {
        match c {
            std::path::Component::CurDir => {}
            std::path::Component::ParentDir => {
                clean.pop();
            }
            other => clean.push(other.as_os_str()),
        }
    }
    if let Ok(canon) = fs::canonicalize(&clean) {
        return canon;
    }
    let mut existing = clean.clone();
    let mut tail = Vec::new();
    while !existing.exists() {
        if let Some(name) = existing.file_name() {
            tail.push(name.to_os_string());
        } else {
            break;
        }
        if !existing.pop() {
            break;
        }
    }
    let mut base = fs::canonicalize(&existing).unwrap_or(existing);
    for t in tail.into_iter().rev() {
        base.push(t);
    }
    base
}

fn objects_dir(data_dir: &Path) -> PathBuf {
    data_dir.join("checkpoints").join("objects")
}

fn index_path(data_dir: &Path) -> PathBuf {
    data_dir.join("checkpoints").join("index.json")
}

fn ledger_path(data_dir: &Path) -> PathBuf {
    data_dir.join("checkpoints").join("writes.json")
}

fn tasks_dir(data_dir: &Path) -> PathBuf {
    data_dir.join("checkpoints").join("tasks")
}

pub fn task_key_ok(key: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^(?:task|turn)-[0-9]{1,24}$").unwrap())
        .is_match(key)
}

fn now_s() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn now_ns() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0)
}

fn atomic_write(path: &Path, body: &[u8]) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        privatefs::private_dir(parent, 0o700)?;
    }
    let mut tmp_os = path.as_os_str().to_os_string();
    tmp_os.push(".tmp");
    let tmp = PathBuf::from(tmp_os);
    privatefs::private_write(&tmp, body)?;
    fs::rename(&tmp, path)
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct VersionRow {
    #[serde(rename = "ref")]
    pub blob_ref: String,
    pub at: u64,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct LedgerRow {
    #[serde(rename = "ref")]
    pub blob_ref: String,
    pub at: u64,
    pub root: String,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct PendingEntry {
    pub sig: [u64; 2],
    #[serde(rename = "ref")]
    pub blob_ref: String,
    #[serde(default)]
    pub why: String,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct ChangeEntry {
    pub root: String,
    pub rel: String,
    pub kind: String,
    pub before: Option<String>,
    #[serde(default)]
    pub why: String,
    #[serde(default)]
    pub after: String,
    pub at: u64,
    #[serde(default)]
    pub undone: Option<u64>,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct TaskManifest {
    pub key: String,
    pub label: String,
    pub started: u64,
    pub updated: u64,
    pub updated_ns: u128,
    #[serde(default)]
    pub pending: BTreeMap<String, PendingEntry>,
    #[serde(default)]
    pub pending_bytes: u64,
    #[serde(default)]
    pub changes: BTreeMap<String, ChangeEntry>,
    #[serde(default)]
    pub untracked: usize,
}

#[derive(Clone, Debug)]
pub struct PruneReport {
    pub ok: bool,
    pub freed_bytes: u64,
    pub left_bytes: u64,
    pub dropped: usize,
    pub why: String,
}

#[derive(Clone, Debug)]
pub struct UndoResult {
    pub ok: bool,
    pub path: String,
    pub did: String,
    pub changed: bool,
    pub why: String,
}

fn read_index(data_dir: &Path) -> BTreeMap<String, Vec<VersionRow>> {
    fs::read_to_string(index_path(data_dir))
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn write_index(data_dir: &Path, idx: &BTreeMap<String, Vec<VersionRow>>) -> std::io::Result<()> {
    let body = serde_json::to_vec(idx).map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
    atomic_write(&index_path(data_dir), &body)
}

fn read_ledger(data_dir: &Path) -> Result<BTreeMap<String, LedgerRow>, String> {
    let p = ledger_path(data_dir);
    if !p.exists() {
        return Ok(BTreeMap::new());
    }
    let s = fs::read_to_string(&p)
        .map_err(|e| format!("the record of what tasks wrote could not be read: {e}"))?;
    serde_json::from_str(&s)
        .map_err(|e| format!("the record of what tasks wrote could not be parsed: {e}"))
}

fn write_ledger(data_dir: &Path, ledger: &BTreeMap<String, LedgerRow>) -> std::io::Result<()> {
    let body = serde_json::to_vec(ledger).map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
    atomic_write(&ledger_path(data_dir), &body)
}

pub fn file_ref(path: &Path) -> String {
    match fs::read(path) {
        Ok(bytes) => hex_encode(&sha256(&bytes)),
        Err(_) => String::new(),
    }
}

pub fn read_task(data_dir: &Path, key: &str) -> Option<TaskManifest> {
    if !task_key_ok(key) {
        return None;
    }
    fs::read_to_string(tasks_dir(data_dir).join(format!("{key}.json")))
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
}

fn write_task(data_dir: &Path, man: &TaskManifest) -> std::io::Result<()> {
    if !task_key_ok(&man.key) {
        return Ok(());
    }
    let body = serde_json::to_vec(man).map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
    atomic_write(&tasks_dir(data_dir).join(format!("{}.json", man.key)), &body)
}

pub fn list_tasks(data_dir: &Path) -> Result<Vec<TaskManifest>, String> {
    let dir = tasks_dir(data_dir);
    if !dir.exists() {
        return Ok(Vec::new());
    }
    let entries = fs::read_dir(&dir)
        .map_err(|e| format!("the kept task manifests could not be read: {e}"))?;
    let mut out = Vec::new();
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        if let Some(key) = name.strip_suffix(".json") {
            if task_key_ok(key) {
                if let Some(man) = read_task(data_dir, key) {
                    out.push(man);
                }
            }
        }
    }
    out.sort_by(|a, b| (b.updated_ns, b.updated).cmp(&(a.updated_ns, a.updated)));
    Ok(out)
}

fn referenced_index(idx: &BTreeMap<String, Vec<VersionRow>>) -> HashSet<String> {
    let mut set = HashSet::new();
    for rows in idx.values() {
        for r in rows {
            if !r.blob_ref.is_empty() {
                set.insert(r.blob_ref.clone());
            }
        }
    }
    set
}

fn task_refs(data_dir: &Path) -> HashSet<String> {
    let mut set = HashSet::new();
    for man in list_tasks(data_dir).unwrap_or_default() {
        for row in man.pending.values() {
            if !row.blob_ref.is_empty() {
                set.insert(row.blob_ref.clone());
            }
        }
        for row in man.changes.values() {
            if let Some(b) = &row.before {
                if !b.is_empty() {
                    set.insert(b.clone());
                }
            }
        }
    }
    set
}

pub fn prune(data_dir: &Path, budget: u64) -> PruneReport {
    let mut idx = read_index(data_dir);
    let obj_dir = objects_dir(data_dir);
    let mut freed = 0u64;
    let tasks = task_refs(data_dir);
    let mut live: HashSet<String> = referenced_index(&idx).union(&tasks).cloned().collect();

    if let Ok(entries) = fs::read_dir(&obj_dir) {
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            if name.ends_with(".tmp") || live.contains(&name) {
                continue;
            }
            let p = entry.path();
            if let Ok(meta) = fs::metadata(&p) {
                freed = freed.saturating_add(meta.len());
            }
            let _ = fs::remove_file(&p);
        }
    }

    let size_of = |r: &str| fs::metadata(obj_dir.join(r)).map(|m| m.len()).unwrap_or(0);
    let mut total: u64 = live.iter().map(|r| size_of(r)).sum();
    let mut dropped = 0usize;

    if total > budget {
        let mut flat: Vec<(u64, String, usize, String)> = Vec::new();
        for (rel, rows) in &idx {
            for (i, r) in rows.iter().enumerate() {
                if i + 1 == rows.len() {
                    continue; // never drop newest version
                }
                flat.push((r.at, rel.clone(), i, r.blob_ref.clone()));
            }
        }
        flat.sort_by_key(|x| x.0);
        let mut to_remove: BTreeMap<String, HashSet<usize>> = BTreeMap::new();
        let mut given_back = Vec::new();
        for (_at, rel, i, blob) in flat {
            if total <= budget {
                break;
            }
            to_remove.entry(rel).or_default().insert(i);
            given_back.push(blob);
            dropped += 1;
            total = total.saturating_sub(given_back.last().map(|b| size_of(b)).unwrap_or(0));
        }
        for (rel, drop_set) in to_remove {
            if let Some(rows) = idx.get_mut(&rel) {
                let kept: Vec<VersionRow> = rows
                    .iter()
                    .enumerate()
                    .filter(|(i, _)| !drop_set.contains(i))
                    .map(|(_, r)| r.clone())
                    .collect();
                *rows = kept;
            }
        }
        let _ = write_index(data_dir, &idx);
        live = referenced_index(&idx).union(&tasks).cloned().collect();
        for b in given_back {
            if !live.contains(&b) {
                let p = obj_dir.join(&b);
                freed = freed.saturating_add(size_of(&b));
                let _ = fs::remove_file(&p);
            }
        }
        total = live.iter().map(|r| size_of(r)).sum();
    }

    let ok = total <= budget;
    PruneReport {
        ok,
        freed_bytes: freed,
        left_bytes: total,
        dropped,
        why: if ok {
            String::new()
        } else {
            format!(
                "the copies in the store come to {} MB and the budget is {} MB, and every copy left is the newest of its file",
                total / (1024 * 1024),
                budget / (1024 * 1024)
            )
        },
    }
}

pub fn snapshot(data_dir: &Path, path: &Path, root: &Path) -> Result<String, String> {
    let Ok(body) = fs::read(path) else {
        return Ok(String::new());
    };
    let blob_ref = hex_encode(&sha256(&body));
    let obj_dir = objects_dir(data_dir);
    privatefs::private_dir(&obj_dir, 0o700).map_err(|e| e.to_string())?;
    let blob = obj_dir.join(&blob_ref);
    if !blob.exists() {
        atomic_write(&blob, &body).map_err(|e| e.to_string())?;
    }
    let base = fs::canonicalize(root).unwrap_or_else(|_| root.to_path_buf());
    let real = fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let rel = real
        .strip_prefix(&base)
        .unwrap_or(&real)
        .to_string_lossy()
        .into_owned();
    let mut idx = read_index(data_dir);
    let rows = idx.entry(rel).or_default();
    rows.push(VersionRow {
        blob_ref: blob_ref.clone(),
        at: now_s(),
    });
    if rows.len() > VERSIONS_KEPT {
        let start = rows.len() - VERSIONS_KEPT;
        rows.drain(0..start);
    }
    write_index(data_dir, &idx).map_err(|e| e.to_string())?;
    let pr = prune(data_dir, BUDGET_BYTES);
    if !pr.ok {
        return Err(pr.why);
    }
    Ok(blob_ref)
}

pub fn record_write(data_dir: &Path, path: &Path, root: &Path) -> Result<String, String> {
    let base = fs::canonicalize(root).unwrap_or_else(|_| root.to_path_buf());
    let real = fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let rel = real
        .strip_prefix(&base)
        .unwrap_or(&real)
        .to_string_lossy()
        .into_owned();
    let digest = file_ref(&real);
    let mut ledger = read_ledger(data_dir)?;
    ledger.insert(
        rel,
        LedgerRow {
            blob_ref: digest.clone(),
            at: now_s(),
            root: base.to_string_lossy().into_owned(),
        },
    );
    if ledger.len() > LEDGER_KEPT {
        let mut by_age: Vec<(u64, String)> = ledger.iter().map(|(k, v)| (v.at, k.clone())).collect();
        by_age.sort();
        for (_, k) in by_age.into_iter().take(ledger.len() - LEDGER_KEPT) {
            ledger.remove(&k);
        }
    }
    write_ledger(data_dir, &ledger).map_err(|e| e.to_string())?;
    Ok(digest)
}

pub fn task_prepare(data_dir: &Path, key: &str, files: &BTreeMap<String, [u64; 2]>, label: &str) -> Option<TaskManifest> {
    if !task_key_ok(key) {
        return None;
    }
    let mut man = read_task(data_dir, key).unwrap_or_else(|| TaskManifest {
        key: key.to_string(),
        label: if label.is_empty() { key.to_string() } else { label.to_string() },
        started: now_s(),
        updated: now_s(),
        updated_ns: now_ns(),
        pending: BTreeMap::new(),
        pending_bytes: 0,
        changes: BTreeMap::new(),
        untracked: 0,
    });
    let obj_dir = objects_dir(data_dir);
    let mut used = man.pending_bytes;
    for (path, sig) in files {
        if man.changes.contains_key(path) {
            continue;
        }
        if let Some(row) = man.pending.get(path) {
            if row.sig == *sig && !row.blob_ref.is_empty() && obj_dir.join(&row.blob_ref).exists() {
                continue;
            }
        }
        if sig[0] > TASK_FILE_MAX_BYTES {
            man.pending.insert(
                path.clone(),
                PendingEntry {
                    sig: *sig,
                    blob_ref: String::new(),
                    why: WHY_TOO_BIG.to_string(),
                },
            );
            continue;
        }
        if used.saturating_add(sig[0]) > TASK_BYTES_MAX {
            man.pending.insert(
                path.clone(),
                PendingEntry {
                    sig: *sig,
                    blob_ref: String::new(),
                    why: WHY_BUDGET.to_string(),
                },
            );
            continue;
        }
        let Ok(body) = fs::read(path) else {
            continue;
        };
        let blob_ref = hex_encode(&sha256(&body));
        let _ = privatefs::private_dir(&obj_dir, 0o700);
        let blob = obj_dir.join(&blob_ref);
        if !blob.exists() {
            let _ = atomic_write(&blob, &body);
        }
        used = used.saturating_add(body.len() as u64);
        man.pending.insert(
            path.clone(),
            PendingEntry {
                sig: *sig,
                blob_ref,
                why: String::new(),
            },
        );
    }
    man.pending_bytes = used;
    let _ = write_task(data_dir, &man);
    Some(man)
}

pub fn task_record(
    data_dir: &Path,
    key: &str,
    before: &BTreeMap<String, [u64; 2]>,
    after: &BTreeMap<String, [u64; 2]>,
    root_of: impl Fn(&Path) -> PathBuf,
    label: &str,
) -> Vec<(String, &'static str)> {
    if !task_key_ok(key) {
        return Vec::new();
    }
    let mut touched: Vec<(String, bool)> = Vec::new();
    for (p, sig) in after {
        if before.get(p) != Some(sig) {
            touched.push((p.clone(), true));
        }
    }
    for p in before.keys() {
        if !after.contains_key(p) {
            touched.push((p.clone(), false));
        }
    }
    if touched.is_empty() {
        return Vec::new();
    }
    let mut man = read_task(data_dir, key).unwrap_or_else(|| TaskManifest {
        key: key.to_string(),
        label: if label.is_empty() { key.to_string() } else { label.to_string() },
        started: now_s(),
        updated: now_s(),
        updated_ns: now_ns(),
        ..TaskManifest::default()
    });
    let obj_dir = objects_dir(data_dir);
    let now = now_s();
    let mut out = Vec::new();
    for (path, still_exists) in touched {
        let now_ref = if still_exists {
            file_ref(Path::new(&path))
        } else {
            String::new()
        };
        if let Some(existing) = man.changes.get_mut(&path) {
            existing.after = now_ref;
            existing.at = now;
            existing.undone = None;
            continue;
        }
        if man.changes.len() >= TASK_FILES_MAX {
            man.untracked += 1;
            continue;
        }
        let root_path = root_of(Path::new(&path));
        let root_canon = fs::canonicalize(&root_path).unwrap_or(root_path);
        let real = fs::canonicalize(&path).unwrap_or_else(|_| PathBuf::from(&path));
        let rel = real
            .strip_prefix(&root_canon)
            .unwrap_or(&real)
            .to_string_lossy()
            .into_owned();
        let (kind, before_ref, why) = if !before.contains_key(&path) {
            ("created", Some(String::new()), String::new())
        } else {
            let k = if still_exists { "edited" } else { "deleted" };
            let got = man.pending.remove(&path);
            let sig = before[&path];
            match got {
                Some(pe) if !pe.blob_ref.is_empty() && pe.sig == sig && obj_dir.join(&pe.blob_ref).exists() => {
                    (k, Some(pe.blob_ref), String::new())
                }
                Some(pe) => (k, None, if pe.why.is_empty() { WHY_UNSEEN.to_string() } else { pe.why }),
                None => (k, None, WHY_UNSEEN.to_string()),
            }
        };
        man.changes.insert(
            path.clone(),
            ChangeEntry {
                root: root_canon.to_string_lossy().into_owned(),
                rel,
                kind: kind.to_string(),
                before: before_ref,
                why,
                after: now_ref,
                at: now,
                undone: None,
            },
        );
        out.push((path, kind));
    }
    man.updated = now;
    man.updated_ns = now_ns();
    let _ = write_task(data_dir, &man);
    out
}

pub fn undo_hint(data_dir: &Path, key: &str) -> String {
    let Some(man) = read_task(data_dir, key) else {
        return String::new();
    };
    let rows: Vec<&ChangeEntry> = man.changes.values().filter(|r| r.undone.is_none()).collect();
    if rows.is_empty() {
        return String::new();
    }
    let back = rows.iter().filter(|r| r.before.is_some()).count();
    let n = rows.len();
    if n == 1 && back == 0 {
        return "This task changed 1 file, and no copy of it was kept, so it cannot be put back.".to_string();
    }
    let mut line = format!(
        "This task changed {n} file{}; task_changes with action undo puts {} back as {} before the task",
        if n == 1 { "" } else { "s" },
        if n == 1 {
            "it".to_string()
        } else if back == n {
            format!("all {back}")
        } else {
            format!("{back} of them")
        },
        if n == 1 { "it was" } else { "they were" }
    );
    if back < n && n > 1 {
        line.push_str(&format!(" ({} had no copy kept)", n - back));
    }
    line.push('.');
    line
}

pub fn task_undo_one(
    data_dir: &Path,
    key: &str,
    path: &str,
    allowed_roots: &[PathBuf],
    force: bool,
) -> UndoResult {
    let Some(mut man) = read_task(data_dir, key) else {
        return UndoResult {
            ok: false,
            path: path.to_string(),
            did: String::new(),
            changed: false,
            why: "the task did not change it".to_string(),
        };
    };
    let Some(row) = man.changes.get(path).cloned() else {
        return UndoResult {
            ok: false,
            path: path.to_string(),
            did: String::new(),
            changed: false,
            why: "the task did not change it".to_string(),
        };
    };
    if row.undone.is_some() {
        return UndoResult {
            ok: true,
            path: path.to_string(),
            did: "already".to_string(),
            changed: false,
            why: String::new(),
        };
    }
    let root = fs::canonicalize(&row.root).unwrap_or_else(|_| PathBuf::from(&row.root));
    let allowed = allowed_roots.iter().any(|a| {
        let ra = fs::canonicalize(a).unwrap_or_else(|_| a.clone());
        root == ra || root.starts_with(&ra)
    });
    if !allowed {
        return UndoResult {
            ok: false,
            path: path.to_string(),
            did: String::new(),
            changed: false,
            why: "it is outside the folders a task may change".to_string(),
        };
    }
    if let Err(why) = validate_rel_path(&row.rel, &root) {
        return UndoResult {
            ok: false,
            path: path.to_string(),
            did: String::new(),
            changed: false,
            why,
        };
    }
    let target = root.join(&row.rel);
    if fs::symlink_metadata(&target)
        .map(|m| m.file_type().is_symlink())
        .unwrap_or(false)
    {
        return UndoResult {
            ok: false,
            path: target.to_string_lossy().into_owned(),
            did: String::new(),
            changed: false,
            why: "a link now sits on the way to it, so I will not follow it".to_string(),
        };
    }
    let Some(before) = row.before.as_deref() else {
        return UndoResult {
            ok: false,
            path: target.to_string_lossy().into_owned(),
            did: String::new(),
            changed: false,
            why: format!(
                "no copy was kept, because {}",
                if row.why.is_empty() { WHY_UNSEEN } else { &row.why }
            ),
        };
    };
    let now_ref = file_ref(&target);
    if now_ref != row.after && !force {
        return UndoResult {
            ok: false,
            path: target.to_string_lossy().into_owned(),
            did: String::new(),
            changed: true,
            why: "it changed since the task left it, so I left it alone (say force to put it back anyway)".to_string(),
        };
    }
    if force && !now_ref.is_empty() {
        let _ = snapshot(data_dir, &target, &root);
    }
    let did = if !before.is_empty() {
        if let Err(why) = validate_ref(before) {
            return UndoResult {
                ok: false,
                path: target.to_string_lossy().into_owned(),
                did: String::new(),
                changed: false,
                why,
            };
        }
        let blob = objects_dir(data_dir).join(before.to_lowercase());
        let Ok(body) = fs::read(&blob) else {
            return UndoResult {
                ok: false,
                path: target.to_string_lossy().into_owned(),
                did: String::new(),
                changed: false,
                why: WHY_GIVEN_BACK.to_string(),
            };
        };
        if let Err(e) = atomic_write(&target, &body) {
            return UndoResult {
                ok: false,
                path: target.to_string_lossy().into_owned(),
                did: String::new(),
                changed: false,
                why: e.to_string(),
            };
        }
        "restored"
    } else {
        let _ = fs::remove_file(&target);
        "removed"
    };
    if let Some(entry) = man.changes.get_mut(path) {
        entry.undone = Some(now_s());
    }
    let _ = write_task(data_dir, &man);
    UndoResult {
        ok: true,
        path: target.to_string_lossy().into_owned(),
        did: did.to_string(),
        changed: false,
        why: String::new(),
    }
}

// ---- recording what a call changed ----

const WALK_MAX: usize = 20_000;
const WALK_SKIP: [&str; 8] = [".git", "node_modules", ".venv", "venv", "target", "__pycache__", ".cache", "dist"];

/// Every regular file under `root` with its size and time, links left alone.
fn folder_state(root: &Path) -> BTreeMap<String, [u64; 2]> {
    let mut out = BTreeMap::new();
    let mut dirs = vec![root.to_path_buf()];
    while let Some(dir) = dirs.pop() {
        for entry in fs::read_dir(&dir).into_iter().flatten().flatten() {
            let Ok(meta) = entry.path().symlink_metadata() else { continue };
            if meta.is_dir() {
                if !WALK_SKIP.contains(&entry.file_name().to_string_lossy().as_ref()) {
                    dirs.push(entry.path());
                }
            } else if meta.is_file() && out.len() < WALK_MAX {
                let at = meta
                    .modified()
                    .ok()
                    .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                    .map_or(0, |d| d.as_nanos() as u64);
                out.insert(entry.path().to_string_lossy().into_owned(), [meta.len(), at]);
            }
        }
    }
    out
}

/// Run a tool, keeping a copy of the working files first when it can write, so
/// "undo what that task changed" has something to put back.
pub(crate) async fn call_tracked(
    tool: &dyn stick_core::Tool,
    args: serde_json::Value,
    ctx: &stick_core::ToolContext,
) -> Result<stick_core::ToolOutput, stick_core::ToolError> {
    let name = tool.spec().name;
    if tool.access_mode() != stick_core::AccessMode::Write || name == "task_changes" || name == "restore_file" {
        return tool.call(args, ctx).await;
    }
    let (key, label) = match (ctx.task_id, ctx.origin_msg) {
        (Some(id), _) => (format!("task-{id}"), format!("task {id}")),
        (None, Some(mid)) if mid >= 0 => (format!("turn-{mid}"), "a chat turn".to_string()),
        _ => return tool.call(args, ctx).await,
    };
    let root = ctx.data_dir.join("out");
    let before = folder_state(&root);
    let first = read_task(&ctx.data_dir, &key).map_or(true, |m| m.changes.is_empty());
    task_prepare(&ctx.data_dir, &key, &before, &label);
    let result = tool.call(args, ctx).await;
    let after = folder_state(&root);
    let changed = task_record(&ctx.data_dir, &key, &before, &after, |_| root.clone(), &label);
    // A call that changed nothing leaves no record to push real ones out.
    if first && changed.is_empty() {
        let _ = fs::remove_file(tasks_dir(&ctx.data_dir).join(format!("{key}.json")));
    }
    match result {
        Ok(mut out) if first && !changed.is_empty() => {
            let hint = undo_hint(&ctx.data_dir, &key);
            if !hint.is_empty() {
                out.text = format!("{}\n note: {hint}", out.text);
            }
            Ok(out)
        }
        other => other,
    }
}
