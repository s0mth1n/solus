//! Code tools ported from `backend/stick` one at a time.
//! `review_code`, `review_change`, `export_patch`, `verify_code`,
//! `project_map`, `worktree`, `review_conventions`, `fix_finding`,
//! `fix_change_finding`, `fix_batch`, `hygiene_sweep`, `hygiene_fix`,
//! `hygiene_gate`.

#![deny(unsafe_code)]

use crate::tools_approval::{looks_secret, str_arg};
use crate::tools_files::resolve_tool_path;
use crate::{codepatch, repo, AgentShared, WeakAgentOps};
use async_trait::async_trait;
use regex::Regex;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs;
use std::process::{Command, Stdio};
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};
use stick_core::{AccessMode, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_safety::{deny, redact as safe_redact};
use stick_upkeep::review as upkeep_review;

// ---------------- shared path helpers ----------------

fn basename(path: &str) -> String {
    Path::new(path)
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_else(|| path.to_string())
}

fn read_capped(path: &Path, max_bytes: usize) -> String {
    let Ok(bytes) = fs::read(path) else {
        return String::new();
    };
    let n = bytes.len().min(max_bytes);
    String::from_utf8_lossy(&bytes[..n]).into_owned()
}

fn path_abs(path: &Path) -> PathBuf {
    fs::canonicalize(path).unwrap_or_else(|_| {
        if path.is_absolute() {
            path.to_path_buf()
        } else {
            std::env::current_dir()
                .unwrap_or_else(|_| PathBuf::from("."))
                .join(path)
        }
    })
}

// ---------------- review_code ----------------

const REVIEW_MAX_FILES: usize = 200;
const REVIEW_MAX_BYTES: usize = 400_000;
const REVIEW_MAX_DEPTH: usize = 4;
const REVIEW_MAX_FINDINGS: usize = 40;
const CODE_EXT: &[&str] = &[
    ".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".sh", ".bash", ".go", ".rb",
];

#[derive(Clone, Debug)]
pub(crate) struct CodeFinding {
    pub class: String,
    pub path: String,
    pub line: usize,
    pub severity: String,
    pub cost: String,
    pub attribution: String,
}

fn rank(sev: &str) -> u8 {
    match sev {
        "high" => 0,
        "medium" => 1,
        "low" => 2,
        _ => 9,
    }
}

fn from_upkeep(f: upkeep_review::Finding) -> CodeFinding {
    CodeFinding {
        class: f.class,
        path: f.path,
        line: f.line,
        severity: f.severity,
        cost: f.cost,
        attribution: String::new(),
    }
}

pub(crate) fn review_file_findings(path: &Path) -> Vec<CodeFinding> {
    let text = read_capped(path, REVIEW_MAX_BYTES);
    let ps = path.to_string_lossy().into_owned();
    upkeep_review::review_text(&text, &ps)
        .into_iter()
        .map(from_upkeep)
        .collect()
}

struct ReviewReport {
    what: String,
    files: Vec<String>,
    skipped: Vec<String>,
    findings: Vec<CodeFinding>,
    text: String,
}

fn review_render(res: &ReviewReport) -> String {
    let mut head = format!(
        "I reviewed {}",
        if res.what.is_empty() { "nothing" } else { &res.what }
    );
    if !res.files.is_empty() {
        head.push_str(&format!(
            " ({} file{})",
            res.files.len(),
            if res.files.len() == 1 { "" } else { "s" }
        ));
    }
    head.push_str(". I did not change anything.");
    let mut lines = vec![head];
    if !res.skipped.is_empty() {
        let shown: Vec<String> = res.skipped.iter().take(6).cloned().collect();
        let mut s = format!("I did not read: {}.", shown.join("; "));
        if res.skipped.len() > 6 {
            s.push_str(" ...");
        }
        lines.push(s);
    }
    if res.findings.is_empty() {
        lines.push(String::new());
        lines.push(
            "Nothing here looks like it would cost you anything. That is the whole finding: I would rather say that than invent one."
                .to_string(),
        );
        return lines.join("\n");
    }
    lines.push(String::new());
    lines.push(format!(
        "{} thing{} worth fixing, worst first:",
        res.findings.len(),
        if res.findings.len() == 1 { "" } else { "s" }
    ));
    for f in &res.findings {
        lines.push(String::new());
        lines.push(format!(
            "{} - {}:{} - {}",
            f.severity.to_uppercase(),
            basename(&f.path),
            f.line,
            f.class
        ));
        lines.push(format!("  {}", f.cost));
    }
    lines.join("\n")
}

fn is_code_path(path: &Path) -> bool {
    let name = path.to_string_lossy();
    CODE_EXT.iter().any(|ext| name.ends_with(ext))
}

fn walk_code(root: &Path, dir: &Path, depth: usize, files: &mut Vec<PathBuf>, skipped: &mut Vec<String>) {
    if depth >= REVIEW_MAX_DEPTH {
        skipped.push(format!(
            "deeper than {} folders under {}",
            REVIEW_MAX_DEPTH,
            root.to_string_lossy()
        ));
        return;
    }
    let Ok(rd) = fs::read_dir(dir) else {
        return;
    };
    let mut entries: Vec<PathBuf> = rd.flatten().map(|e| e.path()).collect();
    entries.sort();
    for p in entries {
        let name = p
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        let meta = match fs::symlink_metadata(&p) {
            Ok(m) => m,
            Err(_) => continue,
        };
        if meta.is_dir() {
            if !name.starts_with('.') && name != "__pycache__" && name != "node_modules" {
                walk_code(root, &p, depth + 1, files, skipped);
            }
            continue;
        }
        if !meta.is_file() || !is_code_path(&p) {
            continue;
        }
        if files.len() >= REVIEW_MAX_FILES {
            if !skipped.iter().any(|s| s.starts_with("more than")) {
                skipped.push(format!("more than {} files", REVIEW_MAX_FILES));
            }
            return;
        }
        if meta.len() > REVIEW_MAX_BYTES as u64 {
            skipped.push(format!(
                "{} (larger than {} bytes)",
                p.to_string_lossy(),
                REVIEW_MAX_BYTES
            ));
            continue;
        }
        files.push(p);
    }
}

fn from_patch(text: &str, label: &str) -> Vec<(String, usize, String)> {
    static PLUS_RE: OnceLock<Regex> = OnceLock::new();
    let plus_re = PLUS_RE.get_or_init(|| Regex::new(r"\+(\d+)").unwrap());
    let mut out = Vec::new();
    let mut cur = label.to_string();
    let mut lineno = 0usize;
    for line in text.lines() {
        if let Some(rest) = line.strip_prefix("+++ ") {
            let p = rest.trim();
            cur = p.strip_prefix("b/").unwrap_or(p).to_string();
            lineno = 0;
            continue;
        }
        if line.starts_with("@@") {
            lineno = plus_re
                .captures(line)
                .and_then(|c| c[1].parse::<usize>().ok())
                .map(|n| n.saturating_sub(1))
                .unwrap_or(0);
            continue;
        }
        if line.starts_with('+') && !line.starts_with("+++") {
            lineno += 1;
            out.push((cur.clone(), lineno, line[1..].to_string()));
        } else if !line.starts_with('-') {
            lineno += 1;
        }
    }
    out
}

fn review_target(target: Option<&Path>, diff_text: &str) -> ReviewReport {
    if !diff_text.trim().is_empty() {
        let pieces = from_patch(diff_text, "the diff");
        let mut per_file: BTreeMap<String, Vec<(usize, String)>> = BTreeMap::new();
        for (path, line, added) in pieces {
            per_file.entry(path).or_default().push((line, added));
        }
        let mut findings = Vec::new();
        for (path, rows) in &per_file {
            let text = rows
                .iter()
                .map(|r| r.1.as_str())
                .collect::<Vec<_>>()
                .join("\n");
            let first = rows.first().map(|r| r.0).unwrap_or(1);
            for mut f in upkeep_review::review_text(&text, path)
                .into_iter()
                .map(from_upkeep)
            {
                f.line = first + f.line.saturating_sub(1);
                findings.push(f);
            }
        }
        let files: Vec<String> = per_file.keys().cloned().collect();
        let mut res = ReviewReport {
            what: "a diff".to_string(),
            files,
            skipped: Vec::new(),
            findings,
            text: String::new(),
        };
        res.text = review_render(&res);
        return res;
    }
    let Some(target) = target else {
        let mut res = ReviewReport {
            what: "nothing".to_string(),
            files: Vec::new(),
            skipped: Vec::new(),
            findings: Vec::new(),
            text: String::new(),
        };
        res.text = "I need something to review: a file, a folder, or the patch you exported.".to_string();
        return res;
    };
    if !target.exists() {
        let mut res = ReviewReport {
            what: "nothing".to_string(),
            files: Vec::new(),
            skipped: Vec::new(),
            findings: Vec::new(),
            text: String::new(),
        };
        res.text = format!(
            "There is nothing at {}, so there is nothing to review.",
            basename(&target.to_string_lossy())
        );
        return res;
    }
    let mut files: Vec<PathBuf> = Vec::new();
    let mut skipped: Vec<String> = Vec::new();
    let what;
    if target.is_dir() {
        let raw = target.to_string_lossy().trim_end_matches('/').to_string();
        what = format!("the folder {}", basename(&raw));
        walk_code(target, target, 0, &mut files, &mut skipped);
    } else {
        what = format!("the file {}", basename(&target.to_string_lossy()));
        if target.to_string_lossy().ends_with(".patch") {
            let patch = read_capped(target, REVIEW_MAX_BYTES);
            return review_target(None, &patch);
        }
        files.push(target.to_path_buf());
    }
    let names: Vec<String> = files.iter().map(|p| basename(&p.to_string_lossy())).collect();
    let mut findings = Vec::new();
    for p in &files {
        let Ok(meta) = fs::metadata(p) else {
            skipped.push(format!("{} (could not read it)", p.to_string_lossy()));
            continue;
        };
        if meta.len() > REVIEW_MAX_BYTES as u64 {
            skipped.push(format!(
                "{} (larger than {} bytes)",
                p.to_string_lossy(),
                REVIEW_MAX_BYTES
            ));
            continue;
        }
        let text = match fs::read(p) {
            Ok(b) => {
                let n = b.len().min(REVIEW_MAX_BYTES);
                String::from_utf8_lossy(&b[..n]).into_owned()
            }
            Err(_) => {
                skipped.push(format!("{} (could not read it)", p.to_string_lossy()));
                continue;
            }
        };
        let ps = p.to_string_lossy().into_owned();
        findings.extend(
            upkeep_review::review_text(&text, &ps)
                .into_iter()
                .map(from_upkeep),
        );
    }
    findings.sort_by(|a, b| {
        rank(&a.severity)
            .cmp(&rank(&b.severity))
            .then_with(|| a.path.cmp(&b.path))
            .then_with(|| a.line.cmp(&b.line))
    });
    findings.truncate(REVIEW_MAX_FINDINGS);
    let mut res = ReviewReport {
        what,
        files: names,
        skipped,
        findings,
        text: String::new(),
    };
    res.text = review_render(&res);
    res
}

pub(crate) struct ReviewCodeTool {
    deny_cfg: Option<deny::DenyConfig>,
}

impl ReviewCodeTool {
    pub(crate) fn new(deny_cfg: Option<deny::DenyConfig>) -> Self {
        Self { deny_cfg }
    }
}

#[async_trait]
impl Tool for ReviewCodeTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "review_code".to_string(),
            description: "Review code he asked about and report what would actually bite him, worst first. Give a file, a folder, an exported .patch, or the diff text itself. Each finding names the file, the line, the failure class (unhandled path, swallowed exception, unsupported claim, a test that cannot fail, resource leak, race) and one sentence of what it would cost. It is a report only: it changes nothing, and a fix is edit_code's job. If nothing is worth fixing it says so rather than inventing findings, and it says what it did not read.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "target": {"type": "string"},
                    "diff": {"type": "string"}
                },
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let raw = str_arg(&args, "target");
        let target = if raw.is_empty() {
            None
        } else {
            match resolve_tool_path(raw, ctx, self.deny_cfg.as_ref(), true) {
                Ok(p) => Some(p),
                Err(_) if !Path::new(raw).is_absolute() => {
                    Some(ctx.data_dir.join(raw))
                }
                Err(e) => return Err(e),
            }
        };
        let got = review_target(target.as_deref(), str_arg(&args, "diff"));
        Ok(ToolOutput::ok(got.text))
    }
}


