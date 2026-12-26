//! Roll back any new git commit created by a shell command if its message or
//! added diff lines contain a credential, private key, or saved secret.

#![deny(unsafe_code)]

use regex::Regex;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use stick_safety::{redact, secrets};

fn commit_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"\bgit\b[^\n;&|]*\bcommit\b").unwrap())
}

fn git_cmd(repo: &Path, args: &[&str]) -> (bool, String) {
    // The repository may have been written by the command just run.
    match stick_safety::safegit::command(repo, args).output() {
        Ok(out) => (
            out.status.success(),
            String::from_utf8_lossy(&out.stdout).into_owned(),
        ),
        Err(_) => (false, String::new()),
    }
}

fn named_dirs(cmd: &str, cwd: &Path) -> Vec<PathBuf> {
    let mut out = vec![cwd.to_path_buf()];
    let mut here = cwd.to_path_buf();
    let words: Vec<String> = stick_safety::shlexutil::split(cmd)
        .unwrap_or_else(|_| cmd.split_whitespace().map(ToString::to_string).collect());
    for pair in words.windows(2) {
        let kw = pair[0].as_str();
        if kw != "cd" && kw != "-C" {
            continue;
        }
        let raw = pair[1].trim_end_matches([';', '&', '|']);
        if raw.is_empty() {
            continue;
        }
        let expanded = stick_safety::pathutil::expanduser(raw);
        let p = PathBuf::from(expanded);
        let target = if p.is_absolute() { p } else { here.join(p) };
        if kw == "cd" {
            here = target.clone();
        }
        out.push(target);
    }
    out
}

fn head_of(repo: &Path) -> String {
    let (ok, out) = git_cmd(repo, &["rev-parse", "-q", "--verify", "HEAD"]);
    if ok {
        out.trim().to_string()
    } else {
        String::new()
    }
}

/// Snapshot `(repo_root, head_sha)` for repositories touched by a `git commit` command.
pub fn before(cmd: &str, cwd: &Path) -> Vec<(PathBuf, String)> {
    if !commit_re().is_match(cmd) {
        return Vec::new();
    }
    let mut repos: Vec<(PathBuf, String)> = Vec::new();
    for dir in named_dirs(cmd, cwd) {
        if !dir.is_dir() {
            continue;
        }
        let (ok, top) = git_cmd(&dir, &["rev-parse", "--show-toplevel"]);
        let top = top.trim();
        if !ok || top.is_empty() {
            continue;
        }
        let root = PathBuf::from(top);
        if !repos.iter().any(|(r, _)| r == &root) {
            let head = head_of(&root);
            repos.push((root, head));
        }
    }
    repos
}

pub(crate) fn carries_credential(line: &str) -> bool {
    redact::has_key_shape(line) || secrets::scrub(line) != line
}

fn where_in_commit(repo: &Path, sha: &str) -> Vec<String> {
    let mut found = Vec::new();
    let (ok, msg) = git_cmd(repo, &["log", "-1", "--format=%B", sha]);
    if ok && msg.lines().any(carries_credential) {
        found.push("the commit message".to_string());
    }
    let (ok, patch) = git_cmd(
        repo,
        &["show", "--format=", "--unified=0", "--no-ext-diff", "--no-color", sha],
    );
    if !ok {
        return found;
    }
    let mut name = String::new();
    for line in patch.lines() {
        if let Some(rest) = line.strip_prefix("+++ ") {
            name = rest.strip_prefix("b/").unwrap_or(rest).to_string();
        } else if let Some(added) = line.strip_prefix('+') {
            let label = if name.is_empty() { "a file" } else { name.as_str() };
            if !found.iter().any(|f| f == label) && carries_credential(added) {
                found.push(label.to_string());
            }
        }
    }
    found
}

/// The commits made here since HEAD was `was`, newest first, and where HEAD
/// stood before the first of them. What a pull brought in is not among them.
fn made_since(repo: &Path, was: &str) -> (Vec<String>, String) {
    let (_, log) = git_cmd(repo, &["reflog", "show", "-n", "200", "--format=%H %gs", "HEAD"]);
    let mut made = Vec::new();
    let mut before_first = String::new();
    let mut just_made = false;
    for line in log.lines() {
        let (sha, how) = line.split_once(' ').unwrap_or((line, ""));
        if just_made {
            before_first = sha.to_string();
        }
        if sha == was {
            break;
        }
        just_made = how.starts_with("commit");
        if just_made {
            made.push(sha.to_string());
        }
    }
    (made, before_first)
}

