//! TOTP second factor for actions that cannot be taken back (row 56).
//! Ported from `backend/stick/secondfactor.py` (originally shaped after
//! zeroclaw `crates/zeroclaw-security/src/security/otp.rs`).
//!
//! Persistent replay guard and lockout live behind `FactorKv` so a restart
//! never re-opens an accepted step window.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use crate::crypto::{base32_decode, base32_encode, constant_time_eq, hmac_sha1, random_bytes};
use crate::privatefs;
use crate::risk;

pub const STEP: u64 = 30;
pub const DIGITS: usize = 6;
pub const SKEW: i64 = 1;
pub const ATTEMPTS: u64 = 5;
pub const LOCKOUT: u64 = 600;

const SEED_FILE: &str = "second_factor.seed";
const ISSUER: &str = "Stick";
const ACCOUNT: &str = "owner";
pub const KV_LAST_STEP: &str = "second_factor:last_step";
pub const KV_FAILS: &str = "second_factor:failures";

pub trait FactorKv {
    fn get(&self, key: &str) -> Option<String>;
    fn set(&self, key: &str, value: &str);
}

#[derive(Clone, Debug)]
pub struct FactorError(pub String);

impl std::fmt::Display for FactorError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for FactorError {}

pub fn seed_path(data_dir: &Path) -> PathBuf {
    data_dir.join(SEED_FILE)
}

pub fn enrolled(data_dir: &Path) -> bool {
    seed_path(data_dir).is_file()
}

fn read_seed(data_dir: &Path) -> Result<Vec<u8>, FactorError> {
    let raw = fs::read_to_string(seed_path(data_dir))
        .map_err(|_| FactorError("no authenticator is enrolled".to_string()))?;
    let b32 = raw.trim();
    if b32.is_empty() {
        return Err(FactorError("no authenticator is enrolled".to_string()));
    }
    base32_decode(b32)
        .map_err(|_| FactorError("the enrolled authenticator seed cannot be read".to_string()))
}

fn write_seed(data_dir: &Path, b32: &str) -> Result<(), FactorError> {
    let path = seed_path(data_dir);
    let tmp = data_dir.join(format!("{SEED_FILE}.tmp"));
    privatefs::private_write(&tmp, b32.as_bytes())
        .map_err(|e| FactorError(format!("could not write seed: {e}")))?;
    fs::rename(&tmp, &path).map_err(|e| FactorError(format!("could not save seed: {e}")))?;
    Ok(())
}

/// Idempotent enrolment: returns the `otpauth://` URI for the enrolment page only.
pub fn enrol(data_dir: &Path) -> Result<String, FactorError> {
    if !enrolled(data_dir) {
        let raw = random_bytes(20)
            .map_err(|e| FactorError(format!("could not generate seed: {e}")))?;
        write_seed(data_dir, &base32_encode(&raw))?;
    }
    uri(data_dir)
}

pub fn uri(data_dir: &Path) -> Result<String, FactorError> {
    let b32 = base32_encode(&read_seed(data_dir)?);
    Ok(format!(
        "otpauth://totp/{ISSUER}%3A{ACCOUNT}?secret={b32}&issuer={ISSUER}&algorithm=SHA1&digits={DIGITS}&period={STEP}"
    ))
}

/// Compute the RFC 6238 TOTP code for a single counter step.
pub fn code_at(seed: &[u8], counter: u64, digits: usize) -> String {
    let mac = hmac_sha1(seed, &counter.to_be_bytes());
    let off = (mac[19] & 0x0f) as usize;
    let bin = ((mac[off] as u32 & 0x7f) << 24)
        | ((mac[off + 1] as u32) << 16)
        | ((mac[off + 2] as u32) << 8)
        | (mac[off + 3] as u32);
    let modulus = 10u32.pow(digits as u32);
    format!("{:0width$}", bin % modulus, width = digits)
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

pub fn locked_out(kv: &dyn FactorKv, now: Option<f64>) -> i64 {
    let now = now.unwrap_or_else(now_secs);
    let raw = kv.get(KV_FAILS).unwrap_or_else(|| "0:0".to_string());
    let Some((_, until_s)) = raw.split_once(':') else {
        return 0;
    };
    let until = until_s.parse::<f64>().unwrap_or(0.0);
    ((until - now) as i64).max(0)
}

fn record_failure(kv: &dyn FactorKv, now: f64) {
    let raw = kv.get(KV_FAILS).unwrap_or_else(|| "0:0".to_string());
    let fails = raw
        .split_once(':')
        .and_then(|(f, _)| f.parse::<u64>().ok())
        .unwrap_or(0)
        + 1;
    let until = if fails >= ATTEMPTS {
        now + LOCKOUT as f64
    } else {
        0.0
    };
    kv.set(KV_FAILS, &format!("{fails}:{until}"));
}

pub fn verify(
    data_dir: &Path,
    kv: &dyn FactorKv,
    code: &str,
    now: Option<f64>,
) -> (bool, String) {
    let now = now.unwrap_or_else(now_secs);
    let left = locked_out(kv, Some(now));
    if left > 0 {
        return (
            false,
            format!("too many wrong codes. Try again in {} min.", left / 60 + 1),
        );
    }
    let clean: String = code.chars().filter(|c| !c.is_whitespace()).collect();
    if clean.len() != DIGITS || !clean.chars().all(|c| c.is_ascii_digit()) {
        record_failure(kv, now);
        return (false, format!("that is not a {DIGITS}-digit code"));
    }
    let seed = match read_seed(data_dir) {
        Ok(s) => s,
        Err(e) => return (false, e.0),
    };
    let counter = (now / STEP as f64).floor() as i64;
    let last = kv
        .get(KV_LAST_STEP)
        .and_then(|s| s.parse::<f64>().ok())
        .unwrap_or(0.0) as i64;
    for delta in -SKEW..=SKEW {
        let c = counter + delta;
        if c < 0 || c <= last {
            continue;
        }
        let expected = code_at(&seed, c as u64, DIGITS);
        if constant_time_eq(expected.as_bytes(), clean.as_bytes()) {
            kv.set(KV_LAST_STEP, &c.to_string());
            kv.set(KV_FAILS, "0:0");
            return (true, String::new());
        }
    }
    record_failure(kv, now);
    (false, "that code did not work".to_string())
}

/// True for a recursive/forced `rm` whose targets are not strictly inside scratch.
pub fn gates(cmd: &str, data_dir: &str) -> bool {
    if !risk::rm_blocked_public(cmd) && !risk::is_catastrophic_rm(cmd) {
        return false;
    }
    if !risk::is_catastrophic_rm(cmd) {
        return false;
    }
    !risk::rm_in_scratch_public(cmd, data_dir)
}