// ---------------- shared git helpers ----------------

fn git_hardened(root: &Path, args: &[&str]) -> Result<std::process::Output, std::io::Error> {
    Command::new("git")
        .arg("-c")
        .arg("core.hooksPath=/dev/null")
        // A repository's own config must not get to run programs while we
        // only read it.
        .args(["-c", "core.fsmonitor=false"])
        .args(args)
        .current_dir(root)
        .env("GIT_TERMINAL_PROMPT", "0")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_ASKPASS", "/bin/true")
        .stdin(Stdio::null())
        .output()
}

fn git_root(start: &Path) -> Option<PathBuf> {
    let mut d = path_abs(start);
    for _ in 0..8 {
        if d.join(".git").is_dir() {
            return Some(d);
        }
        let Some(parent) = d.parent() else {
            break;
        };
        if parent == d {
            break;
        }
        d = parent.to_path_buf();
    }
    None
}

pub(crate) fn tool_repo_root(ctx: &ToolContext) -> PathBuf {
    git_root(&ctx.work_dir)
        .or_else(|| git_root(&ctx.data_dir))
        .unwrap_or_else(|| path_abs(&ctx.data_dir))
}

fn rel_display(path: &Path, root: &Path) -> String {
    path.strip_prefix(root)
        .unwrap_or(path)
        .to_string_lossy()
        .replace('\\', "/")
}

