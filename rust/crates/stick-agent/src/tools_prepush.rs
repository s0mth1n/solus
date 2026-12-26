//! `pre_push_review`: review exactly what is being pushed, before it goes.
//!
//! `install` puts a pre-push hook in the repo that calls this program back and
//! then runs any hook that was there before. Only a new swallowed exception, a
//! test that cannot fail or a secret in the added lines stops a push.

#![deny(unsafe_code)]

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::Write;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};
use std::time::Instant;

use async_trait::async_trait;
use regex::Regex;
use serde_json::{json, Value};
use stick_core::{AccessMode, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_safety::{deny, redact};
use stick_upkeep::review as upkeep_review;

use crate::tools::ApprovalBroker;
use crate::tools_approval::{str_arg, ApprovalNonces};
use crate::tools_files::resolve_tool_path;
use crate::{AgentShared, WeakAgentOps};

const BYPASS_ENV: &str = "STICK_SKIP_HOOK";
const LOG: &str = "stick-bypass.log";
const OLD: &str = "pre-push.before-stick";
const MARK: &str = "Installed by Stick";
const HOOK_ARG: &str = "pre-push-hook";
const BLOCKING: &[&str] = &["swallowed exception", "test cannot fail"];

fn git(root: &Path, args: &[&str]) -> Result<String, String> {
    let out = stick_safety::safegit::command(root, args)
        .output()
        .map_err(|e| format!("git could not be run: {e}"))?;
    if !out.status.success() {
        let why: String = String::from_utf8_lossy(&out.stderr).trim().chars().take(200).collect();
        return Err(format!("git {} failed: {why}", args.first().copied().unwrap_or("")));
    }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}

fn secret_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"\b(gh[pousr]_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})\b")
            .unwrap()
    })
}

fn is_zero(sha: &str) -> bool {
    !sha.is_empty() && sha.bytes().all(|b| b == b'0')
}

fn is_sha(s: &str) -> bool {
    s.len() >= 7 && s.bytes().all(|b| b.is_ascii_hexdigit())
}

struct Line {
    path: String,
    number: usize,
    text: String,
    added: bool,
}

/// The lines of a patch as they stand in the new file. Context comes along so
/// a handler still has its `except` above it.
fn patch_lines(patch: &str) -> Vec<Line> {
    static PLUS: OnceLock<Regex> = OnceLock::new();
    let plus = PLUS.get_or_init(|| Regex::new(r"\+(\d+)").unwrap());
    let mut out = Vec::new();
    let (mut path, mut number, mut in_hunk) = (String::new(), 0usize, false);
    for line in patch.lines() {
        if line.starts_with("diff --") {
            in_hunk = false;
        } else if !in_hunk && line.starts_with("+++ ") {
            let p = line[4..].trim();
            path = p.strip_prefix("b/").unwrap_or(p).to_string();
        } else if line.starts_with("@@") {
            number = plus
                .captures(line)
                .and_then(|c| c[1].parse::<usize>().ok())
                .map_or(0, |n| n.saturating_sub(1));
            in_hunk = true;
        } else if in_hunk && !line.starts_with('-') && !line.starts_with('\\') {
            number += 1;
            out.push(Line {
                path: path.clone(),
                number,
                text: line.get(1..).unwrap_or("").to_string(),
                added: line.starts_with('+'),
            });
        }
    }
    out
}

struct Finding {
    class: String,
    path: String,
    line: usize,
    cost: String,
}

struct Pushed {
    commits: usize,
    files: BTreeSet<String>,
    blocking: Vec<Finding>,
    notes: Vec<Finding>,
}

