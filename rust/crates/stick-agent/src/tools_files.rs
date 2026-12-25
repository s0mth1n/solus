//! Group 2 files and documents tools:
//! `read_document`, `search_files`, `documents`, `edit_document`,
//! `restore_file`, `send_download`.

#![deny(unsafe_code)]

use crate::checkpoints;
use crate::tools::{confine_to_work_dir, record_produced_file};
use crate::tools_approval::{clip_str, is_worker_ctx, str_arg, wrap_untrusted};
use async_trait::async_trait;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::fs;
use std::io::Read;
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;
use stick_core::{tz, AccessMode, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_media::zip_pure::write_bytes_atomic;
use stick_media::{docanswer, docedit, docindex, docread};
use stick_safety::deny;

const MAX_SEARCH_FILE_BYTES: u64 = 2 * 1024 * 1024;
const SKIP_DIRS: &[&str] = &[".git", "target", "node_modules", "__pycache__", ".venv"];

/// Confine a path to `work_dir` for workers or `data_dir` (checking `out/`
/// fallback for relative names) for the front turn, and enforce `deny::refuse`.
pub(crate) fn resolve_tool_path(
    raw: &str,
    ctx: &ToolContext,
    deny_cfg: Option<&deny::DenyConfig>,
    allow_front_data_dir: bool,
) -> Result<PathBuf, ToolError> {
    let target = if !is_worker_ctx(ctx) && allow_front_data_dir {
        let p = Path::new(raw.trim());
        if p.is_absolute() {
            confine_to_work_dir(&ctx.data_dir, raw)?
        } else {
            let direct = confine_to_work_dir(&ctx.data_dir, raw)?;
            if direct.exists() {
                direct
            } else {
                let in_out = confine_to_work_dir(&ctx.work_dir, raw)?;
                if in_out.exists() {
                    in_out
                } else {
                    direct
                }
            }
        }
    } else {
        confine_to_work_dir(&ctx.work_dir, raw)?
    };
    let data_dir_s = ctx.data_dir.to_string_lossy().into_owned();
    if let Some(why) = deny::refuse(&target.to_string_lossy(), deny_cfg, Some(&data_dir_s)) {
        return Err(ToolError::Denied(why));
    }
    Ok(target)
}

// ---------------- read_document ----------------

pub struct ReadDocumentTool {
    deny_cfg: Option<deny::DenyConfig>,
}

impl ReadDocumentTool {
    pub fn new(deny_cfg: Option<deny::DenyConfig>) -> Self {
        Self { deny_cfg }
    }
}

#[async_trait]
impl Tool for ReadDocumentTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "read_document".to_string(),
            description: "Extract text from a document in the data directory (pdf, docx, xlsx, pptx, csv, txt...); a /sdcard path works when all-files access is on.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "path": {"type": "string"}
                },
                "required": ["path"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let raw = str_arg(&args, "path");
        if raw.is_empty() {
            return Err(ToolError::InvalidArgs("path is required".to_string()));
        }
        let target = resolve_tool_path(raw, ctx, self.deny_cfg.as_ref(), true)?;
        let res = docread::read_document(&target, 0, docread::DEFAULT_LIMIT)
            .map_err(|e| ToolError::Failed(e.to_string()))?;
        let bad = docread::unreadable_reason(&res.text);
        if !bad.is_empty() {
            return Ok(ToolOutput::err(format!("could not read {raw}: {bad}")));
        }
        let mut head = format!(
            "Document: {} ({} page(s), chars {}..{} of {})",
            target
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_else(|| raw.to_string()),
            res.meta.pages,
            res.meta.from,
            res.meta.to,
            res.meta.total
        );
        if res.meta.more {
            head.push_str(" [truncated]");
        }
        Ok(ToolOutput::ok(format!(
            "{head}\n{}",
            wrap_untrusted("DOCUMENT", &res.text)
        )))
    }
}

// ---------------- search_files ----------------

pub struct SearchFilesTool {
    deny_cfg: Option<deny::DenyConfig>,
}

impl SearchFilesTool {
    pub fn new(deny_cfg: Option<deny::DenyConfig>) -> Self {
        Self { deny_cfg }
    }
}

