//! `review_conventions`: the rules a repo writes down about itself, checked
//! against its code. `propose_conventions`: a CONVENTIONS.md read off what the
//! code already does, with the count behind each rule.
//!
//! A rule it cannot turn into a check without guessing is listed as not
//! enforced.

#![deny(unsafe_code)]

use std::collections::BTreeMap;
use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};

use async_trait::async_trait;
use regex::Regex;
use serde_json::{json, Value};
use stick_core::{AccessMode, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_safety::{deny, redact};

use crate::tools_approval::str_arg;
use crate::tools_files::resolve_tool_path;
use crate::{carddisplay, AgentShared};

const RULE_FILES: &[&str] = &[
    "CONVENTIONS.md",
    "AGENTS.md",
    "CONTRIBUTING.md",
    "docs/CONVENTIONS.md",
    ".editorconfig",
    "STYLE.md",
];
const MAX_RULES: usize = 60;
const MAX_FILES: usize = 400;
const MAX_BYTES: u64 = 400_000;
const SKIP_DIRS: &[&str] = &["__pycache__", "node_modules", "out", "venv", "build", "dist"];
const MIN_SHARE: f64 = 0.60;
const CLEAN_SHARE: f64 = 0.90;

macro_rules! re {
    ($pattern:expr) => {{
        static RE: OnceLock<Regex> = OnceLock::new();
        RE.get_or_init(|| Regex::new($pattern).unwrap())
    }};
}

/// A regular file's text; a link or a pipe is not followed.
fn read(path: &Path) -> Option<String> {
    if !fs::symlink_metadata(path).ok()?.is_file() {
        return None;
    }
    let mut buf = Vec::new();
    fs::File::open(path).ok()?.take(MAX_BYTES).read_to_end(&mut buf).ok()?;
    Some(String::from_utf8_lossy(&buf).into_owned())
}

fn py_files(root: &Path) -> Vec<(PathBuf, String)> {
    let mut paths = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            let Ok(kind) = entry.file_type() else { continue };
            if kind.is_dir() {
                if !name.starts_with('.') && !SKIP_DIRS.contains(&name.as_str()) {
                    stack.push(entry.path());
                }
            } else if kind.is_file() && name.ends_with(".py") {
                paths.push(entry.path());
            }
        }
    }
    paths.sort();
    paths.truncate(MAX_FILES);
    paths
        .into_iter()
        .filter_map(|p| read(&p).map(|t| (p, t)))
        .collect()
}

fn rel(path: &Path, root: &Path) -> String {
    path.strip_prefix(root).unwrap_or(path).to_string_lossy().into_owned()
}

fn plural(n: usize) -> &'static str {
    if n == 1 {
        ""
    } else {
        "s"
    }
}

// ---------------- the written rules ----------------

#[derive(Debug)]
struct Check {
    rule: String,
    place: String,
    token: String,
    needs: String,
}

/// One written rule as one check, or `None` when it is ambiguous.
fn to_check(text: &str, place: &str, negative: bool) -> Option<Check> {
    let ticks: Vec<&str> = re!(r"`([^`]+)`")
        .captures_iter(text)
        .filter_map(|c| c.get(1).map(|m| m.as_str()))
        .collect();
    let first = *ticks.first()?;
    let low = text.to_lowercase();
    let made = |token: &str, needs: &str| {
        Some(Check {
            rule: text.to_string(),
            place: place.to_string(),
            token: token.to_string(),
            needs: needs.to_string(),
        })
    };
    if low.contains(" without ") && ticks.len() >= 2 {
        return made(first, ticks[1]);
    }
    if ticks.len() >= 2 && re!(r"\b(after|with|unless|in)\b").is_match(&low) {
        // "`timeout=` in a `run(`" anchors on the second token
        return if re!(r"\bin\b").is_match(&low) {
            made(ticks[1], first)
        } else {
            made(first, ticks[1])
        };
    }
    if negative && !low.contains(" without ") && !low.contains(" after ") {
        return made(first, "");
    }
    None
}

