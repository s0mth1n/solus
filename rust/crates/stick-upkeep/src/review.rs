//! Per-file static checks ported from `backend/stick/review.py` to back
//! `hygiene` and `hygienegate`. Purely read-only; no files are modified.

#![deny(unsafe_code)]

use regex::Regex;
use std::path::Path;
use std::sync::OnceLock;

pub const HIGH: &str = "high";
pub const MEDIUM: &str = "medium";
pub const LOW: &str = "low";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Finding {
    pub class: String,
    pub path: String,
    pub line: usize,
    pub severity: String,
    pub cost: String,
    pub name: Option<String>,
}

fn finding(cls: &str, path: &str, line: usize, sev: &str, cost: String) -> Finding {
    Finding {
        class: cls.to_string(),
        path: path.to_string(),
        line,
        severity: sev.to_string(),
        cost,
        name: None,
    }
}

fn intended_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)never raise|must not raise|cannot raise|best effort|best-effort|ignore[sd]? (?:any|all) (?:error|failure)|swallow|silently|never a turn blocker|never a blocker",
        )
        .unwrap()
    })
}

fn def_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^(\s*)(?:async )?def \w+").unwrap())
}

fn except_header_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*except\b[^:]*:\s*$").unwrap())
}

fn except_inline_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^\s*except\b[^:]*:\s*(?:pass|continue|return None|return)\s*(?:#.*)?$")
            .unwrap()
    })
}

fn with_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\bwith\b").unwrap())
}

fn subprocess_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"subprocess\.(?:run|Popen|call)\(").unwrap())
}

fn claim_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)never (?:raises|fails|crashes)|cannot fail|always (?:succeeds|returns)|guaranteed to|no errors? possible",
        )
        .unwrap()
    })
}

fn qualified_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)\b(?:for|except|unless|when|if|only|apart from|other than|barring|as long as|provided)\b",
        )
        .unwrap()
    })
}

fn catches_all_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"except\s+(?:Exception|BaseException)?\s*:").unwrap())
}

fn test_def_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*(?:async )?def test_").unwrap())
}

fn const_assert_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*(?:assert True|assert \d+ == \d+)\s*$").unwrap())
}

fn skip_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"skipif\(\s*True|@pytest\.mark\.skip\b").unwrap())
}

fn has_standalone_open(line: &str) -> bool {
    let mut from = 0usize;
    while let Some(rel) = line[from..].find("open(") {
        let pos = from + rel;
        let ok = line[..pos]
            .chars()
            .next_back()
            .map(|c| !c.is_alphanumeric() && c != '_' && c != '.')
            .unwrap_or(true);
        if ok {
            return true;
        }
        from = pos + 5;
    }
    false
}

fn in_string(line: &str, at: usize) -> bool {
    let mut quote = '\0';
    for ch in line[..at].chars() {
        if ch == '"' || ch == '\'' {
            if quote == '\0' {
                quote = ch;
            } else if quote == ch {
                quote = '\0';
            }
        }
    }
    quote != '\0'
}

fn enclosing_intent(lines: &[&str], at: usize) -> String {
    let start = at.min(lines.len().saturating_sub(1));
    for i in (0..=start).rev() {
        let Some(caps) = def_re().captures(lines[i]) else {
            continue;
        };
        let indent = caps.get(1).map(|m| m.as_str().len()).unwrap_or(0);
        let max_j = (i + 6).min(lines.len());
        for j in (i + 1)..max_j {
            let head = lines[j].trim();
            if head.starts_with("\"\"\"") || head.starts_with("'''") {
                let q = &head[..3];
                let mut chunk = vec![head[3..].to_string()];
                let max_k = (j + 6).min(lines.len());
                for line in lines.iter().take(max_k).skip(j + 1) {
                    chunk.push(line.trim().to_string());
                    if line.contains(q) {
                        break;
                    }
                }
                return chunk.join(" ");
            }
            let cur_indent = lines[j].len() - lines[j].trim_start().len();
            if !head.is_empty() && cur_indent <= indent && !head.starts_with('#') {
                break;
            }
        }
        return String::new();
    }
    String::new()
}

