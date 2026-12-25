//! Out-of-band consent: one-time approval, secret-entry, factor-enrolment,
//! and reveal links. Ported from `backend/stick/consent.py` (shaped after
//! zeroclaw's SOP approval plane, Apache-2.0).
//!
//! Only the SHA-256 of a link token is stored in `consent.db` (mode 0600);
//! secret values are never stored here.

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

use regex::Regex;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};

use crate::crypto::{constant_time_eq, hex_encode, random_hex, random_urlsafe, sha256};
use crate::redact::redact;
use crate::secrets;

pub const SOURCES: &[&str] = &[
    "agent",
    "telegram_button",
    "telegram_command",
    "app",
    "link",
    "system",
];
pub const KINDS: &[&str] = &["approve", "secret", "factor_enrol", "reveal"];

pub const OPEN: &str = "open";
pub const APPROVED: &str = "approved";
pub const DENIED: &str = "denied";
pub const EXPIRED: &str = "expired";
pub const USED: &str = "used";

pub const DEFAULT_TTL: u64 = 900;
pub const MAX_TTL: u64 = 86_400;
pub const MAX_SUMMARY: usize = 700;

pub const NAME_RULE: &str = "1-40 chars of letters, digits, dot, dash or underscore, no spaces";

const SCHEMA: &str = r#"
CREATE TABLE IF NOT EXISTS gates (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    card TEXT NOT NULL DEFAULT '',
    digest TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    risk TEXT NOT NULL DEFAULT 'high',
    secret_name TEXT NOT NULL DEFAULT '',
    hosts TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL,
    choice TEXT NOT NULL DEFAULT '',
    principal TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    decided_at REAL,
    needs_factor INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ledger (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    gate_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    principal TEXT NOT NULL DEFAULT '',
    decision TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS gates_state ON gates(state, expires_at);
CREATE INDEX IF NOT EXISTS ledger_gate ON ledger(gate_id);
"#;

pub type FactorVerifier = Arc<dyn Fn(&str) -> (bool, String) + Send + Sync>;

#[derive(Clone, Debug)]
pub struct ConsentError(pub String);

impl std::fmt::Display for ConsentError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for ConsentError {}

#[derive(Clone, Debug)]
pub struct Principal {
    pub source: String,
    pub identity: String,
    pub channel: String,
}

impl Principal {
    pub fn new(source: &str, identity: &str, channel: &str) -> Result<Self, ConsentError> {
        if !SOURCES.contains(&source) {
            return Err(ConsentError(format!("unknown principal source {source:?}")));
        }
        Ok(Self {
            source: source.to_string(),
            identity: identity.chars().take(120).collect(),
            channel: channel.chars().take(60).collect(),
        })
    }

    pub fn agent(name: &str) -> Self {
        Self {
            source: "agent".to_string(),
            identity: name.chars().take(120).collect(),
            channel: if name.is_empty() {
                "agent".to_string()
            } else {
                name.chars().take(60).collect()
            },
        }
    }

    pub fn telegram_button(user: &str) -> Self {
        Self {
            source: "telegram_button".to_string(),
            identity: user.chars().take(120).collect(),
            channel: "telegram".to_string(),
        }
    }

    pub fn telegram_command(user: &str) -> Self {
        Self {
            source: "telegram_command".to_string(),
            identity: user.chars().take(120).collect(),
            channel: "telegram".to_string(),
        }
    }

    pub fn app(client: &str) -> Self {
        Self {
            source: "app".to_string(),
            identity: client.chars().take(120).collect(),
            channel: "app".to_string(),
        }
    }

    pub fn link() -> Self {
        Self {
            source: "link".to_string(),
            identity: String::new(),
            channel: "link".to_string(),
        }
    }

    pub fn system() -> Self {
        Self {
            source: "system".to_string(),
            identity: String::new(),
            channel: "system".to_string(),
        }
    }

    pub fn is_out_of_band(&self) -> bool {
        self.source != "agent"
    }

    pub fn as_json(&self) -> String {
        json!({
            "source": self.source,
            "identity": self.identity,
            "channel": self.channel,
        })
        .to_string()
    }
}

#[derive(Clone, Debug)]
pub struct Gate {
    pub id: String,
    pub kind: String,
    pub card: String,
    pub digest: String,
    pub summary: String,
    pub risk: String,
    pub secret_name: String,
    pub hosts: Vec<String>,
    pub state: String,
    pub choice: String,
    pub principal: Value,
    pub reason: String,
    pub created_at: f64,
    pub expires_at: f64,
    pub decided_at: Option<f64>,
    pub needs_factor: bool,
    pub link: String,
}

#[derive(Clone, Debug)]
pub struct OpenedGate {
    pub gate: Gate,
    pub token: String,
}

#[derive(Clone, Debug)]
pub struct ResolveResult {
    pub outcome: String,
    pub gate: Option<Gate>,
    pub why: String,
    pub granted: Option<bool>,
}

#[derive(Clone, Debug)]
pub struct SecretSubmitResult {
    pub outcome: String,
    pub name: String,
    pub why: String,
    pub gate: Option<Gate>,
}

#[derive(Clone, Debug)]
pub struct RevealResult {
    pub outcome: String,
    pub name: String,
    pub value: Option<String>,
}

#[derive(Clone, Debug)]
pub struct LedgerEntry {
    pub seq: i64,
    pub gate_id: String,
    pub kind: String,
    pub principal: String,
    pub decision: String,
    pub reason: String,
    pub ts: f64,
}

struct ConfigState {
    path: Option<PathBuf>,
    base_url: String,
    ttl: u64,
    ready: bool,
    verifier: Option<FactorVerifier>,
}

impl Default for ConfigState {
    fn default() -> Self {
        Self {
            path: None,
            base_url: String::new(),
            ttl: DEFAULT_TTL,
            ready: false,
            verifier: None,
        }
    }
}

fn state() -> &'static Mutex<ConfigState> {
    static S: OnceLock<Mutex<ConfigState>> = OnceLock::new();
    S.get_or_init(|| Mutex::new(ConfigState::default()))
}

fn name_ok(name: &str) -> bool {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"^[A-Za-z0-9_.-]{1,40}$").unwrap())
        .is_match(name)
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn hash_token(token: &str) -> String {
    hex_encode(&sha256(token.as_bytes()))
}

