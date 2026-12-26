//! Fixing what a review found, and proving it is fixed before saying so.
//! `fix_finding`, `fix_change_finding`, `hygiene_fix`, `fix_batch`.
//!
//! Only shapes whose fix is not a guess are changed. After the change the
//! review runs again: a finding that is still there, or a test that now fails,
//! puts the file back.

#![deny(unsafe_code)]

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};

use async_trait::async_trait;
use regex::Regex;
use serde_json::{json, Value};
use stick_core::{AccessMode, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_safety::redact;

use crate::tools::{run_gated_tests, ApprovalBroker, ShellConfig};
use crate::tools_approval::{str_arg, ApprovalNonces};
use crate::tools_code::{
    review_change, review_file_findings, review_target, tool_repo_root, CodeFinding,
};
use crate::tools_files::resolve_tool_path;
use crate::{carddisplay, codepatch, repo, AgentShared, WeakAgentOps};

const MAX_TAKE: usize = 10;
const MAX_CARD_CHARS: usize = 3000;

#[derive(Debug, Clone)]
struct Change {
    old: String,
    new: String,
    why: &'static str,
}

fn basename(path: &str) -> String {
    Path::new(path)
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_else(|| path.to_string())
}

fn headline(f: &CodeFinding) -> String {
    format!(
        "{} - {}:{} - {}",
        f.severity.to_uppercase(),
        basename(&f.path),
        f.line,
        f.class
    )
}

// ---------------- which findings have a mechanical fix ----------------

fn what_to_do(class: &str) -> &'static str {
    match class {
        "swallowed exception" => "make the handler do something with the error",
        "resource leak" => "wrap the open in a with block so the file is closed on every path",
        "race" => "do the operation and handle the failure instead of checking first, so there is no window between the check and the use",
        "unhandled path" => "handle the case the code does not handle, which means deciding what should happen",
        "unsupported claim" => "either make the code match the sentence or change the sentence to what the code does",
        "test cannot fail" => "write an assertion that would fail if the code were broken",
        _ => "decide what the code should do in this case",
    }
}

fn describe(class: &str, action: &str) -> String {
    format!(
        "I cannot fix this one mechanically without guessing: the fix for a {class} is to {action}, and which way is right depends on what you meant. Tell me which and I will make the change."
    )
}

fn without_eol(line: &str) -> (&str, &str) {
    let body = line.trim_end_matches(['\n', '\r']);
    (body, &line[body.len()..])
}

/// Grow the region upward until it is the only one like it: the edit path
/// refuses an ambiguous region, and the finding knows which line it means.
fn widen(lines: &[&str], n: usize, mut old: String, mut new: String, text: &str) -> (String, String) {
    let mut head = 0;
    while text.matches(old.as_str()).count() > 1 && head < 4 && n >= head + 2 {
        head += 1;
        let prev = lines[n - 1 - head];
        old = format!("{prev}{old}");
        new = format!("{prev}{new}");
    }
    (old, new)
}

fn propose(f: &CodeFinding, text: &str) -> Result<Change, String> {
    static SUB_RE: OnceLock<Regex> = OnceLock::new();
    let lines: Vec<&str> = text.split_inclusive('\n').collect();
    let n = f.line;
    if n < 1 || n > lines.len() {
        return Err(format!(
            "that finding points at line {n}, which is not in the file any more. Run the review again."
        ));
    }
    let line = lines[n - 1];
    let (body, eol) = without_eol(line);
    let eol = if eol.is_empty() { "\n" } else { eol };

    if body.contains("makedirs") && !body.contains("exist_ok") {
        let Some(open) = body.trim_end().strip_suffix(')') else {
            return Err(describe(&f.class, "add exist_ok=True to this os.makedirs call"));
        };
        let new = format!("{open}, exist_ok=True){eol}");
        let (old, new) = widen(&lines, n, line.to_string(), new, text);
        return Ok(Change {
            old,
            new,
            why: "a second run of this would raise, and exist_ok=True is what makes it safe to run twice",
        });
    }

    if body.contains("subprocess.") && !body.contains("timeout") {
        let re = SUB_RE.get_or_init(|| {
            Regex::new(r"(subprocess\.(?:run|call|check_output)\()(.*)(\)\s*)$").unwrap()
        });
        if let Some(c) = re.captures(body) {
            let start = c.get(0).map(|m| m.start()).unwrap_or(0);
            let new = format!(
                "{}{}{}, timeout=60{}{eol}",
                &body[..start],
                &c[1],
                &c[2],
                &c[3]
            );
            let (old, new) = widen(&lines, n, line.to_string(), new, text);
            return Ok(Change {
                old,
                new,
                why: "a child that hangs would otherwise hold this forever, and 60 seconds is a bound rather than a guess about how long it needs",
            });
        }
    }

    if f.class == "swallowed exception" {
        let next = lines.get(n).copied().unwrap_or("");
        let word = next.trim();
        if word == "pass" || word == "..." {
            let indent = &next[..next.len() - next.trim_start().len()];
            let new = format!("{line}{indent}raise{eol}");
            let (old, new) = widen(&lines, n, format!("{line}{next}"), new, text);
            return Ok(Change {
                old,
                new,
                why: "the failure becomes visible instead of disappearing; if this really is meant to be silent, say so in the docstring and I will leave it alone",
            });
        }
    }
    Err(describe(&f.class, what_to_do(&f.class)))
}

