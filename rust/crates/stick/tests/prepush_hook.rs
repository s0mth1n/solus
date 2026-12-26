//! The hook `pre_push_review` installs calls this program back.

use std::io::Write;
use std::path::Path;
use std::process::{Command, Stdio};

fn git(root: &Path, args: &[&str]) -> String {
    let out = stick_safety::safegit::command(root, args).output().unwrap();
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    String::from_utf8_lossy(&out.stdout).trim().to_string()
}

#[test]
fn the_program_reviews_the_refs_git_hands_it_and_stops_a_bad_push() {
    let d = std::env::temp_dir().join(format!("stick-hook-bin-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(&d).unwrap();
    git(&d, &["init", "-q", "-b", "main"]);
    git(&d, &["config", "user.name", "t"]);
    git(&d, &["config", "user.email", "t@example.com"]);
    let bad = "def f(g):\n    try:\n        g()\n    except Exception:\n        pass\n";
    std::fs::write(d.join("a.py"), bad).unwrap();
    git(&d, &["add", "-A"]);
    git(&d, &["commit", "-q", "--no-gpg-sign", "-m", "a"]);
    let head = git(&d, &["rev-parse", "HEAD"]);
    let row = format!("refs/heads/main {head} refs/heads/main {}\n", "0".repeat(40));
    let mut child = Command::new(env!("CARGO_BIN_EXE_stick"))
        .arg("pre-push-hook")
        .current_dir(&d)
        .env_remove("STICK_SKIP_HOOK")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(row.as_bytes()).unwrap();
    let out = child.wait_with_output().unwrap();
    let said = String::from_utf8_lossy(&out.stdout);
    assert_eq!(out.status.code(), Some(1), "{said}");
    assert!(said.contains("swallowed exception"), "{said}");
}
