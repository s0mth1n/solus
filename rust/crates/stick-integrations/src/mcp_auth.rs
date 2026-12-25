//! MCP credential pin verification and pending OAuth code registry mirroring
//! `backend/stick/mcp_auth.py`.

use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};
use stick_safety::crypto::{constant_time_eq, hex_encode, sha256};

pub fn pin_of(value: &str) -> String {
    hex_encode(&sha256(value.as_bytes()))
}

pub fn pin_matches(expected_hex: &str, candidate: &str) -> bool {
    let actual = pin_of(candidate);
    constant_time_eq(expected_hex.trim().to_ascii_lowercase().as_bytes(), actual.as_bytes())
}

pub fn secret_names(env_map: &HashMap<String, String>, headers_map: &HashMap<String, String>) -> Vec<String> {
    let mut names = Vec::new();
    for v in env_map.values().chain(headers_map.values()) {
        for n in stick_safety::secrets::placeholder_names(v) {
            if !names.contains(&n) {
                names.push(n);
            }
        }
    }
    names.sort();
    names
}

#[derive(Default)]
pub struct PendingAuth {
    codes: Mutex<HashMap<String, String>>,
}

impl PendingAuth {
    pub fn global() -> &'static PendingAuth {
        static G: OnceLock<PendingAuth> = OnceLock::new();
        G.get_or_init(PendingAuth::default)
    }

    pub fn store(&self, server_name: &str, code: &str) {
        self.codes
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .insert(server_name.to_string(), code.to_string());
    }

    pub fn take_code(&self, server_name: &str) -> Option<String> {
        self.codes
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remove(server_name)
    }
}
