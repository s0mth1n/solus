//! JavaScript snippets for browser form interaction, navigation, and waiting.
//! Mirrors `backend/stick/browser_ops.py`. `fill_js` re-asserts `location.origin`
//! inside the page before typing so redirects can never exfiltrate credentials.

use serde_json::json;

fn js_str(s: &str) -> String {
    json!(s).to_string()
}

pub fn fill_js(selector: &str, value: &str, expected_origin: Option<&str>) -> String {
    let sel = js_str(selector);
    let val = js_str(value);
    let guard = match expected_origin {
        Some(orig) if !orig.trim().is_empty() => format!(
            "if (location.origin !== {}) return 'origin_mismatch';\n",
            js_str(orig.trim().trim_end_matches('/'))
        ),
        _ => String::new(),
    };
    format!(
        "(() => {{\n\
         {guard}\
         const el = document.querySelector({sel});\n\
         if (!el) return 'not_found';\n\
         el.focus();\n\
         el.value = {val};\n\
         el.dispatchEvent(new Event('input', {{ bubbles: true }}));\n\
         el.dispatchEvent(new Event('change', {{ bubbles: true }}));\n\
         return 'ok';\n\
         }})()"
    )
}

pub fn wait_js(selector: &str) -> String {
    format!("Boolean(document.querySelector({}))", js_str(selector))
}

pub fn press_js(key: &str) -> String {
    let k = js_str(key);
    format!(
        "(() => {{\n\
         const el = document.activeElement || document.body;\n\
         el.dispatchEvent(new KeyboardEvent('keydown', {{ key: {k}, bubbles: true }}));\n\
         el.dispatchEvent(new KeyboardEvent('keyup', {{ key: {k}, bubbles: true }}));\n\
         return true;\n\
         }})()"
    )
}

pub fn scroll_js(delta_y: i32) -> String {
    format!("window.scrollBy(0, {delta_y}); return window.scrollY;")
}

pub fn click_label_js(label: &str) -> String {
    let target = js_str(&label.trim().to_ascii_lowercase());
    format!(
        "(() => {{\n\
         const want = {target};\n\
         const els = document.querySelectorAll('a, button, [role=\"button\"], input[type=\"submit\"]');\n\
         for (const el of els) {{\n\
           const txt = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().toLowerCase();\n\
           if (txt === want || txt.includes(want)) {{ el.click(); return true; }}\n\
         }}\n\
         return false;\n\
         }})()"
    )
}

pub fn click_any_js(labels: &[&str]) -> String {
    let arr = json!(labels
        .iter()
        .map(|s| s.trim().to_ascii_lowercase())
        .collect::<Vec<_>>());
    format!(
        "(() => {{\n\
         const wants = {arr};\n\
         const els = document.querySelectorAll('a, button, [role=\"button\"], input[type=\"submit\"]');\n\
         for (const el of els) {{\n\
           const txt = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().toLowerCase();\n\
           if (wants.some(w => txt === w || txt.includes(w))) {{ el.click(); return txt; }}\n\
         }}\n\
         return '';\n\
         }})()"
    )
}

pub fn dismiss_js() -> String {
    click_any_js(&[
        "accept all",
        "accept",
        "agree",
        "got it",
        "dismiss",
        "close",
        "not now",
    ])
}

pub fn state_js() -> &'static str {
    "({ url: location.href, title: document.title, ready: document.readyState })"
}