/// Review the refs git handed the hook: `local_ref local_sha remote_ref
/// remote_sha`, one per line.
fn review(root: &Path, refs: &str) -> Result<Pushed, String> {
    let mut got = Pushed {
        commits: 0,
        files: BTreeSet::new(),
        blocking: Vec::new(),
        notes: Vec::new(),
    };
    let mut seen = BTreeSet::new();
    for row in refs.lines() {
        let parts: Vec<&str> = row.split_whitespace().collect();
        if parts.len() < 4 || is_zero(parts[1]) {
            continue; // a delete: nothing to review
        }
        let (local, remote) = (parts[1], parts[3]);
        if !is_sha(local) || !is_sha(remote) {
            return Err("those are not the refs git hands a pre-push hook".to_string());
        }
        let unseen_by_remote = ["rev-list", local, "--not", "--remotes"];
        let listed = if is_zero(remote) {
            git(root, &unseen_by_remote)?
        } else {
            // a forced push may name a commit this clone never had
            git(root, &["rev-list", &format!("{remote}..{local}")])
                .or_else(|_| git(root, &unseen_by_remote))?
        };
        let commits: Vec<&str> = listed.split_whitespace().collect();
        let Some(oldest) = commits.last() else {
            continue;
        };
        // A secret added and then removed is still in the history that goes.
        for sha in &commits {
            if !seen.insert(sha.to_string()) {
                continue;
            }
            let patch = git(root, &["show", "-m", "--first-parent", "--no-color", "--format=", sha])?;
            for l in patch_lines(&patch).into_iter().filter(|l| l.added) {
                if secret_re().is_match(&l.text) {
                    got.blocking.push(Finding {
                        class: "secret".to_string(),
                        path: l.path,
                        line: l.number,
                        cost: "a credential would be pushed to the remote and stay in its history".to_string(),
                    });
                }
            }
        }
        let base = match git(root, &["rev-parse", "--verify", "--quiet", &format!("{oldest}^")]) {
            Ok(parent) => parent.trim().to_string(),
            // no parent: compare with the empty tree
            Err(_) => git(root, &["hash-object", "-t", "tree", "/dev/null"])?.trim().to_string(),
        };
        let patch = git(root, &["diff", "--no-color", &base, local])?;
        let mut files: BTreeMap<String, Vec<Line>> = BTreeMap::new();
        for line in patch_lines(&patch) {
            files.entry(line.path.clone()).or_default().push(line);
        }
        for (path, rows) in files {
            got.files.insert(path.clone());
            if !path.ends_with(".py") {
                continue;
            }
            // each run of consecutive lines is reviewed where it stands
            for chunk in rows.chunk_by(|a, b| b.number == a.number + 1) {
                let first = chunk[0].number;
                let touched: BTreeSet<usize> =
                    chunk.iter().filter(|l| l.added).map(|l| l.number).collect();
                let text: Vec<&str> = chunk.iter().map(|l| l.text.as_str()).collect();
                for f in upkeep_review::review_text(&text.join("\n"), &path) {
                    let line = first + f.line.saturating_sub(1);
                    // a handler is reported at its `except`, and the change is
                    // often the body under it
                    if !touched.contains(&line) && !touched.contains(&(line + 1)) {
                        continue;
                    }
                    let blocks = BLOCKING.contains(&f.class.as_str());
                    let found = Finding { class: f.class, path: path.clone(), line, cost: f.cost };
                    if blocks {
                        got.blocking.push(found);
                    } else {
                        got.notes.push(found);
                    }
                }
            }
        }
    }
    got.commits = seen.len();
    Ok(got)
}

fn base_name(path: &str) -> &str {
    path.rsplit('/').next().unwrap_or(path)
}

fn plural(n: usize) -> &'static str {
    if n == 1 {
        ""
    } else {
        "s"
    }
}

fn render(got: &Pushed, seconds: f64) -> String {
    if got.commits == 0 {
        return format!("Stick review: nothing to push (no commits in this push). {seconds:.2}s");
    }
    let mut lines = vec![format!(
        "Stick review of {} commit{} ({} file{}) - {seconds:.2}s",
        got.commits,
        plural(got.commits),
        got.files.len(),
        plural(got.files.len())
    )];
    if !got.blocking.is_empty() {
        lines.push(String::new());
        lines.push(format!("BLOCKED - fix these, or push with {BYPASS_ENV}=1 to override:"));
        for f in &got.blocking {
            lines.push(format!("  {}:{}  {}", base_name(&f.path), f.line, f.class));
            lines.push(format!("    {}", f.cost));
        }
    }
    for f in got.notes.iter().take(5) {
        lines.push(format!("  note: {}:{}  {}", base_name(&f.path), f.line, f.class));
    }
    if got.blocking.is_empty() {
        lines.push(if got.notes.is_empty() {
            "Nothing to block on.".to_string()
        } else {
            "Nothing to block on; the notes above are advisory.".to_string()
        });
    }
    lines.join("\n")
}

