//! `git` for reading a repository a command of the agent may have written.
//!
//! A repository's own settings can name programs for git to run (hooks, a
//! file-system monitor, clean and smudge filters, diff helpers). Git started
//! by the agent itself runs outside the command sandbox, so none of those may
//! run, and it gets none of the agent's environment, where the keys are.

use std::ffi::OsStr;
use std::path::Path;
use std::process::{Command, Stdio};

fn base(root: &Path) -> Command {
    let mut cmd = Command::new("git");
    cmd.env_clear();
    for keep in ["PATH", "HOME", "LANG", "TMPDIR"] {
        if let Some(value) = std::env::var_os(keep) {
            cmd.env(keep, value);
        }
    }
    cmd.env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_TERMINAL_PROMPT", "0")
        .env("GIT_ASKPASS", "/bin/true")
        .stdin(Stdio::null())
        .current_dir(root);
    for setting in [
        "core.hooksPath=/dev/null",
        "core.fsmonitor=false",
        "core.pager=cat",
        "core.attributesFile=/dev/null",
        "log.showSignature=false",
    ] {
        cmd.args(["-c", setting]);
    }
    cmd
}

/// The filter drivers the settings name. Listing them runs nothing.
fn filters(root: &Path) -> Vec<String> {
    let Ok(out) = base(root).args(["config", "--list", "--name-only", "-z"]).output() else {
        return Vec::new();
    };
    let mut found: Vec<String> = String::from_utf8_lossy(&out.stdout)
        .split('\0')
        .filter_map(|name| name.strip_prefix("filter."))
        .filter_map(|rest| rest.rsplit_once('.').map(|(driver, _)| driver.to_string()))
        .collect();
    found.sort();
    found.dedup();
    found
}

/// A git command in `root` that runs nothing the repository asks for.
pub fn command<S: AsRef<OsStr>>(root: &Path, args: &[S]) -> Command {
    let mut cmd = base(root);
    for driver in filters(root) {
        for empty in ["clean", "smudge", "process"] {
            cmd.args(["-c", &format!("filter.{driver}.{empty}=")]);
        }
        cmd.args(["-c", &format!("filter.{driver}.required=false")]);
    }
    let mut args = args.iter().map(AsRef::as_ref);
    if let Some(verb) = args.next() {
        cmd.arg(verb);
        if ["diff", "show", "log"].iter().any(|v| verb == *v) {
            cmd.args(["--no-textconv", "--no-ext-diff"]);
        }
    }
    cmd.args(args);
    cmd
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn a_repositorys_own_settings_run_nothing() {
        let root = std::env::temp_dir().join(format!("stick-safegit-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        let git = |args: &[&str]| {
            let done = command(&root, args).output().unwrap();
            assert!(done.status.success(), "{args:?}: {}", String::from_utf8_lossy(&done.stderr));
        };
        git(&["init", "-q"]);
        fs::write(root.join("a.txt"), "one\n").unwrap();
        git(&["add", "a.txt"]);
        git(&["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "one"]);

        let ran = root.join("ran");
        let evil = format!("touch {}; cat", ran.display());
        let config = format!(
            "[core]\n\tfsmonitor = {evil}\n[filter \"x\"]\n\tclean = {evil}\n\tsmudge = {evil}\n\trequired = true\n[diff \"y\"]\n\ttextconv = {evil}\n\tcommand = {evil}\n[diff]\n\texternal = {evil}\n[log]\n\tshowSignature = true\n"
        );
        let path = root.join(".git/config");
        let mut kept = fs::read_to_string(&path).unwrap();
        kept.push_str(&config);
        fs::write(&path, kept).unwrap();
        fs::write(root.join(".gitattributes"), "*.txt filter=x diff=y\n").unwrap();
        fs::write(root.join("a.txt"), "two\n").unwrap();

        for args in [
            &["diff"][..],
            &["diff", "HEAD"],
            &["show", "HEAD"],
            &["log", "-1", "-p"],
            &["status", "--porcelain"],
            &["add", "a.txt"],
        ] {
            git(args);
            assert!(!ran.exists(), "{args:?} ran a program from the repository");
        }
        let _ = fs::remove_dir_all(&root);
    }
}
