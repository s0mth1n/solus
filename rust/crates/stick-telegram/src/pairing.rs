//! Pairing a bot that has no owner (VISION V76). The first owner is whoever
//! sends this server's one-time code from a private chat. The code is written
//! to the service log and to a 0600 file in the data folder, so sending it
//! proves access to the server. Until then nothing else runs.

use crate::{forward_origin, TelegramClient};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::Duration;
use stick_core::atomicwrite::atomic_write_bytes_mode;
use stick_core::clock::Clock;
use stick_core::config::save_owner;
use stick_core::{Channel, ChannelError, InterruptSignal, OutboundMessage};

pub const PAIRING_FILE: &str = "pairing.json";
/// 32 letters and digits with no look-alikes, so a random byte maps evenly.
const ALPHABET: &[u8] = b"ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
/// 50 bits.
const CODE_LEN: usize = 10;
pub const TTL_S: f64 = 3600.0;
/// Wrong codes one sender may try in an hour before being ignored.
pub const SENDER_TRIES: u32 = 5;
const SENDER_WINDOW_S: f64 = 3600.0;
/// Wrong codes from everybody before the code is thrown away for a new one.
pub const CODE_TRIES: u32 = 50;
const NOTICE_GAP_S: f64 = 600.0;
const NOTICES_PER_HOUR: usize = 20;
const MAX_TRACKED: usize = 500;

pub const NOTICE: &str = "I have no owner yet. If this server is yours, send me the pairing code it shows: run \"sudo stick-ctl health\" or look in \"sudo stick-ctl logs\".";

/// A private, typed, unforwarded message from somebody who may be the owner.
#[derive(Debug, Clone)]
pub struct PairingMessage {
    pub from_id: i64,
    pub text: String,
}

impl TelegramClient {
    /// Read messages while there is no owner. Refuses once there is one.
    pub async fn pairing_poll(&self) -> Result<Vec<PairingMessage>, ChannelError> {
        if !self.allowed.is_empty() {
            return Err(ChannelError::Other("this bot already has an owner".to_string()));
        }
        let mut max_offset = self.current_offset();
        let result = self.get_updates(json!(["message"])).await?;
        let mut out = Vec::new();
        for u in result.as_array().into_iter().flatten() {
            if let Some(uid) = u.get("update_id").and_then(Value::as_i64) {
                max_offset = max_offset.max(uid + 1);
            }
            let Some(m) = u.get("message") else { continue };
            let from_id = m.pointer("/from/id").and_then(Value::as_i64).unwrap_or(0);
            let private = m.pointer("/chat/type").and_then(Value::as_str) == Some("private")
                && m.pointer("/chat/id").and_then(Value::as_i64) == Some(from_id);
            let bot = m.pointer("/from/is_bot").and_then(Value::as_bool).unwrap_or(false);
            if from_id <= 0 || !private || bot || forward_origin(m, None).is_some() {
                continue;
            }
            let Some(text) = m.get("text").and_then(Value::as_str) else { continue };
            out.push(PairingMessage { from_id, text: text.to_string() });
        }
        self.state.lock().unwrap_or_else(|e| e.into_inner()).offset = max_offset;
        Ok(out)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verdict {
    /// The code matched: this sender is the owner.
    Paired,
    /// Tell them how to pair.
    Notice,
    Silent,
}

/// The pending code and the limits on guessing it. Kept on disk, so a restart
/// neither changes the code shown at install nor forgives wrong guesses.
pub struct Pairing {
    path: PathBuf,
    code: String,
    expires: f64,
    wrong: u32,
    senders: BTreeMap<i64, (u32, f64)>,
    notices: BTreeMap<i64, f64>,
}

fn new_code() -> std::io::Result<String> {
    let mut raw = [0u8; CODE_LEN];
    std::fs::File::open("/dev/urandom")?.read_exact(&mut raw)?;
    Ok(raw.iter().map(|b| ALPHABET[*b as usize % ALPHABET.len()] as char).collect())
}

/// Words that have the shape of a code, hyphens and punctuation ignored.
fn candidates(text: &str) -> impl Iterator<Item = String> + '_ {
    text.split_whitespace().filter_map(|w| {
        let word: String = w.chars().filter(char::is_ascii_alphanumeric).collect();
        let word = word.to_ascii_uppercase();
        (word.len() == CODE_LEN && word.bytes().all(|b| ALPHABET.contains(&b))).then_some(word)
    })
}

pub fn shown(code: &str) -> String {
    let (a, b) = code.split_at(code.len() / 2);
    format!("{a}-{b}")
}

fn read_file(path: &Path) -> Value {
    std::fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or(Value::Null)
}

/// The code still waiting to be sent, for the operator's health report.
pub fn pending_code(data_dir: &Path, now: f64) -> Option<String> {
    let v = read_file(&data_dir.join(PAIRING_FILE));
    let code = v.get("code")?.as_str()?;
    let live = v.get("expires").and_then(Value::as_f64).is_some_and(|t| t > now);
    (live && code.len() == CODE_LEN).then(|| shown(code))
}

impl Pairing {
    pub fn load(data_dir: &Path) -> Self {
        let path = data_dir.join(PAIRING_FILE);
        let v = read_file(&path);
        let pairs = |key: &str| {
            v.get(key)
                .and_then(Value::as_object)
                .into_iter()
                .flatten()
                .filter_map(|(k, x)| Some((k.parse::<i64>().ok()?, x.clone())))
                .collect::<Vec<_>>()
        };
        Self {
            code: v.get("code").and_then(Value::as_str).unwrap_or("").to_string(),
            expires: v.get("expires").and_then(Value::as_f64).unwrap_or(0.0),
            wrong: v.get("wrong").and_then(Value::as_u64).unwrap_or(0) as u32,
            senders: pairs("senders")
                .into_iter()
                .filter_map(|(k, x)| Some((k, (x.get(0)?.as_u64()? as u32, x.get(1)?.as_f64()?))))
                .collect(),
            notices: pairs("notices")
                .into_iter()
                .filter_map(|(k, x)| Some((k, x.as_f64()?)))
                .collect(),
            path,
        }
    }