fn clean_text(text: &str) -> String {
    let collapsed = text.split_whitespace().collect::<Vec<_>>().join(" ");
    let r = redact(&collapsed);
    secrets::scrub(&r)
}

pub fn action_digest(parts: &[&str]) -> String {
    let raw = serde_json::to_string(parts).unwrap_or_else(|_| "[]".to_string());
    hex_encode(&sha256(raw.as_bytes()))
}

pub fn page_path(kind: &str) -> &'static str {
    match kind {
        "secret" => "/s/",
        "factor_enrol" => "/f/",
        "reveal" => "/r/",
        _ => "/c/",
    }
}

pub fn link_for(token: &str, kind: &str) -> String {
    let base = base_url();
    if base.is_empty() || token.is_empty() {
        return String::new();
    }
    format!("{base}{}{token}", page_path(kind))
}

pub fn configure(data_dir: &str, base: &str, ttl: u64) {
    let mut st = state().lock().unwrap_or_else(|e| e.into_inner());
    st.path = if data_dir.trim().is_empty() {
        None
    } else {
        Some(Path::new(data_dir).join("consent.db"))
    };
    st.base_url = base.trim().trim_end_matches('/').to_string();
    st.ttl = ttl.clamp(60, MAX_TTL);
    st.ready = false;
}

pub fn set_factor_verifier(verifier: Option<FactorVerifier>) {
    let mut st = state().lock().unwrap_or_else(|e| e.into_inner());
    st.verifier = verifier;
}

pub fn configured() -> bool {
    state()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .path
        .is_some()
}

pub fn base_url() -> String {
    state()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .base_url
        .clone()
}

fn connect() -> Result<Connection, ConsentError> {
    let (path, already_ready) = {
        let st = state().lock().unwrap_or_else(|e| e.into_inner());
        let p = st
            .path
            .clone()
            .ok_or_else(|| ConsentError("consent is not configured".to_string()))?;
        (p, st.ready)
    };
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            let _ = std::fs::create_dir_all(parent);
        }
    }
    let fresh = !path.exists();
    let conn = Connection::open(&path)
        .map_err(|e| ConsentError(format!("consent db open failed: {e}")))?;
    let _ = conn.busy_timeout(std::time::Duration::from_secs(10));
    #[cfg(unix)]
    if fresh {
        use std::os::unix::fs::PermissionsExt;
        let _ = std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600));
    }
    let _ = fresh;
    let _ = conn.execute_batch("PRAGMA journal_mode=DELETE; PRAGMA synchronous=FULL;");
    if !already_ready {
        conn.execute_batch(SCHEMA)
            .map_err(|e| ConsentError(format!("consent schema failed: {e}")))?;
        let _ = conn.execute(
            "ALTER TABLE gates ADD COLUMN needs_factor INTEGER NOT NULL DEFAULT 0",
            [],
        );
        let mut st = state().lock().unwrap_or_else(|e| e.into_inner());
        st.ready = true;
    }
    Ok(conn)
}