fn git_show(root: &Path, args: &[&str]) -> Result<String, String> {
    let out = git_hardened(root, args)
        .map_err(|e| format!("I could not read the change with git: {e}"))?;
    if !out.status.success() {
        let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
        let stdout = String::from_utf8_lossy(&out.stdout).trim().to_string();
        let msg = if !stderr.is_empty() { stderr } else { stdout };
        let msg: String = msg.chars().take(300).collect();
        return Err(format!("git could not show the change: {msg}"));
    }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}

fn read_change(root: &Path, staged: bool, base: &str) -> Result<String, String> {
    if base.starts_with('-') {
        return Err("base must be a branch or commit name".to_string());
    }
    if !base.is_empty() {
        let range = format!("{base}...HEAD");
        return git_show(root, &["diff", "--no-color", "--no-ext-diff", "--no-textconv", &range]);
    }
    if staged {
        return git_show(root, &["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--cached"]);
    }
    git_show(root, &["diff", "--no-color", "--no-ext-diff", "--no-textconv"])
}

fn describe_change(staged: bool, base: &str) -> String {
    if !base.is_empty() {
        format!("the change on this branch against {base}")
    } else if staged {
        "the staged change".to_string()
    } else {
        "the uncommitted change".to_string()
    }
}

struct Hunk {
    path: String,
    added: Vec<(usize, String)>,
    removed: Vec<(usize, String)>,
    touched: HashSet<usize>,
}

fn parse_hunks(patch: &str) -> Vec<Hunk> {
    static PLUS_RE: OnceLock<Regex> = OnceLock::new();
    let plus_re = PLUS_RE.get_or_init(|| Regex::new(r"\+(\d+)").unwrap());
    let mut out: Vec<Hunk> = Vec::new();
    let mut cur: Option<Hunk> = None;
    let mut lineno = 0usize;
    for line in patch.lines() {
        if let Some(rest) = line.strip_prefix("+++ ") {
            if let Some(prev) = cur.take() {
                out.push(prev);
            }
            let p = rest.trim();
            let path = p.strip_prefix("b/").unwrap_or(p).to_string();
            cur = Some(Hunk {
                path: path.clone(),
                added: Vec::new(),
                removed: Vec::new(),
                touched: HashSet::new(),
            });
            continue;
        }
        let Some(h) = cur.as_mut() else {
            continue;
        };
        if line.starts_with("@@") {
            lineno = plus_re
                .captures(line)
                .and_then(|c| c[1].parse::<usize>().ok())
                .map(|n| n.saturating_sub(1))
                .unwrap_or(0);
            continue;
        }
        if let Some(text) = line.strip_prefix('+') {
            lineno += 1;
            h.added.push((lineno, text.to_string()));
            h.touched.insert(lineno);
        } else if let Some(text) = line.strip_prefix('-') {
            h.removed.push((lineno + 1, text.to_string()));
        } else {
            lineno += 1;
        }
    }
    if let Some(prev) = cur.take() {
        out.push(prev);
    }
    out.retain(|h| h.path != "/dev/null");
    out
}

