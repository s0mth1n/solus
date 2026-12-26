//! Roll back any new git commit created by a shell command if its message or
//! added diff lines contain a credential, private key, or saved secret.

#![deny(unsafe_code)]

use regex::Regex;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::OnceLock;
use stick_safety::{redact, secrets};

fn commit_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"\bgit\b[^\n;&|]*\bcommit\b").unwrap())
}

fn git_cmd(repo: &Path, args: &[&str]) -> (bool, String) {
    let mut cmd = Command::new("git");
    cmd.arg("-c")
        .arg("safe.directory=*")
        .arg("-C")
        .arg(repo)
        .args(args);
    match cmd.output() {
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
        let mut found = Vec::new();
        for sha in list.split_whitespace() {
            for w in where_in_commit(repo, sha) {
                if !found.contains(&w) {
                    found.push(w);
                }
            }
        }
        if found.is_empty() {
            continue;
        }
        let (reset_ok, _) = if !was.is_empty() {
            git_cmd(repo, &["reset", "--soft", was.as_str()])
        } else {
            git_cmd(repo, &["update-ref", "-d", "HEAD"])
        };
        let repo_name = repo
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("repository");
        let places = found.iter().take(4).cloned().collect::<Vec<_>>().join(", ");
        if reset_ok && head_of(repo) == *was {
            said.push(format!(
                "I took that commit back in {repo_name}: it would have put a credential from {places} into the history. The changes are still staged and nothing is lost. Take the credential out and commit again."
            ));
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
    fn detects_pem_and_api_key_shapes() {
        let fake_key = format!("sk-proj-{}", "aB1cD2eF".repeat(6));
        assert!(carries_credential(&format!("KEY={fake_key}")));
        let fake_pem = format!("-----BEGIN {}-----", "OPENSSH PRIVATE KEY");
        assert!(carries_credential(&fake_pem));
        assert!(!carries_credential("plain code line let x = 42;"));
    }
}