fn pick<'a>(findings: &'a [CodeFinding], which: &str) -> Result<&'a CodeFinding, String> {
    if findings.is_empty() {
        return Err("there is nothing in the review to fix".to_string());
    }
    let w = which.trim().to_lowercase();
    if matches!(w.as_str(), "" | "first" | "the first one") {
        return Ok(&findings[0]);
    }
    if let Ok(n) = w.parse::<usize>() {
        return n.checked_sub(1).and_then(|i| findings.get(i)).ok_or_else(|| {
            format!("there are only {} findings, so there is no number {w}", findings.len())
        });
    }
    if let Some(f) = findings.iter().find(|f| f.class == w) {
        return Ok(f);
    }
    let mut classes: Vec<&str> = findings.iter().map(|f| f.class.as_str()).collect();
    classes.sort_unstable();
    classes.dedup();
    Err(format!(
        "I do not have a finding called \"{w}\". The ones I have are: {}",
        classes.join(", ")
    ))
}

// ---------------- applying it, and proving it ----------------

struct Fixed {
    applied: bool,
    diff: String,
    why: String,
    tests: Option<codepatch::TestResult>,
    test_source: String,
}

impl Fixed {
    fn put_back(diff: String, why: String) -> Self {
        Self {
            applied: false,
            diff,
            why,
            tests: None,
            test_source: String::new(),
        }
    }
}

fn count(path: &Path, class: &str) -> usize {
    review_file_findings(path)
        .iter()
        .filter(|f| f.class == class)
        .count()
}

fn restore(path: &Path, before: &str) -> Result<(), String> {
    fs::write(path, before).map_err(|e| {
        format!(
            "I could not put {} back ({e}); the copy kept before the change is in the data folder",
            basename(&path.to_string_lossy())
        )
    })
}

fn read_source(path: &Path) -> Result<String, String> {
    fs::read_to_string(path)
        .map_err(|e| format!("I could not read {}: {e}", basename(&path.to_string_lossy())))
}

/// One change, re-reviewed, then the tests. Put back when either says no.
async fn apply_fix(
    finding: &CodeFinding,
    path: &Path,
    change: &Change,
    test: &str,
    root: &Path,
    ctx: &ToolContext,
    cfg: &ShellConfig,
) -> Result<Fixed, String> {
    let before = read_source(path)?;
    let before_count = count(path, &finding.class);
    let done = codepatch::apply(path, &change.old, &change.new, Some(&ctx.data_dir), Some(root))?;
    if !done.ok {
        return Ok(Fixed::put_back(done.diff, done.why));
    }
    let after_count = count(path, &finding.class);
    if after_count >= before_count {
        restore(path, &before)?;
        return Ok(Fixed::put_back(
            done.diff,
            format!(
                "the change went in but the review still reports the same number of {} findings on this file ({before_count} before, {after_count} after), so I put the file back rather than call it fixed",
                finding.class
            ),
        ));
    }
    let conv = repo::conventions(&repo::find_root(path));
    let (command, test_source) = if test.trim().is_empty() {
        (conv.test.clone(), conv.test_source.clone())
    } else {
        (test.trim().to_string(), "the command you gave me".to_string())
    };
    let mut tests = None;
    if !command.is_empty() {
        let scoped = repo::scoped_test(&command, &[path.to_path_buf()], &conv.cwd);
        let got = run_gated_tests(&scoped, &conv.cwd, ctx, cfg).await;
        if got.ran && !got.ok {
            restore(path, &before)?;
            return Ok(Fixed::put_back(
                done.diff,
                format!(
                    "the finding is gone, but the tests failed with the change in place ({}), so I put the file back",
                    got.why
                ),
            ));
        }
        tests = Some(got);
    }
    Ok(Fixed {
        applied: true,
        diff: done.diff,
        why: String::new(),
        tests,
        test_source,
    })
}