fn write_ledger(
    conn: &Connection,
    gate_id: &str,
    kind: &str,
    principal: &Principal,
    decision: &str,
    reason: &str,
    ts: f64,
) {
    let cleaned: String = clean_text(reason).chars().take(300).collect();
    let _ = conn.execute(
        "INSERT INTO ledger (gate_id, kind, principal, decision, reason, ts) VALUES (?1,?2,?3,?4,?5,?6)",
        params![gate_id, kind, principal.as_json(), decision, cleaned, ts],
    );
}

fn read_gate_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<Gate> {
    let hosts_raw: String = row.get(8)?;
    let principal_raw: String = row.get(11)?;
    let hosts: Vec<String> = serde_json::from_str(&hosts_raw).unwrap_or_default();
    let principal: Value = serde_json::from_str(&principal_raw).unwrap_or_else(|_| json!({}));
    Ok(Gate {
        id: row.get(0)?,
        kind: row.get(2)?,
        card: row.get(3)?,
        digest: row.get(4)?,
        summary: row.get(5)?,
        risk: row.get(6)?,
        secret_name: row.get(7)?,
        hosts,
        state: row.get(9)?,
        choice: row.get(10)?,
        principal,
        reason: row.get(12)?,
        created_at: row.get(13)?,
        expires_at: row.get(14)?,
        decided_at: row.get(15)?,
        needs_factor: row.get::<_, i64>(16)? != 0,
        link: String::new(),
    })
}

const GATE_COLS: &str = "id, token_hash, kind, card, digest, summary, risk, secret_name, hosts, state, choice, principal, reason, created_at, expires_at, decided_at, needs_factor";

fn fetch_by_id(conn: &Connection, gate_id: &str) -> Option<Gate> {
    if gate_id.is_empty() {
        return None;
    }
    let sql = format!("SELECT {GATE_COLS} FROM gates WHERE id=?1");
    conn.query_row(&sql, params![gate_id], read_gate_row)
        .optional()
        .ok()
        .flatten()
}

fn fetch_by_token(conn: &Connection, token: &str) -> Option<Gate> {
    if token.is_empty() || token.len() > 200 {
        return None;
    }
    let sql = format!("SELECT {GATE_COLS} FROM gates WHERE token_hash=?1");
    conn.query_row(&sql, params![hash_token(token)], read_gate_row)
        .optional()
        .ok()
        .flatten()
}

fn expire_gate(conn: &Connection, gate_id: &str, now: f64) -> bool {
    let changed = conn
        .execute(
            "UPDATE gates SET state=?1, decided_at=?2 WHERE id=?3 AND state=?4",
            params![EXPIRED, now, gate_id, OPEN],
        )
        .unwrap_or(0)
        == 1;
    if changed {
        write_ledger(conn, gate_id, "timed_out", &Principal::system(), "", "", now);
    }
    changed
}

pub fn sweep(now: Option<f64>) -> usize {
    let now = now.unwrap_or_else(now_secs);
    let Ok(conn) = connect() else {
        return 0;
    };
    let ids: Vec<String> = conn
        .prepare("SELECT id FROM gates WHERE state=?1 AND expires_at<=?2")
        .ok()
        .and_then(|mut s| {
            s.query_map(params![OPEN, now], |r| r.get::<_, String>(0))
                .ok()
                .map(|rows| rows.filter_map(Result::ok).collect())
        })
        .unwrap_or_default();
    ids.into_iter().filter(|id| expire_gate(&conn, id, now)).count()
}