fn is_probably_binary(path: &Path) -> bool {
    let Ok(mut f) = fs::File::open(path) else {
        return true;
    };
    let mut buf = [0u8; 1024];
    let n = f.read(&mut buf).unwrap_or(0);
    buf[..n].contains(&0)
}

#[async_trait]
impl Tool for SearchFilesTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "search_files".to_string(),
            description: "Find a phrase inside the files in a folder: every matching line, with its file and line number, in one call. Case does not matter. The answer says how many matches there were and how many it is not showing, so a capped answer is never mistaken for the whole of it.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The words to look for."},
                    "path": {"type": "string", "description": "The folder, e.g. out or /sdcard/Documents."},
                    "limit": {"type": "integer", "description": "How many matching lines to show (default 40). The count is always of all of them."}
                },
                "required": ["query"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let query = str_arg(&args, "query");
        if query.is_empty() {
            return Err(ToolError::InvalidArgs("query is required".to_string()));
        }
        let q_low = query.to_ascii_lowercase();
        let limit = args.get("limit").and_then(Value::as_u64).unwrap_or(40).clamp(1, 200) as usize;
        let raw_dir = str_arg(&args, "path");
        let root = if raw_dir.is_empty() {
            ctx.work_dir.clone()
        } else {
            resolve_tool_path(raw_dir, ctx, self.deny_cfg.as_ref(), true)?
        };
        if !root.exists() {
            return Ok(ToolOutput::ok("No files matched (that folder does not exist yet)."));
        }
        let mut stack = vec![root.clone()];
        let mut hits = Vec::new();
        let mut total_matches = 0usize;
        let mut skipped_files = 0usize;
        let data_dir_s = ctx.data_dir.to_string_lossy().into_owned();

        while let Some(cur) = stack.pop() {
            let meta = match fs::symlink_metadata(&cur) {
                Ok(m) => m,
                Err(_) => continue,
            };
            if meta.file_type().is_symlink() {
                continue;
            }
            if meta.is_dir() {
                let name = cur.file_name().and_then(|n| n.to_str()).unwrap_or("");
                if cur != root && SKIP_DIRS.contains(&name) {
                    continue;
                }
                if let Ok(rd) = fs::read_dir(&cur) {
                    let mut children: Vec<PathBuf> = rd.flatten().map(|e| e.path()).collect();
                    children.sort();
                    for ch in children.into_iter().rev() {
                        stack.push(ch);
                    }
                }
                continue;
            }
            if !meta.is_file() {
                continue;
            }
            if deny::refuse(&cur.to_string_lossy(), self.deny_cfg.as_ref(), Some(&data_dir_s)).is_some() {
                skipped_files += 1;
                continue;
            }
            if meta.len() > MAX_SEARCH_FILE_BYTES || is_probably_binary(&cur) {
                skipped_files += 1;
                continue;
            }
            let Ok(text) = fs::read_to_string(&cur) else {
                skipped_files += 1;
                continue;
            };
            let rel = cur
                .strip_prefix(&root)
                .unwrap_or(&cur)
                .to_string_lossy()
                .into_owned();
            for (idx, line) in text.lines().enumerate() {
                if line.to_ascii_lowercase().contains(&q_low) {
                    total_matches += 1;
                    if hits.len() < limit {
                        hits.push(format!("{rel}:{}: {}", idx + 1, clip_str(line.trim(), 200)));
                    }
                }
            }
        }
        if total_matches == 0 {
            let note = if skipped_files > 0 {
                format!(" ({skipped_files} binary/large/denied file(s) skipped)")
            } else {
                String::new()
            };
            return Ok(ToolOutput::ok(format!("No matches for \"{query}\"{note}.")));
        }
        let omitted = total_matches.saturating_sub(hits.len());
        let mut head = format!(
            "Found {total_matches} matching line(s) for \"{query}\"; showing {}",
            hits.len()
        );
        if omitted > 0 {
            head.push_str(&format!(" ({omitted} not shown)"));
        }
        if skipped_files > 0 {
            head.push_str(&format!("; {skipped_files} binary/large/denied file(s) skipped"));
        }
        Ok(ToolOutput::ok(format!(
            "{head}.\n{}",
            wrap_untrusted("FILE MATCHES", &hits.join("\n"))
        )))
    }
}

