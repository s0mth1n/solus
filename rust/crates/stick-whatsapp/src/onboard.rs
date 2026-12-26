//! WhatsApp onboarding checks and chat prompt flow, ported from
//! `backend/stick/waonboard.py`.

use serde_json::{Map, Value};
use stick_safety::crypto::random_urlsafe;

pub const STEPS: &[&str] = &["phone_number_id", "access_token", "app_secret", "numbers"];

pub const FOLLOW_UP: &str = "Two things this cannot do from here, and Meta's dashboard is where they happen: point the webhook at this box (the URL is your TLS proxy plus /webhook, and the verify token above is what Meta echoes back), and subscribe the app to the messages field. Until both are done the box is up and the webhook refuses every POST, which is the safe way round.";

const FOREIGN: &[(&[&str], &str)] = &[
    (&["sk-"], "That is an OpenAI key, not a Meta WhatsApp access token."),
    (
        &["xoxb-", "xoxp-"],
        "That is a Slack token, not a Meta WhatsApp access token.",
    ),
    (
        &["ghp_", "gho_"],
        "That is a GitHub token, not a Meta WhatsApp access token.",
    ),
];

pub fn validate_phone_number_id(value: &str) -> Result<(), &'static str> {
    let s = value.trim();
    if s.is_empty() {
        return Err("The Phone Number ID is required.");
    }
    if !s.bytes().all(|b| b.is_ascii_digit()) {
        return Err("The Phone Number ID is numeric: no '+', no spaces, no dashes.");
    }
    if (10..=12).contains(&s.len()) {
        return Err("That looks like the phone number itself. I need the Phone Number ID instead: Meta's own id for the number, 13 to 18 digits, on the API Setup page just below the 'From' dropdown.");
    }
    if s.len() < 13 {
        return Err("That looks too short for a Phone Number ID (13-18 digits).");
    }
    if s.len() > 20 {
        return Err("That looks too long for a Phone Number ID (13-18 digits).");
    }
    Ok(())
}

pub fn validate_access_token(value: &str) -> Result<(), String> {
    let s = value.trim();
    if s.is_empty() {
        return Err("The access token is required.".to_string());
    }
    for (prefixes, reason) in FOREIGN {
        if prefixes.iter().any(|p| s.starts_with(p)) {
            return Err((*reason).to_string());
        }
    }
    if !s.starts_with("EAA") {
        return Err("Meta WhatsApp access tokens start with EAA. Check you copied the one from API Setup, not some other key.".to_string());
    }
    let len = s.chars().count();
    if len < 100 {
        return Err(format!("That token looks too short ({len} characters)."));
    }
    Ok(())
}

pub fn validate_app_secret(value: &str) -> Result<(), String> {
    let s = value.trim();
    if s.is_empty() {
        return Err("The app secret is required.".to_string());
    }
    if !s.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("The app secret is hex: digits and the letters a to f only. It is the 'App secret' on Settings, Basic, not another token.".to_string());
    }
    if s.len() != 32 {
        return Err(format!(
            "The app secret is exactly 32 hex characters (that is {}).",
            s.len()
        ));
    }
    Ok(())
}

/// Strip '+', spaces, and dashes from each comma-separated number.
pub fn normalise_numbers(value: &str) -> String {
    value
        .split(',')
        .map(|part| {
            part.chars()
                .filter(|c| !c.is_whitespace() && *c != '-' && *c != '+')
                .collect::<String>()
        })
        .filter(|p| !p.is_empty())
        .collect::<Vec<_>>()
        .join(",")
}

pub fn new_verify_token() -> Result<String, std::io::Error> {
    random_urlsafe(32)
}

fn non_empty<'a>(st: &'a Map<String, Value>, key: &str) -> bool {
    st.get(key)
        .and_then(Value::as_str)
        .map(|s| !s.is_empty())
        .unwrap_or(false)
}

/// Return the next onboarding question, or `""` once all fields are collected.
pub fn question(st: &Map<String, Value>) -> String {
    if !non_empty(st, "wa_phone_number_id") {
        return "WhatsApp needs three values from Meta. First the Phone Number ID: on the API Setup page, under the 'From' dropdown. It is the id, 13 to 18 digits, not the phone number.".to_string();
    }
    if !non_empty(st, "wa_access_token") {
        return "Now the access token. Meta's start with EAA. A temporary one from API Setup lasts a day; a System User token does not expire.".to_string();
    }
    if !non_empty(st, "wa_app_secret") {
        return "Now the app secret: Settings, Basic, 'App secret'. 32 hex characters. Without it the webhook refuses every message, so I will not turn the channel on without it.".to_string();
    }
    if !non_empty(st, "wa_numbers") {
        return "Which numbers may talk to it? Send them with the country code, comma separated. I will strip the '+', spaces and dashes.".to_string();
    }
    String::new()
}

/// Consume one owner answer. Mutates `st` in place and returns `(reply, done)`.
pub fn take(st: &mut Map<String, Value>, text: &str) -> (String, bool) {
    let t = text.trim();
    if !non_empty(st, "wa_phone_number_id") {
        if let Err(why) = validate_phone_number_id(t) {
            return (why.to_string(), false);
        }
        st.insert("wa_phone_number_id".to_string(), Value::String(t.to_string()));
        return (question(st), false);
    }
    if !non_empty(st, "wa_access_token") {
        if let Err(why) = validate_access_token(t) {
            return (why, false);
        }
        st.insert("wa_access_token".to_string(), Value::String(t.to_string()));
        return (question(st), false);
    }
    if !non_empty(st, "wa_app_secret") {
        if let Err(why) = validate_app_secret(t) {
            return (why, false);
        }
        st.insert("wa_app_secret".to_string(), Value::String(t.to_string()));
        return (question(st), false);
    }
    if !non_empty(st, "wa_numbers") {
        let nums = normalise_numbers(t);
        if nums.is_empty() {
            return (
                "I need at least one number with its country code, or the channel stays off."
                    .to_string(),
                false,
            );
        }
        let vt = match new_verify_token() {
            Ok(v) => v,
            Err(e) => {
                return (
                    format!("Could not generate a webhook verify token: {e}"),
                    false,
                );
            }
        };
        st.insert("wa_numbers".to_string(), Value::String(nums));
        st.insert("wa_verify_token".to_string(), Value::String(vt.clone()));
        return (
            format!(
                "Saved. The webhook verify token is {vt} - copy it now, into Meta's webhook dialog, because I will not print it again.\n\n{FOLLOW_UP}"
            ),
            true,
        );
    }
    (String::new(), true)
}

/// Extract the fields formatted for `data/messaging.json`.
pub fn fields(st: &Map<String, Value>) -> Map<String, Value> {
    let get = |k: &str| {
        Value::String(
            st.get(k)
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string(),
        )
    };
    let mut out = Map::new();
    out.insert("phone_number_id".to_string(), get("wa_phone_number_id"));
    out.insert("access_token".to_string(), get("wa_access_token"));
    out.insert("app_secret".to_string(), get("wa_app_secret"));
    out.insert("verify_token".to_string(), get("wa_verify_token"));
    out.insert("allowed_numbers".to_string(), get("wa_numbers"));
    out
}