fn function_body(lines: &[&str], at: usize) -> String {
    let start_idx = at.min(lines.len().saturating_sub(1));
    let mut found = None;
    for i in (0..=start_idx).rev() {
        if let Some(caps) = def_re().captures(lines[i]) {
            let indent = caps.get(1).map(|m| m.as_str().len()).unwrap_or(0);
            found = Some((i, indent));
            break;
        }
    }
    let Some((start, indent)) = found else {
        let end = (at + 40).min(lines.len());
        return lines[at.min(lines.len())..end].join("\n");
    };
    let mut out = vec![lines[start]];
    for line in lines.iter().skip(start + 1) {
        let trimmed = line.trim();
        let cur_indent = line.len() - line.trim_start().len();
        if !trimmed.is_empty()
            && cur_indent <= indent
            && !trimmed.starts_with('#')
            && !trimmed.starts_with(')')
            && !trimmed.starts_with(']')
        {
            break;
        }
        out.push(*line);
    }
    out.join("\n")
}

fn check_swallowed(text: &str, path: &str) -> Vec<Finding> {
    let mut out = Vec::new();
    let lines: Vec<&str> = text.lines().collect();
    for (i, line) in lines.iter().enumerate() {
        if !except_header_re().is_match(line) {
            if except_inline_re().is_match(line) {
                out.push(finding(
                    "swallowed exception",
                    path,
                    i + 1,
                    HIGH,
                    "an error disappears here, so a failure will look like a success and he will not know to look".to_string(),
                ));
            }
            continue;
        }
        let mut body = Vec::new();
        let end = (i + 6).min(lines.len());
        for nxt in &lines[(i + 1)..end] {
            let t = nxt.trim();
            if t.is_empty() || t.starts_with('#') {
                continue;
            }
            if !nxt.starts_with(' ') && !nxt.starts_with('\t') {
                break;
            }
            body.push(t);
        }
        if !body.is_empty()
            && body.iter().all(|b| {
                matches!(*b, "pass" | "continue" | "return" | "return None" | "..." | "raise")
                    || b.starts_with('#')
            })
        {
            if body[0] == "raise" {
                continue;
            }
            if intended_re().is_match(&enclosing_intent(&lines, i)) {
                continue;
            }
            out.push(finding(
                "swallowed exception",
                path,
                i + 1,
                HIGH,
                "the handler does nothing, so this failure is invisible from the outside"
                    .to_string(),
            ));
        }
    }
    out
}

fn check_leaks(text: &str, path: &str) -> Vec<Finding> {
    let mut out = Vec::new();
    let closed = text.contains(".close(");
    let has_timeout = text.contains("timeout");
    for (i, line) in text.lines().enumerate() {
        if !closed && has_standalone_open(line) && !with_re().is_match(line) {
            out.push(finding(
                "resource leak",
                path,
                i + 1,
                MEDIUM,
                "this file is opened without a with block and nothing in the file closes it, so a long run leaks handles".to_string(),
            ));
        }
        if subprocess_re().is_match(line) && !has_timeout {
            out.push(finding(
                "unhandled path",
                path,
                i + 1,
                MEDIUM,
                "this can wait forever if the child hangs, and nothing here bounds it".to_string(),
            ));
        }
    }
    out
}

fn check_races(text: &str, path: &str) -> Vec<Finding> {
    let mut out = Vec::new();
    let lines: Vec<&str> = text.lines().collect();
    for (i, line) in lines.iter().enumerate() {
        let p1 = line.find("os.path.exists(");
        let p2 = line.find("os.path.isfile(");
        let pos = match (p1, p2) {
            (Some(a), Some(b)) => Some(a.min(b)),
            (Some(a), None) => Some(a),
            (None, Some(b)) => Some(b),
            (None, None) => None,
        };
        if let Some(p) = pos {
            if !in_string(line, p) {
                let end = (i + 4).min(lines.len());
                let window = lines[i..end].join("\n");
                if (window.contains("os.makedirs(") || window.contains("open("))
                    && !window.contains("exist_ok=True")
                {
                    out.push(finding(
                        "race",
                        path,
                        i + 1,
                        MEDIUM,
                        "the check and the use are separate, so the thing can vanish between them and the run fails on a path it just confirmed".to_string(),
                    ));
                }
            }
        }
        if let Some(p) = line.find("os.makedirs(") {
            if !in_string(line, p) && !line.contains("exist_ok") {
                out.push(finding(
                    "unhandled path",
                    path,
                    i + 1,
                    LOW,
                    "this raises if the folder already exists, which is the normal case on a second run".to_string(),
                ));
            }
        }
    }
    out
}

