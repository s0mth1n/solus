//! Repository root, test command, formatter, and indentation conventions.
//! Ported from `backend/stick/repo.py`.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use regex::Regex;

const ROOT_MARKS: &[&str] = &[
    ".git",
    "Cargo.toml",
    "pyproject.toml",
    "package.json",
    "Makefile",
    "setup.cfg",
    "tox.ini",
    "setup.py",
];
const MAX_UP: usize = 8;

#[derive(Clone, Debug, Default)]
pub struct RepoConventions {
    pub root: PathBuf,
    pub test: String,
    pub test_source: String,
    pub cwd: PathBuf,
    pub checks: Vec<(String, String)>,
}

#[derive(Clone, Debug)]
pub struct FileStyle {
    pub newline: &'static str,
    pub indent: String,
}

pub fn find_root(path: &Path) -> PathBuf {
    let abs = fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let start = abs.parent().unwrap_or(&abs).to_path_buf();
    let mut cur = start.clone();
    for _ in 0..MAX_UP {
        if ROOT_MARKS.iter().any(|m| cur.join(m).exists()) {
            return cur;
        }
        let Some(parent) = cur.parent() else {
            break;
        };
        if parent == cur {
            break;
        }
        cur = parent.to_path_buf();
    }
    start
}

fn read_text(path: &Path) -> String {
    fs::read_to_string(path).unwrap_or_default()
}

fn formatters(root: &Path) -> Vec<(String, String)> {
    let mut out = Vec::new();
    let py = read_text(&root.join("pyproject.toml"));
    for tool in ["ruff", "black", "isort"] {
        let needle = format!("[tool.{tool}");
        if py.lines().any(|l| l.starts_with(&needle)) {
            out.push((tool.to_string(), format!("pyproject.toml [tool.{tool}]")));
        }
    }
    let pkg = read_text(&root.join("package.json"));
    if !pkg.is_empty() {
        for tool in ["eslint", "prettier"] {
            let needle = format!("\"{tool}\"");
            if pkg.contains(&needle) {
                out.push((tool.to_string(), format!("package.json ({tool})")));
            }
        }
    }
    for name in [".pre-commit-config.yaml", ".pre-commit-config.yml"] {
        if root.join(name).is_file() {
            out.push(("pre-commit".to_string(), name.to_string()));
            break;
        }
    }
    out
}

pub fn conventions(root: &Path) -> RepoConventions {
    let checks = formatters(root);
    let py = read_text(&root.join("pyproject.toml"));
    if !py.is_empty() {
        if py.lines().any(|l| l.starts_with("[tool.pytest")) {
            return RepoConventions {
                root: root.to_path_buf(),
                test: "python -m pytest -q".to_string(),
                test_source: "pyproject.toml [tool.pytest]".to_string(),
                cwd: root.to_path_buf(),
                checks,
            };
        }
        if py.contains("pytest") && root.join("tests").is_dir() {
            return RepoConventions {
                root: root.to_path_buf(),
                test: "python -m pytest -q".to_string(),
                test_source: "pyproject.toml (pytest is a dependency)".to_string(),
                cwd: root.to_path_buf(),
                checks,
            };
        }
    }
    let mk = read_text(&root.join("Makefile"));
    if mk.lines().any(|l| l.trim_start().starts_with("test") && l.contains(':')) {
        return RepoConventions {
            root: root.to_path_buf(),
            test: "make test".to_string(),
            test_source: "Makefile target 'test'".to_string(),
            cwd: root.to_path_buf(),
            checks,
        };
    }
    let pkg = read_text(&root.join("package.json"));
    if !pkg.is_empty() {
        if let Ok(v) = serde_json::from_str::<serde_json::Value>(&pkg) {
            let script = v
                .get("scripts")
                .and_then(|s| s.get("test"))
                .and_then(|t| t.as_str())
                .unwrap_or("");
            if !script.is_empty() && !script.contains("no test specified") {
                return RepoConventions {
                    root: root.to_path_buf(),
                    test: "npm test --silent".to_string(),
                    test_source: "package.json scripts.test".to_string(),
                    cwd: root.to_path_buf(),
                    checks,
                };
            }
        }
    }
    if root.join("Cargo.toml").is_file() {
        return RepoConventions {
            root: root.to_path_buf(),
            test: "cargo test".to_string(),
            test_source: "Cargo.toml".to_string(),
            cwd: root.to_path_buf(),
            checks,
        };
    }
    RepoConventions {
        root: root.to_path_buf(),
        test: String::new(),
        test_source: String::new(),
        cwd: root.to_path_buf(),
        checks,
    }
}

