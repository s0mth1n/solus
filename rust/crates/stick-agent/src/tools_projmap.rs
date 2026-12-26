//! `project_map`: what is in a folder, in one call, instead of a listing and a
//! read per file. The walk only stats; a file is opened, for its first line,
//! only when a name is being looked up.

#![deny(unsafe_code)]

use std::collections::HashMap;
use std::fs;
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::sync::Arc;

use async_trait::async_trait;
use serde_json::{json, Value};
use stick_core::{AccessMode, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_safety::{deny, redact};

use crate::tools_approval::str_arg;
use crate::tools_files::resolve_tool_path;
use crate::{carddisplay, AgentShared};

const MAX_FILES: usize = 50_000;
const SHOWN: usize = 40;
const HEAD_BYTES: u64 = 4096;
const HEAD_CHARS: usize = 120;
const SKIP_DIRS: &[&str] = &[
    ".git", "__pycache__", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", "dist", "build", "target", ".worktrees",
];

fn language(name: &str) -> &'static str {
    let ext = name.rsplit_once('.').map(|(_, e)| e.to_lowercase());
    match ext.as_deref().unwrap_or("") {
        "py" => "python",
        "js" => "javascript",
        "ts" => "typescript",
        "tsx" => "tsx",
        "jsx" => "jsx",
        "go" => "go",
        "rs" => "rust",
        "java" => "java",
        "kt" => "kotlin",
        "rb" => "ruby",
        "php" => "php",
        "c" | "h" => "c",
        "cc" | "cpp" => "c++",
        "cs" => "c#",
        "swift" => "swift",
        "sh" => "shell",
        "sql" => "sql",
        "md" => "markdown",
        "json" => "json",
        "yaml" | "yml" => "yaml",
        "toml" => "toml",
        "html" => "html",
        "css" => "css",
        "xml" => "xml",
        "txt" => "text",
        _ => "",
    }
}

fn size(n: u64) -> String {
    let mut v = n as f64;
    for unit in ["B", "KB", "MB"] {
        if v < 1024.0 {
            return if unit == "B" {
                format!("{n} B")
            } else {
                format!("{v:.1} {unit}")
            };
        }
        v /= 1024.0;
    }
    format!("{v:.1} GB")
}

/// Regular files under `root` as (relative path, bytes), and whether the walk
/// stopped at the cap. Links are not followed.
fn walk(root: &Path) -> (Vec<(String, u64)>, bool) {
    let mut out = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let Ok(meta) = entry.metadata() else {
                continue;
            };
            let path = entry.path();
            if meta.is_dir() {
                if !SKIP_DIRS.iter().any(|s| entry.file_name() == *s) {
                    stack.push(path);
                }
            } else if meta.is_file() {
                if out.len() >= MAX_FILES {
                    out.sort();
                    return (out, true);
                }
                let rel = path.strip_prefix(root).unwrap_or(&path);
                out.push((rel.to_string_lossy().into_owned(), meta.len()));
            }
        }
    }
    out.sort();
    (out, false)
}

/// The first line that says something, from the first few lines of the file.
fn head_of(path: &Path) -> String {
    let Ok(file) = fs::File::open(path) else {
        return String::new();
    };
    BufReader::new(file.take(HEAD_BYTES))
        .lines()
        .take(5)
        .map_while(Result::ok)
        .map(|l| l.trim().chars().take(HEAD_CHARS).collect::<String>())
        .find(|l| !l.is_empty())
        .unwrap_or_default()
}

fn summary(root: &Path, files: &[(String, u64)]) -> String {
    if files.is_empty() {
        return "empty: there are no files in that folder".to_string();
    }
    let mut folders: HashMap<&str, (usize, u64)> = HashMap::new();
    let mut langs: HashMap<&str, usize> = HashMap::new();
    for (rel, bytes) in files {
        let folder = rel.split_once('/').map_or("(top level)", |(f, _)| f);
        let got = folders.entry(folder).or_default();
        got.0 += 1;
        got.1 += bytes;
        let lang = language(rel);
        if !lang.is_empty() {
            *langs.entry(lang).or_default() += 1;
        }
    }
    let total: u64 = files.iter().map(|f| f.1).sum();
    let name = root
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_else(|| root.to_string_lossy().into_owned());
    let mut lines = vec![format!(
        "{} files, {}, in {} folders under {name}",
        files.len(),
        size(total),
        folders.len()
    )];
    if !langs.is_empty() {
        let mut order: Vec<_> = langs.into_iter().collect();
        order.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(b.0)));
        let shown: Vec<String> = order.iter().take(8).map(|(k, v)| format!("{k} {v}")).collect();
        lines.push(format!("languages: {}", shown.join(", ")));
    }
    let mut order: Vec<_> = folders.into_iter().collect();
    order.sort_by(|a, b| b.1 .0.cmp(&a.1 .0).then(a.0.cmp(b.0)));
    for (folder, (n, bytes)) in order.iter().take(SHOWN) {
        lines.push(format!("  {folder}/ {n} files, {}", size(*bytes)));
    }
    if order.len() > SHOWN {
        lines.push(format!(
            "  showing {SHOWN} of {} folders, {} left out - ask for a folder, or use find for a name",
            order.len(),
            order.len() - SHOWN
        ));
    }
    lines.join("\n")
}