fn find_def(root: &Path, name: &str, skip: Option<&Path>) -> String {
    let pattern = format!(r"^\s*(async\s+)?def\s+{}\s*\(", regex::escape(name));
    let Ok(re) = Regex::new(&pattern) else {
        return String::new();
    };
    let skip_abs = skip.map(path_abs);
    let mut dirs = vec![root.to_path_buf()];
    while let Some(dir) = dirs.pop() {
        let Ok(rd) = fs::read_dir(&dir) else {
            continue;
        };
        let mut entries: Vec<PathBuf> = rd.flatten().map(|e| e.path()).collect();
        entries.sort();
        let mut subdirs = Vec::new();
        for p in entries {
            let Some(fname) = p.file_name().map(|n| n.to_string_lossy().into_owned()) else {
                continue;
            };
            let Ok(meta) = fs::symlink_metadata(&p) else {
                continue;
            };
            if meta.is_dir() {
                if !fname.starts_with('.') && fname != "__pycache__" && fname != "node_modules" && fname != "out" {
                    subdirs.push(p);
                }
                continue;
            }
            if !meta.is_file() || !fname.ends_with(".py") {
                continue;
            }
            if skip_abs.as_ref().map(|s| *s == path_abs(&p)).unwrap_or(false) {
                continue;
            }
            if meta.len() > REVIEW_MAX_BYTES as u64 {
                continue;
            }
            let text = read_capped(&p, REVIEW_MAX_BYTES);
            for (i, line) in text.lines().enumerate() {
                if re.is_match(line) {
                    return format!("{}:{}", rel_display(&p, root), i + 1);
                }
            }
        }
        for sub in subdirs.into_iter().rev() {
            dirs.push(sub);
        }
    }
    String::new()
}

fn duplicate_helper(root: &Path, path: &str, added: &[(usize, String)]) -> Vec<CodeFinding> {
    static DEF_RE: OnceLock<Regex> = OnceLock::new();
    let def_re = DEF_RE.get_or_init(|| Regex::new(r"^\s*(?:async\s+)?def\s+(\w+)\s*\(").unwrap());
    let mut out = Vec::new();
    let skip = root.join(path);
    for (lineno, text) in added {
        let Some(caps) = def_re.captures(text) else {
            continue;
        };
        let name = &caps[1];
        if name.starts_with('_') {
            continue;
        }
        let where_ = find_def(root, name, Some(&skip));
        if !where_.is_empty() {
            out.push(CodeFinding {
                class: "duplicate helper".to_string(),
                path: path.to_string(),
                line: *lineno,
                severity: "medium".to_string(),
                attribution: "introduced".to_string(),
                cost: format!(
                    "this adds a second {name} when there is already one at {where_}, so a fix to one will not reach the other"
                ),
            });
        }
    }
    out
}

fn last_caller(root: &Path, file_abs: &Path, removed: &[(usize, String)]) -> Vec<CodeFinding> {
    static CALL_RE: OnceLock<Regex> = OnceLock::new();
    let call_re = CALL_RE.get_or_init(|| Regex::new(r"\b(\w+)\s*\(").unwrap());
    let mut out = Vec::new();
    if removed.is_empty() {
        return out;
    }
    let first_at = removed.iter().map(|r| r.0).min().unwrap_or(1);
    let mut names: BTreeSet<String> = BTreeSet::new();
    for (_, text) in removed {
        for caps in call_re.captures_iter(text) {
            names.insert(caps[1].to_string());
        }
    }
    if names.is_empty() {
        return out;
    }
    let now = read_capped(file_abs, REVIEW_MAX_BYTES);
    let builtins: HashSet<&str> = [
        "if", "for", "while", "return", "print", "len", "str", "int", "list", "dict", "set",
        "open", "range", "sorted", "super", "isinstance", "Exception", "ValueError",
    ]
    .into_iter()
    .collect();
    for name in names {
        if builtins.contains(name.as_str()) {
            continue;
        }
        let defn_pat = format!(r"^\s*(?:async\s+)?def\s+{}\s*\(", regex::escape(&name));
        let defn = Regex::new(&defn_pat).unwrap();
        let call_pat = format!(r"\b{}\s*\(", regex::escape(&name));
        let call = Regex::new(&call_pat).unwrap();
        let still_called = now
            .lines()
            .any(|ln| call.is_match(ln) && !defn.is_match(ln));
        if still_called {
            continue;
        }
        let where_ = find_def(root, &name, None);
        if !where_.is_empty() {
            out.push(CodeFinding {
                class: "left behind".to_string(),
                path: file_abs.to_string_lossy().into_owned(),
                line: first_at,
                severity: "medium".to_string(),
                attribution: "left behind".to_string(),
                cost: format!(
                    "this removes the last call to {name}, which is still defined at {where_}, so it is now dead code"
                ),
            });
        }
    }
    out
}

fn made_worse(h: &Hunk, file_text: &str) -> Vec<CodeFinding> {
    let mut out = Vec::new();
    if h.touched.is_empty() {
        return out;
    }
    for f in review_file_text(file_text, &h.path) {
        if h.touched.contains(&f.line) {
            let mut f = f;
            f.attribution = "introduced".to_string();
            out.push(f);
        } else if h.touched.iter().any(|t| t.abs_diff(f.line) == 1) {
            let mut f = f;
            f.attribution = "made worse".to_string();
            f.cost = format!(
                "the change touches the line next to this one, so it now runs through new code: {}",
                f.cost
            );
            out.push(f);
        }
    }
    out
}

fn review_file_text(text: &str, path: &str) -> Vec<CodeFinding> {
    upkeep_review::review_text(text, path)
        .into_iter()
        .map(from_upkeep)
        .collect()
}

struct ChangeReport {
    what: String,
    files: Vec<String>,
    findings: Vec<CodeFinding>,
    text: String,
}

fn render_change(res: &ChangeReport) -> String {
    let mut lines = vec![format!(
        "I reviewed {} ({} file{}). I did not change anything.",
        res.what,
        res.files.len(),
        if res.files.len() == 1 { "" } else { "s" }
    )];
    if res.findings.is_empty() {
        lines.push(String::new());
        lines.push(
            "Nothing in this change looks like it would cost you anything. That is the whole finding: I would rather say that than invent one."
                .to_string(),
        );
        return lines.join("\n");
    }
    lines.push(String::new());
    lines.push(format!(
        "{} thing{} in this change, worst first:",
        res.findings.len(),
        if res.findings.len() == 1 { "" } else { "s" }
    ));
    for f in &res.findings {
        lines.push(String::new());
        lines.push(format!(
            "{} - {}:{} - {} ({})",
            f.severity.to_uppercase(),
            basename(&f.path),
            f.line,
            f.class,
            f.attribution
        ));
        lines.push(format!("  {}", f.cost));
    }
    lines.join("\n")
}

