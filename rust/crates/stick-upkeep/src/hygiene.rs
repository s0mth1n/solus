//! Repo-wide Python hygiene sweep, mirroring `backend/stick/hygiene.py`.
//!
//! Conservative dead-code checks report what was skipped (`string`, `public`,
//! `decorated`, `dunder`, `entry`, `test`). Never modifies any file.

#![deny(unsafe_code)]

use crate::review::{self, Finding, HIGH, LOW, MEDIUM};
use regex::Regex;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

pub const MAX_FILES: usize = 400;
pub const MAX_BYTES: u64 = 400_000;
pub const MAX_FINDINGS: usize = 60;
const SKIP_DIRS: &[&str] = &[
    ".git",
    "__pycache__",
    "node_modules",
    "out",
    ".venv",
    "venv",
    "build",
    "dist",
    ".mypy_cache",
    ".pytest_cache",
];

const HYGIENE_REVIEW_CLASSES: &[&str] = &[
    "swallowed exception",
    "test cannot fail",
    "resource leak",
    "unhandled path",
    "race",
];

pub(crate) fn todo_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)(?://|#)\s*(TODO|FIXME|XXX|HACK)\b[:\s]*(.*)").unwrap())
}

fn def_line_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(").unwrap())
}

fn any_def_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*(?:async\s+)?def\s+\w+").unwrap())
}

fn word_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\b(\w+)\b").unwrap())
}

fn str_ident_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"['"]([A-Za-z_]\w*)['"]"#).unwrap())
}

fn getattr_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"getattr\([^,]+,\s*['"](\w+)['"]"#).unwrap())
}

fn from_import_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)^\s*from\s+\S+\s+import\s+(.+)$").unwrap())
}

fn severity_rank(s: &str) -> u8 {
    match s {
        HIGH => 0,
        MEDIUM => 1,
        LOW => 2,
        _ => 9,
    }
}

fn class_rank(c: &str) -> u8 {
    match c {
        "swallowed exception" | "test cannot fail" => 0,
        "never called" => 1,
        "defined twice" => 2,
        "resource leak" => 3,
        "unrecorded decision" => 4,
        _ => 9,
    }
}

#[derive(Debug, Clone)]
pub struct HygieneReport {
    pub root: PathBuf,
    pub files: usize,
    pub findings: Vec<Finding>,
    pub all_findings: Vec<Finding>,
    pub by_class: BTreeMap<String, usize>,
    pub total: usize,
    pub skipped: BTreeMap<String, usize>,
    pub text: String,
}

fn walk_py(dir: &Path, out: &mut Vec<PathBuf>) {
    if out.len() >= MAX_FILES {
        return;
    }
    let Ok(rd) = fs::read_dir(dir) else {
        return;
    };
    let mut entries: Vec<PathBuf> = rd.flatten().map(|e| e.path()).collect();
    entries.sort();
    let mut subdirs = Vec::new();
    for p in entries {
        let name = p
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        let Ok(meta) = fs::symlink_metadata(&p) else {
            continue;
        };
        if meta.is_dir() {
            if !name.starts_with('.') && !SKIP_DIRS.contains(&name.as_str()) {
                subdirs.push(p);
            }
        } else if meta.is_file() && name.ends_with(".py") && meta.len() <= MAX_BYTES {
            out.push(p);
            if out.len() >= MAX_FILES {
                return;
            }
        }
    }
    for sub in subdirs {
        walk_py(&sub, out);
        if out.len() >= MAX_FILES {
            return;
        }
    }
}

fn read_capped(path: &Path) -> String {
    let Ok(bytes) = fs::read(path) else {
        return String::new();
    };
    let cap = (MAX_BYTES as usize).min(bytes.len());
    String::from_utf8_lossy(&bytes[..cap]).into_owned()
}

struct TopDef {
    name: String,
    line: usize,
    decorated: bool,
    body_norm: String,
}