    fn save(&self) -> std::io::Result<()> {
        let senders: BTreeMap<String, (u32, f64)> =
            self.senders.iter().map(|(k, v)| (k.to_string(), *v)).collect();
        let notices: BTreeMap<String, f64> =
            self.notices.iter().map(|(k, v)| (k.to_string(), *v)).collect();
        let body = json!({
            "code": self.code,
            "expires": self.expires,
            "wrong": self.wrong,
            "senders": senders,
            "notices": notices,
        })
        .to_string();
        atomic_write_bytes_mode(&self.path, body.as_bytes(), Some(0o600))
    }

    /// The live code, replaced once expired or guessed at too often.
    pub fn code(&mut self, now: f64) -> std::io::Result<String> {
        let sane = self.code.len() == CODE_LEN && self.expires <= now + TTL_S;
        if !sane || now >= self.expires || self.wrong >= CODE_TRIES {
            self.code = new_code()?;
            self.expires = now + TTL_S;
            self.wrong = 0;
            self.save()?;
        }
        Ok(self.code.clone())
    }

    pub fn hear(&mut self, from_id: i64, text: &str, now: f64) -> std::io::Result<Verdict> {
        let live = self.code(now)?;
        self.senders.retain(|_, (_, since)| now - *since < SENDER_WINDOW_S);
        self.notices.retain(|_, at| now - *at < SENDER_WINDOW_S);
        let mut tries = self.senders.get(&from_id).map_or(0, |s| s.0);
        if tries >= SENDER_TRIES {
            return Ok(Verdict::Silent);
        }
        let mut guessed = false;
        for guess in candidates(text) {
            if guess == live {
                return Ok(Verdict::Paired);
            }
            guessed = true;
            tries += 1;
            self.wrong += 1;
            if tries >= SENDER_TRIES || self.wrong >= CODE_TRIES {
                break;
            }
        }
        if guessed {
            if self.senders.len() >= MAX_TRACKED && !self.senders.contains_key(&from_id) {
                self.senders.pop_first();
            }
            let since = self.senders.get(&from_id).map_or(now, |s| s.1);
            self.senders.insert(from_id, (tries, since));
        }
        let told = self.notices.get(&from_id).is_some_and(|at| now - at < NOTICE_GAP_S);
        let verdict = if told || self.notices.len() >= NOTICES_PER_HOUR {
            Verdict::Silent
        } else {
            self.notices.insert(from_id, now);
            Verdict::Notice
        };
        self.save()?;
        Ok(verdict)
    }
}

fn announce(code: &str) {
    eprintln!(
        "[stick] this bot has no owner yet. To become the owner, send it this code in a private Telegram chat within an hour: {}",
        shown(code)
    );
}

/// Wait for the owner's code. Nothing but pairing happens meanwhile. `None`
/// when shutting down first.
pub async fn wait_for_owner(
    client: &TelegramClient,
    data_dir: &Path,
    clock: &dyn Clock,
    shutdown: &InterruptSignal,
) -> Result<Option<i64>, ChannelError> {
    let disk = |e: std::io::Error| ChannelError::Other(format!("pairing: {e}"));
    let mut pairing = Pairing::load(data_dir);
    let mut announced = String::new();
    let mut backoff = 2u64;
    while !shutdown.is_set() {
        let code = pairing.code(clock.now_unix()).map_err(disk)?;
        if code != announced {
            announce(&code);
            announced = code;
        }
        let polled = tokio::select! {
            _ = shutdown.notified() => break,
            r = client.pairing_poll() => r,
        };
        let messages = match polled {
            Ok(m) => m,
            Err(e @ ChannelError::Unauthorized { .. }) | Err(e @ ChannelError::Conflict) => return Err(e),
            Err(_) => {
                clock.sleep(Duration::from_secs(backoff)).await;
                backoff = (backoff * 2).min(60);
                continue;
            }
        };
        backoff = 2;
        for m in messages {
            match pairing.hear(m.from_id, &m.text, clock.now_unix()).map_err(disk)? {
                Verdict::Paired => {
                    save_owner(data_dir, m.from_id).map_err(disk)?;
                    client.commit_offset();
                    let _ = std::fs::remove_file(data_dir.join(PAIRING_FILE));
                    eprintln!("[stick] paired: the owner is Telegram user {}", m.from_id);
                    return Ok(Some(m.from_id));
                }
                Verdict::Notice => {
                    let _ = client.send(&OutboundMessage::plain(m.from_id, NOTICE, None)).await;
                }
                Verdict::Silent => {}
            }
        }
        client.commit_offset();
    }
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dir(label: &str) -> PathBuf {
        let p = std::env::temp_dir().join(format!("stick-pairing-{label}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&p);
        std::fs::create_dir_all(&p).unwrap();
        p
    }

    fn wrong_for(code: &str) -> String {
        let other = if code.starts_with('A') { 'B' } else { 'A' };
        std::iter::once(other).chain(code.chars().skip(1)).collect()
    }

    #[test]
    fn a_code_is_long_random_private_and_found_however_it_is_typed() {
        use std::os::unix::fs::PermissionsExt;
        let d = dir("shape");
        let mut p = Pairing::load(&d);
        let code = p.code(100.0).unwrap();
        assert_eq!(code.len(), CODE_LEN);
        assert_ne!(new_code().unwrap(), new_code().unwrap());
        let mode = std::fs::metadata(d.join(PAIRING_FILE)).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o600);
        let typed = format!("/start {}", shown(&code).to_ascii_lowercase());
        assert_eq!(p.hear(7, &typed, 101.0).unwrap(), Verdict::Paired);
        assert_eq!(pending_code(&d, 101.0), Some(shown(&code)));
    }

    #[test]
    fn an_expired_code_does_not_pair() {
        let d = dir("expiry");
        let mut p = Pairing::load(&d);
        let code = p.code(100.0).unwrap();
        assert_eq!(pending_code(&d, 100.0 + TTL_S), None);
        assert_ne!(p.hear(7, &code, 100.0 + TTL_S).unwrap(), Verdict::Paired);
        assert_ne!(p.code(100.0 + TTL_S).unwrap(), code);
    }

    #[test]
    fn a_guesser_is_shut_out_even_across_a_restart_and_in_one_message() {
        let d = dir("sender");
        let mut p = Pairing::load(&d);
        let code = p.code(100.0).unwrap();
        let many = vec![wrong_for(&code); SENDER_TRIES as usize].join(" ");
        p.hear(9, &format!("{many} {code}"), 101.0).unwrap();
        let mut again = Pairing::load(&d);
        assert_eq!(again.hear(9, &code, 102.0).unwrap(), Verdict::Silent);
        // The owner is not locked out by somebody else's guessing.
        assert_eq!(again.hear(7, &code, 103.0).unwrap(), Verdict::Paired);
    }

    #[test]
    fn many_guessers_burn_the_code() {
        let d = dir("burn");
        let mut p = Pairing::load(&d);
        let code = p.code(100.0).unwrap();
        for who in 0..CODE_TRIES {
            p.hear(1000 + i64::from(who), &wrong_for(&code), 101.0).unwrap();
        }
        assert_ne!(p.hear(7, &code, 102.0).unwrap(), Verdict::Paired);
        assert_ne!(p.code(102.0).unwrap(), code);
    }

    #[test]
    fn notices_to_strangers_are_bounded() {
        let d = dir("notice");
        let mut p = Pairing::load(&d);
        assert_eq!(p.hear(1, "/start", 100.0).unwrap(), Verdict::Notice);
        assert_eq!(p.hear(1, "hello", 101.0).unwrap(), Verdict::Silent);
        let told = (2..100).filter(|id| p.hear(*id, "/start", 102.0).unwrap() == Verdict::Notice);
        assert_eq!(told.count(), NOTICES_PER_HOUR - 1);
    }
}