fn render_fix(said: &Fixed, finding: &CodeFinding) -> String {
    let mut lines = vec![headline(finding), format!("  {}", finding.cost), String::new()];
    if !said.diff.is_empty() {
        lines.push(said.diff.trim_end().to_string());
        lines.push(String::new());
    }
    if !said.applied {
        lines.push(format!("{}. Nothing was changed.", said.why.trim_end_matches('.')));
        return lines.join("\n");
    }
    lines.push(format!("Changed {}.", basename(&finding.path)));
    lines.push("The review no longer reports that finding on this file.".to_string());
    match &said.tests {
        None => lines.push(
            "No test command was found for this project, so nothing was run to check it."
                .to_string(),
        ),
        Some(t) => {
            lines.push(format!("Test command: {} (from {}).", t.command, said.test_source));
            lines.push(if !t.ran {
                format!("I did not run the tests: {}.", t.why.trim_end_matches('.'))
            } else {
                "The tests passed.".to_string()
            });
            if t.ran && !t.output.is_empty() {
                lines.push(String::new());
                lines.push(t.output.clone());
            }
        }
    }
    lines.join("\n")
}

// ---------------- one commit per finding, on a new branch ----------------

fn git(root: &Path, args: &[&str]) -> Result<String, String> {
    let out = stick_safety::safegit::command(root, args)
        .env("GIT_AUTHOR_NAME", "stick-agent")
        .env("GIT_AUTHOR_EMAIL", "agent@stick.local")
        .env("GIT_COMMITTER_NAME", "stick-agent")
        .env("GIT_COMMITTER_EMAIL", "agent@stick.local")
        .output()
        .map_err(|e| format!("git could not be run: {e}"))?;
    if !out.status.success() {
        let said = if out.stderr.is_empty() { &out.stdout } else { &out.stderr };
        let said: String = String::from_utf8_lossy(said).trim().chars().take(300).collect();
        return Err(format!("git {} failed: {said}", args.first().copied().unwrap_or("")));
    }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}

fn batch_findings(root: &Path, target: &Path) -> Result<Vec<CodeFinding>, String> {
    if !git(root, &["status", "--porcelain"])?.trim().is_empty() {
        return Err("the tree has uncommitted changes, so a commit per finding would mix them together. Commit or stash them first and I will make the branch.".to_string());
    }
    let found: Vec<CodeFinding> = stick_upkeep::hygiene::sweep(target)
        .findings
        .into_iter()
        .map(|f| CodeFinding {
            class: f.class,
            path: f.path,
            line: f.line,
            severity: f.severity,
            cost: f.cost,
            attribution: String::new(),
        })
        .collect();
    if found.is_empty() {
        return Err("the sweep found nothing to fix".to_string());
    }
    Ok(found)
}

/// A file the batch may rewrite and stage: tracked, and inside the repo.
fn tracked(root: &Path, path: &Path) -> Option<String> {
    let real = fs::canonicalize(path).ok()?;
    let rel = real
        .strip_prefix(fs::canonicalize(root).ok()?)
        .ok()?
        .to_string_lossy()
        .into_owned();
    git(root, &["ls-files", "--error-unmatch", "--", &rel]).ok()?;
    Some(rel)
}

