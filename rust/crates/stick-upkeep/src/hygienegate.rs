//! Judge a git change against existing per-file debt, mirroring
//! `backend/stick/hygienegate.py`. Read-only `git diff` / `git show` only.

#![deny(unsafe_code)]

use crate::hygiene;
use crate::review;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fmt;
use std::fs;
use std::io::Read;
use std::path::Path;
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

pub const PER_FILE: &[&str] = &[
    "swallowed exception",
    "test cannot fail",
    "resource leak",
    "unrecorded decision",
    "unhandled path",
    "race",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GateError(pub String);

impl fmt::Display for GateError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for GateError {}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DeltaItem {
    pub class: String,
    pub path: String,
    pub was: usize,
    pub now: usize,
    pub delta: usize,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExistingItem {
    pub class: String,
    pub path: String,
    pub was: usize,
    pub now: usize,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GateReport {
    pub what: String,
    pub files: Vec<String>,
    pub added: Vec<DeltaItem>,
    pub removed: Vec<DeltaItem>,
    pub existing: Vec<ExistingItem>,
    pub uncomparable: Vec<String>,
    pub dead_code_judged: bool,
    pub text: String,
}

fn run_git(root: &Path, args: &[String]) -> Result<String, GateError> {
    let mut child = Command::new("git")
        .args(args)
        .current_dir(root)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| GateError(format!("I could not read the change with git: {e}")))?;

    let deadline = Instant::now() + Duration::from_secs(60);
    let status = loop {
        match child.try_wait() {
            Ok(Some(st)) => break st,
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(GateError(
                        "I could not read the change with git: timed out".to_string(),
                    ));
                }
                thread::sleep(Duration::from_millis(10));
            }
            Err(e) => {
                return Err(GateError(format!(
                    "I could not read the change with git: {e}"
                )));
            }
        }
    };
    let mut stdout = String::new();
    let mut stderr = String::new();
    if let Some(mut o) = child.stdout.take() {
        let _ = o.read_to_string(&mut stdout);
    }
    if let Some(mut e) = child.stderr.take() {
        let _ = e.read_to_string(&mut stderr);
    }
    if !status.success() {
        let msg = if stderr.trim().is_empty() {
            stdout.trim()
        } else {
            stderr.trim()
        };
        let clipped: String = msg.chars().take(300).collect();
        return Err(GateError(format!("git could not show the change: {clipped}")));
    }
    Ok(stdout)
}

fn touched(root: &Path, staged: bool, base: &str) -> Result<Vec<String>, GateError> {
    let args: Vec<String> = if !base.is_empty() {
        vec![
            "diff".to_string(),
            "--name-only".to_string(),
            format!("{base}...HEAD"),
        ]
    } else if staged {
        vec![
            "diff".to_string(),
            "--name-only".to_string(),
            "--cached".to_string(),
        ]
    } else {
        vec!["diff".to_string(), "--name-only".to_string()]
    };
    let out = run_git(root, &args)?;
    Ok(out
        .lines()
        .filter(|p| p.ends_with(".py"))
        .map(ToString::to_string)
        .collect())
}

fn base_text(root: &Path, path: &str, staged: bool, base: &str) -> Result<String, GateError> {
    let spec = if !base.is_empty() {
        format!("{base}:{path}")
    } else if staged {
        format!("HEAD:{path}")
    } else {
        format!(":{path}")
    };
    run_git(root, &["show".to_string(), spec])
        .map_err(|e| GateError(format!("no base version of {path} ({e})")))
}

fn counts(texts: &HashMap<String, String>) -> BTreeMap<(String, String), usize> {
    let mut out = BTreeMap::new();
    for (path, text) in texts {
        for f in review::review_text(text, path) {
            if PER_FILE.contains(&f.class.as_str()) {
                *out.entry((f.class, path.clone())).or_insert(0) += 1;
            }
        }
        for line in text.lines() {
            if hygiene::todo_re().is_match(line) {
                *out.entry(("unrecorded decision".to_string(), path.clone()))
                    .or_insert(0) += 1;
            }
        }
    }
    out
}