pub(crate) fn review_change(root: &Path, staged: bool, base: &str) -> Result<ChangeReport, String> {
    let patch = read_change(root, staged, base)?;
    let what = describe_change(staged, base);
    let hunks = parse_hunks(&patch);
    if hunks.is_empty() {
        return Ok(ChangeReport {
            what: what.clone(),
            files: Vec::new(),
            findings: Vec::new(),
            text: format!(
                "I read {what} and it changes nothing, so there is nothing to review."
            ),
        });
    }
    let files: Vec<String> = hunks.iter().map(|h| h.path.clone()).collect();
    let mut findings = Vec::new();
    for h in &hunks {
        let full = root.join(&h.path);
        let file_text = if full.is_file() {
            read_capped(&full, REVIEW_MAX_BYTES)
        } else {
            h.added
                .iter()
                .map(|a| a.1.as_str())
                .collect::<Vec<_>>()
                .join("\n")
        };
        findings.extend(made_worse(h, &file_text));
        findings.extend(duplicate_helper(root, &h.path, &h.added));
        findings.extend(last_caller(root, &full, &h.removed));
    }
    let mut seen: HashSet<(String, String, usize)> = HashSet::new();
    let mut uniq = Vec::new();
    for f in findings {
        let key = (f.class.clone(), f.path.clone(), f.line);
        if seen.insert(key) {
            uniq.push(f);
        }
    }
    uniq.sort_by(|a, b| {
        rank(&a.severity)
            .cmp(&rank(&b.severity))
            .then_with(|| a.path.cmp(&b.path))
            .then_with(|| a.line.cmp(&b.line))
    });
    uniq.truncate(REVIEW_MAX_FINDINGS);
    let mut res = ChangeReport {
        what,
        files,
        findings: uniq,
        text: String::new(),
    };
    res.text = render_change(&res);
    Ok(res)
}


// ---------------- export_patch ----------------

struct PatchExport {
    path: String,
    files: Vec<String>,
    changed_lines: usize,
}

fn rel_for_patch(path: &Path, root: &Path) -> Result<String, String> {
    let p = path_abs(path);
    let r = path_abs(root);
    let rel = p.strip_prefix(&r).map_err(|_| {
        format!(
            "{} is outside the project folder, so a patch would have to carry an absolute path",
            basename(&p.to_string_lossy())
        )
    })?;
    if rel.to_string_lossy().starts_with("..") {
        return Err(format!(
            "{} is outside the project folder, so a patch would have to carry an absolute path",
            basename(&p.to_string_lossy())
        ));
    }
    Ok(rel.to_string_lossy().replace('\\', "/"))
}

fn unified_diff_git(rel: &str, before: &str, after: &str) -> String {
    if before == after {
        return String::new();
    }
    let a: Vec<&str> = before.lines().collect();
    let b: Vec<&str> = after.lines().collect();
    let mut prefix = 0usize;
    while prefix < a.len() && prefix < b.len() && a[prefix] == b[prefix] {
        prefix += 1;
    }
    let mut suffix = 0usize;
    while suffix < a.len() - prefix
        && suffix < b.len() - prefix
        && a[a.len() - 1 - suffix] == b[b.len() - 1 - suffix]
    {
        suffix += 1;
    }
    let ctx = 3usize;
    let start = prefix.saturating_sub(ctx);
    let a_end = (a.len() - suffix + ctx).min(a.len());
    let b_end = (b.len() - suffix + ctx).min(b.len());
    let mut out = format!(
        "diff --git a/{rel} b/{rel}\n--- a/{rel}\n+++ b/{rel}\n@@ -{},{} +{},{} @@\n",
        start + 1,
        a_end - start,
        start + 1,
        b_end - start
    );
    for line in &a[start..prefix] {
        out.push(' ');
        out.push_str(line);
        out.push('\n');
    }
    for line in &a[prefix..a.len() - suffix] {
        out.push('-');
        out.push_str(line);
        out.push('\n');
    }
    for line in &b[prefix..b.len() - suffix] {
        out.push('+');
        out.push_str(line);
        out.push('\n');
    }
    for line in &a[a.len() - suffix..a_end] {
        out.push(' ');
        out.push_str(line);
        out.push('\n');
    }
    out
}