/// Exit status and what to print: a push that could not be reviewed is stopped.
fn verdict(root: &Path, refs: &str) -> (i32, String) {
    let started = Instant::now();
    match review(root, refs) {
        Ok(got) => (
            i32::from(!got.blocking.is_empty()),
            redact::redact(&render(&got, started.elapsed().as_secs_f64())),
        ),
        Err(why) => (
            1,
            format!("Stick review: NOT RUN - {why}. This push was not reviewed; push with {BYPASS_ENV}=1 to override."),
        ),
    }
}

/// The repo's own hooks folder, never through a link.
fn hooks_dir(root: &Path) -> Result<PathBuf, String> {
    let git_dir = git(root, &["rev-parse", "--git-common-dir"])?;
    let dir = root.join(git_dir.trim()).join("hooks");
    if fs::symlink_metadata(&dir).is_ok_and(|m| !m.is_dir()) {
        return Err("the hooks folder of that repo is a link, so I left it alone".to_string());
    }
    Ok(dir)
}

/// What the hook runs: called by git in the repo, so this is its own program.
pub fn hook_main(root: &Path, refs: &str, bypass: bool) -> (i32, String) {
    if bypass {
        let logged = hooks_dir(root).ok().and_then(|d| {
            if fs::symlink_metadata(d.join(LOG)).is_ok_and(|m| !m.is_file()) {
                return None;
            }
            let mut f = fs::OpenOptions::new().create(true).append(true).open(d.join(LOG)).ok()?;
            let at = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map_or(0, |d| d.as_secs());
            writeln!(f, "{at} bypassed the pre-push review").ok()
        });
        let record = if logged.is_some() {
            format!("This bypass is recorded in {LOG}.")
        } else {
            "I could not record this bypass.".to_string()
        };
        return (0, format!("Stick review skipped: {BYPASS_ENV}=1. {record}"));
    }
    verdict(root, refs)
}

fn quote(s: &str) -> String {
    format!("'{}'", s.replace('\'', r"'\''"))
}

/// Put the hook in place, keeping any hook that was already there.
fn install(root: &Path, program: &Path) -> Result<String, String> {
    let dir = hooks_dir(root)?;
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let hook = dir.join("pre-push");
    let old = dir.join(OLD);
    for path in [&hook, &old] {
        if fs::symlink_metadata(path).is_ok_and(|m| !m.is_file()) {
            return Err("there is a link where the hook goes, so I left it alone".to_string());
        }
    }
    if hook.exists() {
        let body = fs::read(&hook).map_err(|e| e.to_string())?;
        if !String::from_utf8_lossy(&body).contains(MARK) {
            // a rename keeps its bytes and its mode
            fs::rename(&hook, &old).map_err(|e| e.to_string())?;
        }
    }
    let script = format!(
        "#!/bin/sh\n# {MARK}. Reviews the push, then runs any hook that was here before.\n# To skip once, and leave a record of it:  {BYPASS_ENV}=1 git push\nrefs=$(cat)\nprintf '%s\\n' \"$refs\" | {} {HOOK_ARG} || exit 1\nold=\"$(dirname \"$0\")/{OLD}\"\nif [ -x \"$old\" ]; then printf '%s\\n' \"$refs\" | \"$old\" \"$@\"; fi\n",
        quote(&program.to_string_lossy())
    );
    fs::write(&hook, script).map_err(|e| e.to_string())?;
    fs::set_permissions(&hook, fs::Permissions::from_mode(0o755)).map_err(|e| e.to_string())?;
    let mut said = format!(
        "Installed the pre-push review at {}.\nIt runs on every push from this checkout and reviews exactly the commits going out. To skip one push, and leave a record: {BYPASS_ENV}=1 git push",
        hook.display()
    );
    if old.exists() {
        said.push_str("\nThe hook that was already there still runs after it.");
    }
    Ok(said)
}

