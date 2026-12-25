//! Accessibility tree helpers mirroring `backend/stick/browser_ax.py`.
//! Uses `backendDOMNodeId`, formats clean element listings, and reports
//! occlusion honestly without ever printing unlisted node IDs.

use serde_json::Value;

pub const PROBE_JS: &str = "(() => document.querySelectorAll('a,button,input,select,textarea,[role]').length)()";
pub const VISIBLE_JS: &str = "(() => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; })()";
pub const POINT_JS: &str = "(() => { const r = el.getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; })()";
pub const SELECT_JS: &str = "(() => { el.value = val; el.dispatchEvent(new Event('change', {bubbles:true})); return el.value; })()";
pub const DATE_JS: &str = "(() => { el.value = val; el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true})); return el.value; })()";

pub fn norm(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

pub fn fold(s: &str) -> String {
    norm(s).to_ascii_lowercase()
}

pub fn clip(s: &str, max_chars: usize) -> String {
    let n = norm(s);
    if n.chars().count() <= max_chars {
        n
    } else {
        let mut head: String = n.chars().take(max_chars.saturating_sub(3)).collect();
        head.push_str("...");
        head
    }
}

pub fn quote(s: &str) -> String {
    serde_json::json!(s).to_string()
}

pub fn well_formed(node: &Value) -> bool {
    node.get("backendDOMNodeId").and_then(Value::as_i64).is_some()
        && node.get("role").is_some()
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AxElement {
    pub node_id: i64,
    pub role: String,
    pub name: String,
    pub value: String,
}

#[derive(Debug, Clone, Default)]
pub struct AxPage {
    pub url: String,
    pub elements: Vec<AxElement>,
}

impl AxPage {
    pub fn from_cdp_nodes(url: &str, nodes: &[Value]) -> Self {
        let mut elements = Vec::new();
        for n in nodes {
            if !well_formed(n) {
                continue;
            }
            let ignored = n.get("ignored").and_then(Value::as_bool).unwrap_or(false);
            if ignored {
                continue;
            }
            let node_id = n.get("backendDOMNodeId").and_then(Value::as_i64).unwrap_or(0);
            let role = n
                .get("role")
                .and_then(|r| r.get("value"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            if !matches!(
                role.as_str(),
                "button" | "link" | "textbox" | "searchbox" | "combobox" | "checkbox" | "radio" | "option" | "heading"
            ) {
                continue;
            }
            let name = n
                .get("name")
                .and_then(|r| r.get("value"))
                .and_then(Value::as_str)
                .map(|s| clip(s, 80))
                .unwrap_or_default();
            let value = n
                .get("value")
                .and_then(|r| r.get("value"))
                .and_then(Value::as_str)
                .map(|s| clip(s, 60))
                .unwrap_or_default();
            elements.push(AxElement {
                node_id,
                role,
                name,
                value,
            });
        }
        Self {
            url: url.to_string(),
            elements,
        }
    }

    pub fn format(&self) -> String {
        let mut lines = Vec::with_capacity(self.elements.len() + 1);
        lines.push(format!("Page: {}", self.url));
        for el in &self.elements {
            if el.value.is_empty() {
                lines.push(format!("[{}] {} \"{}\"", el.node_id, el.role, el.name));
            } else {
                lines.push(format!(
                    "[{}] {} \"{}\" = \"{}\"",
                    el.node_id, el.role, el.name, el.value
                ));
            }
        }
        lines.join("\n")
    }

    /// Explain why clicking `target_id` was occluded without exposing any
    /// unlisted node ID (privacy/consistency rule from `browser_ax.py`).
    pub fn occlusion_message(&self, target_id: i64, covering_label: &str) -> String {
        let label = clip(covering_label, 60);
        if label.is_empty() {
            format!("Element [{target_id}] is covered by another element on the page.")
        } else {
            format!("Element [{target_id}] is covered by \"{label}\".")
        }
    }
}