fn refuse_bad_content(patch: &str) -> Result<(), String> {
    static ABS_RE: OnceLock<Regex> = OnceLock::new();
    static TEMP_RE: OnceLock<Regex> = OnceLock::new();
    let abs_re = ABS_RE.get_or_init(|| {
        Regex::new(r#"(^|[\s"'(=])(/home/|/Users/|/tmp/|/var/folders/|[A-Za-z]:\\)"#).unwrap()
    });
    let temp_re = TEMP_RE.get_or_init(|| {
        Regex::new(r"/\.stick-editset/|\.stick-edit\b|/tmp/tmp|pytest-of-").unwrap()
    });
    let added = patch
        .lines()
        .filter(|ln| ln.starts_with('+') && !ln.starts_with("+++"))
        .map(|ln| &ln[1..]);
    for line in added {
        if safe_redact::redact(line) != line || looks_secret(line) {
            return Err(
                "that change carries a secret, so I will not put it in a patch. Give it to me as a command or a file instead."
                    .to_string(),
            );
        }
        if temp_re.is_match(line) {
            return Err(
                "that change carries a temporary path, which would not exist anywhere else"
                    .to_string(),
            );
        }
        if let Some(m) = abs_re.find(line) {
            return Err(format!(
                "that change carries an absolute path ({}), which would not apply on another machine",
                m.as_str().trim()
            ));
        }
    }
    for line in patch.lines() {
        if (line.starts_with("--- ") || line.starts_with("+++ ")) && abs_re.is_match(&line[4..]) {
            return Err(
                "the patch would carry an absolute path in its header, so I have not written it"
                    .to_string(),
            );
        }
    }
    Ok(())
}

fn patch_temp_dir() -> PathBuf {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    std::env::temp_dir().join(format!("stick-patch-{}-{nanos}", std::process::id()))
}

struct PatchPart {
    rel: String,
    before: String,
    after: String,
}

fn verify_patch(patch: &str, parts: &[PatchPart]) -> Result<(), String> {
    let tmp = patch_temp_dir();
    let _ = fs::remove_dir_all(&tmp);
    fs::create_dir_all(&tmp).map_err(|e| format!("could not make a temp copy: {e}"))?;
    let result = (|| -> Result<(), String> {
        for p in parts {
            let dest = tmp.join(&p.rel);
            if let Some(parent) = dest.parent() {
                fs::create_dir_all(parent)
                    .map_err(|e| format!("could not make a temp copy: {e}"))?;
            }
            fs::write(&dest, p.before.as_bytes())
                .map_err(|e| format!("could not make a temp copy: {e}"))?;
        }
        let pf = tmp.join(".stick-check.patch");
        fs::write(&pf, patch.as_bytes()).map_err(|e| format!("could not write the check patch: {e}"))?;
        let pf_s = pf.to_string_lossy().into_owned();
        let res = git_hardened(&tmp, &["apply", "--unsafe-paths", "--directory", ".", &pf_s])
            .map_err(|e| format!("I could not run git apply to check it: {e}"))?;
        if !res.status.success() {
            let stderr = String::from_utf8_lossy(&res.stderr).trim().to_string();
            let stdout = String::from_utf8_lossy(&res.stdout).trim().to_string();
            let msg = if !stderr.is_empty() { stderr } else { stdout };
            let first = msg.lines().next().unwrap_or("").to_string();
            let why = if first.is_empty() {
                "git apply refused it".to_string()
            } else {
                first
            };
            return Err(format!(
                "the patch does not apply cleanly to a clean copy of those files ({why}), so I have not given it to you"
            ));
        }
        for p in parts {
            let got = tmp.join(&p.rel);
            let text = match fs::read(&got) {
                Ok(b) => String::from_utf8_lossy(&b).into_owned(),
                Err(_) => return Err(format!("{} is missing after applying the patch", p.rel)),
            };
            if text != p.after {
                return Err(format!(
                    "applying the patch does not produce the change I planned for {}, so I have not given it to you",
                    p.rel
                ));
            }
        }
        Ok(())
    })();
    let _ = fs::remove_dir_all(&tmp);
    result
}

fn export_patch_impl(
    edits: &[(PathBuf, String, String)],
    root: &Path,
    out_path: &Path,
) -> Result<PatchExport, String> {
    let mut parts = Vec::new();
    let mut chunks = Vec::new();
    for (path, old, new) in edits {
        let planned = codepatch::plan(path, old, new)?;
        let rel = rel_for_patch(Path::new(&planned.path), root)?;
        if !planned.before.ends_with('\n') || !planned.after.ends_with('\n') {
            return Err(format!(
                "{rel} does not end with a newline, which a patch cannot express without a marker I will not fake. Make the edit in place instead."
            ));
        }
        let body = unified_diff_git(&rel, &planned.before, &planned.after);
        if body.is_empty() {
            return Err(format!(
                "{rel} would not change, so there is no patch to export for it"
            ));
        }
        parts.push(PatchPart {
            rel: rel.clone(),
            before: planned.before,
            after: planned.after,
        });
        chunks.push(body);
    }
    let patch = chunks.concat();
    refuse_bad_content(&patch)?;
    verify_patch(&patch, &parts)?;
    if let Some(parent) = out_path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("could not write the patch: {e}"))?;
    }
    fs::write(out_path, patch.as_bytes()).map_err(|e| format!("could not write the patch: {e}"))?;
    let changed = patch
        .lines()
        .filter(|ln| (ln.starts_with('+') || ln.starts_with('-')) && !ln.starts_with("+++") && !ln.starts_with("---"))
        .count();
    Ok(PatchExport {
        path: out_path.to_string_lossy().into_owned(),
        files: parts.iter().map(|p| p.rel.clone()).collect(),
        changed_lines: changed,
    })
}

fn render_patch(got: &PatchExport, root: &Path) -> String {
    let n = got.files.len();
    let rel = rel_for_patch(Path::new(&got.path), root).unwrap_or_else(|_| got.path.clone());
    let mut lines = vec![format!(
        "{} file{}, {} changed line{}:",
        n,
        if n == 1 { "" } else { "s" },
        got.changed_lines,
        if got.changed_lines == 1 { "" } else { "s" }
    )];
    for f in &got.files {
        lines.push(format!("  {f}"));
    }
    lines.push(String::new());
    lines.push(format!("Patch: {}", got.path));
    lines.push(format!("Apply it from {} with:", root.to_string_lossy()));
    lines.push(format!("  git apply {rel}"));
    lines.push(String::new());
    lines.push(
        "I checked it by applying it to a clean copy of those files and comparing the result with the change I planned; it matched. Nothing in your repo was changed to make it."
            .to_string(),
    );
    lines.join("\n")
}

fn patch_timestamp() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    let (y, m, d) = stick_core::dates::civil_from_days(days);
    let hh = rem / 3600;
    let mm = (rem % 3600) / 60;
    let ss = rem % 60;
    format!("{y:04}{m:02}{d:02}-{hh:02}{mm:02}{ss:02}")
}

pub(crate) struct ExportPatchTool;