#[allow(clippy::too_many_arguments)]
async fn build_batch(
    root: &Path,
    findings: &[CodeFinding],
    branch: &str,
    limit: usize,
    test: &str,
    ctx: &ToolContext,
    cfg: &ShellConfig,
) -> Result<String, String> {
    let wanted = limit.min(findings.len());
    let mut commits: Vec<String> = Vec::new();
    let mut left: Vec<String> = Vec::new();
    let mut made = false;
    // Last line of each file first would keep numbers true; instead the sweep
    // is read again after every commit, and a finding is matched by content.
    let mut shift: std::collections::HashMap<String, Vec<usize>> = Default::default();
    for finding in findings.iter().take(wanted) {
        let mut f = finding.clone();
        // A fix that added a line above moved this one down by one.
        f.line += shift
            .get(&f.path)
            .map(|at| at.iter().filter(|l| **l < finding.line).count())
            .unwrap_or(0);
        let mut leave = |why: &str| {
            let why: String = why.chars().take(160).collect();
            left.push(format!(
                "  {} - {}:{} - {why}",
                f.class,
                basename(&f.path),
                finding.line
            ));
        };
        let path = PathBuf::from(&f.path);
        let Some(rel) = tracked(root, &path) else {
            leave("git does not track this file");
            continue;
        };
        let text = match read_source(&path) {
            Ok(t) => t,
            Err(e) => {
                leave(&e);
                continue;
            }
        };
        let change = match propose(&f, &text) {
            Ok(c) => c,
            Err(e) => {
                leave(&e);
                continue;
            }
        };
        // THE TESTS RUN AT THIS COMMIT, not at the end of the batch
        let said = apply_fix(&f, &path, &change, test, root, ctx, cfg).await?;
        if !said.applied {
            leave(&said.why);
            continue;
        }
        let message = format!(
            "{class}: {name}\n\nFound by the sweep at {name}:{line}.\n\nWhy it matters: {cost}\n\nThe change: {why}\n",
            class = f.class,
            name = basename(&f.path),
            line = finding.line,
            cost = f.cost,
            why = change.why,
        );
        let committed = (|| {
            if !made {
                // only when there is a fix to put on it: no empty branch
                git(root, &["checkout", "-q", "-b", branch])?;
            }
            git(root, &["add", "--", &rel])?;
            git(root, &["commit", "-q", "--no-gpg-sign", "-m", &message])?;
            git(root, &["rev-parse", "--short", "HEAD"])
        })();
        let head = match committed {
            Ok(h) => h,
            Err(e) => {
                restore(&path, &text)?;
                return Err(e);
            }
        };
        made = true;
        if change.new.matches('\n').count() > change.old.matches('\n').count() {
            shift.entry(f.path.clone()).or_default().push(finding.line);
        }
        let tested = match &said.tests {
            Some(t) if t.ran => "tests passed at this commit",
            Some(_) => "the test command could not be run, so nothing was run at this commit",
            None => "no test command was found, so nothing was run at this commit",
        };
        commits.push(format!(
            "  {}  {} - {}:{}\n    {tested}",
            head.trim(),
            f.class,
            basename(&f.path),
            finding.line
        ));
    }

    let mut lines = Vec::new();
    if made {
        lines.push(format!(
            "Branch {branch}: {} commit{}, one per finding.",
            commits.len(),
            if commits.len() == 1 { "" } else { "s" }
        ));
        lines.push(String::new());
        lines.extend(commits.iter().cloned());
        lines.push(String::new());
        lines.push("The repo is on that branch now.".to_string());
    } else {
        lines.push(format!(
            "I made no branch: none of the top {wanted} findings could be fixed without guessing."
        ));
    }
    if !left.is_empty() {
        lines.push(String::new());
        lines.push(format!("Left out ({}):", left.len()));
        lines.extend(left);
    }
    lines.push(String::new());
    lines.push(format!(
        "Took {} of the top {wanted} findings the sweep offered (of {} in the repo). Nothing outside those files was staged, and no branch was merged or pushed.",
        commits.len(),
        findings.len()
    ));
    Ok(lines.join("\n"))
}

// ---------------- the tools ----------------

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Finding,
    Change,
    Hygiene,
    Batch,
}

