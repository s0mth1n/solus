//! `worktree`: a job's own copy of a git checkout, so its edits cannot touch
//! the tree someone else is reading.
//!
//! One tree per lane at `<repo>/.worktrees/<lane>` on `stick-worker/<lane>`.
//! It is removed only when both probes answered and both say nothing was done;
//! anything else keeps it and says so.

#![deny(unsafe_code)]

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use async_trait::async_trait;
use serde_json::{json, Value};
use stick_core::{AccessMode, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_safety::deny;

use crate::tools_approval::str_arg;
use crate::tools_files::resolve_tool_path;
use crate::AgentShared;

/// Run git; `Err` carries what it said.
fn git(root: &Path, args: &[&str]) -> Result<String, String> {
    let out = stick_safety::safegit::command(root, args)
        .output()
        .map_err(|e| format!("git could not be run: {e}"))?;
    if !out.status.success() {
        return Err(String::from_utf8_lossy(&out.stderr).trim().chars().take(200).collect());
    }
    Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
}

/// The nearest folder with a `.git` entry: a linked worktree has a file there.
fn repo_root(path: &Path) -> Option<PathBuf> {
    fs::canonicalize(path)
        .ok()?
        .ancestors()
        .find(|d| d.join(".git").exists())
        .map(Path::to_path_buf)
}

fn lane_ok(lane: &str) -> bool {
    (1..=40).contains(&lane.len())
        && lane.chars().all(|c| c.is_ascii_alphanumeric() || "._-".contains(c))
        && !lane.starts_with(['.', '-'])
}

/// Keep `.worktrees/` out of the parent's status without touching a file that
/// is committed.
fn exclude(root: &Path) {
    let Ok(dir) = git(root, &["rev-parse", "--git-common-dir"]) else {
        return;
    };
    let info = root.join(dir).join("info");
    let path = info.join("exclude");
    if fs::symlink_metadata(&path).is_ok_and(|m| !m.is_file()) {
        return;
    }
    let have = fs::read_to_string(&path).unwrap_or_default();
    if have.lines().any(|l| l == ".worktrees/") {
        return;
    }
    let _ = fs::create_dir_all(&info);
    if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(&path) {
        let gap = if have.is_empty() || have.ends_with('\n') { "" } else { "\n" };
        let _ = writeln!(f, "{gap}.worktrees/");
    }
}

/// The record of the new tree, or `None` when one cannot be made here.
fn create(repo: &Path, lane: &str) -> Option<Value> {
    let root = repo_root(repo)?;
    // an unborn HEAD gives nothing to branch from
    let base = git(&root, &["rev-parse", "HEAD"]).ok()?;
    let folder = root.join(".worktrees");
    // never through a link somebody left in the checkout
    if fs::symlink_metadata(&folder).is_ok_and(|m| !m.is_dir()) {
        return None;
    }
    fs::create_dir_all(&folder).ok()?;
    exclude(&root);
    // git would check out into an empty folder a link leads to
    if fs::symlink_metadata(folder.join(lane)).is_ok_and(|m| m.file_type().is_symlink()) {
        return None;
    }
    let path = folder.join(lane).to_string_lossy().into_owned();
    let branch = format!("stick-worker/{lane}");
    git(&root, &["worktree", "add", &path, "-b", &branch, "HEAD"]).ok()?;
    Some(json!({"path": path, "branch": branch, "repo_root": root, "base_commit": base}))
}

/// Inspect a lane's tree and remove it only when it proves empty. Returns what
/// to say, and whether the record can be dropped.
fn finish(info: &Value) -> (String, bool) {
    let get = |k: &str| info.get(k).and_then(Value::as_str).unwrap_or("").to_string();
    let (path, branch, root, base) = (get("path"), get("branch"), get("repo_root"), get("base_commit"));
    let tree = PathBuf::from(&path);
    if !tree.is_dir() {
        return (format!("the worktree at {path} is already gone"), true);
    }
    let unknown = |what: &str| {
        (
            format!("could not inspect the worktree: {what} UNKNOWN, so nothing was removed. It is at {path} on {branch}."),
            false,
        )
    };
    if base.is_empty() {
        return unknown("commits");
    }
    let Some(commits) = git(&tree, &["rev-list", "--count", &format!("{base}..HEAD")])
        .ok()
        .and_then(|n| n.parse::<u64>().ok())
    else {
        return unknown("commits");
    };
    let Ok(status) = git(&tree, &["status", "--porcelain", "--untracked-files=normal", "--ignored"]) else {
        return unknown("uncommitted work");
    };
    if commits > 0 || !status.is_empty() {
        let state = if status.is_empty() { "clean" } else { "uncommitted or ignored files" };
        return (
            format!("the worktree is kept at {path} on branch {branch}: {commits} commit(s), {state}. Review or merge the branch before removing it."),
            false,
        );
    }
    let root = PathBuf::from(root);
    // without --force, so git refuses too if something appeared meanwhile
    match git(&root, &["worktree", "remove", &path]) {
        Ok(_) => {
            // -d, not -D: only a branch with nothing of its own goes
            let _ = git(&root, &["branch", "-d", &branch]);
            (format!("nothing was done in it, so the worktree at {path} and its branch are removed"), true)
        }
        Err(e) => (
            format!("nothing was done in it, but git refused to remove it ({e}); it is at {path}."),
            false,
        ),
    }
}

struct WorktreeTool {
    store: Arc<dyn Store>,
    deny_cfg: Option<deny::DenyConfig>,
}

#[async_trait]
impl Tool for WorktreeTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "worktree".to_string(),
            description: "A copy of a git checkout for this job, so your edits cannot touch the tree someone else is reading. op=create makes <repo>/.worktrees/<lane> on branch stick-worker/<lane>: work there. op=finish inspects it and removes it only when it provably has nothing in it. Call finish before you report. repo is a path inside the checkout.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["create", "finish"]},
                    "lane": {"type": "string"},
                    "repo": {"type": "string"}
                },
                "required": ["op", "lane"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if ctx.read_only_task || ctx.role_restricted {
            return Ok(ToolOutput::err("refused: this job may not change files"));
        }
        let lane = str_arg(&args, "lane").trim();
        if !lane_ok(lane) {
            return Ok(ToolOutput::err(
                "error: a lane name is up to 40 letters, digits, dots, dashes or underscores",
            ));
        }
        let key = format!("worktree:{lane}");
        let failed = |e: stick_core::StoreError| ToolError::Failed(e.to_string());
        match str_arg(&args, "op") {
            "create" | "" => {
                let repo = match str_arg(&args, "repo") {
                    "" | "." => ctx.work_dir.clone(),
                    raw => resolve_tool_path(raw, ctx, self.deny_cfg.as_ref(), true)?,
                };
                // the checkout itself must be somewhere this job may write
                if let Some(root) = repo_root(&repo) {
                    resolve_tool_path(&root.to_string_lossy(), ctx, self.deny_cfg.as_ref(), true)?;
                }
                let Some(info) = create(&repo, lane) else {
                    return Ok(ToolOutput::ok(format!(
                        "no worktree: {} is not a git checkout with a commit in it, or one could not be made. Work in the folder you have; nothing of his was changed.",
                        repo.display()
                    )));
                };
                self.store.kv_set(&key, &info.to_string()).map_err(failed)?;
                Ok(ToolOutput::ok(format!(
                    "Work in this worktree, not the main checkout: {}\nIts branch is {}. Commit what you change; a tree with nothing in it is removed by finish, and one with work is kept for him to review.",
                    info["path"].as_str().unwrap_or(""),
                    info["branch"].as_str().unwrap_or("")
                )))
            }
            "finish" => {
                let recorded = self
                    .store
                    .kv_get(&key)
                    .map_err(failed)?
                    .and_then(|raw| serde_json::from_str::<Value>(&raw).ok());
                let Some(info) = recorded else {
                    return Ok(ToolOutput::err(format!(
                        "error: no worktree was recorded for lane {lane}"
                    )));
                };
                let (said, done) = finish(&info);
                if done {
                    self.store.kv_del(&key).map_err(failed)?;
                }
                Ok(ToolOutput::ok(said))
            }
            _ => Ok(ToolOutput::err("error: worktree op is create or finish")),
        }
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    let tool: Arc<dyn Tool> = Arc::new(WorktreeTool {
        store: Arc::clone(&shared.store),
        deny_cfg: shared.deny_cfg.clone(),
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
        let d = std::env::temp_dir().join(format!("stick-wt-{label}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        git(&d, &["init", "-q", "-b", "main"]).unwrap();
        fs::write(d.join("a.txt"), "one\n").unwrap();
        git(&d, &["add", "-A"]).unwrap();
        commit(&d);
        d
    }

    fn commit(d: &Path) {
        git(d, &["config", "user.name", "t"]).unwrap();
        git(d, &["config", "user.email", "t@example.com"]).unwrap();
        git(d, &["commit", "-q", "--no-gpg-sign", "-m", "x"]).unwrap();
    }

    #[test]
    fn an_untouched_tree_is_removed_and_the_parent_stays_clean() {
        let d = repo("empty");
        let info = create(&d, "row1").unwrap();
        let tree = PathBuf::from(info["path"].as_str().unwrap());
        assert!(tree.join("a.txt").is_file());
        assert_eq!(git(&d, &["status", "--porcelain"]).unwrap(), "");
        let (said, done) = finish(&info);
        assert!(done && !tree.exists(), "{said}");
        assert!(git(&d, &["branch", "--list", "stick-worker/row1"]).unwrap().is_empty());
    }

    #[test]
    fn a_tree_with_work_in_it_is_kept() {
        let d = repo("work");
        let info = create(&d, "row2").unwrap();
        let tree = PathBuf::from(info["path"].as_str().unwrap());
        fs::write(tree.join("a.txt"), "two\n").unwrap();
        let (said, done) = finish(&info);
        assert!(!done && said.contains("kept") && tree.exists(), "{said}");
        git(&tree, &["add", "-A"]).unwrap();
        commit(&tree);
        let (said, done) = finish(&info);
        assert!(!done && said.contains("1 commit"), "{said}");
    }

    #[test]
    fn a_link_where_the_tree_goes_is_not_checked_out_into() {
        let d = repo("lane-link");
        let elsewhere = d.with_extension("elsewhere");
        let _ = fs::remove_dir_all(&elsewhere);
        fs::create_dir_all(&elsewhere).unwrap();
        fs::create_dir_all(d.join(".worktrees")).unwrap();
        std::os::unix::fs::symlink(&elsewhere, d.join(".worktrees/row4")).unwrap();
        assert!(create(&d, "row4").is_none());
        assert!(fs::read_dir(&elsewhere).unwrap().next().is_none());
    }

    #[test]
    fn no_tree_outside_a_checkout_and_no_odd_lane() {
        let d = std::env::temp_dir().join(format!("stick-wt-none-{}", std::process::id()));
        fs::create_dir_all(&d).unwrap();
        assert!(create(&d, "row3").is_none() || repo_root(&d).is_some());
        assert!(!lane_ok("../x") && !lane_ok("-f") && !lane_ok("") && lane_ok("row71"));
    }
}