#[async_trait]
impl Tool for ExportPatchTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "export_patch".to_string(),
            description: "Turn a change into a patch file he can apply himself, without touching his repo. Give every file with the exact text to replace (old) and what should replace it (new), the same way edit_code_set works. You get back the files, the number of changed lines, the exact git apply command and where the patch is. The patch is proven first: it is applied to a clean copy of those files and the result compared with the planned change, so a patch that would not apply is never handed over. It refuses a patch carrying a secret, an absolute path or a temp path, and it writes nothing into the repo - no staging, no commit.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "edits": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "old": {"type": "string"},
                                "new": {"type": "string"}
                            },
                            "required": ["path", "old", "new"]
                        }
                    },
                    "name": {"type": "string"}
                },
                "required": ["edits"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let root = ctx.data_dir.clone();
        let raw = args.get("edits").and_then(Value::as_array);
        let Some(raw) = raw.filter(|a| !a.is_empty()) else {
            return Ok(ToolOutput::err(
                "error: give me at least one {path, old, new} to put in the patch",
            ));
        };
        let mut edits = Vec::new();
        for e in raw {
            if e.as_object().is_none() {
                return Ok(ToolOutput::err("error: each edit is {path, old, new}"));
            }
            let path = str_arg(e, "path");
            if path.is_empty() {
                return Ok(ToolOutput::err("error: one of the edits has no path"));
            }
            let p = Path::new(path);
            let full = if p.is_absolute() {
                p.to_path_buf()
            } else {
                root.join(p)
            };
            let old = e.get("old").and_then(Value::as_str).unwrap_or("").to_string();
            let new = e.get("new").and_then(Value::as_str).unwrap_or("").to_string();
            edits.push((full, old, new));
        }
        let mut name = str_arg(&args, "name").to_string();
        if name.is_empty() {
            name = format!("stick-{}.patch", patch_timestamp());
        }
        if !name.ends_with(".patch") {
            name.push_str(".patch");
        }
        let name = Path::new(&name)
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_else(|| "stick.patch".to_string());
        let out_path = root.join("out").join("patches").join(name);
        let project = repo::find_root(&edits[0].0);
        match export_patch_impl(&edits, &project, &out_path) {
            Ok(got) => Ok(ToolOutput::ok(render_patch(&got, &project))),
            Err(e) => Ok(ToolOutput::err(format!("error: {e}"))),
        }
    }
}

pub(crate) struct ReviewChangeTool;

#[async_trait]
impl Tool for ReviewChangeTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "review_change".to_string(),
            description: "Review a change rather than a whole file: the uncommitted change, the staged change, or this branch against a base branch. Findings are about what the change did - introduced, made worse, or left a now-unused thing behind - each with the line in the NEW version, a class and one sentence of cost. It also says when a change removes the last caller of something, and when a new function duplicates one that already exists, naming where the original is. Read-only: no git write, nothing edited.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "base": {"type": "string"},
                    "staged": {"type": "boolean"}
                },
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let root = tool_repo_root(ctx);
        let staged = args.get("staged").and_then(Value::as_bool).unwrap_or(false);
        let base = str_arg(&args, "base");
        match review_change(&root, staged, base) {
            Ok(got) => Ok(ToolOutput::ok(got.text)),
            Err(e) => Ok(ToolOutput::err(format!("error: {e}"))),
        }
    }
}

/// `hygiene_sweep` and `hygiene_gate`: read a folder, change nothing.
struct HygieneTool {
    gate: bool,
    deny_cfg: Option<deny::DenyConfig>,
}