fn looks_like_test(path: &Path) -> bool {
    let name = path
        .file_name()
        .map(|s| s.to_string_lossy().into_owned())
        .unwrap_or_default();
    name.starts_with("test_")
        || name.ends_with("_test.py")
        || name.contains(".test.")
        || name.contains(".spec.")
        || name.ends_with("_test.go")
}

pub fn scoped_test(command: &str, files: &[PathBuf], root: &Path) -> String {
    static JS_TEST_RE: OnceLock<Regex> = OnceLock::new();
    if command.is_empty() || files.is_empty() {
        return command.to_string();
    }
    let tests: Vec<String> = files
        .iter()
        .filter(|f| looks_like_test(f))
        .map(|f| {
            f.strip_prefix(root)
                .unwrap_or(f)
                .to_string_lossy()
                .into_owned()
        })
        .collect();
    if tests.is_empty() {
        return command.to_string();
    }
    let joined = tests.join(" ");
    if command.contains("pytest") {
        format!("{command} {joined}")
    } else if JS_TEST_RE
        .get_or_init(|| Regex::new(r"\b(?:npm test|jest|vitest)\b").unwrap())
        .is_match(command)
    {
        format!("{command} -- {joined}")
    } else {
        command.to_string()
    }
}

pub fn describe(conv: &RepoConventions) -> String {
    if conv.test.is_empty() {
        let mut s = "This project does not declare a test command, so I did not run anything to check it.".to_string();
        if !conv.checks.is_empty() {
            let list: Vec<String> = conv.checks.iter().map(|(n, src)| format!("{n} ({src})")).collect();
            s.push_str(&format!(" It does declare {}.", list.join(", ")));
        }
        return s;
    }
    let mut s = format!("Test command: {} (from {}).", conv.test, conv.test_source);
    if !conv.checks.is_empty() {
        let list: Vec<String> = conv.checks.iter().map(|(n, src)| format!("{n} ({src})")).collect();
        s.push_str(&format!(" This repo also declares {}.", list.join(", ")));
    }
    s
}

pub fn style(text: &str) -> FileStyle {
    let newline = if text.contains("\r\n") { "\r\n" } else { "\n" };
    let mut tabs = 0usize;
    let mut spaces = 0usize;
    let mut width = 0usize;
    for line in text.lines() {
        if line.starts_with('\t') {
            tabs += 1;
        } else if line.starts_with(' ') {
            spaces += 1;
            let n = line.len() - line.trim_start_matches(' ').len();
            if n > 0 && (width == 0 || n < width) {
                width = n;
            }
        }
    }
    let indent = if tabs > spaces {
        "tabs".to_string()
    } else if spaces > 0 {
        format!("spaces:{}", if width == 0 { 4 } else { width })
    } else {
        String::new()
    };
    FileStyle { newline, indent }
}

pub fn indent_ok(file_text: &str, new: &str) -> String {
    let st = style(file_text);
    if st.indent.is_empty() {
        return String::new();
    }
    let added: Vec<&str> = new
        .lines()
        .filter(|ln| (ln.starts_with('\t') || ln.starts_with(' ')) && !ln.trim().is_empty())
        .collect();
    if added.is_empty() {
        return String::new();
    }
    if st.indent == "tabs" {
        if added.iter().any(|ln| ln.starts_with(' ')) {
            return "this file is indented with tabs and that change uses spaces, so I have not written it".to_string();
        }
    } else if added.iter().any(|ln| ln.starts_with('\t')) {
        return "this file is indented with spaces and that change uses tabs, so I have not written it".to_string();
    }
    String::new()
}
