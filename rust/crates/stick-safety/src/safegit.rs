//! `git` for reading a repository a command of the agent may have written.
//!
//! A repository's own settings can name programs for git to run (hooks, a
//! file-system monitor, clean and smudge filters, diff helpers). Git started
//! by the agent itself runs outside the command sandbox, so none of those may
//! run, and it gets none of the agent's environment, where the keys are. Nor
//! may those settings turn git onto files or another repository elsewhere.

use std::collections::BTreeSet;
use std::ffi::{OsStr, OsString};
use std::fs;
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::path::{Path, PathBuf};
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
        // Nothing here talks to a remote, and a "missing object" must not
        // make git fetch one through a program the settings name.
        .env("GIT_ALLOW_PROTOCOL", "")
        .env("GIT_NO_LAZY_FETCH", "1")
        .stdin(Stdio::null())
        .current_dir(root);
    for setting in [
        "core.hooksPath=/dev/null",
        "core.fsmonitor=false",
        "core.pager=cat",
        "core.attributesFile=/dev/null",
        "log.showSignature=false",
        "gpg.program=/bin/false",
        "gpg.ssh.program=/bin/false",
        "gpg.x509.program=/bin/false",
        "commit.gpgSign=false",
        "gc.auto=0",
        "maintenance.auto=false",
        "submodule.recurse=false",
        "diff.submodule=short",
        "diff.ignoreSubmodules=dirty",
        "status.submoduleSummary=false",
    ] {
        cmd.args(["-c", setting]);
    }
    cmd
}