/// The refs a push of the current branch would hand the hook.
fn head_refs(root: &Path) -> Result<String, String> {
    let head = git(root, &["rev-parse", "HEAD"])?.trim().to_string();
    let upstream = git(root, &["rev-parse", "--verify", "--quiet", "@{upstream}"])
        .map(|s| s.trim().to_string())
        .unwrap_or_else(|_| "0".repeat(40));
    Ok(format!("HEAD {head} upstream {upstream}"))
}

struct PrePushTool {
    deny_cfg: Option<deny::DenyConfig>,
    nonces: ApprovalNonces,
    broker: Option<Arc<dyn ApprovalBroker>>,
}

#[async_trait]
impl Tool for PrePushTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "pre_push_review".to_string(),
            description: "Set up or run the review that happens before a push. action=install puts a pre-push hook in the repo (he approves it on a card), keeping any hook that was already there; action=check reviews exactly the commits a push would send. It blocks only on a new swallowed exception, a secret in the added lines, or a test that cannot fail. path is a folder in the repo. It never rewrites history and never pushes.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["check", "install"]},
                    "path": {"type": "string"},
                    "refs": {"type": "string"}
                },
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let approved = self.nonces.consume_if_valid("pre_push_review", &args);
        let (_, clean) = ApprovalNonces::strip_nonce(&args);
        let folder = match str_arg(&clean, "path") {
            "" | "." => ctx.work_dir.clone(),
            raw => resolve_tool_path(raw, ctx, self.deny_cfg.as_ref(), true)?,
        };
        let Some(root) = fs::canonicalize(&folder)
            .ok()
            .and_then(|f| f.ancestors().find(|d| d.join(".git").exists()).map(Path::to_path_buf))
        else {
            return Ok(ToolOutput::err("error: that is not a git repository"));
        };
        resolve_tool_path(&root.to_string_lossy(), ctx, self.deny_cfg.as_ref(), true)?;
        match str_arg(&clean, "action") {
            "install" => {
                if ctx.read_only_task || ctx.role_restricted {
                    return Ok(ToolOutput::err("refused: this job may not change files"));
                }
                if approved.is_none() {
                    let summary = format!(
                        "put a pre-push review hook in {}; it runs on every push from there",
                        root.display()
                    );
                    let command = format!("write {}/.git/hooks/pre-push", root.display());
                    return self
                        .nonces
                        .ask_card(self.broker.as_deref(), ctx, "pre_push_review", clean, summary, command)
                        .await;
                }
                let program = std::env::current_exe()
                    .map_err(|e| ToolError::Failed(format!("could not find my own program: {e}")))?;
                Ok(match install(&root, &program) {
                    Ok(said) => ToolOutput::ok(said),
                    Err(e) => ToolOutput::err(format!("error: {e}")),
                })
            }
            "" | "check" => {
                let refs = match str_arg(&clean, "refs") {
                    "" => head_refs(&root),
                    given => Ok(given.to_string()),
                };
                Ok(match refs {
                    Ok(refs) => ToolOutput::ok(verdict(&root, &refs).1),
                    Err(e) => ToolOutput::err(format!("error: {e}")),
                })
            }
            _ => Ok(ToolOutput::err("error: action is check or install")),
        }
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    let tool: Arc<dyn Tool> = Arc::new(PrePushTool {
        deny_cfg: shared.deny_cfg.clone(),
        nonces: ApprovalNonces::new(),
        broker: Some(Arc::new(WeakAgentOps(Arc::downgrade(shared)))),
    });
    for set in [&shared.front_tools, &shared.worker_tools] {
        set.lock()
            .unwrap_or_else(|e| e.into_inner())
            .register(Arc::clone(&tool));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn repo(label: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("stick-pp-{label}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        git(&d, &["init", "-q", "-b", "main"]).unwrap();
        git(&d, &["config", "user.name", "t"]).unwrap();
        git(&d, &["config", "user.email", "t@example.com"]).unwrap();
        d
    }

    fn commit(d: &Path, name: &str, text: &str) -> String {
        fs::write(d.join(name), text).unwrap();
        git(d, &["add", "-A"]).unwrap();
        git(d, &["commit", "-q", "--no-gpg-sign", "-m", name]).unwrap();
        git(d, &["rev-parse", "HEAD"]).unwrap().trim().to_string()
    }

    fn row(from: &str, to: &str) -> String {
        format!("refs/heads/main {to} refs/heads/main {from}")
    }

    #[test]
    fn a_new_swallow_blocks_and_an_old_one_does_not() {
        let d = repo("swallow");
        let old = "def f(g):\n    try:\n        g()\n    except Exception:\n        pass\n";
        let first = commit(&d, "old.py", old);
        let second = commit(&d, "ok.py", "def h():\n    return 1\n");
        let (code, said) = verdict(&d, &row(&first, &second));
        assert_eq!(code, 0, "{said}");
        let third = commit(&d, "new.py", old);
        let (code, said) = verdict(&d, &row(&second, &third));
        assert_eq!(code, 1, "{said}");
        assert!(said.contains("new.py:4  swallowed exception"), "{said}");
        // a first push has no parent commit and is still read
        let (code, said) = verdict(&d, &row(&"0".repeat(40), &third));
        assert_eq!(code, 1, "{said}");
    }

    #[test]
    fn a_secret_removed_again_still_blocks_the_push() {
        let d = repo("secret");
        let base = commit(&d, "a.txt", "one\n");
        let key = format!("{}{}", "AKIA", "Q".repeat(16));
        commit(&d, "b.txt", &format!("key = {key}\n"));
        let last = commit(&d, "b.txt", "key = gone\n");
        let (code, said) = verdict(&d, &row(&base, &last));
        assert_eq!(code, 1, "{said}");
        assert!(said.contains("secret") && !said.contains(&key), "{said}");
    }

    #[test]
    fn a_push_that_cannot_be_read_is_stopped() {
        let d = repo("broken");
        commit(&d, "a.txt", "one\n");
        let (code, said) = verdict(&d, &row(&"0".repeat(40), &"1".repeat(40)));
        assert_eq!(code, 1);
        assert!(said.contains("NOT RUN"), "{said}");
    }

    #[test]
    fn a_bypass_is_not_logged_through_a_link() {
        let d = repo("log-link");
        let kept = d.join("kept");
        fs::write(&kept, "mine\n").unwrap();
        std::os::unix::fs::symlink(&kept, d.join(".git/hooks").join(LOG)).unwrap();
        let (code, said) = hook_main(&d, "", true);
        assert!(code == 0 && said.contains("could not record"), "{said}");
        assert_eq!(fs::read_to_string(&kept).unwrap(), "mine\n");
    }

    #[test]
    fn install_keeps_the_old_hook_and_it_still_runs() {
        let d = repo("install");
        let hook = d.join(".git/hooks/pre-push");
        fs::create_dir_all(hook.parent().unwrap()).unwrap();
        fs::write(&hook, "#!/bin/sh\ncat > seen\n").unwrap();
        fs::set_permissions(&hook, fs::Permissions::from_mode(0o755)).unwrap();
        // `true` stands in for the program the hook calls back
        install(&d, Path::new("true")).unwrap();
        install(&d, Path::new("true")).unwrap();
        let mut child = std::process::Command::new("sh")
            .arg(&hook)
            .current_dir(&d)
            .stdin(std::process::Stdio::piped())
            .spawn()
            .unwrap();
        child.stdin.take().unwrap().write_all(b"a b c d\n").unwrap();
        assert!(child.wait().unwrap().success());
        assert_eq!(fs::read_to_string(d.join("seen")).unwrap(), "a b c d\n");
    }

    #[test]
    fn a_git_file_pointing_elsewhere_gets_no_hook() {
        let outside = repo("elsewhere");
        let inside = std::env::temp_dir().join(format!("stick-pp-gitfile-{}", std::process::id()));
        let _ = fs::remove_dir_all(&inside);
        fs::create_dir_all(&inside).unwrap();
        fs::write(inside.join(".git"), format!("gitdir: {}\n", outside.join(".git").display())).unwrap();
        let said = install(&inside, Path::new("/opt/stick/stick")).unwrap_err();
        assert!(said.contains("leads to another repository"), "{said}");
        assert!(!outside.join(".git/hooks/pre-push").exists());
        let _ = fs::remove_dir_all(&inside);
    }
}
