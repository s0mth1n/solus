//! Multi-file atomic journalled edits (all-or-none rollback on failure or crash).
//! Ported from `backend/stick/editset.py`.

use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};

use crate::codepatch::{self, EditPlan, TestResult};
use crate::repo;

pub const MAX_FILES: usize = 12;
pub const JOURNAL_DIR: &str = ".stick-editset";

#[derive(Clone, Debug)]
pub struct FileEdit {
    pub path: PathBuf,
    pub old: String,
    pub new: String,
}

#[derive(Clone, Debug)]
pub struct SetPlan {
    pub files: Vec<PathBuf>,
    pub parts: Vec<EditPlan>,
    pub changed_lines: usize,
    pub diff: String,
    pub root: PathBuf,
}

#[derive(Clone, Debug)]
pub struct SetResult {
    pub applied: bool,
    pub reverted: bool,
    pub why: String,
    pub diff: String,
    pub files: Vec<PathBuf>,
    pub changed_lines: usize,
    pub tests: TestResult,
    pub per_file: BTreeMap<String, String>,
    /// Where `tests.command` belongs.
    pub test_dir: PathBuf,
}

#[derive(Serialize, Deserialize)]
struct JournalEntry {
    path: String,
}

pub fn plan(edits: &[FileEdit], root: &Path, max_files: usize) -> Result<SetPlan, String> {
    if edits.is_empty() {
        return Err("there is nothing to change: give me at least one file and the text to change in it".to_string());
    }
    if edits.len() > max_files {
        return Err(format!(
            "that is {} files and the most I will change in one set is {max_files}, so I have not touched anything. Split it into sets of {max_files} or fewer.",
            edits.len()
        ));
    }
    let mut seen = HashSet::new();
    let mut parts = Vec::with_capacity(edits.len());
    let mut files = Vec::with_capacity(edits.len());
    for e in edits {
        let key = e.path.to_string_lossy().into_owned();
        if key.is_empty() {
            return Err("one of the changes has no file, so I have not touched anything".to_string());
        }
        if !seen.insert(key) {
            let name = e.path.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
            return Err(format!(
                "{name} appears twice in this set. Two changes to one file have to be one change, or I cannot show you what the file will look like."
            ));
        }
        let got = codepatch::plan(&e.path, &e.old, &e.new).map_err(|err| {
            let name = e.path.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
            format!("{name}: {err}")
        })?;
        parts.push(got);
        files.push(e.path.clone());
    }
    let mut changed_lines = 0usize;
    for p in &parts {
        for line in p.diff.lines() {
            if (line.starts_with('+') || line.starts_with('-'))
                && !line.starts_with("+++")
                && !line.starts_with("---")
            {
                changed_lines += 1;
            }
        }
    }
    let combined = parts
        .iter()
        .map(|p| p.diff.trim_end())
        .collect::<Vec<_>>()
        .join("\n");
    Ok(SetPlan {
        files,
        parts,
        changed_lines,
        diff: combined,
        root: root.to_path_buf(),
    })
}

fn rollback_dir(jd: &Path) -> Vec<String> {
    let mut back = Vec::new();
    let man = jd.join("manifest.json");
    let Ok(raw) = fs::read_to_string(&man) else {
        let _ = fs::remove_dir_all(jd);
        return back;
    };
    let Ok(entries) = serde_json::from_str::<Vec<JournalEntry>>(&raw) else {
        let _ = fs::remove_dir_all(jd);
        return back;
    };
    for (i, ent) in entries.into_iter().enumerate() {
        let orig = jd.join(format!("{i}.orig"));
        if orig.is_file() && fs::copy(&orig, &ent.path).is_ok() {
            back.push(ent.path);
        }
    }
    let _ = fs::remove_dir_all(jd);
    back
}

pub fn recover(root: &Path) -> Vec<String> {
    let base = root.join(JOURNAL_DIR);
    if !base.is_dir() {
        return Vec::new();
    }
    let mut restored = Vec::new();
    if let Ok(entries) = fs::read_dir(&base) {
        let mut dirs: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
        dirs.sort();
        for d in dirs {
            restored.extend(rollback_dir(&d));
        }
    }
    let _ = fs::remove_dir(&base);
    restored
}

