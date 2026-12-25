//! Google Docs wrapper mirroring `backend/stick/gdocs.py`.
//! Renders structured Markdown while keeping leading/trailing spaces OUTSIDE
//! `**` / `*` emphasis markers (so `**Pack **` can never occur).

use crate::google::auth::GoogleAuth;
use regex::Regex;
use serde_json::{json, Value};
use std::sync::OnceLock;
use std::time::Duration;

pub const DEFAULT_BASE_URL: &str = "https://docs.googleapis.com/v1/documents";

pub fn doc_id(input: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"/document/d/([A-Za-z0-9_-]+)").unwrap());
    if let Some(c) = re.captures(input) {
        return c[1].to_string();
    }
    input.trim().to_string()
}

pub fn resolve_link_target(link: &Value) -> Option<String> {
    if let Some(u) = link.get("url").and_then(Value::as_str) {
        if !u.trim().is_empty() {
            return Some(u.trim().to_string());
        }
    }
    if let Some(hid) = link.get("headingId").and_then(Value::as_str) {
        return Some(format!("#{hid}"));
    }
    if let Some(bid) = link.get("bookmarkId").and_then(Value::as_str) {
        return Some(format!("#{bid}"));
    }
    None
}

fn wrap_marker(text: &str, marker: &str) -> String {
    let lead_len = text.len() - text.trim_start().len();
    let trail_start = text.trim_end().len();
    if trail_start <= lead_len {
        return text.to_string();
    }
    let lead = &text[..lead_len];
    let core = &text[lead_len..trail_start];
    let trail = &text[trail_start..];
    format!("{lead}{marker}{core}{marker}{trail}")
}

pub fn render_plain_text(doc: &Value) -> String {
    let mut out = String::new();
    let Some(content) = doc
        .get("body")
        .and_then(|b| b.get("content"))
        .and_then(Value::as_array)
    else {
        return out;
    };
    for elem in content {
        if let Some(para) = elem.get("paragraph") {
            if let Some(runs) = para.get("elements").and_then(Value::as_array) {
                for r in runs {
                    if let Some(t) = r
                        .get("textRun")
                        .and_then(|tr| tr.get("content"))
                        .and_then(Value::as_str)
                    {
                        out.push_str(t);
                    }
                }
            }
        }
    }
    out
}

pub fn render_structure(doc: &Value) -> String {
    let mut lines = Vec::new();
    let Some(content) = doc
        .get("body")
        .and_then(|b| b.get("content"))
        .and_then(Value::as_array)
    else {
        return String::new();
    };
    for elem in content {
        let Some(para) = elem.get("paragraph") else {
            continue;
        };
        let style = para
            .get("paragraphStyle")
            .and_then(|ps| ps.get("namedStyleType"))
            .and_then(Value::as_str)
            .unwrap_or("NORMAL_TEXT");
        let prefix = match style {
            "HEADING_1" => "# ",
            "HEADING_2" => "## ",
            "HEADING_3" => "### ",
            _ if para.get("bullet").is_some() => "- ",
            _ => "",
        };
        let mut line = String::new();
        if let Some(runs) = para.get("elements").and_then(Value::as_array) {
            for r in runs {
                let Some(tr) = r.get("textRun") else {
                    continue;
                };
                let raw = tr.get("content").and_then(Value::as_str).unwrap_or("");
                let txt = raw.trim_end_matches('\n');
                if txt.is_empty() {
                    continue;
                }
                let ts = tr.get("textStyle");
                let bold = ts
                    .and_then(|s| s.get("bold"))
                    .and_then(Value::as_bool)
                    .unwrap_or(false);
                let italic = ts
                    .and_then(|s| s.get("italic"))
                    .and_then(Value::as_bool)
                    .unwrap_or(false);
                let mut seg = txt.to_string();
                if bold {
                    seg = wrap_marker(&seg, "**");
                }
                if italic {
                    seg = wrap_marker(&seg, "*");
                }
                if let Some(target) = ts
                    .and_then(|s| s.get("link"))
                    .and_then(resolve_link_target)
                {
                    seg = format!("[{seg}]({target})");
                }
                line.push_str(&seg);
            }
        }
        if !line.trim().is_empty() {
            lines.push(format!("{prefix}{line}"));
        }
    }
    lines.join("\n")
}

pub async fn docs_read(auth: &GoogleAuth, base_url: &str, id_or_url: &str) -> Result<String, String> {
    let base = base_url.trim_end_matches('/');
    let id = doc_id(id_or_url);
    let (status, doc) = auth
        .call("GET", &format!("{base}/{id}"), None, Duration::from_secs(12))
        .await?;
    if !(200..300).contains(&status) {
        return Err(format!("Docs read failed (HTTP {status})"));
    }
    Ok(render_plain_text(&doc))
}

pub async fn docs_structure(
    auth: &GoogleAuth,
    base_url: &str,
    id_or_url: &str,
) -> Result<String, String> {
    let base = base_url.trim_end_matches('/');
    let id = doc_id(id_or_url);
    let (status, doc) = auth
        .call("GET", &format!("{base}/{id}"), None, Duration::from_secs(12))
        .await?;
    if !(200..300).contains(&status) {
        return Err(format!("Docs read failed (HTTP {status})"));
    }
    Ok(render_structure(&doc))
}

pub async fn docs_create(
    auth: &GoogleAuth,
    base_url: &str,
    title: &str,
    body_text: &str,
) -> Result<String, String> {
    if let Some(why) = auth.write_refusal("create a Google Doc") {
        return Err(why);
    }
    let base = base_url.trim_end_matches('/');
    let (status, created) = auth
        .call(
            "POST",
            base,
            Some(&json!({ "title": title })),
            Duration::from_secs(12),
        )
        .await?;
    if !(200..300).contains(&status) {
        return Err(format!("Docs create failed (HTTP {status})"));
    }
    let id = created
        .get("documentId")
        .and_then(Value::as_str)
        .ok_or_else(|| "Docs create response missing documentId".to_string())?;
    if !body_text.is_empty() {
        let req = json!({
            "requests": [{
                "insertText": {
                    "location": { "index": 1 },
                    "text": body_text
                }
            }]
        });
        let (us, _) = auth
            .call(
                "POST",
                &format!("{base}/{id}:batchUpdate"),
                Some(&req),
                Duration::from_secs(15),
            )
            .await?;
        if !(200..300).contains(&us) {
            return Err(format!("Docs created ({id}), but text insert failed (HTTP {us})"));
        }
    }
    // Read back doc before confirming.
    let (vs, verified) = auth
        .call("GET", &format!("{base}/{id}"), None, Duration::from_secs(12))
        .await?;
    if !(200..300).contains(&vs) {
        return Err(format!("Docs created ({id}), but read-back failed (HTTP {vs})"));
    }
    let read_chars = render_plain_text(&verified).chars().count();
    Ok(format!("Created Google Doc \"{title}\" (id: {id}, {read_chars} chars verified)."))
}