// ---------------- documents ----------------

pub struct DocumentsTool {
    store: Arc<dyn Store>,
}

impl DocumentsTool {
    pub fn new(store: Arc<dyn Store>) -> Self {
        Self { store }
    }
}

#[async_trait]
impl Tool for DocumentsTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "documents".to_string(),
            description: "Ask his documents a question: searches every file he has given me (pdf, docx, xlsx, pptx, csv, text) and returns the passages that answer it, each with its file and page. Pass claims - the sentences you are about to say - to be told which of them a passage actually backs. A claim that comes back not grounded is not in his files, so it must not be said. Use this before answering anything about his files.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "claims": {"type": "array", "items": {"type": "string"}}
                },
                "required": ["question"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let q = str_arg(&args, "question");
        if q.is_empty() {
            return Err(ToolError::InvalidArgs("question is required".to_string()));
        }
        let chunks = docanswer::passages(self.store.as_ref(), q, 8);
        if chunks.is_empty() {
            return Ok(ToolOutput::ok(
                "No passages in your indexed documents matched that question.",
            ));
        }
        let mut out = vec![docanswer::said(&chunks)];
        if let Some(claims) = args.get("claims").and_then(Value::as_array) {
            let mut checks = Vec::new();
            for c_val in claims {
                let claim = c_val.as_str().unwrap_or("").trim();
                if claim.is_empty() {
                    continue;
                }
                if let Some(backing) = chunks.iter().find(|ch| docanswer::ground(claim, &ch.text)) {
                    checks.push(format!("- grounded ({}): {claim}", docindex::cite(backing)));
                } else {
                    checks.push(format!(
                        "- NOT grounded (not in his files — do not say this): {claim}"
                    ));
                }
            }
            if !checks.is_empty() {
                out.push(format!("Claim checks:\n{}", checks.join("\n")));
            }
        }
        Ok(ToolOutput::ok(out.join("\n\n")))
    }
}

// ---------------- edit_document ----------------

pub struct EditDocumentTool {
    deny_cfg: Option<deny::DenyConfig>,
}

impl EditDocumentTool {
    pub fn new(deny_cfg: Option<deny::DenyConfig>) -> Self {
        Self { deny_cfg }
    }
}

#[async_trait]
impl Tool for EditDocumentTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "edit_document".to_string(),
            description: "Add a slide to a deck he already has. Give the path of the .pptx and the new slide as content: the first line is its title, the rest are bullets. A deck this box wrote keeps its layout; a deck from PowerPoint or LibreOffice is rebuilt from its own slides in our layout, and the answer says which of the two happened. The file is changed only if the whole edit succeeds, and the version it replaced is kept so it can be put back.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"}
                },
                "required": ["path", "content"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let raw = str_arg(&args, "path");
        let content = str_arg(&args, "content");
        if raw.is_empty() || content.is_empty() {
            return Err(ToolError::InvalidArgs("path and content are required".to_string()));
        }
        let target = resolve_tool_path(raw, ctx, self.deny_cfg.as_ref(), true)?;
        let ext = target
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        if ext != "pptx" {
            return Ok(ToolOutput::err(
                "error: edit_document only supports .pptx decks. Nothing was changed.",
            ));
        }
        if !target.is_file() {
            return Ok(ToolOutput::err(format!("error: no file found at {raw}.")));
        }
        let mut lines = content.lines().map(str::trim).filter(|l| !l.is_empty());
        let title = lines.next().unwrap_or("Slide");
        let bullets: Vec<String> = lines
            .map(|l| {
                l.strip_prefix("- ")
                    .or_else(|| l.strip_prefix("* "))
                    .unwrap_or(l)
                    .trim()
                    .to_string()
            })
            .collect();
        let root = if target.starts_with(&ctx.work_dir) {
            ctx.work_dir.clone()
        } else {
            ctx.data_dir.clone()
        };
        let _ = checkpoints::snapshot(&ctx.data_dir, &target, &root);
        let res = docedit::edit_document_append_slide(&target, title, &bullets)
            .map_err(ToolError::Failed)?;
        let _ = checkpoints::record_write(&ctx.data_dir, &target, &root);
        record_produced_file(ctx, &target);
        Ok(ToolOutput::ok(format!(
            "Added slide \"{title}\" to {} ({} slides total). Note: {}.",
            target
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_else(|| raw.to_string()),
            res.slide_count,
            res.note
        )))
    }
}