fn check(root: &Path) -> String {
    let negative = re!(r"(?i)^\s*[-*]\s*\**\s*(?:never|must not|must never|do not|don't)\b\**\s*(.+)$");
    let positive = re!(r"(?i)^\s*[-*]\s*\**\s*(?:always|prefer)\b\**\s*(.+)$");
    let mut docs = Vec::new();
    let mut checks = Vec::new();
    let mut skipped = Vec::new();
    for name in RULE_FILES {
        // `docs/` may itself be a link out of the repo
        let file = root.join(name);
        let inside = file.parent().and_then(|p| fs::canonicalize(p).ok()).is_some_and(|p| {
            fs::canonicalize(root).is_ok_and(|root| p.starts_with(root))
        });
        let Some(text) = inside.then(|| read(&file)).flatten() else {
            continue;
        };
        docs.push(*name);
        for (i, line) in text.lines().enumerate() {
            let neg = negative.captures(line);
            let is_neg = neg.is_some();
            let Some(caps) = neg.or_else(|| positive.captures(line)) else {
                continue;
            };
            if checks.len() >= MAX_RULES {
                break;
            }
            let rule = caps[1].trim().to_string();
            let place = format!("{name}:{}", i + 1);
            match to_check(&rule, &place, is_neg) {
                Some(c) => checks.push(c),
                None => skipped.push((rule, place)),
            }
        }
    }
    if docs.is_empty() {
        return "This repo does not write its rules down in a CONVENTIONS.md, AGENTS.md, CONTRIBUTING.md, STYLE.md or .editorconfig, so there is nothing of its own to check. I have not invented rules for it.".to_string();
    }
    let mut lines = vec![format!(
        "Read {} rule{} from {}.",
        checks.len(),
        plural(checks.len()),
        docs.join(", ")
    )];
    if !skipped.is_empty() {
        lines.push(String::new());
        lines.push("Rules I could not read, so I did not enforce them:".to_string());
        for (rule, place) in skipped.iter().take(6) {
            let rule: String = rule.chars().take(70).collect();
            lines.push(format!("  {rule} ({place}) - no code token I can test without guessing"));
        }
    }
    let mut broken: BTreeMap<(&str, &str), Vec<String>> = BTreeMap::new();
    let mut total = 0;
    if !checks.is_empty() {
        for (path, text) in py_files(root) {
            let rows: Vec<&str> = text.lines().collect();
            for (i, line) in rows.iter().enumerate() {
                for c in &checks {
                    if !line.contains(&c.token) {
                        continue;
                    }
                    // what is required may be on the next line
                    let window = rows[i..rows.len().min(i + 2)].join("\n");
                    if !c.needs.is_empty() && window.contains(&c.needs) {
                        continue;
                    }
                    total += 1;
                    broken
                        .entry((&c.rule, &c.place))
                        .or_default()
                        .push(format!("{}:{}", rel(&path, root), i + 1));
                }
            }
        }
    }
    lines.push(String::new());
    if total == 0 {
        lines.push("The code follows every rule I could read. Nothing to report.".to_string());
        return lines.join("\n");
    }
    lines.push(format!(
        "{total} place{} break{} {} of this repo's own rules:",
        plural(total),
        if total == 1 { "s" } else { "" },
        broken.len()
    ));
    let mut order: Vec<_> = broken.into_iter().collect();
    order.sort_by_key(|(_, hits)| std::cmp::Reverse(hits.len()));
    for ((rule, place), hits) in order {
        let rule: String = rule.chars().take(90).collect();
        lines.push(String::new());
        lines.push(format!("  \"{rule}\" ({place}) - {} place{}", hits.len(), plural(hits.len())));
        for hit in hits.iter().take(3) {
            lines.push(format!("    {hit}"));
        }
        if hits.len() > 3 {
            lines.push(format!("    ... and {} more", hits.len() - 3));
        }
    }
    lines.join("\n")
}

// ---------------- the rules the code already follows ----------------

struct Practice {
    rule: &'static str,
    why: &'static str,
    good: usize,
    exceptions: Vec<String>,
}

impl Practice {
    fn total(&self) -> usize {
        self.good + self.exceptions.len()
    }

    fn share(&self) -> f64 {
        self.good as f64 / self.total().max(1) as f64
    }
}

/// Is there a docstring under the signature that starts at `at`?
fn documented(rows: &[&str], at: usize) -> bool {
    let end = (at..rows.len().min(at + 12))
        .find(|i| rows[*i].split('#').next().unwrap_or("").trim_end().ends_with(':'));
    let Some(end) = end else {
        return false;
    };
    rows[end + 1..]
        .iter()
        .map(|l| l.trim().trim_start_matches(['r', 'b', 'u']))
        .find(|l| !l.is_empty())
        .is_some_and(|l| l.starts_with('"') || l.starts_with('\''))
}