impl Kind {
    fn name(self) -> &'static str {
        match self {
            Kind::Finding => "fix_finding",
            Kind::Change => "fix_change_finding",
            Kind::Hygiene => "hygiene_fix",
            Kind::Batch => "fix_batch",
        }
    }
}

struct FixTool {
    kind: Kind,
    cfg: ShellConfig,
    nonces: Arc<ApprovalNonces>,
    broker: Option<Arc<dyn ApprovalBroker>>,
}

impl FixTool {
    fn path_of(&self, raw: &str, ctx: &ToolContext) -> Result<PathBuf, ToolError> {
        resolve_tool_path(raw, ctx, self.cfg.deny_cfg.as_ref(), true)
    }

    /// Show the card unless this call is his approval of exactly this plan.
    async fn card(
        &self,
        args: &Value,
        ctx: &ToolContext,
        plan: String,
        summary: String,
    ) -> Result<Option<ToolOutput>, ToolError> {
        let name = self.kind.name();
        let approved = self.nonces.consume_if_valid(name, args);
        let (_, mut clean) = ApprovalNonces::strip_nonce(args);
        if let Some(seen) = approved {
            if seen.get("plan").and_then(Value::as_str) == Some(plan.as_str()) {
                return Ok(None);
            }
            return Ok(Some(ToolOutput::err(
                "the file changed after the card was shown, so nothing was written. Ask again and I will show the new change.",
            )));
        }
        if plan.chars().count() > MAX_CARD_CHARS {
            return Ok(Some(ToolOutput::err(
                "that change is too long to approve in one message, so nothing was written",
            )));
        }
        let shown = carddisplay::sanitize_command_for_display(&plan, false);
        if let Value::Object(map) = &mut clean {
            map.insert("plan".to_string(), Value::String(plan));
        }
        self.nonces
            .ask_card(self.broker.as_deref(), ctx, name, clean, summary, shown)
            .await
            .map(Some)
    }

    async fn one(&self, args: &Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let which = str_arg(args, "which");
        let raw = str_arg(args, "target");
        let test = str_arg(args, "test");
        let staged = args.get("staged").and_then(Value::as_bool).unwrap_or(false);
        let base = str_arg(args, "base");
        let root = tool_repo_root(ctx);
        let (findings, files_before): (Vec<CodeFinding>, Vec<String>) = match self.kind {
            Kind::Finding => {
                if raw.is_empty() {
                    return Ok(ToolOutput::err("error: give the file or folder that was reviewed"));
                }
                let target = self.path_of(raw, ctx)?;
                (review_target(Some(&target), "").findings, Vec::new())
            }
            Kind::Hygiene => {
                let target = match raw {
                    "" | "." => ctx.work_dir.clone(),
                    _ => self.path_of(raw, ctx)?,
                };
                let found = stick_upkeep::hygiene::sweep(&target)
                    .findings
                    .into_iter()
                    .map(|f| CodeFinding {
                        class: f.class,
                        path: f.path,
                        line: f.line,
                        severity: f.severity,
                        cost: f.cost,
                        attribution: String::new(),
                    })
                    .collect();
                (found, Vec::new())
            }
            _ => match review_change(&root, staged, base) {
                Ok(got) => (got.findings, got.files),
                Err(e) => return Ok(ToolOutput::err(format!("error: {e}"))),
            },
        };
        let mut finding = match pick(&findings, which) {
            Ok(f) => f.clone(),
            Err(e) => return Ok(ToolOutput::err(format!("error: {e}"))),
        };
        if self.kind == Kind::Change {
            finding.path = root.join(&finding.path).to_string_lossy().into_owned();
        }
        // The same fence a hand edit has, whatever the review walked over.
        let path = self.path_of(&finding.path, ctx)?;
        let planned = read_source(&path)
            .and_then(|text| propose(&finding, &text))
            .and_then(|c| codepatch::plan(&path, &c.old, &c.new).map(|p| (c, p.diff)));
        let (change, diff) = match planned {
            Ok(got) => got,
            Err(e) => {
                return Ok(ToolOutput::err(format!(
                    "error: {e}\n\nThe finding: {} - {}",
                    headline(&finding),
                    finding.cost
                )))
            }
        };
        let mut summary = format!("fix a {} in {}", finding.class, basename(&finding.path));
        if !test.is_empty() {
            summary.push_str(&format!(
                ", then run: {}",
                carddisplay::sanitize_command_for_display(test, false)
            ));
        }
        if let Some(answer) = self
            .card(args, ctx, format!("{diff}\n{}", change.why), summary)
            .await?
        {
            return Ok(answer);
        }
        let said = match apply_fix(&finding, &path, &change, test, &root, ctx, &self.cfg).await {
            Ok(said) => said,
            Err(e) => return Ok(ToolOutput::err(format!("error: {e}"))),
        };
        let mut out = render_fix(&said, &finding);
        if said.applied && self.kind == Kind::Change {
            // THE REST OF THE CHANGE MUST BE INTACT
            match review_change(&root, staged, base) {
                Ok(after) => {
                    let mut was = files_before.clone();
                    let mut now = after.files.clone();
                    was.sort();
                    now.sort();
                    let left = after.findings.iter().any(|f| {
                        f.class == finding.class && root.join(&f.path) == Path::new(&finding.path)
                    });
                    out.push_str("\n\n");
                    out.push_str(&if was == now {
                        format!("The rest of the change is intact: {} file(s) still in it.", now.len())
                    } else {
                        format!(
                            "The change now touches {} files where it touched {} before, so I am not calling the rest of it intact.",
                            now.len(),
                            was.len()
                        )
                    });
                    out.push_str(&format!(
                        "\nThis finding is {} in the change now.",
                        if left { "still" } else { "gone" }
                    ));
                }
                Err(e) => out.push_str(&format!("\n\nI could not read the change again: {e}")),
            }
        }
        Ok(ToolOutput::ok(redact::redact(&carddisplay::escape_bidi(&out))))
    }