pub fn score(root: &Path, staged: bool, base: &str) -> Result<GateReport, GateError> {
    let files = touched(root, staged, base)?;
    let what = if !base.is_empty() {
        format!("the change against {base}")
    } else if staged {
        "the staged change".to_string()
    } else {
        "the uncommitted change".to_string()
    };
    let mut rep = GateReport {
        what,
        files,
        added: Vec::new(),
        removed: Vec::new(),
        existing: Vec::new(),
        uncomparable: Vec::new(),
        dead_code_judged: false,
        text: String::new(),
    };
    if rep.files.is_empty() {
        rep.text = format!(
            "I read {} and it changes no python file, so there is nothing to score.",
            rep.what
        );
        return Ok(rep);
    }

    let mut now_texts = HashMap::new();
    let mut base_texts = HashMap::new();
    for path in &rep.files {
        let full = root.join(path);
        let Ok(bytes) = fs::read(&full) else {
            rep.uncomparable
                .push(format!("{path} (I could not read it now)"));
            continue;
        };
        let now_s = String::from_utf8_lossy(&bytes).into_owned();
        match base_text(root, path, staged, base) {
            Ok(base_s) => {
                now_texts.insert(path.clone(), now_s);
                base_texts.insert(path.clone(), base_s);
            }
            Err(e) => rep.uncomparable.push(e.to_string()),
        }
    }

    let now = counts(&now_texts);
    let was = counts(&base_texts);
    let keys: BTreeSet<(String, String)> = now.keys().chain(was.keys()).cloned().collect();
    for key in keys {
        let n = now.get(&key).copied().unwrap_or(0);
        let b = was.get(&key).copied().unwrap_or(0);
        let (cls, path) = key;
        if n > b {
            rep.added.push(DeltaItem {
                class: cls,
                path,
                was: b,
                now: n,
                delta: n - b,
            });
        } else if n < b {
            rep.removed.push(DeltaItem {
                class: cls,
                path,
                was: b,
                now: n,
                delta: b - n,
            });
        } else if n > 0 {
            rep.existing.push(ExistingItem {
                class: cls,
                path,
                was: b,
                now: n,
            });
        }
    }
    rep.text = render(&rep);
    Ok(rep)
}

pub fn render(res: &GateReport) -> String {
    let mut lines = vec![format!(
        "Scoring {} ({} python file{}). I changed nothing.",
        res.what,
        res.files.len(),
        if res.files.len() == 1 { "" } else { "s" }
    )];
    if !res.uncomparable.is_empty() {
        let head: Vec<&str> = res.uncomparable.iter().take(4).map(String::as_str).collect();
        lines.push(String::new());
        lines.push(format!(
            "I could not compare: {}. Anything in those files is not counted as new or as old.",
            head.join("; ")
        ));
    }
    if res.added.is_empty() && res.removed.is_empty() && res.existing.is_empty() {
        lines.push(String::new());
        lines.push(
            "This change adds nothing that would cost him later, and removes nothing either."
                .to_string(),
        );
        lines.push(String::new());
        lines.push(
            "I did not judge dead code: that needs a whole-repo sweep, not a change.".to_string(),
        );
        return lines.join("\n");
    }
    if !res.added.is_empty() {
        lines.push(String::new());
        lines.push("New in this change:".to_string());
        for a in &res.added {
            let base = Path::new(&a.path)
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_else(|| a.path.clone());
            lines.push(format!("  {} - {base} - {} now, {} before", a.class, a.now, a.was));
        }
    }
    if !res.removed.is_empty() {
        lines.push(String::new());
        lines.push("Removed by this change (the good direction):".to_string());
        for a in &res.removed {
            let base = Path::new(&a.path)
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_else(|| a.path.clone());
            lines.push(format!("  {} - {base} - {} now, {} before", a.class, a.now, a.was));
        }
    }
    if !res.existing.is_empty() {
        lines.push(String::new());
        lines.push("Already there before this change, untouched:".to_string());
        for a in &res.existing {
            let base = Path::new(&a.path)
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_else(|| a.path.clone());
            lines.push(format!("  {} - {base} - {}", a.class, a.now));
        }
    }
    lines.push(String::new());
    lines.push(
        "I did not judge dead code: that needs a whole-repo sweep, not a change.".to_string(),
    );
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counts_compare_per_file_debt_and_render_message() {
        let mut before = HashMap::new();
        before.insert("a.py".to_string(), "# TODO old\n".to_string());
        let mut after = HashMap::new();
        after.insert(
            "a.py".to_string(),
            "# TODO old\n# TODO new\ntry:\n    x()\nexcept Exception:\n    pass\n".to_string(),
        );
        let c_was = counts(&before);
        let c_now = counts(&after);
        assert_eq!(c_was.get(&("unrecorded decision".to_string(), "a.py".to_string())), Some(&1));
        assert_eq!(c_now.get(&("unrecorded decision".to_string(), "a.py".to_string())), Some(&2));
        assert_eq!(c_now.get(&("swallowed exception".to_string(), "a.py".to_string())), Some(&1));

        let rep = GateReport {
            what: "the uncommitted change".to_string(),
            files: vec!["a.py".to_string()],
            added: vec![DeltaItem {
                class: "unrecorded decision".to_string(),
                path: "a.py".to_string(),
                was: 1,
                now: 2,
                delta: 1,
            }],
            removed: Vec::new(),
            existing: Vec::new(),
            uncomparable: vec!["b.py (no base)".to_string()],
            dead_code_judged: false,
            text: String::new(),
        };
        let rendered = render(&rep);
        assert!(rendered.contains("New in this change:"), "{rendered}");
        assert!(rendered.contains("I did not judge dead code"), "{rendered}");
    }
}