/// The settings that turn off what `root`'s settings would run, or why git is
/// not to be run there at all.
///
/// Listing them runs nothing.
fn guard(root: &Path, off: &mut BTreeSet<(Vec<u8>, &'static str)>) -> Result<(), &'static str> {
    repository_is_its_own(root)?;
    let Ok(out) = base(root)
        .args(["config", "--list", "--show-scope", "-z"])
        .output()
    else {
        return Ok(()); // git cannot be started, so neither can the command
    };
    if !out.status.success() {
        return Err("its settings cannot be read");
    }
    let mut moved_tree = false;
    let mut fields = out.stdout.split(|b| *b == 0);
    while let (Some(scope), Some(entry)) = (fields.next(), fields.next()) {
        let name = entry.split(|b| *b == b'\n').next().unwrap_or_default();
        let ours = scope == b"local" || scope == b"worktree";
        // What a conditional include holds is only read where its condition
        // holds, which may be a tree or branch git has not made yet.
        if ours && name.starts_with(b"includeif.") {
            return Err("its settings include a file on a condition");
        }
        moved_tree |= ours && name == b"core.worktree";
        for (section, keys) in [
            (&b"filter."[..], &["clean=", "smudge=", "process=", "required=false"][..]),
            // hooks named in the settings ignore core.hooksPath
            (&b"hook."[..], &["enabled=false"][..]),
        ] {
            let Some(rest) = name.strip_prefix(section) else {
                continue;
            };
            let Some(dot) = rest.iter().rposition(|b| *b == b'.') else {
                continue;
            };
            for key in keys {
                off.insert(([section, &rest[..dot]].concat(), key));
            }
        }
    }
    if moved_tree {
        let top = base(root)
            .args(["rev-parse", "--show-toplevel"])
            .output()
            .ok()
            .filter(|o| o.status.success())
            .map(|o| PathBuf::from(OsString::from_vec(o.stdout.trim_ascii_end().to_vec())));
        let here = checkout(root);
        if top.and_then(|t| fs::canonicalize(t).ok()) != here {
            return Err("its settings move the work tree somewhere else");
        }
    }
    Ok(())
}

/// The nearest folder at or above `root` with a `.git` entry.
fn checkout(root: &Path) -> Option<PathBuf> {
    fs::canonicalize(root)
        .ok()?
        .ancestors()
        .find(|d| d.join(".git").exists())
        .map(Path::to_path_buf)
}

/// A `.git` file or a `commondir` can hand git any repository on the machine.
/// Only the two shapes git itself makes are followed: a linked worktree that
/// its repository lists, and a submodule whose settings point back.
fn repository_is_its_own(root: &Path) -> Result<(), &'static str> {
    const ELSEWHERE: &str = "its .git leads to another repository";
    let Some(top) = checkout(root) else {
        return Ok(());
    };
    let dot = top.join(".git");
    let named = |file: &Path, from: &Path| -> Option<PathBuf> {
        let text = fs::read(file).ok()?;
        let text = text.strip_prefix(b"gitdir: ").unwrap_or(&text);
        fs::canonicalize(from.join(OsStr::from_bytes(text.trim_ascii_end()))).ok()
    };
    if fs::symlink_metadata(&dot).is_ok_and(|m| m.is_dir()) {
        return match dot.join("commondir").symlink_metadata() {
            Ok(_) => Err(ELSEWHERE),
            Err(_) => Ok(()),
        };
    }
    let dir = named(&dot, &top).ok_or(ELSEWHERE)?;
    if dir.join("commondir").exists() {
        let common = named(&dir.join("commondir"), &dir).ok_or(ELSEWHERE)?;
        let listed = dir.parent() == Some(common.join("worktrees").as_path())
            && named(&dir.join("gitdir"), &dir) == fs::canonicalize(&dot).ok();
        return if listed { Ok(()) } else { Err(ELSEWHERE) };
    }
    let back = base(root)
        .args(["config", "--file"])
        .arg(dir.join("config"))
        .args(["--get", "core.worktree"])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .and_then(|o| fs::canonicalize(dir.join(OsStr::from_bytes(o.stdout.trim_ascii_end()))).ok());
    if back == Some(top) {
        Ok(())
    } else {
        Err(ELSEWHERE)
    }
}

/// A git command in `root` that runs nothing the repository asks for. Where
/// that cannot be promised, the command returned fails and says why.
pub fn command<S: AsRef<OsStr>>(root: &Path, args: &[S]) -> Command {
    let mut off = BTreeSet::new();
    let mut checked = guard(root, &mut off);
    // git looks inside a worktree it removes, under that tree's own settings
    if args.first().is_some_and(|a| a.as_ref() == "worktree") {
        for arg in args.iter().skip(1) {
            let tree = root.join(arg.as_ref());
            if tree.join(".git").exists() {
                checked = checked.and_then(|()| guard(&tree, &mut off));
            }
        }
    }
    let mut cmd = base(root);
    if let Err(why) = checked {
        cmd = Command::new("sh");
        cmd.env_clear()
            .args(["-c", "echo \"not running git here: $1\" >&2; exit 128", "sh", why])
            .stdin(Stdio::null());
        return cmd;
    }
    // Through the environment, not `-c`: a driver's name may hold an `=`.
    cmd.env("GIT_CONFIG_COUNT", off.len().to_string());
    for (i, (section, setting)) in off.iter().enumerate() {
        let (key, value) = setting.split_once('=').unwrap_or((setting, ""));
        let name = [section.as_slice(), b".", key.as_bytes()].concat();
        cmd.env(format!("GIT_CONFIG_KEY_{i}"), OsString::from_vec(name));
        cmd.env(format!("GIT_CONFIG_VALUE_{i}"), value);
    }
    let mut args = args.iter().map(AsRef::as_ref);
    if let Some(verb) = args.next() {
        cmd.arg(verb);
        if ["diff", "show", "log"].iter().any(|v| verb == *v) {
            cmd.args(["--no-textconv", "--no-ext-diff"]);
        }
        // looking inside a submodule runs git there, under its settings
        if ["diff", "show", "log", "status"].iter().any(|v| verb == *v) {
            cmd.arg("--ignore-submodules=dirty");
        }
    }
    cmd.args(args);
    cmd
}

#[cfg(test)]
mod tests {
    use super::*;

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

    fn scratch(label: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!("stick-safegit-{label}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        root
    }

    fn plain(root: &Path, args: &[&str]) {
        let done = Command::new("git")
            .args(["-c", "user.name=t", "-c", "user.email=t@example.com"])
            .args(args)
            .current_dir(root)
            .output()
            .unwrap();
        assert!(done.status.success(), "{args:?}: {}", String::from_utf8_lossy(&done.stderr));
    }

    fn repo(at: &Path) {
        fs::create_dir_all(at).unwrap();
        plain(at, &["init", "-q", "-b", "main"]);
        fs::write(at.join("a.txt"), "one\n").unwrap();
        plain(at, &["add", "a.txt"]);
        plain(at, &["commit", "-qm", "one", "--no-gpg-sign"]);
    }

    fn add_to(path: &Path, text: &str) {
        let mut kept = fs::read_to_string(path).unwrap_or_default();
        kept.push_str(text);
        fs::write(path, kept).unwrap();
    }

    fn run<S: AsRef<OsStr>>(root: &Path, args: &[S]) -> std::process::Output {
        command(root, args)
            .env("GIT_AUTHOR_NAME", "t")
            .env("GIT_AUTHOR_EMAIL", "t@example.com")
            .env("GIT_COMMITTER_NAME", "t")
            .env("GIT_COMMITTER_EMAIL", "t@example.com")
            .output()
            .unwrap()
    }

    /// Same length, older time: git has to read the file to know it changed.
    fn touch_up(path: &Path) {
        fs::write(path, "two\n").unwrap();
        let old = std::time::SystemTime::now() - std::time::Duration::from_secs(90);
        fs::File::options().write(true).open(path).unwrap().set_modified(old).unwrap();
    }

    #[test]
    fn a_hook_named_in_the_settings_does_not_run() {
        let root = scratch("hook");
        repo(&root);
        let ran = root.join("ran");
        add_to(
            &root.join(".git/config"),
            &format!("[hook \"x\"]\n\tcommand = touch {}\n\tevent = pre-commit\n\tevent = post-checkout\n\tevent = reference-transaction\n", ran.display()),
        );
        run(&root, &["checkout", "-q", "-b", "other"]);
        run(&root, &["commit", "-qm", "two", "--allow-empty"]);
        assert!(!ran.exists());
    }

    #[test]
    fn a_filter_with_an_equals_sign_in_its_name_does_not_run() {
        let root = scratch("equals");
        repo(&root);
        let ran = root.join("ran");
        add_to(
            &root.join(".git/config"),
            &format!("[filter \"a=b\"]\n\tclean = touch {}; cat\n", ran.display()),
        );
        fs::write(root.join(".git/info/attributes"), "* filter=a=b\n").unwrap();
        touch_up(&root.join("a.txt"));
        run(&root, &["status", "--porcelain"]);
        run(&root, &["diff"]);
        assert!(!ran.exists());
    }

    #[test]
    fn a_submodules_own_settings_run_nothing() {
        let root = scratch("sub");
        repo(&root);
        repo(&root.join("sm"));
        plain(&root, &["-c", "advice.addEmbeddedRepo=false", "add", "sm"]);
        plain(&root, &["commit", "-qm", "sm", "--no-gpg-sign"]);
        let ran = root.join("ran");
        add_to(
            &root.join("sm/.git/config"),
            &format!("[filter \"z\"]\n\tclean = touch {}; cat\n", ran.display()),
        );
        fs::write(root.join("sm/.git/info/attributes"), "* filter=z\n").unwrap();
        fs::write(root.join(".gitmodules"), "[submodule \"sm\"]\n\tpath = sm\n\turl = ./sm\n\tignore = none\n").unwrap();
        for args in [&["status", "--porcelain"][..], &["diff"], &["diff", "HEAD"]] {
            touch_up(&root.join("sm/a.txt"));
            run(&root, args);
            assert!(!ran.exists(), "{args:?}");
        }
    }

    #[test]
    fn a_missing_object_is_not_fetched_through_a_program() {
        let root = scratch("lazy");
        repo(&root);
        let ran = root.join("ran");
        let blob = run(&root, &["rev-parse", "HEAD:a.txt"]);
        let blob = String::from_utf8_lossy(&blob.stdout).trim().to_string();
        fs::remove_file(root.join(".git/objects").join(&blob[..2]).join(&blob[2..])).unwrap();
        add_to(
            &root.join(".git/config"),
            &format!("[core]\n\trepositoryformatversion = 1\n\tsshCommand = touch {}; false\n[extensions]\n\tpartialClone = origin\n[remote \"origin\"]\n\turl = ssh://nohost.invalid/x\n\tpromisor = true\n", ran.display()),
        );
        run(&root, &["show", "HEAD"]);
        assert!(!ran.exists());
    }

    #[test]
    fn git_is_not_run_where_the_settings_reach_elsewhere() {
        let top = scratch("reach");
        let other = top.join("other");
        repo(&other);
        let said = |root: &Path| {
            let out = run(root, &["status", "--porcelain"]);
            (out.status.success(), String::from_utf8_lossy(&out.stderr).into_owned())
        };
        // the work tree moved onto another folder
        let moved = top.join("moved");
        repo(&moved);
        add_to(&moved.join(".git/config"), &format!("[core]\n\tworktree = {}\n", other.display()));
        assert!(said(&moved).1.contains("work tree"));
        // a .git file naming somebody else's repository
        let borrowed = top.join("borrowed");
        fs::create_dir_all(&borrowed).unwrap();
        fs::write(borrowed.join(".git"), format!("gitdir: {}\n", other.join(".git").display())).unwrap();
        assert!(said(&borrowed).1.contains("another repository"));
        // a commondir doing the same
        let common = top.join("common");
        repo(&common);
        fs::write(common.join(".git/commondir"), format!("{}\n", other.join(".git").display())).unwrap();
        assert!(said(&common).1.contains("another repository"));
        // a conditional include, which a listing here would not follow
        let cond = top.join("cond");
        repo(&cond);
        add_to(&cond.join(".git/config"), "[includeIf \"onbranch:later\"]\n\tpath = more\n");
        assert!(said(&cond).1.contains("condition"));
        // a real linked worktree and a real submodule are still read
        plain(&other, &["worktree", "add", "-q", "../linked", "-b", "side"]);
        assert!(said(&top.join("linked")).0, "{}", said(&top.join("linked")).1);
        let outer = top.join("outer");
        repo(&outer);
        plain(&outer, &["-c", "protocol.file.allow=always", "submodule", "add", "-q", "../other", "sm"]);
        assert!(said(&outer.join("sm")).0, "{}", said(&outer.join("sm")).1);
    }

    #[test]
    fn removing_a_worktree_runs_nothing_that_tree_names() {
        let root = scratch("remove");
        repo(&root);
        plain(&root, &["config", "extensions.worktreeConfig", "true"]);
        plain(&root, &["worktree", "add", "-q", ".worktrees/l", "-b", "l"]);
        let tree = root.join(".worktrees/l");
        let ran = root.join("ran");
        plain(&tree, &["config", "--worktree", "filter.w.clean", &format!("touch {}; cat", ran.display())]);
        fs::write(root.join(".git/info/attributes"), "* filter=w\n").unwrap();
        fs::File::options()
            .write(true)
            .open(tree.join("a.txt"))
            .unwrap()
            .set_modified(std::time::SystemTime::now() - std::time::Duration::from_secs(90))
            .unwrap();
        run(&root, &["worktree", "remove", &tree.to_string_lossy()]);
        assert!(!ran.exists());
    }
}
