//! Exact-unique single-file code edit with unified diff, syntax check/revert,
//! checkpoint snapshot, and git-write-refusing test runner.
//! Ported from `backend/stick/codepatch.py`.

use std::fs;
use std::path::Path;
use std::process::Command;
use std::sync::OnceLock;

use regex::Regex;

use crate::{checkpoints, repo};

pub const MAX_BYTES: u64 = 2_000_000;

fn git_write_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r"\bgit\b[^;&|]*\s(?:add|commit|push|stash|tag|reset|checkout|switch|merge|rebase|cherry-pick|revert|am|apply|clean|rm|mv|restore)\b",
        )
        .unwrap()
    })
}

pub fn language_of(path: &Path) -> &'static str {
    match path
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_lowercase())
        .as_deref()
    {
        Some("py" | "pyi") => "python",
        Some("js" | "mjs" | "cjs" | "jsx" | "ts" | "tsx") => "node",
        Some("sh" | "bash") => "bash",
        _ => "",
    }
}

#[derive(Clone, Debug)]
pub struct EditPlan {
    pub path: String,
    pub before: String,
    pub after: String,
    pub diff: String,
    pub start: usize,
}

#[derive(Clone, Debug)]
pub struct ApplyResult {
    pub ok: bool,
    pub diff: String,
    pub reverted: bool,
    pub why: String,
    pub path: String,
    pub kept: String,
}

#[derive(Clone, Debug, Default)]
pub struct TestResult {
    pub ran: bool,
    pub ok: bool,
    pub why: String,
    pub output: String,
    pub command: String,
}

pub fn locate(text: &str, old: &str) -> Result<(usize, usize), String> {
    if old.trim().is_empty() {
        return Err("the region to replace is empty, so I cannot tell what to change".to_string());
    }
    let mut hits = Vec::new();
    let mut start = 0usize;
    while let Some(rel) = text[start..].find(old) {
        let idx = start + rel;
        hits.push(idx);
        let step = text[idx..].chars().next().map(|c| c.len_utf8()).unwrap_or(1);
        start = idx + step;
        if start > text.len() {
            break;
        }
    }
    if hits.is_empty() {
        return Err("the code I was told to replace is not in the file as it is now, so I have not changed anything. Nothing was written.".to_string());
    }
    if hits.len() > 1 {
        return Err(format!(
            "that code appears {} times in the file, so I cannot tell which one you mean. Nothing was written.",
            hits.len()
        ));
    }
    Ok((hits[0], hits[0] + old.len()))
}