fn derive(root: &Path, files: &[(PathBuf, String)]) -> Vec<Practice> {
    let practice = |rule, why| Practice {
        rule,
        why,
        good: 0,
        exceptions: Vec::new(),
    };
    let mut all = vec![
        practice("`os.makedirs(` with `exist_ok`", "a second run would otherwise raise"),
        practice("`subprocess.run(` with `timeout=`", "a child that hangs would otherwise hold the run"),
        practice("an `except` that does something with the error", "a silent handler makes a failure look like a success"),
        practice("a docstring on every public function", "the next reader has to guess otherwise"),
        practice("`open(` inside a `with`", "a file left open leaks handles on a long run"),
    ];
    let makedirs = re!(r"os\.makedirs\(");
    let run = re!(r"subprocess\.(run|call|check_output)\(");
    let handler = re!(r"^\s*except\b");
    let public = re!(r"^(?:async\s+)?def\s+[A-Za-z]");
    let open = re!(r"(?:^|[^\w.])open\(");
    for (path, text) in files {
        let rows: Vec<&str> = text.lines().collect();
        for (i, line) in rows.iter().enumerate() {
            let at = format!("{}:{}", rel(path, root), i + 1);
            let window = rows[i..rows.len().min(i + 3)].join("\n");
            let note = |p: &mut Practice, ok: bool| {
                if ok {
                    p.good += 1;
                } else {
                    p.exceptions.push(at.clone());
                }
            };
            if makedirs.is_match(line) {
                note(&mut all[0], window.contains("exist_ok"));
            }
            if run.is_match(line) {
                note(&mut all[1], window.contains("timeout="));
            }
            if handler.is_match(line) {
                let first = rows[i + 1..]
                    .iter()
                    .take(3)
                    .map(|l| l.trim())
                    .find(|l| !l.is_empty() && !l.starts_with('#'));
                let quiet = matches!(first, Some("pass" | "..." | "continue" | "return None" | "return"));
                note(&mut all[2], !quiet);
            }
            if public.is_match(line) {
                note(&mut all[3], documented(&rows, i));
            }
            if open.is_match(line) {
                note(&mut all[4], window.contains("with open("));
            }
        }
    }
    all.retain(|p| p.total() > 0);
    all
}

fn proposal(name: &str, files: usize, practices: &[Practice]) -> String {
    let mut lines = vec![
        "# CONVENTIONS (proposal)".to_string(),
        String::new(),
        format!("This is a PROPOSAL, not a decision of yours. Every rule below was read off the code in {name} and carries the count behind it. The suggestion at the end is mine and is marked as mine."),
        String::new(),
        format!("## What the code already does ({files} files read)"),
        String::new(),
    ];
    let (rules, mixed): (Vec<&Practice>, Vec<&Practice>) =
        practices.iter().partition(|p| p.share() >= MIN_SHARE);
    if rules.is_empty() {
        lines.push("Nothing is done consistently enough to write down.".to_string());
    }
    for p in &rules {
        lines.push(if p.share() >= CLEAN_SHARE {
            format!("- **Always** {}. {} of {} places already do it; it matters because {}.", p.rule, p.good, p.total(), p.why)
        } else {
            format!("- **Prefer** {}. {} of {} places do it, and {} do not: {}.", p.rule, p.good, p.total(), p.exceptions.len(), p.why)
        });
    }
    if !mixed.is_empty() {
        lines.push(String::new());
        lines.push("### Followed by some files and not others".to_string());
        for p in mixed {
            lines.push(format!("{} - {} of {} places, so it is not a rule yet.", p.rule, p.good, p.total()));
        }
    }
    lines.push(String::new());
    lines.push("## Exceptions, named".to_string());
    for p in rules.iter().filter(|p| !p.exceptions.is_empty()) {
        let shown: Vec<&str> = p.exceptions.iter().take(5).map(String::as_str).collect();
        let more = p.exceptions.len().saturating_sub(5);
        let more = if more > 0 { format!(" and {more} more") } else { String::new() };
        lines.push(format!("- {}: {}{more}", p.rule, shown.join(", ")));
    }
    lines.push(String::new());
    lines.push("## My suggestion (mine, not derived from the code)".to_string());
    lines.push("Add a test for every module that has none: I have not counted this, so it is a suggestion and not a rule.".to_string());
    lines.push(String::new());
    lines.push("Delete any line you disagree with; the file is only useful if it says what you actually want.".to_string());
    lines.join("\n")
}

