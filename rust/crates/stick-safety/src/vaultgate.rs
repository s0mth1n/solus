//! A saved item used on a site it is not saved for (issue 100, piece 1).
//! Ported from `backend/stick/vaultgate.py`.
//!
//! Nothing returned to the model (errors or tool output) ever carries the
//! approval link, its token, or the secret value.

use std::sync::{Arc, Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

use crate::consent;
use crate::secrets::{self, SecretError};

/// `(text, name, gate_id) -> delivered`
pub type Notifier = Arc<dyn Fn(&str, &str, &str) -> bool + Send + Sync>;

fn notifier_slot() -> &'static Mutex<Option<Notifier>> {
    static N: OnceLock<Mutex<Option<Notifier>>> = OnceLock::new();
    N.get_or_init(|| Mutex::new(None))
}

pub fn set_notifier(notifier: Option<Notifier>) {
    let mut g = notifier_slot().lock().unwrap_or_else(|e| e.into_inner());
    *g = notifier;
}

pub fn digest(name: &str, origin: &str) -> String {
    consent::action_digest(&["vault_use", name, origin])
}

fn norm(origin: &str) -> String {
    origin.trim().trim_end_matches('/').to_lowercase()
}

fn granted_gate(name: &str, origin: &str) -> String {
    for g in secrets::granted_of(name) {
        if g.get("origin").and_then(|v| v.as_str()) == Some(origin) {
            return g
                .get("gate")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
        }
    }
    String::new()
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

pub fn value_for(name: &str, origin: &str) -> Result<String, SecretError> {
    let origin = norm(origin);
    if origin.is_empty() {
        return Err(SecretError(
            "this page has no http(s) origin, so a saved credential cannot be bound to it"
                .to_string(),
        ));
    }
    let miss = match secrets::resolve_origin(name, &origin) {
        Ok(value) => {
            if !secrets::origins_of(name).contains(&origin) {
                consent::note(
                    &granted_gate(name, &origin),
                    "used",
                    "always",
                    &consent::vault_reason(name, &origin, "always"),
                );
            }
            return Ok(value);
        }
        Err(e) => {
            if e.0.starts_with("no secret named ") {
                return Err(e);
            }
            e.0
        }
    };

    if !consent::configured() {
        return Err(SecretError(format!(
            "{miss} Approvals are not set up on this box, so no link to allow it here can be sent, and nothing was typed."
        )));
    }
    let want = digest(name, &origin);
    let gates = consent::gates_for(&want, "approve");

    for g in &gates {
        if !consent::is_vault_use(g) || g.state != consent::APPROVED {
            continue;
        }
        if !matches!(g.choice.as_str(), "once" | "session" | "") {
            continue;
        }
        if consent::consume(
            &g.id,
            &want,
            &consent::vault_reason(name, &origin, "once"),
            "once",
        ) {
            return secrets::approved_value(name);
        }
    }

    let now = now_secs();
    if let Some(first) = gates.first() {
        if consent::is_vault_use(first) && first.state == consent::DENIED && now < first.expires_at
        {
            return Err(SecretError(format!(
                "{miss} The owner denied filling {name} on {origin}, so nothing was typed and no new link was sent. Ask him before trying again."
            )));
        }
    }

    for g in &gates {
        if consent::is_vault_use(g) && g.state == consent::OPEN {
            return Err(SecretError(format!(
                "{miss} A link to allow {name} on {origin} is already waiting for the owner, so nothing was typed. Run the same fill again after he taps Allow."
            )));
        }
    }

    if consent::base_url().is_empty() {
        return Err(SecretError(format!(
            "{miss} No approval link can be sent from this box (public_base_url is empty), so nothing was typed."
        )));
    }
    let notifier = notifier_slot().lock().unwrap_or_else(|e| e.into_inner()).clone();
    let Some(notify) = notifier else {
        return Err(SecretError(format!(
            "{miss} No approval link can be sent from here (nothing is set up to send it to the owner), so nothing was typed."
        )));
    };

    let saved = {
        let origins = secrets::origins_of(name);
        if origins.is_empty() {
            "no site".to_string()
        } else {
            origins.join(", ")
        }
    };
    let kind = secrets::kind_of(name);
    let summary = format!(
        "Fill the saved {kind} {name} on {origin}. It is saved for {saved}, not for {origin}."
    );
    let opened = consent::open_gate(
        "approve",
        &summary,
        &want,
        "",
        "high",
        name,
        &[origin.clone()],
        None,
        false,
    )
    .map_err(|_| {
        SecretError(format!(
            "{miss} The approval link could not be made, so nothing was typed."
        ))
    })?;
    if opened.gate.link.is_empty() {
        consent::expire(&opened.gate.id);
        return Err(SecretError(format!(
            "{miss} No approval link can be sent from this box (public_base_url is empty), so nothing was typed."
        )));
    }
    let mins = (((opened.gate.expires_at - now) / 60.0) as i64).max(1);
    let text = format!(
        "{name} is saved for {saved}, and a fill was asked on {origin}.\n{}\nAllow once lets this one fill through; Always allow adds {origin} to {name} until you revoke it. The link works once and expires in {mins} min. Nothing is typed until you answer.",
        opened.gate.link
    );
    if !notify(&text, name, &opened.gate.id) {
        consent::expire(&opened.gate.id);
        return Err(SecretError(format!(
            "{miss} The link to allow it here could not be sent to the owner, so nothing was sent and nothing was typed."
        )));
    }
    Err(SecretError(format!(
        "{miss} A one-time link to allow it here was sent to the owner; nothing was typed. Run the same fill again after he taps Allow."
    )))
}