/// Extract top-level Python `def`/`async def` declarations and normalized bodies
/// while skipping triple-quoted string literals.
fn top_defs(text: &str) -> Vec<TopDef> {
    let lines: Vec<&str> = text.lines().collect();
    let mut defs = Vec::new();
    let mut triple: Option<&'static str> = None;
    let mut i = 0usize;
    while i < lines.len() {
        let line = lines[i];
        if let Some(q) = triple {
            if line.contains(q) {
                triple = None;
            }
            i += 1;
            continue;
        }
        if let Some(caps) = def_line_re().captures(line) {
            let name = caps[1].to_string();
            let mut decorated = false;
            let mut back = i;
            while back > 0 {
                let prev = lines[back - 1].trim();
                if prev.starts_with('@') {
                    decorated = true;
                    break;
                }
                if prev.is_empty() || prev.starts_with('#') {
                    back -= 1;
                    continue;
                }
                break;
            }
            let mut body = vec![line];
            let mut j = i + 1;
            while j < lines.len() {
                let nxt = lines[j];
                let t = nxt.trim();
                if !t.is_empty()
                    && !nxt.starts_with(' ')
                    && !nxt.starts_with('\t')
                    && !t.starts_with('#')
                    && !t.starts_with(')')
                    && !t.starts_with(']')
                {
                    break;
                }
                body.push(nxt);
                j += 1;
            }
            let body_norm = body
                .join(" ")
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ");
            defs.push(TopDef {
                name,
                line: i + 1,
                decorated,
                body_norm,
            });
            i = j;
            continue;
        }
        let trimmed = line.trim();
        let d_count = trimmed.matches("\"\"\"").count();
        let s_count = trimmed.matches("'''").count();
        if d_count % 2 == 1 {
            triple = Some("\"\"\"");
        } else if s_count % 2 == 1 {
            triple = Some("'''");
        }
        i += 1;
    }
    defs
}

fn used_names(text: &str) -> HashSet<String> {
    let mut used = HashSet::new();
    for line in text.lines() {
        if any_def_re().is_match(line) {
            continue;
        }
        for m in word_re().find_iter(line) {
            used.insert(m.as_str().to_string());
        }
    }
    used
}

fn public_names(texts: &HashMap<PathBuf, String>) -> HashSet<String> {
    let mut out = HashSet::new();
    for (path, text) in texts {
        let base = path
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        if !base.starts_with("__init__") {
            continue;
        }
        for caps in str_ident_re().captures_iter(text) {
            out.insert(caps[1].to_string());
        }
        for caps in from_import_re().captures_iter(text) {
            out.insert(caps[1].to_string());
        }
    }
    out
}