/// Write the proposal, never over a file that is there.
fn propose(root: &Path) -> Result<String, String> {
    let files = py_files(root);
    if files.is_empty() {
        return Err("I found no Python to read the rules from".to_string());
    }
    let name = root
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();
    let text = proposal(&name, files.len(), &derive(root, &files));
    // create_new also refuses a link left where the file would go
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(root.join("CONVENTIONS.md"))
        .map_err(|e| match e.kind() {
            std::io::ErrorKind::AlreadyExists => "there is already a CONVENTIONS.md; I will not overwrite a file that may be yours".to_string(),
            _ => format!("I could not write CONVENTIONS.md: {e}"),
        })?;
    writeln!(file, "{text}").map_err(|e| e.to_string())?;
    Ok(text)
}

// ---------------- the tools ----------------

struct ConventionsTool {
    write: bool,
    deny_cfg: Option<deny::DenyConfig>,
}

#[async_trait]
impl Tool for ConventionsTool {
    fn spec(&self) -> ToolSpec {
        let (name, description) = if self.write {
            ("propose_conventions", "Write a CONVENTIONS.md for a repo by reading what the code already does. Each rule is derived from the code and carries the count behind it, the file is marked as a proposal, and it never overwrites an existing one. path is the repo folder.")
        } else {
            ("review_conventions", "Check the code against the rules the repo writes down for itself (CONVENTIONS.md, AGENTS.md, CONTRIBUTING.md, STYLE.md, .editorconfig): each place that breaks one, naming the rule and where it is written. A rule it cannot read is listed as not enforced. Read-only. path is the repo folder.")
        };
        ToolSpec {
            name: name.to_string(),
            description: description.to_string(),
            parameters: json!({
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        if self.write {
            AccessMode::Write
        } else {
            AccessMode::ReadOnly
        }
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let root = match str_arg(&args, "path") {
            "" | "." => ctx.work_dir.clone(),
            raw => resolve_tool_path(raw, ctx, self.deny_cfg.as_ref(), true)?,
        };
        if !root.is_dir() {
            return Ok(ToolOutput::err("error: give the folder of the repo"));
        }
        let out = if !self.write {
            Ok(check(&root))
        } else if ctx.read_only_task || ctx.role_restricted {
            Err("this job may not change files".to_string())
        } else {
            propose(&root)
        };
        Ok(match out {
            Ok(text) => ToolOutput::ok(redact::redact(&carddisplay::escape_bidi(&text))),
            Err(e) => ToolOutput::err(format!("error: {e}")),
        })
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    for write in [false, true] {
        let tool: Arc<dyn Tool> = Arc::new(ConventionsTool {
            write,
            deny_cfg: shared.deny_cfg.clone(),
        });
        for set in [&shared.front_tools, &shared.worker_tools] {
            set.lock()
                .unwrap_or_else(|e| e.into_inner())
                .register(Arc::clone(&tool));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn folder(label: &str, files: &[(&str, &str)]) -> PathBuf {
        let d = std::env::temp_dir().join(format!("stick-conv-{label}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        for (name, text) in files {
            fs::write(d.join(name), text).unwrap();
        }
        d
    }

    #[test]
    fn a_written_rule_is_checked_and_one_it_cannot_read_is_named() {
        let d = folder(
            "check",
            &[
                ("AGENTS.md", "- Never `print(`\n- Always be kind\n"),
                ("a.py", "def f():\n    print(1)\n"),
            ],
        );
        let got = check(&d);
        assert!(got.contains("1 place breaks 1"), "{got}");
        assert!(got.contains("(AGENTS.md:1)") && got.contains("a.py:2"), "{got}");
        assert!(got.contains("be kind (AGENTS.md:2)"), "{got}");
    }

    #[test]
    fn rules_are_not_read_through_a_linked_folder() {
        let out = folder("outside", &[("CONVENTIONS.md", "- Never `secret_token`\n")]);
        let d = folder("linked", &[("a.py", "secret_token = 1\n")]);
        std::os::unix::fs::symlink(&out, d.join("docs")).unwrap();
        assert!(check(&d).contains("does not write its rules down"), "{}", check(&d));
    }

    #[test]
    fn a_proposal_counts_what_the_code_does_and_is_never_overwritten() {
        let code = "import os\n\n\ndef build(p):\n    \"\"\"Make it.\"\"\"\n    os.makedirs(p, exist_ok=True)\n";
        let d = folder("propose", &[("a.py", code)]);
        let got = propose(&d).unwrap();
        assert!(got.contains("**Always** `os.makedirs(` with `exist_ok`. 1 of 1"), "{got}");
        assert!(got.contains("a docstring on every public function. 1 of 1"), "{got}");
        assert!(propose(&d).unwrap_err().contains("already"));
        // what it wrote is read back as a check the code passes
        assert!(check(&d).contains("follows every rule"), "{}", check(&d));
    }
}