#[async_trait]
impl Tool for HygieneTool {
    fn spec(&self) -> ToolSpec {
        let (name, description) = if self.gate {
            ("hygiene_gate", "Judge a change in a git repo against the debt already there: the same checks run over the python files as they are and as the base had them, and only what the change added is held against it. staged reads the staged change; base compares against a commit or branch.")
        } else {
            ("hygiene_sweep", "Sweep a repo's python files for what will cost later: a function nothing calls, a helper defined twice, a test that cannot fail, an except that hides a real failure. A report only; a fix is edit_code's job.")
        };
        ToolSpec {
            name: name.to_string(),
            description: description.to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "target": {"type": "string"},
                    "staged": {"type": "boolean"},
                    "base": {"type": "string"}
                },
                "required": ["target"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let root = match str_arg(&args, "target") {
            "" | "." => ctx.work_dir.clone(),
            raw => resolve_tool_path(raw, ctx, self.deny_cfg.as_ref(), true)?,
        };
        if !root.is_dir() {
            return Ok(ToolOutput::err("error: give the folder to read"));
        }
        if !self.gate {
            return Ok(ToolOutput::ok(stick_upkeep::hygiene::sweep(&root).text));
        }
        let staged = args.get("staged").and_then(Value::as_bool).unwrap_or(false);
        let base = str_arg(&args, "base");
        if base.starts_with('-') {
            return Ok(ToolOutput::err("error: base is a commit or branch name"));
        }
        match stick_upkeep::hygienegate::score(&root, staged, base) {
            Ok(report) => Ok(ToolOutput::ok(stick_upkeep::hygienegate::render(&report))),
            Err(e) => Ok(ToolOutput::err(format!("error: {}", e.0))),
        }
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    for gate in [false, true] {
        let tool: Arc<dyn Tool> = Arc::new(HygieneTool { gate, deny_cfg: shared.deny_cfg.clone() });
        shared.worker_tools.lock().unwrap_or_else(|e| e.into_inner()).register(tool);
    }
    let _broker: Arc<dyn crate::tools::ApprovalBroker> =
        Arc::new(WeakAgentOps(Arc::downgrade(shared)));
    let tool: Arc<dyn Tool> = Arc::new(ReviewCodeTool::new(shared.deny_cfg.clone()));
    shared
        .front_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(tool.clone());
    shared
        .worker_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(tool);
    let change: Arc<dyn Tool> = Arc::new(ReviewChangeTool);
    shared
        .front_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(change.clone());
    shared
        .worker_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(change);
    let export: Arc<dyn Tool> = Arc::new(ExportPatchTool);
    shared
        .front_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(export.clone());
    shared
        .worker_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(export);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn the_hygiene_tools_report_on_a_folder_and_change_nothing() {
        let dir = temp_dir("hygiene");
        fs::write(dir.join("a.py"), "def never_called():\n    pass\n").unwrap();
        let ctx = ToolContext::front(dir.clone(), 1, None, None);
        let ctx = ToolContext { work_dir: dir.clone(), ..ctx };
        let sweep = HygieneTool { gate: false, deny_cfg: None };
        let got = sweep.call(json!({"target": "."}), &ctx).await.unwrap();
        assert!(got.text.contains("never_called"), "{}", got.text);
        assert_eq!(fs::read_to_string(dir.join("a.py")).unwrap(), "def never_called():\n    pass\n");
        let _ = fs::remove_dir_all(dir);
    }

    fn temp_dir(label: &str) -> PathBuf {
        let p = std::env::temp_dir().join(format!(
            "stick-tools-code-{label}-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[tokio::test]
    async fn review_code_reports_swallowed_exception_and_writes_nothing() {
        let root = temp_dir("review-code");
        let file = root.join("bad.py");
        let text = "import os\n\n\ndef safe(fn):\n    try:\n        return fn()\n    except Exception:\n        pass\n";
        fs::write(&file, text).unwrap();
        let tool = ReviewCodeTool::new(None);
        let ctx = ToolContext::front(root.clone(), 1, None, None);
        let out = tool
            .call(json!({"target": file.to_string_lossy()}), &ctx)
            .await
            .unwrap();
        assert!(out.ok, "{}", out.text);
        assert!(out.text.contains("swallowed exception"), "{}", out.text);
        assert!(out.text.contains("I did not change anything"), "{}", out.text);
        assert_eq!(fs::read_to_string(&file).unwrap(), text);
        let _ = fs::remove_dir_all(&root);
    }
    fn git_setup(root: &Path, args: &[&str]) {
        let out = git_hardened(root, args).unwrap();
        assert!(out.status.success(), "git {:?}: {}", args, String::from_utf8_lossy(&out.stderr));
    }

    #[tokio::test]
    async fn review_change_names_introduced_finding_in_new_version() {
        let root = temp_dir("review-change");
        git_setup(&root, &["init", "-q"]);
        git_setup(&root, &["config", "user.email", "t@example.com"]);
        git_setup(&root, &["config", "user.name", "t"]);
        let base = "import os\n\n\ndef helper(value):\n    return value + 1\n\n\ndef main():\n    return helper(1)\n";
        fs::write(root.join("a.py"), base).unwrap();
        git_setup(&root, &["add", "-A"]);
        git_setup(&root, &["commit", "-q", "-m", "base"]);
        let changed = "import os\n\n\ndef helper(value):\n    return value + 1\n\n\ndef main():\n    os.makedirs(\"out\")\n    return helper(1)\n";
        fs::write(root.join("a.py"), changed).unwrap();
        let tool = ReviewChangeTool;
        let ctx = ToolContext::front(root.clone(), 1, None, None);
        let out = tool.call(json!({}), &ctx).await.unwrap();
        assert!(out.text.contains("I reviewed the uncommitted change"), "{}", out.text);
        assert!(out.text.contains("unhandled path"), "{}", out.text);
        assert!(out.text.contains("a.py:9"), "{}", out.text);
        assert_eq!(fs::read_to_string(root.join("a.py")).unwrap(), changed);
        let _ = fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn export_patch_writes_proven_patch_and_leaves_repo_unchanged() {
        let root = temp_dir("export-patch");
        let a = "x = 0\ny = 1\n";
        let b = "x = 0\ny = 1\n";
        fs::write(root.join("a.py"), a).unwrap();
        fs::write(root.join("b.py"), b).unwrap();
        let tool = ExportPatchTool;
        let ctx = ToolContext::front(root.clone(), 1, None, None);
        let out = tool
            .call(
                json!({"name": "fix", "edits": [
                    {"path": root.join("a.py").to_string_lossy(), "old": "x = 0\n", "new": "x = 2\n"},
                    {"path": root.join("b.py").to_string_lossy(), "old": "y = 1\n", "new": "y = 3\n"}
                ]}),
                &ctx,
            )
            .await
            .unwrap();
        assert!(out.text.contains("2 files, 4 changed lines:"), "{}", out.text);
        assert!(out.text.contains("git apply out/patches/fix.patch"), "{}", out.text);
        let patch = root.join("out/patches/fix.patch");
        assert!(patch.is_file());
        let patch_text = fs::read_to_string(&patch).unwrap();
        assert!(patch_text.contains("diff --git a/a.py b/a.py"), "{}", patch_text);
        assert_eq!(fs::read_to_string(root.join("a.py")).unwrap(), a);
        assert_eq!(fs::read_to_string(root.join("b.py")).unwrap(), b);
        let _ = fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn export_patch_refuses_secret_and_writes_no_patch() {
        let root = temp_dir("export-secret");
        fs::write(root.join("a.py"), "out = 0\n").unwrap();
        let tool = ExportPatchTool;
        let ctx = ToolContext::front(root.clone(), 1, None, None);
        let out = tool
            .call(
                json!({"edits": [{"path": "a.py", "old": "out = 0\n", "new": concat!("out = 0\nk = \"AK", "IAABCDEFGHIJKLMNOP\"\n")}]}),
                &ctx,
            )
            .await
            .unwrap();
        assert!(out.text.starts_with("error:"), "{}", out.text);
        assert!(!root.join("out/patches").exists());
        let _ = fs::remove_dir_all(&root);
    }


    #[test]
    fn a_base_that_is_an_option_is_refused() {
        let got = read_change(Path::new("."), false, "--output=/tmp/x");
        assert!(got.unwrap_err().contains("branch or commit"));
    }
}
