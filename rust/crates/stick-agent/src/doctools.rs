//! The file-writing tools: PDF, spreadsheet, slides and a voice note
//! (Python `tools.py`). Each writes into the job's own folder and records the
//! file; delivery sends what was recorded.

use crate::tools::record_produced_file;
use async_trait::async_trait;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use stick_core::{AccessMode, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_media::{docgen, photo_pdf, sheetwrite, slidewrite, tts};

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Pdf,
    Sheet,
    Slides,
    Speak,
}

pub struct DocTool {
    kind: Kind,
    speech: tts::TtsConfig,
}

impl DocTool {
    /// The writers, plus `speak` when a speech endpoint and key are set.
    pub fn all(speech: tts::TtsConfig) -> Vec<std::sync::Arc<dyn Tool>> {
        let voiced = !speech.base_url.trim().is_empty() && !speech.api_key.trim().is_empty();
        [Kind::Pdf, Kind::Sheet, Kind::Slides, Kind::Speak]
            .into_iter()
            .filter(|k| *k != Kind::Speak || voiced)
            .map(|kind| {
                std::sync::Arc::new(DocTool { kind, speech: speech.clone() })
                    as std::sync::Arc<dyn Tool>
            })
            .collect()
    }
}

fn str_arg<'a>(args: &'a Value, key: &str) -> &'a str {
    args.get(key).and_then(Value::as_str).unwrap_or("").trim()
}

/// A name inside the job folder, from the given filename or else the title.
fn target(ctx: &ToolContext, args: &Value, ext: &str) -> Result<PathBuf, ToolError> {
    let given = str_arg(args, "filename");
    let stem = if given.is_empty() { str_arg(args, "title") } else { given };
    let stem = Path::new(stem)
        .file_stem()
        .map(|s| s.to_string_lossy().into_owned())
        .unwrap_or_default();
    let mut stem = photo_pdf::slug(&stem);
    if stem.is_empty() {
        stem = "document".to_string();
    }
    std::fs::create_dir_all(&ctx.work_dir).map_err(|e| ToolError::Failed(e.to_string()))?;
    Ok(ctx.work_dir.join(format!("{stem}.{ext}")))
}

fn cell(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        other => other.to_string(),
    }
}

#[async_trait]
impl Tool for DocTool {
    fn spec(&self) -> ToolSpec {
        let (name, description, parameters) = match self.kind {
            Kind::Pdf => (
                "pdf",
                "Write a PDF and hand it over. The body uses ## headings, - bullets and pipe tables. \
                 kind is 'prose' or 'table'. Sources are real URLs.",
                json!({"type": "object", "properties": {
                    "title": {"type": "string"}, "body": {"type": "string"},
                    "kind": {"type": "string", "enum": ["table", "prose"]},
                    "sources": {"type": "array", "items": {"type": "string"}},
                    "filename": {"type": "string"}}, "required": ["title", "body"]}),
            ),
            Kind::Sheet => (
                "spreadsheet",
                "Write a spreadsheet file (.xlsx) and hand it over: rows is a list of rows, each a \
                 list of cells, and the first row is the header.",
                json!({"type": "object", "properties": {
                    "title": {"type": "string"},
                    "rows": {"type": "array", "items": {"type": "array"}},
                    "filename": {"type": "string"}}, "required": ["rows"]}),
            ),
            Kind::Slides => (
                "slides",
                "Write a presentation (.pptx) and hand it over: content has one slide per block, \
                 blocks separated by a line of three dashes; a block's first line is its title.",
                json!({"type": "object", "properties": {
                    "title": {"type": "string"}, "content": {"type": "string"},
                    "filename": {"type": "string"}}, "required": ["title", "content"]}),
            ),
            Kind::Speak => (
                "speak",
                "Say words as a voice note. Only when the owner's own message asks for voice.",
                json!({"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}),
            ),
        };
        ToolSpec {
            name: name.to_string(),
            description: description.to_string(),
            parameters,
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let invalid = |m: &str| ToolError::InvalidArgs(m.to_string());
        let path = match self.kind {
            Kind::Pdf => {
                let (title, body) = (str_arg(&args, "title"), str_arg(&args, "body"));
                if body.is_empty() {
                    return Err(invalid("body is required"));
                }
                let sources: Vec<String> = args
                    .get("sources")
                    .and_then(Value::as_array)
                    .map(|a| a.iter().map(cell).collect())
                    .unwrap_or_default();
                let kind = if str_arg(&args, "kind") == "table" { "table" } else { "prose" };
                let path = target(ctx, &args, "pdf")?;
                docgen::write_pdf(&path, title, body, kind, &sources).map_err(ToolError::Failed)?;
                path
            }
            Kind::Sheet => {
                let rows: Vec<Vec<String>> = args
                    .get("rows")
                    .and_then(Value::as_array)
                    .map(|rows| {
                        rows.iter()
                            .filter_map(Value::as_array)
                            .map(|r| r.iter().map(cell).collect())
                            .collect()
                    })
                    .unwrap_or_default();
                if rows.is_empty() {
                    return Err(invalid("rows must be a list of lists"));
                }
                let path = target(ctx, &args, "xlsx")?;
                let title = str_arg(&args, "title");
                let sheet = if title.is_empty() { "Sheet1" } else { title };
                sheetwrite::write_xlsx(&path, sheet, &rows).map_err(ToolError::Failed)?;
                path
            }
            Kind::Slides => {
                let slides = slidewrite::slides_from_text(str_arg(&args, "content"));
                if slides.is_empty() {
                    return Err(invalid("content is required"));
                }
                let path = target(ctx, &args, "pptx")?;
                slidewrite::write_pptx(&path, &slides).map_err(ToolError::Failed)?;
                path
            }
            Kind::Speak => {
                let audio = tts::synthesize(
                    &self.speech,
                    &tts::ReqwestTtsTransport::new(),
                    str_arg(&args, "text"),
                    "alloy",
                )
                .await
                .map_err(ToolError::Failed)?;
                std::fs::create_dir_all(&ctx.work_dir)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                let path = ctx.work_dir.join("voice-note.ogg");
                std::fs::write(&path, audio).map_err(|e| ToolError::Failed(e.to_string()))?;
                path
            }
        };
        record_produced_file(ctx, &path);
        let size = std::fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
        let name = path.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        Ok(ToolOutput::ok(format!(
            "Wrote {name} ({size} bytes). It is sent to the owner with your reply."
        )))
    }
}