#[allow(clippy::too_many_arguments)]
pub fn open_gate(
    kind: &str,
    summary: &str,
    digest: &str,
    card: &str,
    risk: &str,
    secret_name: &str,
    hosts: &[String],
    ttl: Option<u64>,
    needs_factor: bool,
) -> Result<OpenedGate, ConsentError> {
    if !KINDS.contains(&kind) {
        return Err(ConsentError(format!("kind is one of {}", KINDS.join(", "))));
    }
    let _ = sweep(None);
    let token = random_urlsafe(32).map_err(|e| ConsentError(format!("token rng failed: {e}")))?;
    let gate_id = format!(
        "cg-{}",
        random_hex(8).map_err(|e| ConsentError(format!("id rng failed: {e}")))?
    );
    let default_ttl = state().lock().unwrap_or_else(|e| e.into_inner()).ttl;
    let life = ttl.unwrap_or(default_ttl).clamp(60, MAX_TTL);
    let now = now_secs();
    let name = secret_name.trim().to_string();
    let hlist: Vec<String> = hosts
        .iter()
        .map(|h| {
            h.trim()
                .to_lowercase()
                .trim_start_matches(['*', '.'])
                .to_string()
        })
        .filter(|h| !h.is_empty())
        .collect();
    if matches!(kind, "secret" | "reveal") {
        if !name_ok(&name) {
            return Err(ConsentError(format!("secret names are {NAME_RULE}")));
        }
        if kind == "secret" && hlist.is_empty() {
            return Err(ConsentError(
                "list at least one host the secret is for".to_string(),
            ));
        }
    }
    let cleaned_summary: String = clean_text(summary).chars().take(MAX_SUMMARY).collect();
    let risk_s = if risk.is_empty() { "high" } else { risk };
    let conn = connect()?;
    conn.execute(
        "INSERT INTO gates (id, token_hash, kind, card, digest, summary, risk, secret_name, hosts, state, created_at, expires_at, needs_factor) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13)",
        params![
            gate_id,
            hash_token(&token),
            kind,
            card,
            digest,
            cleaned_summary,
            risk_s,
            name,
            serde_json::to_string(&hlist).unwrap_or_else(|_| "[]".to_string()),
            OPEN,
            now,
            now + life as f64,
            if needs_factor { 1i64 } else { 0i64 },
        ],
    )
    .map_err(|e| ConsentError(format!("could not store gate: {e}")))?;
    write_ledger(&conn, &gate_id, "requested", &Principal::system(), "", "", now);
    let url = link_for(&token, kind);
    let gate = Gate {
        id: gate_id,
        kind: kind.to_string(),
        card: card.to_string(),
        digest: digest.to_string(),
        summary: cleaned_summary,
        risk: risk_s.to_string(),
        secret_name: name,
        hosts: hlist,
        state: OPEN.to_string(),
        choice: String::new(),
        principal: json!({}),
        reason: String::new(),
        created_at: now,
        expires_at: now + life as f64,
        decided_at: None,
        needs_factor,
        link: url,
    };
    Ok(OpenedGate { gate, token })
}

pub fn get_gate(gate_id: &str) -> Option<Gate> {
    let conn = connect().ok()?;
    fetch_by_id(&conn, gate_id)
}

pub fn state_of(gate_id: &str) -> String {
    get_gate(gate_id).map(|g| g.state).unwrap_or_default()
}

pub fn cleared_by_link(gate_id: &str) -> bool {
    let Some(g) = get_gate(gate_id) else {
        return false;
    };
    g.state == APPROVED && g.principal.get("source").and_then(Value::as_str) == Some("link")
}

pub fn by_token(token: &str) -> Option<Gate> {
    let conn = connect().ok()?;
    let g = fetch_by_token(&conn, token)?;
    if g.state == OPEN && g.expires_at <= now_secs() {
        expire_gate(&conn, &g.id, now_secs());
        return fetch_by_id(&conn, &g.id);
    }
    Some(g)
}

pub fn is_vault_use(gate: &Gate) -> bool {
    gate.kind == "approve" && !gate.secret_name.is_empty()
}

pub fn vault_origin(gate: &Gate) -> String {
    gate.hosts.first().cloned().unwrap_or_default()
}

pub fn vault_reason(name: &str, origin: &str, choice: &str) -> String {
    format!("item={name} origin={origin} choice={choice}")
}

fn check_factor(code: &str) -> (bool, String) {
    let verifier = state().lock().unwrap_or_else(|e| e.into_inner()).verifier.clone();
    match verifier {
        Some(f) => f(code),
        None => (
            false,
            "the second factor cannot be checked here, so this was not approved".to_string(),
        ),
    }
}