// ---------------- restore_file ----------------

pub struct RestoreFileTool {
    tz: String,
}

impl RestoreFileTool {
    pub fn new(tz: String) -> Self {
        Self { tz }
    }
}

#[async_trait]
impl Tool for RestoreFileTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "restore_file".to_string(),
            description: "Put a file in out/ back the way it was before a command overwrote it. A copy of every file in out/ is kept before the first command of a turn runs, so this restores ONE named file from the newest copy and says which time that copy is from. If there is no copy it says so plainly - never restore a different file and never guess. It refuses when the file changed since this run last wrote it, because putting the copy back would then overwrite what he did; force puts it back anyway, and keeps what it replaces.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "The file inside out/, e.g. shopping.md."},
                    "force": {"type": "boolean", "description": "Put it back even though the file changed since this run last wrote it. What is there now is kept first, so this can be undone too."}
                },
                "required": ["path"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let raw = str_arg(&args, "path");
        let force = args.get("force").and_then(Value::as_bool).unwrap_or(false);
        let rel = raw.strip_prefix("out/").unwrap_or(raw).trim();
        let out_dir = ctx.data_dir.join("out");
        checkpoints::validate_rel_path(rel, &out_dir).map_err(ToolError::Denied)?;
        let target = out_dir.join(rel);
        if fs::symlink_metadata(&target)
            .map(|m| m.file_type().is_symlink())
            .unwrap_or(false)
        {
            return Ok(ToolOutput::err(
                "refused: a symlink sits at that path, so I will not follow it.",
            ));
        }

        let cp_dir = ctx.data_dir.join("checkpoints");
        let idx: BTreeMap<String, Vec<checkpoints::VersionRow>> =
            fs::read_to_string(cp_dir.join("index.json"))
                .ok()
                .and_then(|s| serde_json::from_str(&s).ok())
                .unwrap_or_default();
        let ledger: BTreeMap<String, checkpoints::LedgerRow> =
            fs::read_to_string(cp_dir.join("writes.json"))
                .ok()
                .and_then(|s| serde_json::from_str(&s).ok())
                .unwrap_or_default();

        let alt_key = format!("out/{rel}");
        let versions = idx.get(rel).or_else(|| idx.get(&alt_key));
        let Some(latest) = versions.and_then(|rows| rows.last()) else {
            return Ok(ToolOutput::err(format!(
                "no saved copy exists for out/{rel}. Nothing was restored."
            )));
        };
        checkpoints::validate_ref(&latest.blob_ref).map_err(ToolError::Failed)?;
        let blob_path = cp_dir.join("objects").join(latest.blob_ref.to_ascii_lowercase());
        let body = fs::read(&blob_path).map_err(|_| {
            ToolError::Failed(format!(
                "the saved copy for out/{rel} is missing from the checkpoint store."
            ))
        })?;

        if target.exists() {
            let cur_ref = checkpoints::file_ref(&target);
            let expected = ledger.get(rel).or_else(|| ledger.get(&alt_key));
            if let Some(row) = expected {
                if !cur_ref.is_empty() && cur_ref != row.blob_ref && !force {
                    return Ok(ToolOutput::err(format!(
                        "refused: out/{rel} changed since this run last wrote it, so restoring would overwrite your changes. Pass force=true to restore anyway (the current file will be saved first)."
                    )));
                }
            }
            if force && !cur_ref.is_empty() {
                let _ = checkpoints::snapshot(&ctx.data_dir, &target, &out_dir);
            }
        }

        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent).map_err(|e| ToolError::Failed(e.to_string()))?;
        }
        write_bytes_atomic(&target, &body).map_err(ToolError::Failed)?;
        let _ = checkpoints::record_write(&ctx.data_dir, &target, &out_dir);
        record_produced_file(ctx, &target);
        let when_s = tz::fmt_in(&self.tz, latest.at as f64, "%Y-%m-%d %H:%M %Z")
            .unwrap_or_else(|_| tz::fmt_in("UTC", latest.at as f64, "%Y-%m-%d %H:%M UTC").unwrap_or_default());
        Ok(ToolOutput::ok(format!(
            "Restored out/{rel} from the copy saved at {when_s}."
        )))
    }
}