/// Inspect new commits created since `before()` and soft-reset any carrying credentials.
pub fn after(state: &[(PathBuf, String)]) -> String {
    let mut said = Vec::new();
    for (repo, was) in state {
        let now = head_of(repo);
        if now.is_empty() || &now == was {
            continue;
        }
        let exclude = if was.is_empty() {
            String::new()
        } else {
            format!("^{was}")
        };
        let rev_args: Vec<&str> = if exclude.is_empty() {
            vec!["rev-list", now.as_str()]
        } else {
            vec!["rev-list", now.as_str(), exclude.as_str()]
        };
        let (ok, list) = git_cmd(repo, &rev_args);
        if !ok {
            continue;
        }
        let (made, before_first) = made_since(repo, was);
        let inspect: Vec<&str> = if made.is_empty() {
            list.split_whitespace().collect()
        } else {
            made.iter().map(String::as_str).collect()
        };
        let pushed = inspect.iter().any(|sha| {
            let (ok, on) = git_cmd(repo, &["branch", "-r", "--contains", sha]);
            ok && !on.trim().is_empty() && !where_in_commit(repo, sha).is_empty()
        });
        let mut found = Vec::new();
        for sha in inspect {
            for w in where_in_commit(repo, sha) {
                if !found.contains(&w) {
                    found.push(w);
                }
            }
        }
        if found.is_empty() {
            continue;
        }
        // Only back to where this commit grew from (or what it amended): after
        // a checkout, the old HEAD belongs to another branch.
        let grew = was.is_empty()
            || git_cmd(repo, &["merge-base", "--is-ancestor", was.as_str(), now.as_str()]).0
            || {
                let parent = |rev: &str| git_cmd(repo, &["rev-parse", "-q", "--verify", &format!("{rev}^")]);
                let (old, new) = (parent(was), parent(&now));
                old.0 && old == new
            };
        // After a pull, back to what was pulled and no further.
        let target = if made.is_empty() { was } else { &before_first };
        let (reset_ok, _) = if !grew {
            (false, String::new())
        } else if !target.is_empty() {
            git_cmd(repo, &["reset", "--soft", target.as_str()])
        } else {
            git_cmd(repo, &["update-ref", "-d", "HEAD"])
        };
        let repo_name = repo
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("repository");
        let places = found.iter().take(4).cloned().collect::<Vec<_>>().join(", ");
        if reset_ok && head_of(repo) == *target {
            said.push(format!(
                "I took that commit back in {repo_name}: it would have put a credential from {places} into the history. The changes are still staged and nothing is lost. Take the credential out and commit again."
            ));
            if pushed {
                said.push("It had already been pushed, so treat that credential as leaked and replace it.".to_string());
            }
        } else {
            said.push(format!(
                "The commit just made in {repo_name} has a credential in {places}, and I could not take it back. Undo it before anything is pushed."
            ));
        }
    }
    said.join(" ")
}

#[cfg(test)]
mod tests {
    use super::carries_credential;