    async fn batch(&self, args: &Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let raw = str_arg(args, "target");
        let target = match raw {
            "" | "." => tool_repo_root(ctx),
            _ => self.path_of(raw, ctx)?,
        };
        let Some(root) = target
            .ancestors()
            .find(|d| d.join(".git").exists())
            .map(Path::to_path_buf)
        else {
            return Ok(ToolOutput::err("error: that is not a git repository"));
        };
        // the repo itself must be somewhere this job may write
        self.path_of(&root.to_string_lossy(), ctx)?;
        let limit = args
            .get("limit")
            .and_then(Value::as_u64)
            .filter(|n| *n > 0)
            .map(|n| n as usize)
            .unwrap_or(5)
            .min(MAX_TAKE);
        let test = str_arg(args, "test");
        let branch = match str_arg(args, "branch") {
            "" => format!("stick-fixes-{}", unix_now()),
            b if b.starts_with('-') || b.contains(char::is_whitespace) => {
                return Ok(ToolOutput::err("error: that is not a branch name"))
            }
            b => b.to_string(),
        };
        let findings = match batch_findings(&root, &target) {
            Ok(f) => f,
            Err(e) => return Ok(ToolOutput::err(format!("error: {e}"))),
        };
        let mut plan: Vec<String> = findings
            .iter()
            .take(limit)
            .map(|f| format!("{} - {}:{}", f.class, basename(&f.path), f.line))
            .collect();
        if !test.is_empty() {
            plan.push(format!("test command: {test}"));
        }
        let summary = format!(
            "fix the top findings in {}, one commit each on a new branch; nothing is merged or pushed",
            basename(&root.to_string_lossy())
        );
        if let Some(answer) = self.card(args, ctx, plan.join("\n"), summary).await? {
            return Ok(answer);
        }
        match build_batch(&root, &findings, &branch, limit, test, ctx, &self.cfg).await {
            Ok(text) => Ok(ToolOutput::ok(redact::redact(&carddisplay::escape_bidi(&text)))),
            Err(e) => Ok(ToolOutput::err(format!("error: {e}"))),
        }
    }
}

fn unix_now() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