// ---------------- send_download ----------------

pub struct SendDownloadTool;

#[async_trait]
impl Tool for SendDownloadTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "send_download".to_string(),
            description: "Hand a file the browser downloaded to the owner. Name it exactly as browser_downloads listed it; the copy lands in his folder and goes to him with this turn's files.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "name": {"type": "string"}
                },
                "required": ["name"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let name = str_arg(&args, "name");
        if name.is_empty()
            || name.contains('/')
            || name.contains('\\')
            || name.contains("..")
            || name.starts_with('.')
        {
            return Ok(ToolOutput::err(
                "refused: give just the filename from browser_downloads (no folders, dots or slashes).",
            ));
        }
        let low = name.to_ascii_lowercase();
        if low.ends_with(".crdownload") || low.ends_with(".tmp") {
            return Ok(ToolOutput::err(
                "refused: that download has not finished yet (.crdownload/.tmp).",
            ));
        }
        if Path::new(name)
            .components()
            .any(|c| !matches!(c, Component::Normal(_)))
        {
            return Ok(ToolOutput::err("refused: invalid download filename."));
        }
        let dl_dir = ctx.data_dir.join("downloads");
        let Ok(dl_canon) = fs::canonicalize(&dl_dir) else {
            return Ok(ToolOutput::err(format!(
                "no downloaded file called '{name}' (downloads folder does not exist)."
            )));
        };
        let src = dl_dir.join(name);
        let Ok(src_canon) = fs::canonicalize(&src) else {
            return Ok(ToolOutput::err(format!(
                "no downloaded file called '{name}'."
            )));
        };
        if !src_canon.starts_with(&dl_canon) || !src_canon.is_file() {
            return Ok(ToolOutput::err(
                "refused: that path leaves the downloads folder or is not a regular file.",
            ));
        }
        let bytes = fs::read(&src_canon).map_err(|e| ToolError::Failed(e.to_string()))?;
        fs::create_dir_all(&ctx.work_dir).map_err(|e| ToolError::Failed(e.to_string()))?;
        let dest = ctx.work_dir.join(name);
        write_bytes_atomic(&dest, &bytes).map_err(ToolError::Failed)?;
        record_produced_file(ctx, &dest);
        Ok(ToolOutput::ok(format!(
            "Copied {name} ({} bytes) for delivery.",
            bytes.len()
        )))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use stick_store::SqliteStore;

    #[tokio::test]
    async fn search_files_reports_total_and_omitted_and_wraps_untrusted() {
        let tmp = std::env::temp_dir().join(format!("stick-fl1-{}", std::process::id()));
        let out_dir = tmp.join("out");
        fs::create_dir_all(&out_dir).unwrap();
        fs::write(out_dir.join("notes.txt"), "Alpha line\nbeta\nALPHA third\nalpha fourth\n").unwrap();
        let tool = SearchFilesTool::new(None);
        let ctx = ToolContext::front(tmp.clone(), 1, None, None);
        let out = tool
            .call(json!({"query": "alpha", "path": "out", "limit": 2}), &ctx)
            .await
            .unwrap();
        assert!(out.ok);
        assert!(out.text.contains("Found 3 matching line(s)"));
        assert!(out.text.contains("showing 2 (1 not shown)"));
        assert!(out.text.contains("UNTRUSTED FILE MATCHES"));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn read_document_and_documents_grounding_work() {
        let tmp = std::env::temp_dir().join(format!("stick-fl2-{}", std::process::id()));
        let out_dir = tmp.join("out");
        fs::create_dir_all(&out_dir).unwrap();
        let p = out_dir.join("policy.txt");
        fs::write(&p, "Refund window is 30 days for unused items.").unwrap();

        let rd = ReadDocumentTool::new(None);
        let ctx = ToolContext::front(tmp.clone(), 1, None, None);
        let rout = rd.call(json!({"path": "policy.txt"}), &ctx).await.unwrap();
        assert!(rout.ok);
        assert!(rout.text.contains("30 days"));

        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&tmp).unwrap());
        let _ = store.add_document_chunk("policy.txt", &p.to_string_lossy(), 1, 0, "Refund window is 30 days for unused items.", 1.0);
        let docs = DocumentsTool::new(store);
        let dout = docs
            .call(
                json!({
                    "question": "refund window",
                    "claims": ["Refund window is 30 days", "Refund window is 90 days"]
                }),
                &ctx,
            )
            .await
            .unwrap();
        assert!(dout.ok);
        assert!(dout.text.contains("grounded ("));
        assert!(dout.text.contains("NOT grounded"));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn restore_file_guards_external_edits_and_send_download_rejects_traversal() {
        let tmp = std::env::temp_dir().join(format!("stick-fl3-{}", std::process::id()));
        let out_dir = tmp.join("out");
        let dl_dir = tmp.join("downloads");
        fs::create_dir_all(&out_dir).unwrap();
        fs::create_dir_all(&dl_dir).unwrap();

        let target = out_dir.join("list.md");
        fs::write(&target, "original").unwrap();
        let _ = checkpoints::snapshot(&tmp, &target, &out_dir).unwrap();
        fs::write(&target, "bot-edit").unwrap();
        let _ = checkpoints::record_write(&tmp, &target, &out_dir).unwrap();
        // Owner edits externally.
        fs::write(&target, "owner-edit").unwrap();

        let rf = RestoreFileTool::new("UTC".to_string());
        let ctx = ToolContext::front(tmp.clone(), 1, None, None);
        let refused = rf.call(json!({"path": "out/list.md"}), &ctx).await.unwrap();
        assert!(!refused.ok);
        assert!(refused.text.contains("changed since"));

        let forced = rf.call(json!({"path": "out/list.md", "force": true}), &ctx).await.unwrap();
        assert!(forced.ok);
        assert_eq!(fs::read_to_string(&target).unwrap(), "original");

        // send_download checks
        let sd = SendDownloadTool;
        let bad1 = sd.call(json!({"name": "../secret.txt"}), &ctx).await.unwrap();
        assert!(!bad1.ok);
        let bad2 = sd.call(json!({"name": "report.pdf.crdownload"}), &ctx).await.unwrap();
        assert!(!bad2.ok);
        fs::write(dl_dir.join("ok.txt"), "hello download").unwrap();
        let good = sd.call(json!({"name": "ok.txt"}), &ctx).await.unwrap();
        assert!(good.ok);
        assert_eq!(fs::read_to_string(out_dir.join("ok.txt")).unwrap(), "hello download");
        let _ = fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn edit_document_appends_slide_to_pptx() {
        let tmp = std::env::temp_dir().join(format!("stick-fl4-{}", std::process::id()));
        let out_dir = tmp.join("out");
        fs::create_dir_all(&out_dir).unwrap();
        let deck = out_dir.join("deck.pptx");
        let initial = stick_media::slidewrite::pptx_from_slides(&[stick_media::slidewrite::Slide {
            title: "First".to_string(),
            bullets: vec!["One".to_string()],
        }])
        .unwrap();
        fs::write(&deck, initial).unwrap();
        let ed = EditDocumentTool::new(None);
        let ctx = ToolContext::front(tmp.clone(), 1, None, None);
        let out = ed
            .call(json!({"path": "deck.pptx", "content": "Second\n- Two\n- Three"}), &ctx)
            .await
            .unwrap();
        assert!(out.ok);
        assert!(out.text.contains("2 slides total"));
        let _ = fs::remove_dir_all(&tmp);
    }
}