fn find(
    root: &Path,
    files: &[(String, u64)],
    query: &str,
    readable: impl Fn(&Path) -> bool,
) -> String {
    let q = query.to_lowercase();
    let mut count = 0;
    let mut shown = Vec::new();
    for (rel, _) in files {
        let full: PathBuf = root.join(rel);
        // A file he has put off limits keeps its first line to itself.
        let head = if readable(&full) { head_of(&full) } else { String::new() };
        if !rel.to_lowercase().contains(&q) && !head.to_lowercase().contains(&q) {
            continue;
        }
        count += 1;
        if shown.len() < SHOWN {
            let sep = if head.is_empty() { "" } else { " - " };
            shown.push(format!("  {rel}{sep}{head}"));
        }
    }
    if count == 0 {
        return format!("nothing in the map matches '{query}'");
    }
    let left = if count > shown.len() {
        format!(", {} left out", count - shown.len())
    } else {
        String::new()
    };
    let mut out = vec![format!("{count} files match '{query}'; showing {}{left}", shown.len())];
    out.extend(shown);
    out.join("\n")
}

struct ProjectMapTool {
    deny_cfg: Option<deny::DenyConfig>,
}

#[async_trait]
impl Tool for ProjectMapTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "project_map".to_string(),
            description: "What is in a folder, in one call: how many files, their sizes and languages, and the folders under it. Pass find to look up a name across paths and first lines instead. The answer always says how much it is not showing.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {"path": {"type": "string"}, "find": {"type": "string"}},
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let root = match str_arg(&args, "path") {
            "" | "." => ctx.work_dir.clone(),
            raw => resolve_tool_path(raw, ctx, self.deny_cfg.as_ref(), true)?,
        };
        if !root.is_dir() {
            return Ok(ToolOutput::err("no such directory"));
        }
        let (files, capped) = walk(&root);
        let data = ctx.data_dir.to_string_lossy().into_owned();
        let mut out = match str_arg(&args, "find").trim() {
            "" => summary(&root, &files),
            q => find(&root, &files, q, |p| {
                deny::refuse(&p.to_string_lossy(), self.deny_cfg.as_ref(), Some(&data)).is_none()
            }),
        };
        if capped {
            out.push_str(&format!(
                "\nstopped at {MAX_FILES} files; ask for a folder to see the rest"
            ));
        }
        Ok(ToolOutput::ok(redact::redact(&carddisplay::escape_bidi(&out))))
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    let tool: Arc<dyn Tool> = Arc::new(ProjectMapTool {
        deny_cfg: shared.deny_cfg.clone(),
    });
    for set in [&shared.front_tools, &shared.worker_tools] {
        set.lock()
            .unwrap_or_else(|e| e.into_inner())
            .register(Arc::clone(&tool));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn one_call_gives_the_shape_and_find_names_the_first_line() {
        let data = std::env::temp_dir().join(format!("stick-map-{}", std::process::id()));
        let _ = fs::remove_dir_all(&data);
        fs::create_dir_all(data.join("out/proj/src")).unwrap();
        fs::create_dir_all(data.join("out/proj/.git")).unwrap();
        fs::write(data.join("out/proj/.git/HEAD"), "x").unwrap();
        fs::write(data.join("out/proj/src/pay.py"), "\n# invoices are paid here\n").unwrap();
        fs::write(data.join("out/proj/README.md"), "# Demo\n").unwrap();
        let ctx = ToolContext::front(data, 7, None, None);
        let tool = ProjectMapTool { deny_cfg: None };
        let got = tool.call(json!({"path": "out/proj"}), &ctx).await.unwrap().text;
        assert!(got.starts_with("2 files, "), "{got}");
        assert!(got.contains("src/ 1 files"), "{got}");
        assert!(got.contains("python 1"), "{got}");
        let got = tool
            .call(json!({"path": "out/proj", "find": "Invoices"}), &ctx)
            .await
            .unwrap()
            .text;
        assert!(got.contains("src/pay.py - # invoices are paid here"), "{got}");
        let got = tool
            .call(json!({"path": "out/proj", "find": "absent"}), &ctx)
            .await
            .unwrap()
            .text;
        assert!(got.contains("nothing in the map"), "{got}");
    }
}
