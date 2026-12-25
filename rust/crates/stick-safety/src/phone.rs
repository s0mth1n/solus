//! Phone risk label tables (the subset `risk.browser_outward` uses).
//! Ported from `backend/stick/phone.py`.

use std::sync::OnceLock;

use regex::Regex;

const ENGLISH: &[(&str, &str)] = &[
    ("send", "send"),
    ("post", "send"),
    ("reply", "send"),
    ("forward", "send"),
    ("pay", "pay"),
    ("donate", "pay"),
    ("transfer", "pay"),
    ("delete", "delete"),
    ("remove", "delete"),
    ("clear all", "delete"),
    ("place order", "order"),
    ("buy now", "order"),
    ("checkout", "order"),
    ("confirm order", "order"),
    ("cancel order", "order"),
    ("refund", "order"),
    ("book now", "order"),
    ("subscribe", "order"),
    ("place your order", "order"),
    ("proceed to pay", "pay"),
    ("complete purchase", "order"),
    ("confirm and pay", "pay"),
    ("confirm purchase", "order"),
    ("pay and confirm", "pay"),
    ("uninstall", "delete"),
    ("install", "install"),
    ("factory data reset", "delete"),
    ("factory reset", "delete"),
    ("erase all data", "delete"),
    ("erase everything", "delete"),
    ("reset phone", "delete"),
    ("reset device", "delete"),
    ("delete account", "delete"),
    ("call now", "call"),
    ("dial now", "call"),
];

const SUBMIT: &[&str] = &["submit", "confirm submit", "apply now", "easy apply", "quick apply"];
const EXACT: &[(&str, &str)] = &[
    ("call", "call"),
    ("dial", "call"),
    ("video call", "call"),
];
const CHINESE: &[(&str, &str)] = &[
    ("支付", "pay"),
    ("付款", "pay"),
    ("转账", "pay"),
    ("删除", "delete"),
    ("下单", "order"),
    ("购买", "order"),
    ("结算", "order"),
    ("退款", "order"),
    ("发送", "send"),
    ("发布", "send"),
    ("转发", "send"),
    ("提交订单", "order"),
];
const STATUS_AFTER: &[&str] = &["成功", "记录", "方式", "列表", "中心"];
const RES_WORDS: &[(&str, &str)] = &[
    ("send", "send"),
    ("reply", "send"),
    ("pay", "pay"),
    ("delete", "delete"),
    ("remove", "delete"),
    ("checkout", "order"),
];

fn ws_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\s+").unwrap())
}
fn camel_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"([a-z])([A-Z])").unwrap())
}
fn sep_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[_\-.\s]+").unwrap())
}

/// Return `(action, matched)` when a button label or resource id looks like a
/// send / pay / order / delete / submit control, else `None`.
pub fn classify_label(label: &str, resource_id: &str) -> Option<(String, String)> {
    let collapsed = ws_re().replace_all(label.trim(), " ").to_lowercase();
    let name = collapsed.trim_end_matches(['.', '!', ':', ';']);
    if !name.is_empty() {
        if SUBMIT.contains(&name) {
            return Some(("submit".to_string(), name.to_string()));
        }
        if let Some((_, act)) = EXACT.iter().find(|(w, _)| *w == name) {
            return Some((act.to_string(), name.to_string()));
        }
        for (word, act) in ENGLISH {
            if name == *word || name.starts_with(&format!("{} ", word)) {
                return Some((act.to_string(), word.to_string()));
            }
        }
        let chars: Vec<char> = name.chars().collect();
        for (word, act) in CHINESE {
            let wchars: Vec<char> = word.chars().collect();
            if chars.len() > 12 {
                continue;
            }
            let found = chars
                .windows(wchars.len())
                .position(|w| w == wchars.as_slice());
            let Some(i) = found else { continue };
            if i > 0 && matches!(chars[i - 1], '待' | '已') {
                continue;
            }
            let after: String = chars[i + wchars.len()..].iter().collect();
            if STATUS_AFTER.iter().any(|s| after.starts_with(s)) {
                continue;
            }
            return Some((act.to_string(), word.to_string()));
        }
    }
    if !resource_id.is_empty() {
        let rid = resource_id.rsplit('/').next().unwrap_or(resource_id);
        let rid = camel_re().replace_all(rid, "${1}_${2}").to_lowercase();
        for w in sep_re().split(&rid) {
            if let Some((_, act)) = RES_WORDS.iter().find(|(k, _)| *k == w) {
                return Some((act.to_string(), w.to_string()));
            }
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn label_classification() {
        assert_eq!(
            classify_label("Send message", ""),
            Some(("send".into(), "send".into()))
        );
        assert_eq!(
            classify_label("submit", ""),
            Some(("submit".into(), "submit".into()))
        );
        assert_eq!(
            classify_label("", "btn/sendMessage"),
            Some(("send".into(), "send".into()))
        );
        assert_eq!(classify_label("Call history", ""), None);
        assert_eq!(classify_label("", "loginButton"), None);
    }
}