pub fn apply(p: &SetPlan) -> SetResult {
    let _ = recover(&p.root);
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let jd = p
        .root
        .join(JOURNAL_DIR)
        .join(format!("{nanos}-{}", std::process::id()));
    if let Err(e) = fs::create_dir_all(&jd) {
        return SetResult {
            applied: false,
            reverted: true,
            why: format!("I could not make room to undo a change before starting, so I did not start: {e}"),
            diff: p.diff.clone(),
            files: Vec::new(),
            changed_lines: p.changed_lines,
            tests: TestResult::default(),
            per_file: BTreeMap::new(),
            test_dir: PathBuf::new(),
        };
    }
    let entries: Vec<JournalEntry> = p
        .parts
        .iter()
        .map(|part| JournalEntry {
            path: part.path.clone(),
        })
        .collect();
    for (i, part) in p.parts.iter().enumerate() {
        let orig = jd.join(format!("{i}.orig"));
        if let Err(e) = fs::File::create(&orig)
            .and_then(|mut f| {
                use std::io::Write;
                f.write_all(part.before.as_bytes())?;
                f.sync_all()
            })
        {
            let _ = fs::remove_dir_all(&jd);
            return SetResult {
                applied: false,
                reverted: true,
                why: format!("I could not save a rollback copy before starting: {e}"),
                diff: p.diff.clone(),
                files: Vec::new(),
                changed_lines: p.changed_lines,
                tests: TestResult::default(),
                per_file: BTreeMap::new(),
                test_dir: PathBuf::new(),
            };
        }
    }
    let man_bytes = serde_json::to_vec(&entries).unwrap_or_default();
    if let Err(e) = fs::File::create(jd.join("manifest.json")).and_then(|mut f| {
        use std::io::Write;
        f.write_all(&man_bytes)?;
        f.sync_all()
    }) {
        let _ = fs::remove_dir_all(&jd);
        return SetResult {
            applied: false,
            reverted: true,
            why: format!("I could not write the rollback manifest: {e}"),
            diff: p.diff.clone(),
            files: Vec::new(),
            changed_lines: p.changed_lines,
            tests: TestResult::default(),
            per_file: BTreeMap::new(),
            test_dir: PathBuf::new(),
        };
    }

    let mut written = Vec::new();
    for part in &p.parts {
        let target = Path::new(&part.path);
        if let Err(e) = codepatch::atomic_write_text(target, &part.after) {
            let back = rollback_dir(&jd);
            return SetResult {
                applied: false,
                reverted: true,
                why: format!(
                    "{e}, so I put all {} file{} back as they were",
                    back.len(),
                    if back.len() == 1 { "" } else { "s" }
                ),
                diff: p.diff.clone(),
                files: back.into_iter().map(PathBuf::from).collect(),
                changed_lines: p.changed_lines,
                tests: TestResult::default(),
                per_file: BTreeMap::new(),
                test_dir: PathBuf::new(),
            };
        }
        written.push(target.to_path_buf());
        let syn = codepatch::syntax_error(target);
        if !syn.is_empty() {
            let name = target.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
            let back = rollback_dir(&jd);
            return SetResult {
                applied: false,
                reverted: true,
                why: format!(
                    "{name} would not parse ({syn}), so I put all {} file{} back as they were",
                    back.len(),
                    if back.len() == 1 { "" } else { "s" }
                ),
                diff: p.diff.clone(),
                files: back.into_iter().map(PathBuf::from).collect(),
                changed_lines: p.changed_lines,
                tests: TestResult::default(),
                per_file: BTreeMap::new(),
                test_dir: PathBuf::new(),
            };
        }
    }
    let _ = fs::remove_dir_all(&jd);
    let _ = fs::remove_dir(p.root.join(JOURNAL_DIR));
    SetResult {
        applied: true,
        reverted: false,
        why: String::new(),
        diff: p.diff.clone(),
        files: written,
        changed_lines: p.changed_lines,
        tests: TestResult::default(),
        per_file: BTreeMap::new(),
        test_dir: PathBuf::new(),
    }
}

pub fn per_file_status(output: &str, files: &[PathBuf]) -> BTreeMap<String, String> {
    let mut got = BTreeMap::new();
    for f in files {
        let name = f.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        let hits: Vec<&str> = output.lines().filter(|ln| ln.contains(&name)).collect();
        if !hits.is_empty() {
            let bad = hits.iter().any(|ln| {
                let u = ln.to_uppercase();
                u.contains("FAIL") || u.contains("ERROR")
            });
            got.insert(
                name,
                if bad {
                    "failed".to_string()
                } else {
                    "named in the test output".to_string()
                },
            );
        }
    }
    got
}

pub fn edit_set(edits: &[FileEdit], test: &str, root: &Path) -> Result<SetResult, String> {
    let p = plan(edits, root, MAX_FILES)?;
    let mut res = apply(&p);
    if !res.applied {
        return Ok(res);
    }
    let conv = repo::conventions(root);
    let cmd = if test.trim().is_empty() {
        conv.test.as_str()
    } else {
        test.trim()
    };
    if !cmd.is_empty() {
        let scoped = repo::scoped_test(cmd, &res.files, &conv.cwd);
        // Only named here; the tool runs it through the shell's checks.
        res.tests.command = scoped;
        res.test_dir = conv.cwd.clone();
    }
    Ok(res)
}

pub fn render_result(res: &SetResult) -> String {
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
    let n = res.files.len();
    lines.push(format!(
        "Changed {n} file{}, {} line{}.",
        if n == 1 { "" } else { "s" },
        res.changed_lines,
        if res.changed_lines == 1 { "" } else { "s" }
    ));
    if !res.tests.ran && !res.tests.why.is_empty() {
        lines.push(format!("I did not run the tests: {}.", res.tests.why));
    } else if res.tests.ran && res.tests.ok {
        lines.push("The tests passed for the whole set.".to_string());
    } else if res.tests.ran {
        lines.push("The tests failed, and the changes are still in place for you to look at.".to_string());
    }
    for (name, st) in &res.per_file {
        lines.push(format!("  {name}: {st}"));
    }
    if res.tests.ran && !res.tests.output.is_empty() {
        lines.push(String::new());
        lines.push(res.tests.output.clone());
    }
    lines.join("\n")
}

impl SetResult {
    /// Attach what running `tests.command` showed.
    pub fn set_tests(&mut self, tests: TestResult) {
        self.per_file = per_file_status(&tests.output, &self.files);
        self.tests = tests;
    }
}