pub fn sweep(root: &Path) -> HygieneReport {
    let mut paths = Vec::new();
    walk_py(root, &mut paths);
    let mut texts: HashMap<PathBuf, String> = HashMap::new();
    for p in &paths {
        texts.insert(p.clone(), read_capped(p));
    }

    let mut strings = HashSet::new();
    let mut used = HashSet::new();
    let mut defined: BTreeMap<String, Vec<(PathBuf, TopDef)>> = BTreeMap::new();
    for (p, text) in &texts {
        for caps in str_ident_re().captures_iter(text) {
            strings.insert(caps[1].to_string());
        }
        for caps in getattr_re().captures_iter(text) {
            strings.insert(caps[1].to_string());
        }
        used.extend(used_names(text));
        for d in top_defs(text) {
            defined
                .entry(d.name.clone())
                .or_default()
                .push((p.clone(), d));
        }
    }
    let public = public_names(&texts);

    let mut skipped: BTreeMap<String, usize> = BTreeMap::new();
    let mut raw: Vec<Finding> = Vec::new();

    for (name, where_list) in &defined {
        for (p, d) in where_list {
            let p_norm = p.to_string_lossy().replace('\\', "/");
            if name.starts_with("__") && name.ends_with("__") {
                *skipped.entry("dunder".to_string()).or_insert(0) += 1;
                continue;
            }
            if name == "main" {
                *skipped.entry("entry".to_string()).or_insert(0) += 1;
                continue;
            }
            if name.starts_with("test_") || p_norm.contains("/tests/") {
                *skipped.entry("test".to_string()).or_insert(0) += 1;
                continue;
            }
            if d.decorated {
                *skipped.entry("decorated".to_string()).or_insert(0) += 1;
                continue;
            }
            if public.contains(name) {
                *skipped.entry("public".to_string()).or_insert(0) += 1;
                continue;
            }
            if strings.contains(name) {
                *skipped.entry("string".to_string()).or_insert(0) += 1;
                continue;
            }
            if used.contains(name) {
                continue;
            }
            if name.starts_with('_') {
                *skipped.entry("public".to_string()).or_insert(0) += 1;
                continue;
            }
            raw.push(Finding {
                class: "never called".to_string(),
                path: p.to_string_lossy().into_owned(),
                line: d.line,
                severity: MEDIUM.to_string(),
                cost: format!(
                    "nothing in this repo calls {name}, so it is code he pays to keep and nothing pays him back"
                ),
                name: Some(name.clone()),
            });
        }
    }

    // Duplicate module-level definitions with identical normalized bodies.
    for (name, where_list) in &defined {
        if where_list.len() < 2 || name.starts_with("__") {
            continue;
        }
        let mut files: Vec<&PathBuf> = Vec::new();
        let mut bodies = HashSet::new();
        for (p, d) in where_list {
            if !files.contains(&p) {
                files.push(p);
            }
            bodies.insert(d.body_norm.as_str());
        }
        if files.len() < 2 || bodies.len() != 1 {
            continue;
        }
        let only = *bodies.iter().next().unwrap_or(&"");
        if only.is_empty() {
            continue;
        }
        files.sort();
        let names: Vec<String> = files
            .iter()
            .take(4)
            .filter_map(|f| f.file_name().map(|n| n.to_string_lossy().into_owned()))
            .collect();
        let (first_p, first_d) = &where_list[0];
        raw.push(Finding {
            class: "defined twice".to_string(),
            path: first_p.to_string_lossy().into_owned(),
            line: first_d.line,
            severity: MEDIUM.to_string(),
            cost: format!(
                "{name} is the same function in {}, so a fix to one leaves the other broken",
                names.join(", ")
            ),
            name: Some(name.clone()),
        });
    }

    for (p, text) in &texts {
        let ps = p.to_string_lossy().into_owned();
        for f in review::review_text(text, &ps) {
            if HYGIENE_REVIEW_CLASSES.contains(&f.class.as_str()) {
                raw.push(f);
            }
        }
        for (i, line) in text.lines().enumerate() {
            if let Some(caps) = todo_re().captures(line) {
                let tag = caps[1].to_ascii_uppercase();
                let note_raw = caps.get(2).map(|m| m.as_str().trim()).unwrap_or("");
                let note: String = if note_raw.is_empty() {
                    "no note".to_string()
                } else {
                    note_raw.chars().take(80).collect()
                };
                raw.push(Finding {
                    class: "unrecorded decision".to_string(),
                    path: ps.clone(),
                    line: i + 1,
                    severity: LOW.to_string(),
                    cost: format!(
                        "a {tag} here names a decision nobody wrote down ({note}), so the next person to touch it has to guess"
                    ),
                    name: None,
                });
            }
        }
    }

    let mut seen = HashSet::new();
    let mut uniq = Vec::new();
    for f in raw {
        let abs = fs::canonicalize(&f.path)
            .unwrap_or_else(|_| PathBuf::from(&f.path))
            .to_string_lossy()
            .into_owned();
        let key = (f.class.clone(), abs, f.line);
        if seen.insert(key) {
            uniq.push(f);
        }
    }
    uniq.sort_by(|a, b| {
        severity_rank(&a.severity)
            .cmp(&severity_rank(&b.severity))
            .then_with(|| class_rank(&a.class).cmp(&class_rank(&b.class)))
            .then_with(|| a.path.cmp(&b.path))
            .then_with(|| a.line.cmp(&b.line))
    });

    let mut by_class = BTreeMap::new();
    for f in &uniq {
        *by_class.entry(f.class.clone()).or_insert(0) += 1;
    }
    let total = uniq.len();
    let findings = uniq.iter().take(MAX_FINDINGS).cloned().collect();
    let mut report = HygieneReport {
        root: root.to_path_buf(),
        files: paths.len(),
        findings,
        all_findings: uniq,
        by_class,
        total,
        skipped,
        text: String::new(),
    };
    report.text = render(&report);
    report
}