fn is_qualified(line: &str, start: usize, end: usize) -> bool {
    let tail = line[end..]
        .split(';')
        .next()
        .unwrap_or("")
        .split('.')
        .next()
        .unwrap_or("");
    let head = line[..start].rsplit('.').next().unwrap_or("");
    qualified_re().is_match(tail) || qualified_re().is_match(head)
}

fn check_claims(text: &str, path: &str) -> Vec<Finding> {
    let mut out = Vec::new();
    let lines: Vec<&str> = text.lines().collect();
    for (i, line) in lines.iter().enumerate() {
        let Some(m) = claim_re().find(line) else {
            continue;
        };
        if is_qualified(line, m.start(), m.end()) {
            continue;
        }
        let body = function_body(&lines, i);
        let risky = body.contains("raise ")
            || body.contains("open(")
            || body.contains("[0]")
            || body.contains("int(");
        if risky && !catches_all_re().is_match(&body) {
            out.push(finding(
                "unsupported claim",
                path,
                i + 1,
                MEDIUM,
                format!(
                    "this says \"{}\" while the code under it can raise, so a reader will trust the sentence instead of the code",
                    m.as_str()
                ),
            ));
        }
    }
    out
}

fn check_tests_cannot_fail(text: &str, path: &str) -> Vec<Finding> {
    let base = Path::new(path)
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();
    let norm_path = path.replace('\\', "/");
    if !base.starts_with("test_") && !base.contains("_test.") && !norm_path.contains("/tests/") {
        return Vec::new();
    }
    let lines: Vec<&str> = text.lines().collect();
    let starts: Vec<usize> = lines
        .iter()
        .enumerate()
        .filter_map(|(i, ln)| if test_def_re().is_match(ln) { Some(i) } else { None })
        .collect();
    let mut out = Vec::new();
    for (n, &i) in starts.iter().enumerate() {
        let end = starts.get(n + 1).copied().unwrap_or(lines.len());
        let body: Vec<&str> = lines[(i + 1)..end]
            .iter()
            .copied()
            .filter(|ln| {
                let t = ln.trim();
                !t.is_empty() && !t.starts_with('#')
            })
            .collect();
        let joined = body.join("\n");
        if body.is_empty() || body.iter().all(|ln| matches!(ln.trim(), "pass" | "...")) {
            out.push(finding(
                "test cannot fail",
                path,
                i + 1,
                HIGH,
                "this test has no body that could fail, so it passes whether the code works or not".to_string(),
            ));
            continue;
        }
        if !joined.contains("assert")
            && !joined.contains("pytest.raises")
            && !joined.contains("raises(")
        {
            out.push(finding(
                "test cannot fail",
                path,
                i + 1,
                HIGH,
                "nothing in this test can fail, so it reports success for code that does nothing"
                    .to_string(),
            ));
            continue;
        }
        if body.iter().any(|ln| const_assert_re().is_match(ln)) {
            out.push(finding(
                "test cannot fail",
                path,
                i + 1,
                MEDIUM,
                "this assertion is a constant, so it proves nothing about the code".to_string(),
            ));
        }
        if skip_re().is_match(&joined) {
            out.push(finding(
                "test cannot fail",
                path,
                i + 1,
                HIGH,
                "this test is skipped unconditionally, so it is in the suite without ever running"
                    .to_string(),
            ));
        }
    }
    out
}

/// Run every per-file check on `text`.
pub fn review_text(text: &str, path: &str) -> Vec<Finding> {
    let mut out = Vec::new();
    out.extend(check_swallowed(text, path));
    out.extend(check_leaks(text, path));
    out.extend(check_races(text, path));
    out.extend(check_claims(text, path));
    out.extend(check_tests_cannot_fail(text, path));
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn flags_swallowed_leak_and_empty_test_but_respects_intended() {
        let bad = "def f():\n    try:\n        open('a')\n    except Exception:\n        pass\n";
        let fs = review_text(bad, "app.py");
        assert!(fs.iter().any(|f| f.class == "swallowed exception"));
        assert!(fs.iter().any(|f| f.class == "resource leak"));

        let quiet = "def f():\n    \"\"\"Best effort, never raises.\"\"\"\n    try:\n        x()\n    except Exception:\n        pass\n";
        assert!(!review_text(quiet, "app.py")
            .iter()
            .any(|f| f.class == "swallowed exception"));

        let test = "def test_empty():\n    pass\n";
        assert!(review_text(test, "test_x.py")
            .iter()
            .any(|f| f.class == "test cannot fail"));
    }
}