pub fn resolve(
    token: &str,
    yes: bool,
    principal: &Principal,
    reason: &str,
    choice: &str,
    code: &str,
) -> Result<ResolveResult, ConsentError> {
    let conn = connect()?;
    let Some(gate) = fetch_by_token(&conn, token) else {
        return Ok(ResolveResult {
            outcome: "unknown".to_string(),
            gate: None,
            why: String::new(),
            granted: None,
        });
    };
    let now = now_secs();
    if !principal.is_out_of_band() {
        write_ledger(&conn, &gate.id, "refused", principal, "self_approval", "", now);
        return Ok(ResolveResult {
            outcome: "self_approval_refused".to_string(),
            gate: Some(gate),
            why: String::new(),
            granted: None,
        });
    }
    if gate.kind == "factor_enrol" {
        let changed = conn
            .execute(
                "UPDATE gates SET state=?1, choice='once', principal=?2, decided_at=?3 WHERE id=?4 AND state=?5 AND expires_at>?3",
                params![APPROVED, principal.as_json(), now, gate.id, OPEN],
            )
            .unwrap_or(0)
            == 1;
        if changed {
            write_ledger(&conn, &gate.id, "seen", principal, "enrolment", "", now);
            return Ok(ResolveResult {
                outcome: APPROVED.to_string(),
                gate: fetch_by_id(&conn, &gate.id),
                why: String::new(),
                granted: None,
            });
        }
        return Ok(ResolveResult {
            outcome: "already_answered".to_string(),
            gate: fetch_by_id(&conn, &gate.id),
            why: String::new(),
            granted: None,
        });
    }
    if gate.kind != "approve" {
        return Ok(ResolveResult {
            outcome: "wrong_kind".to_string(),
            gate: Some(gate),
            why: String::new(),
            granted: None,
        });
    }
    if yes && gate.needs_factor {
        if principal.source != "link" {
            write_ledger(&conn, &gate.id, "refused", principal, "needs_factor", "", now);
            return Ok(ResolveResult {
                outcome: "needs_factor".to_string(),
                gate: Some(gate),
                why: "this one cannot be undone, and only its page, with a code from the authenticator, can clear it".to_string(),
                granted: None,
            });
        }
        let (ok, why) = check_factor(code);
        if !ok {
            write_ledger(&conn, &gate.id, "refused", principal, "wrong_code", &why, now);
            return Ok(ResolveResult {
                outcome: "code_refused".to_string(),
                gate: Some(gate),
                why,
                granted: None,
            });
        }
    }
    let want = if yes { APPROVED } else { DENIED };
    let mut final_choice = if matches!(choice, "once" | "session" | "always") {
        choice
    } else if yes {
        "once"
    } else {
        "deny"
    };
    let vault = is_vault_use(&gate);
    if vault && final_choice == "session" {
        final_choice = "once";
    }
    let cleaned_reason: String = clean_text(reason).chars().take(300).collect();
    let changed = conn
        .execute(
            "UPDATE gates SET state=?1, choice=?2, principal=?3, reason=?4, decided_at=?5 WHERE id=?6 AND state=?7 AND expires_at>?5",
            params![
                want,
                if yes { final_choice } else { "deny" },
                principal.as_json(),
                cleaned_reason,
                now,
                gate.id,
                OPEN,
            ],
        )
        .unwrap_or(0)
        == 1;
    if changed && vault {
        let origin = vault_origin(&gate);
        let mut line = vault_reason(&gate.secret_name, &origin, if yes { final_choice } else { "deny" });
        if !reason.is_empty() {
            line.push_str(&format!(" note={reason}"));
        }
        write_ledger(
            &conn,
            &gate.id,
            want,
            principal,
            if yes { "approve" } else { "deny" },
            &line,
            now,
        );
        if !yes {
            return Ok(ResolveResult {
                outcome: DENIED.to_string(),
                gate: fetch_by_id(&conn, &gate.id),
                why: String::new(),
                granted: None,
            });
        }
        if final_choice == "always" {
            let ok = secrets::grant_origin(&gate.secret_name, &origin, &gate.id).unwrap_or(false);
            let _ = conn.execute(
                "UPDATE gates SET state=?1 WHERE id=?2 AND state=?3",
                params![USED, gate.id, APPROVED],
            );
            write_ledger(
                &conn,
                &gate.id,
                if ok { "granted" } else { "refused" },
                principal,
                if ok { "always" } else { "grant_failed" },
                &vault_reason(&gate.secret_name, &origin, "always"),
                now,
            );
            return Ok(ResolveResult {
                outcome: APPROVED.to_string(),
                gate: fetch_by_id(&conn, &gate.id),
                why: String::new(),
                granted: Some(ok),
            });
        }
        let ttl = state().lock().unwrap_or_else(|e| e.into_inner()).ttl;
        let _ = conn.execute(
            "UPDATE gates SET expires_at=?1 WHERE id=?2 AND state=?3",
            params![now + ttl as f64, gate.id, APPROVED],
        );
        return Ok(ResolveResult {
            outcome: APPROVED.to_string(),
            gate: fetch_by_id(&conn, &gate.id),
            why: String::new(),
            granted: None,
        });
    }
    if changed {
        write_ledger(
            &conn,
            &gate.id,
            want,
            principal,
            if yes { "approve" } else { "deny" },
            reason,
            now,
        );
        return Ok(ResolveResult {
            outcome: want.to_string(),
            gate: fetch_by_id(&conn, &gate.id),
            why: String::new(),
            granted: None,
        });
    }
    let cur = fetch_by_id(&conn, &gate.id);
    let mut st = cur.as_ref().map(|g| g.state.as_str()).unwrap_or("");
    if st == OPEN {
        expire_gate(&conn, &gate.id, now);
        st = EXPIRED;
    }
    Ok(ResolveResult {
        outcome: if st == EXPIRED {
            "expired".to_string()
        } else {
            "already_answered".to_string()
        },
        gate: fetch_by_id(&conn, &gate.id),
        why: String::new(),
        granted: None,
    })
}