#[async_trait]
impl Tool for FixTool {
    fn spec(&self) -> ToolSpec {
        let (description, parameters) = match self.kind {
            Kind::Finding => (
                "Fix one finding from review_code, and prove it is fixed. target is what was reviewed; say which finding by its number in the ranked list (1 is the worst) or its class name. He sees the diff on a card first. Afterwards the review runs again and the project's tests run; if the finding is still there or the tests fail, the file goes back. A fix that would be a guess is described instead of made.",
                json!({"type": "object", "properties": {"target": {"type": "string"}, "which": {"type": "string"}, "test": {"type": "string"}}, "required": ["target"]}),
            ),
            Kind::Change => (
                "Fix one finding from review_change. Say which by its number or class. He sees the diff on a card first, then the change is read again to show the rest of it is intact.",
                json!({"type": "object", "properties": {"base": {"type": "string"}, "staged": {"type": "boolean"}, "which": {"type": "string"}, "test": {"type": "string"}}, "required": []}),
            ),
            Kind::Hygiene => (
                "Fix one finding from hygiene_sweep, proven by running the review again and the tests. target is the folder swept; say which finding by number or class. He sees the diff on a card first.",
                json!({"type": "object", "properties": {"target": {"type": "string"}, "which": {"type": "string"}, "test": {"type": "string"}}, "required": []}),
            ),
            Kind::Batch => (
                "Fix the top hygiene findings of a git repo as a batch: a new branch with one commit per finding, tests run at each commit, so he can take some and drop others. Findings that would need a guess are listed and left out. It needs a clean tree and never merges or pushes. He approves the list on a card first.",
                json!({"type": "object", "properties": {"target": {"type": "string"}, "branch": {"type": "string"}, "limit": {"type": "integer"}, "test": {"type": "string"}}, "required": []}),
            ),
        };
        ToolSpec {
            name: self.kind.name().to_string(),
            description: description.to_string(),
            parameters,
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if ctx.read_only_task || ctx.role_restricted {
            return Ok(ToolOutput::err("refused: this job may not change files"));
        }
        if self.kind == Kind::Batch {
            self.batch(&args, ctx).await
        } else {
            self.one(&args, ctx).await
        }
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    let nonces = Arc::new(ApprovalNonces::new());
    let cfg = shared.shell_config();
    let broker: Arc<dyn ApprovalBroker> = Arc::new(WeakAgentOps(Arc::downgrade(shared)));
    for kind in [Kind::Finding, Kind::Change, Kind::Hygiene, Kind::Batch] {
        let tool: Arc<dyn Tool> = Arc::new(FixTool {
            kind,
            cfg: cfg.clone(),
            nonces: Arc::clone(&nonces),
            broker: Some(Arc::clone(&broker)),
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
    use std::sync::Mutex;

    #[derive(Default)]
    struct Card(Mutex<Option<Value>>, Mutex<String>);

    #[async_trait]
    impl ApprovalBroker for Card {
        async fn ask_approval(&self, req: crate::tools::ApprovalRequest) -> Result<String, String> {
            *self.0.lock().unwrap() = Some(req.args);
            *self.1.lock().unwrap() = req.command;
            Ok("waiting for his tap".to_string())
        }
    }

    fn tool(kind: Kind) -> (FixTool, Arc<Card>) {
        let card = Arc::new(Card::default());
        let t = FixTool {
            kind,
            cfg: ShellConfig::default(),
            nonces: Arc::new(ApprovalNonces::new()),
            broker: Some(card.clone()),
        };
        (t, card)
    }

    fn repo_with(label: &str, files: &[(&str, &str)]) -> (PathBuf, ToolContext) {
        let data = std::env::temp_dir().join(format!("stick-fix-{label}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&data);
        let root = data.join("out");
        fs::create_dir_all(&root).unwrap();
        for (name, text) in files {
            fs::write(root.join(name), text).unwrap();
        }
        git(&root, &["init", "-q", "-b", "main"]).unwrap();
        git(&root, &["add", "-A"]).unwrap();
        git(&root, &["commit", "-q", "--no-gpg-sign", "-m", "base"]).unwrap();
        let ctx = ToolContext::front(data, 7, None, None);
        (root, ctx)
    }

    async fn approve(t: &FixTool, card: &Card, args: Value, ctx: &ToolContext) -> String {
        let first = t.call(args, ctx).await.unwrap();
        assert_eq!(first.text, "waiting for his tap", "{}", first.text);
        let approved = card.0.lock().unwrap().take().unwrap();
        t.call(approved, ctx).await.unwrap().text
    }

    const SWALLOW: &str = "def work(fn):\n    try:\n        return fn()\n    except Exception:\n        pass\n";
    const MAKEDIRS: &str = "import os\n\n\ndef build(path):\n    os.makedirs(path)\n    return path\n";
    const LEAK: &str = "def read(path):\n    f = open(path)\n    return f.read()\n";

    #[tokio::test]
    async fn one_finding_is_fixed_after_his_tap_and_the_review_agrees() {
        let (root, ctx) = repo_with("one", &[("a.py", SWALLOW)]);
        let (t, card) = tool(Kind::Finding);
        let out = approve(&t, &card, json!({"target": "out/a.py"}), &ctx).await;
        assert!(card.1.lock().unwrap().contains("raise"));
        assert!(out.contains("no longer reports that finding"), "{out}");
        let now = fs::read_to_string(root.join("a.py")).unwrap();
        assert!(now.ends_with("except Exception:\n        raise\n"), "{now}");
    }

    #[tokio::test]
    async fn a_failing_test_puts_the_file_back() {
        let (root, ctx) = repo_with("fails", &[("a.py", SWALLOW)]);
        let (t, card) = tool(Kind::Finding);
        let out = approve(&t, &card, json!({"target": "out/a.py", "test": "false"}), &ctx).await;
        assert!(out.contains("Nothing was changed"), "{out}");
        assert_eq!(fs::read_to_string(root.join("a.py")).unwrap(), SWALLOW);
    }

    #[tokio::test]
    async fn a_file_that_changed_after_the_card_is_not_written() {
        let (root, ctx) = repo_with("moved", &[("a.py", SWALLOW)]);
        let (t, card) = tool(Kind::Finding);
        t.call(json!({"target": "out/a.py"}), &ctx).await.unwrap();
        let approved = card.0.lock().unwrap().take().unwrap();
        let moved = format!("import os\n{SWALLOW}").replace("Exception", "OSError");
        fs::write(root.join("a.py"), &moved).unwrap();
        let out = t.call(approved, &ctx).await.unwrap();
        assert!(!out.ok, "{}", out.text);
        assert_eq!(fs::read_to_string(root.join("a.py")).unwrap(), moved);
    }

    #[tokio::test]
    async fn a_batch_is_one_commit_per_fixable_finding_on_a_new_branch() {
        let (root, ctx) = repo_with("batch", &[("a.py", SWALLOW), ("b.py", MAKEDIRS), ("c.py", LEAK)]);
        let (t, card) = tool(Kind::Batch);
        let out = approve(&t, &card, json!({"target": "out", "branch": "fixes"}), &ctx).await;
        assert!(out.contains("Branch fixes: 2 commits"), "{out}");
        assert!(out.contains("resource leak - c.py"), "{out}");
        let log = git(&root, &["log", "--oneline", "main..fixes"]).unwrap();
        assert_eq!(log.lines().count(), 2, "{log}");
        assert_eq!(fs::read_to_string(root.join("c.py")).unwrap(), LEAK);
        let body = git(&root, &["log", "-1", "--format=%B%an", "fixes~1"]).unwrap();
        assert!(body.contains("swallowed exception: a.py"), "{body}");
        assert!(body.contains("stick-agent"), "{body}");
    }

    #[tokio::test]
    async fn a_dirty_tree_gets_no_batch() {
        let (root, ctx) = repo_with("dirty", &[("a.py", SWALLOW)]);
        fs::write(root.join("z.py"), "x = 1\n").unwrap();
        let (t, _) = tool(Kind::Batch);
        let out = t.call(json!({"target": "out"}), &ctx).await.unwrap();
        assert!(out.text.contains("uncommitted changes"), "{}", out.text);
    }

    #[test]
    fn a_finding_that_needs_a_guess_is_described_not_patched() {
        let f = CodeFinding {
            class: "resource leak".to_string(),
            path: "c.py".to_string(),
            line: 2,
            severity: "medium".to_string(),
            cost: String::new(),
            attribution: String::new(),
        };
        let why = propose(&f, LEAK).unwrap_err();
        assert!(why.contains("without guessing"), "{why}");
    }
}