    #[test]
    fn a_commit_holding_a_key_is_taken_back_and_stays_staged() {
        let repo = std::env::temp_dir().join(format!("stick-commitguard-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&repo);
        std::fs::create_dir_all(&repo).unwrap();
        let git = |args: &[&str]| {
            let (ok, out) = super::git_cmd(&repo, args);
            assert!(ok, "{args:?}");
            out
        };
        let commit = |msg: &str| {
            git(&["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", msg]);
        };
        git(&["init", "-q"]);
        std::fs::write(repo.join("a.txt"), "plain\n").unwrap();
        git(&["add", "a.txt"]);
        commit("one");
        let first = git(&["rev-parse", "HEAD"]);

        let state = super::before("git commit -qm two", &repo);
        let fake_key = format!("sk-proj-{}", "aB1cD2eF".repeat(6));
        std::fs::write(repo.join("a.txt"), format!("KEY={fake_key}\n")).unwrap();
        git(&["add", "a.txt"]);
        commit("two");
        let said = super::after(&state);
        assert!(said.contains("took that commit back") && said.contains("a.txt"), "{said}");
        assert!(!said.contains(&fake_key), "{said}");
        assert_eq!(git(&["rev-parse", "HEAD"]), first);
        assert!(git(&["diff", "--cached", "--name-only"]).contains("a.txt"));
        let _ = std::fs::remove_dir_all(&repo);
    }

    #[test]
    fn a_checkout_before_the_commit_never_moves_that_branch_elsewhere() {
        let repo = std::env::temp_dir().join(format!("stick-commitco-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&repo);
        std::fs::create_dir_all(&repo).unwrap();
        let git = |args: &[&str]| {
            let (ok, out) = super::git_cmd(&repo, args);
            assert!(ok, "{args:?}");
            out
        };
        let commit = |file: &str, text: &str| {
            std::fs::write(repo.join(file), text).unwrap();
            git(&["add", file]);
            git(&["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", file]);
        };
        git(&["init", "-q"]);
        commit("a.txt", "one\n");
        git(&["branch", "other"]);
        commit("b.txt", "two\n");
        git(&["checkout", "-q", "other"]);
        commit("c.txt", "three\n");
        git(&["checkout", "-q", "-"]);

        let state = super::before("git checkout other && git commit -qm x", &repo);
        git(&["checkout", "-q", "other"]);
        let fake_key = format!("sk-proj-{}", "aB1cD2eF".repeat(6));
        commit("d.txt", &format!("KEY={fake_key}\n"));
        let made = git(&["rev-parse", "HEAD"]);
        let said = super::after(&state);
        assert!(said.contains("could not take it back"), "{said}");
        assert_eq!(git(&["rev-parse", "HEAD"]), made);
        let _ = std::fs::remove_dir_all(&repo);
    }

    #[test]
    fn what_a_pull_brought_in_is_not_taken_back_with_the_commit() {
        let base = std::env::temp_dir().join(format!("stick-commitpull-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        let (theirs, mine) = (base.join("theirs"), base.join("mine"));
        std::fs::create_dir_all(&theirs).unwrap();
        let git = |dir: &std::path::Path, args: &[&str]| {
            let out = std::process::Command::new("git")
                .arg("-C")
                .arg(dir)
                .args(["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"])
                .args(args)
                .output()
                .unwrap();
            assert!(out.status.success(), "{args:?} {}", String::from_utf8_lossy(&out.stderr));
            String::from_utf8_lossy(&out.stdout).trim().to_string()
        };
        let commit = |dir: &std::path::Path, file: &str, text: &str| {
            std::fs::write(dir.join(file), text).unwrap();
            git(dir, &["add", file]);
            git(dir, &["commit", "-qm", file]);
        };
        git(&theirs, &["init", "-q"]);
        commit(&theirs, "a.txt", "one\n");
        git(&base, &["clone", "-q", "theirs", "mine"]);
        commit(&theirs, "b.txt", "two\n");
        let pulled = git(&theirs, &["rev-parse", "HEAD"]);

        let state = super::before("git pull -q && git commit -qm k", &mine);
        git(&mine, &["pull", "-q", "--ff-only"]);
        let fake_key = format!("sk-proj-{}", "aB1cD2eF".repeat(6));
        commit(&mine, "k.txt", &format!("KEY={fake_key}\n"));
        let said = super::after(&state);
        assert!(said.contains("took that commit back") && !said.contains("already been pushed"), "{said}");
        assert_eq!(git(&mine, &["rev-parse", "HEAD"]), pulled);
        assert_eq!(git(&mine, &["diff", "--cached", "--name-only"]), "k.txt");
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn detects_pem_and_api_key_shapes() {
        let fake_key = format!("sk-proj-{}", "aB1cD2eF".repeat(6));
        assert!(carries_credential(&format!("KEY={fake_key}")));
        let fake_pem = format!("-----BEGIN {}-----", "OPENSSH PRIVATE KEY");
        assert!(carries_credential(&fake_pem));
        assert!(!carries_credential("plain code line let x = 42;"));
    }
}