pub fn gates_for(digest: &str, kind: &str) -> Vec<Gate> {
    if digest.is_empty() {
        return Vec::new();
    }
    let _ = sweep(None);
    let Ok(conn) = connect() else {
        return Vec::new();
    };
    let sql = format!(
        "SELECT {GATE_COLS} FROM gates WHERE digest=?1 AND kind=?2 ORDER BY created_at DESC LIMIT 50"
    );
    conn.prepare(&sql)
        .ok()
        .and_then(|mut s| {
            s.query_map(params![digest, kind], read_gate_row)
                .ok()
                .map(|rows| rows.filter_map(Result::ok).collect())
        })
        .unwrap_or_default()
}

pub fn note(gate_id: &str, kind: &str, decision: &str, reason: &str) {
    if let Ok(conn) = connect() {
        write_ledger(&conn, gate_id, kind, &Principal::system(), decision, reason, now_secs());
    }
}

pub fn expire(gate_id: &str) -> bool {
    let Ok(conn) = connect() else {
        return false;
    };
    expire_gate(&conn, gate_id, now_secs())
}

pub fn record_channel_decision(
    card_id: &str,
    granted: bool,
    choice: &str,
    principal: Option<&Principal>,
    reason: &str,
) -> String {
    if card_id.is_empty() {
        return String::new();
    }
    let Ok(conn) = connect() else {
        return String::new();
    };
    let sql = format!(
        "SELECT {GATE_COLS} FROM gates WHERE card=?1 ORDER BY created_at DESC LIMIT 1"
    );
    let Some(gate) = conn
        .query_row(&sql, params![card_id], read_gate_row)
        .optional()
        .ok()
        .flatten()
    else {
        return String::new();
    };
    if gate.state != OPEN {
        return gate.state;
    }
    let default_p = Principal::system();
    let p = principal.unwrap_or(&default_p);
    let want = if granted { APPROVED } else { DENIED };
    let ch = if choice.is_empty() {
        if granted { "once" } else { "deny" }
    } else {
        choice
    };
    let cleaned: String = clean_text(reason).chars().take(300).collect();
    let now = now_secs();
    let changed = conn
        .execute(
            "UPDATE gates SET state=?1, choice=?2, principal=?3, reason=?4, decided_at=?5 WHERE id=?6 AND state=?7",
            params![want, ch, p.as_json(), cleaned, now, gate.id, OPEN],
        )
        .unwrap_or(0)
        == 1;
    if changed {
        write_ledger(
            &conn,
            &gate.id,
            want,
            p,
            if granted { "approve" } else { "deny" },
            reason,
            now,
        );
        want.to_string()
    } else {
        fetch_by_id(&conn, &gate.id)
            .map(|g| g.state)
            .unwrap_or_default()
    }
}

pub fn consume(gate_id: &str, digest: &str, reason: &str, decision: &str) -> bool {
    let Ok(conn) = connect() else {
        return false;
    };
    let Some(gate) = fetch_by_id(&conn, gate_id) else {
        return false;
    };
    if gate.state != APPROVED {
        return false;
    }
    let now = now_secs();
    if !digest.is_empty()
        && !gate.digest.is_empty()
        && !constant_time_eq(gate.digest.as_bytes(), digest.as_bytes())
    {
        write_ledger(&conn, gate_id, "refused", &Principal::system(), "wrong_action", "", now);
        return false;
    }
    if gate.expires_at <= now {
        expire_gate(&conn, gate_id, now);
        return false;
    }
    let ok = conn
        .execute(
            "UPDATE gates SET state=?1 WHERE id=?2 AND state=?3",
            params![USED, gate_id, APPROVED],
        )
        .unwrap_or(0)
        == 1;
    if ok {
        write_ledger(&conn, gate_id, "used", &Principal::system(), decision, reason, now);
    }
    ok
}