pub fn diff(path: &Path, before: &str, after: &str) -> String {
    if before == after {
        return String::new();
    }
    let name = path
        .file_name()
        .map(|s| s.to_string_lossy().into_owned())
        .unwrap_or_default();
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
        "--- a/{name}\n+++ b/{name}\n@@ -{},{} +{},{} @@\n",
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

pub fn plan(path: &Path, old: &str, new: &str) -> Result<EditPlan, String> {
    if !path.is_file() {
        let name = path.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        return Err(format!("there is no file at {name}, so there is nothing to edit"));
    }
    let size = fs::metadata(path).map_err(|e| e.to_string())?.len();
    if size > MAX_BYTES {
        return Err(format!(
            "that file is too big for a small edit ({size} bytes); this is for one change in one file"
        ));
    }
    let before = fs::read_to_string(path).map_err(|e| e.to_string())?;
    let (start, end) = locate(&before, old)?;
    let bad_indent = repo::indent_ok(&before, new);
    if !bad_indent.is_empty() {
        return Err(format!("{bad_indent}. Nothing was written."));
    }
    let after = format!("{}{new}{}", &before[..start], &before[end..]);
    let d = diff(path, &before, &after);
    Ok(EditPlan {
        path: path.to_string_lossy().into_owned(),
        before,
        after,
        diff: d,
        start,
    })
}

pub fn syntax_error(path: &Path) -> String {
    let (exe, args): (&str, Vec<&str>) = match language_of(path) {
        // -I: nothing from the current folder or the environment is imported.
        "python" => ("python3", vec!["-I", "-m", "py_compile"]),
        "node" => ("node", vec!["--check"]),
        "bash" => ("bash", vec!["-n"]),
        _ => return String::new(),
    };
    let mut cmd = Command::new(exe);
    // Outside the command sandbox, so without the agent's keys.
    cmd.env_clear();
    if let Some(search) = std::env::var_os("PATH") {
        cmd.env("PATH", search);
    }
    cmd.args(args).arg(path);
    match cmd.output() {
        Ok(o) if o.status.success() => String::new(),
        Ok(o) => {
            let err = String::from_utf8_lossy(&o.stderr).trim().to_string();
            let out = String::from_utf8_lossy(&o.stdout).trim().to_string();
            let msg = if !err.is_empty() { err } else { out };
            if msg.is_empty() {
                format!("{exe} rejected the file")
            } else {
                msg.chars().take(400).collect()
            }
        }
        Err(_) => String::new(), // checker not installed: do not fabricate failure
    }
}

pub(crate) fn atomic_write_text(path: &Path, text: &str) -> std::io::Result<()> {
    let mut tmp_os = path.as_os_str().to_os_string();
    tmp_os.push(".stick-edit");
    let tmp = std::path::PathBuf::from(tmp_os);
    // A repository can leave a link under this name: never write through it.
    let _ = fs::remove_file(&tmp);
    let mut file = fs::OpenOptions::new().write(true).create_new(true).open(&tmp)?;
    std::io::Write::write_all(&mut file, text.as_bytes())?;
    fs::rename(&tmp, path)
}

pub fn apply(path: &Path, old: &str, new: &str, keep_dir: Option<&Path>, root: Option<&Path>) -> Result<ApplyResult, String> {
    let p = plan(path, old, new)?;
    let kept = if let Some(kd) = keep_dir {
        checkpoints::snapshot(kd, path, root.unwrap_or(kd)).unwrap_or_default()
    } else {
        String::new()
    };
    atomic_write_text(path, &p.after).map_err(|e| e.to_string())?;
    if let Some(kd) = keep_dir {
        let _ = checkpoints::record_write(kd, path, root.unwrap_or(kd));
    }
    let err = syntax_error(path);
    if !err.is_empty() {
        let _ = atomic_write_text(path, &p.before);
        if let Some(kd) = keep_dir {
            let _ = checkpoints::record_write(kd, path, root.unwrap_or(kd));
        }
        let name = path.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        return Ok(ApplyResult {
            ok: false,
            diff: p.diff,
            reverted: true,
            why: format!("that would have left {name} not parsing ({err}), so I put the file back as it was"),
            path: p.path,
            kept,
        });
    }
    Ok(ApplyResult {
        ok: true,
        diff: p.diff,
        reverted: false,
        why: String::new(),
        path: p.path,
        kept,
    })
}

/// A result for a test command that was not run, and why.
pub fn not_run(command: &str, why: impl Into<String>) -> TestResult {
    TestResult {
        ran: false,
        ok: false,
        why: why.into(),
        output: String::new(),
        command: command.to_string(),
    }
}

/// Why this command is never run as a test, whatever else allows it.
pub fn test_refusal(command: &str) -> Option<TestResult> {
    let trimmed = command.trim();
    if trimmed.is_empty() {
        return Some(not_run("", "no test command was named or found near the file"));
    }
    git_write_re().is_match(trimmed).then(|| {
        not_run(
            trimmed,
            "that test command writes to git, and committing is your call, so I have not run it",
        )
    })
}

/// Read what a test command printed. Running it is the caller's job: it goes
/// through the shell's checks and sandbox, never from here.
pub fn judge(command: &str, ok: bool, output: &str) -> TestResult {
    static MISSING_RE: OnceLock<Regex> = OnceLock::new();
    let combined = output.trim();
    let tail: String = {
        let cs: Vec<char> = combined.chars().collect();
        cs[cs.len().saturating_sub(4000)..].iter().collect()
    };
    let missing = MISSING_RE
        .get_or_init(|| {
            Regex::new(r"(?i)No module named (?:pytest|jest|vitest)|command not found|is not recognized as an internal")
                .unwrap()
        })
        .is_match(combined);
    let why = if missing {
        "the test runner is not available here, so the tests did not run".to_string()
    } else if ok {
        String::new()
    } else {
        "the tests failed".to_string()
    };
    TestResult {
        ran: !missing,
        ok: ok && !missing,
        why,
        output: tail,
        command: command.trim().to_string(),
    }
}

pub fn render(res: &ApplyResult, tests: Option<&TestResult>, conv: Option<&repo::RepoConventions>) -> String {
    let mut lines = vec![if res.diff.trim().is_empty() {
        "(no change)".to_string()
    } else {
        res.diff.trim_end().to_string()
    }];
    lines.push(String::new());
    if res.reverted {
        lines.push(format!("{}. Nothing was changed.", res.why));
        return lines.join("\n");
    }
    let name = Path::new(&res.path)
        .file_name()
        .map(|s| s.to_string_lossy().into_owned())
        .unwrap_or_default();
    lines.push(format!("Changed {name}."));
    if let Some(t) = tests {
        if !t.ran && t.why.is_empty() {
            if let Some(c) = conv {
                lines.push(repo::describe(c));
            }
        } else if !t.ran {
            lines.push(format!("I did not run the tests: {}.", t.why));
        } else if t.ok {
            lines.push("The tests passed.".to_string());
        } else {
            lines.push("The tests failed, and the change is still in place for you to look at.".to_string());
        }
        if t.ran && !t.output.is_empty() {
            lines.push(String::new());
            lines.push(t.output.clone());
        }
    }
    lines.join("\n")
}

#[cfg(test)]
mod link_tests {
    use super::*;

    #[test]
    fn an_edit_does_not_write_through_a_link_left_beside_the_file() {
        let d = std::env::temp_dir().join(format!("stick-edit-link-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        fs::write(d.join("kept"), "mine").unwrap();
        fs::write(d.join("a.txt"), "one").unwrap();
        std::os::unix::fs::symlink(d.join("kept"), d.join("a.txt.stick-edit")).unwrap();
        atomic_write_text(&d.join("a.txt"), "two").unwrap();
        assert_eq!(fs::read_to_string(d.join("kept")).unwrap(), "mine");
        assert!(fs::symlink_metadata(d.join("a.txt")).unwrap().is_file());
        assert_eq!(fs::read_to_string(d.join("a.txt")).unwrap(), "two");
        let _ = fs::remove_dir_all(&d);
    }
}