pub fn render(res: &HygieneReport) -> String {
    let base = res
        .root
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| res.root.display().to_string());
    let mut lines = vec![format!(
        "I swept {} python file{} under {base} and found {} thing{}. I changed nothing.",
        res.files,
        if res.files == 1 { "" } else { "s" },
        res.total,
        if res.total == 1 { "" } else { "s" }
    )];
    if !res.skipped.is_empty() {
        let bits: Vec<String> = res
            .skipped
            .iter()
            .map(|(k, v)| {
                let why = match k.as_str() {
                    "string" => "only referenced by name in a string or a getattr",
                    "public" => "exported or private by convention",
                    "decorated" => "decorated, so something else registers them",
                    "dunder" => "dunder",
                    "entry" => "entry points (main)",
                    "test" => "tests",
                    other => other,
                };
                format!("{v} {why}")
            })
            .collect();
        lines.push(format!("I did not judge {}.", bits.join("; ")));
    }
    if res.total == 0 {
        lines.push(String::new());
        lines.push("Nothing here looks like it would cost you later. That is the whole finding.".to_string());
        return lines.join("\n");
    }
    if !res.by_class.is_empty() {
        let mut by_vec: Vec<(&String, &usize)> = res.by_class.iter().collect();
        by_vec.sort_by_key(|(k, _)| class_rank(k));
        let summary: Vec<String> = by_vec.into_iter().map(|(k, v)| format!("{k} {v}")).collect();
        lines.push(String::new());
        lines.push(format!("By kind: {}.", summary.join(", ")));
    }
    lines.push(String::new());
    lines.push("Worst first:".to_string());
    let mut shown = HashSet::new();
    for f in res.all_findings.iter().take(5) {
        shown.insert(f.class.clone());
        let name = Path::new(&f.path)
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_else(|| f.path.clone());
        lines.push(String::new());
        lines.push(format!("{} - {name}:{} - {}", f.severity.to_uppercase(), f.line, f.class));
        lines.push(format!("  {}", f.cost));
    }
    for f in res.all_findings.iter().skip(5) {
        if shown.contains(&f.class) {
            continue;
        }
        shown.insert(f.class.clone());
        let name = Path::new(&f.path)
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_else(|| f.path.clone());
        lines.push(String::new());
        lines.push(format!("{} - {name}:{} - {}", f.severity.to_uppercase(), f.line, f.class));
        lines.push(format!("  {}", f.cost));
    }
    if res.total > shown.len() {
        lines.push(String::new());
        lines.push(format!("... and {} more in these kinds.", res.total - shown.len()));
    }
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(1);

    #[test]
    fn finds_dead_duplicate_and_todo_while_skipping_decorated_and_string() {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "stick-hygiene-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        fs::write(
            dir.join("a.py"),
            "def orphan():\n    return 1\n\ndef dup():\n    return 2\n\n@route\ndef hook():\n    pass\n\ndef by_str():\n    pass\nX = 'by_str'\n# TODO decide later\n",
        )
        .unwrap();
        fs::write(dir.join("b.py"), "def dup():\n    return 2\n").unwrap();

        let rep = sweep(&dir);
        assert_eq!(rep.files, 2);
        assert!(rep.all_findings.iter().any(|f| f.class == "never called" && f.name.as_deref() == Some("orphan")));
        assert!(rep.all_findings.iter().any(|f| f.class == "defined twice" && f.name.as_deref() == Some("dup")));
        assert!(rep.all_findings.iter().any(|f| f.class == "unrecorded decision"));
        assert!(!rep.all_findings.iter().any(|f| f.name.as_deref() == Some("hook")));
        assert!(!rep.all_findings.iter().any(|f| f.name.as_deref() == Some("by_str")));
        assert!(rep.skipped.get("decorated").copied().unwrap_or(0) >= 1);
        assert!(rep.skipped.get("string").copied().unwrap_or(0) >= 1);
        let _ = fs::remove_dir_all(&dir);
    }
}