pub fn approved(gate_id: &str, digest: &str) -> bool {
    let Ok(conn) = connect() else {
        return false;
    };
    let Some(gate) = fetch_by_id(&conn, gate_id) else {
        return false;
    };
    if gate.state != APPROVED {
        return false;
    }
    if !digest.is_empty()
        && !gate.digest.is_empty()
        && !constant_time_eq(gate.digest.as_bytes(), digest.as_bytes())
    {
        return false;
    }
    gate.expires_at > now_secs()
}

pub fn open_gates() -> Vec<Gate> {
    let Ok(conn) = connect() else {
        return Vec::new();
    };
    let sql = format!(
        "SELECT {GATE_COLS} FROM gates WHERE state=?1 ORDER BY created_at DESC LIMIT 50"
    );
    conn.prepare(&sql)
        .ok()
        .and_then(|mut s| {
            s.query_map(params![OPEN], read_gate_row)
                .ok()
                .map(|rows| rows.filter_map(Result::ok).collect())
        })
        .unwrap_or_default()
}

pub fn open_secret_request(
    name: &str,
    hosts: &[String],
    why: &str,
    ttl: Option<u64>,
) -> Result<OpenedGate, ConsentError> {
    let name = name.trim();
    if secrets::names().iter().any(|n| n == name) {
        return Err(ConsentError(format!("a secret named {name} already exists")));
    }
    for g in open_gates() {
        if g.kind == "secret" && g.secret_name == name {
            return Err(ConsentError(format!(
                "the owner already has an open link for {name}"
            )));
        }
    }
    let summary = if why.is_empty() {
        format!("Save the secret {name}")
    } else {
        let short: String = clean_text(why).chars().take(120).collect();
        format!("Save the secret {name} ({short})")
    };
    open_gate(
        "secret",
        &summary,
        &action_digest(&["secret", name]),
        "",
        "high",
        name,
        hosts,
        ttl,
        false,
    )
}

pub fn submit_secret(
    token: &str,
    value: &str,
    hosts: Option<&[String]>,
    principal: Option<&Principal>,
) -> Result<SecretSubmitResult, ConsentError> {
    let default_p = Principal::link();
    let p = principal.unwrap_or(&default_p);
    let conn = connect()?;
    let Some(gate) = fetch_by_token(&conn, token) else {
        return Ok(SecretSubmitResult {
            outcome: "unknown".to_string(),
            name: String::new(),
            why: String::new(),
            gate: None,
        });
    };
    if gate.kind != "secret" {
        return Ok(SecretSubmitResult {
            outcome: "unknown".to_string(),
            name: String::new(),
            why: String::new(),
            gate: None,
        });
    }
    let now = now_secs();
    let ok = conn
        .execute(
            "UPDATE gates SET state=?1, principal=?2, decided_at=?3 WHERE id=?4 AND state=?5 AND expires_at>?3",
            params![USED, p.as_json(), now, gate.id, OPEN],
        )
        .unwrap_or(0)
        == 1;
    if !ok {
        let cur = fetch_by_id(&conn, &gate.id);
        let mut st = cur.as_ref().map(|g| g.state.as_str()).unwrap_or("");
        if st == OPEN {
            expire_gate(&conn, &gate.id, now);
            st = EXPIRED;
        }
        return Ok(SecretSubmitResult {
            outcome: if st == EXPIRED {
                "expired".to_string()
            } else {
                "already_answered".to_string()
            },
            name: gate.secret_name,
            why: String::new(),
            gate: fetch_by_id(&conn, &gate.id),
        });
    }
    let chosen_hosts: Vec<String> = match hosts {
        Some(h) if h.iter().any(|x| !x.trim().is_empty()) => {
            h.iter().filter(|x| !x.trim().is_empty()).cloned().collect()
        }
        _ => gate.hosts.clone(),
    };
    match secrets::save(&gate.secret_name, value, &chosen_hosts, None) {
        Ok(()) => {
            write_ledger(&conn, &gate.id, "secret_saved", p, "saved", "", now);
            Ok(SecretSubmitResult {
                outcome: "saved".to_string(),
                name: gate.secret_name,
                why: String::new(),
                gate: fetch_by_id(&conn, &gate.id),
            })
        }
        Err(e) => {
            write_ledger(&conn, &gate.id, "refused", p, "bad_secret", &e.0, now);
            Ok(SecretSubmitResult {
                outcome: "refused".to_string(),
                name: gate.secret_name,
                why: e.0,
                gate: fetch_by_id(&conn, &gate.id),
            })
        }
    }
}

pub fn open_reveal(
    name: &str,
    rev: i64,
    ttl: Option<u64>,
    hosts: &[String],
) -> Result<OpenedGate, ConsentError> {
    let name = name.trim();
    if !name_ok(name) {
        return Err(ConsentError(format!("secret names are {NAME_RULE}")));
    }
    let rev_s = rev.to_string();
    open_gate(
        "reveal",
        &format!("Show the new password for {name} once"),
        &action_digest(&["reveal", name, &rev_s]),
        "",
        "high",
        name,
        hosts,
        ttl,
        false,
    )
}

pub fn reveal(token: &str, principal: Option<&Principal>) -> Result<RevealResult, ConsentError> {
    let default_p = Principal::link();
    let p = principal.unwrap_or(&default_p);
    if !p.is_out_of_band() {
        return Ok(RevealResult {
            outcome: "self_approval_refused".to_string(),
            name: String::new(),
            value: None,
        });
    }
    let conn = connect()?;
    let Some(gate) = fetch_by_token(&conn, token) else {
        return Ok(RevealResult {
            outcome: "unknown".to_string(),
            name: String::new(),
            value: None,
        });
    };
    if gate.kind != "reveal" {
        return Ok(RevealResult {
            outcome: "unknown".to_string(),
            name: String::new(),
            value: None,
        });
    }
    let now = now_secs();
    let ok = conn
        .execute(
            "UPDATE gates SET state=?1, principal=?2, decided_at=?3 WHERE id=?4 AND state=?5 AND expires_at>?3",
            params![USED, p.as_json(), now, gate.id, OPEN],
        )
        .unwrap_or(0)
        == 1;
    if !ok {
        let cur = fetch_by_id(&conn, &gate.id);
        let mut st = cur.as_ref().map(|g| g.state.as_str()).unwrap_or("");
        if st == OPEN {
            expire_gate(&conn, &gate.id, now);
            st = EXPIRED;
        }
        return Ok(RevealResult {
            outcome: if st == EXPIRED {
                "expired".to_string()
            } else {
                "already_answered".to_string()
            },
            name: gate.secret_name,
            value: None,
        });
    }
    let rev = secrets::rev_of(&gate.secret_name);
    let rev_s = rev.to_string();
    let expected = action_digest(&["reveal", &gate.secret_name, &rev_s]);
    let value = if constant_time_eq(gate.digest.as_bytes(), expected.as_bytes()) {
        secrets::reveal_value(&gate.secret_name, rev)
    } else {
        None
    };
    match value {
        Some(v) => {
            write_ledger(&conn, &gate.id, "revealed", p, "shown", "", now);
            Ok(RevealResult {
                outcome: "shown".to_string(),
                name: gate.secret_name,
                value: Some(v),
            })
        }
        None => {
            write_ledger(&conn, &gate.id, "refused", p, "stale", "", now);
            Ok(RevealResult {
                outcome: "stale".to_string(),
                name: gate.secret_name,
                value: None,
            })
        }
    }
}

pub fn ledger(gate_id: &str) -> Vec<LedgerEntry> {
    let Ok(conn) = connect() else {
        return Vec::new();
    };
    conn.prepare(
        "SELECT seq, gate_id, kind, principal, decision, reason, ts FROM ledger WHERE gate_id=?1 ORDER BY seq",
    )
    .ok()
    .and_then(|mut s| {
        s.query_map(params![gate_id], |r| {
            Ok(LedgerEntry {
                seq: r.get(0)?,
                gate_id: r.get(1)?,
                kind: r.get(2)?,
                principal: r.get(3)?,
                decision: r.get(4)?,
                reason: r.get(5)?,
                ts: r.get(6)?,
            })
        })
        .ok()
        .map(|rows| rows.filter_map(Result::ok).collect())
    })
    .unwrap_or_default()
}

pub fn recent(limit: usize) -> Vec<LedgerEntry> {
    let Ok(conn) = connect() else {
        return Vec::new();
    };
    conn.prepare(
        "SELECT seq, gate_id, kind, principal, decision, reason, ts FROM ledger ORDER BY seq DESC LIMIT ?1",
    )
    .ok()
    .and_then(|mut s| {
        s.query_map(params![limit as i64], |r| {
            Ok(LedgerEntry {
                seq: r.get(0)?,
                gate_id: r.get(1)?,
                kind: r.get(2)?,
                principal: r.get(3)?,
                decision: r.get(4)?,
                reason: r.get(5)?,
                ts: r.get(6)?,
            })
        })
        .ok()
        .map(|rows| rows.filter_map(Result::ok).collect())
    })
    .unwrap_or_default()
}
