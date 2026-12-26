//! His home hub: lights, plugs, sensors and a thermostat behind Home
//! Assistant's REST API (`backend/stick/home.py`).
//!
//! Nothing is discovered: only the configured entities can be named. One
//! attempt per call with a short timeout, and a hub that did not answer is left
//! alone for a while.

use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use stick_web::netpolicy::Policy;

const TIMEOUT: Duration = Duration::from_secs(8);
const COOLDOWN: Duration = Duration::from_secs(60);
const SWITCHABLE: [&str; 7] = ["light", "switch", "fan", "input_boolean", "climate", "humidifier", "media_player"];

/// A change that has been checked and worded but not sent.
pub struct Change {
    path: String,
    body: Value,
    label: String,
    /// "Turn on Hall light (light.hall)".
    pub says: String,
}

pub struct Hub {
    base: String,
    token: String,
    entities: Vec<(String, String)>,
    policy: Policy,
    client: reqwest::Client,
    down_until: Mutex<Option<Instant>>,
}

impl Hub {
    /// `None` unless an address, a token and at least one device are set.
    pub fn new(base: &str, token: &str, entities: Vec<(String, String)>, policy: Policy) -> Option<Self> {
        // A token pasted into a file usually carries a newline.
        let (base, token) = (base.trim().trim_end_matches('/'), token.trim());
        if base.is_empty() || token.is_empty() || entities.is_empty() {
            return None;
        }
        Some(Self {
            base: base.to_string(),
            token: token.to_string(),
            entities,
            policy,
            client: reqwest::Client::builder().timeout(TIMEOUT).build().ok()?,
            down_until: Mutex::new(None),
        })
    }

    pub fn list(&self) -> String {
        let lines: Vec<String> = self.entities.iter().map(|(id, name)| format!("- {name} ({id})")).collect();
        format!("His configured devices (only these can be reached):\n{}", lines.join("\n"))
    }

    fn resolve(&self, raw: &str) -> Result<(&str, String), String> {
        let want = raw.split_whitespace().collect::<Vec<_>>().join(" ").to_lowercase();
        self.entities
            .iter()
            .find(|(id, name)| *id == want || name.to_lowercase() == want)
            .map(|(id, name)| (id.as_str(), format!("{name} ({id})")))
            .ok_or_else(|| {
                let shown: String = raw.chars().take(60).collect();
                format!(
                    "refused: '{shown}' is not one of the devices he configured, so nothing was contacted. {}",
                    self.list()
                )
            })
    }

    async fn request(&self, post: bool, path: &str, body: Option<&Value>, label: &str) -> Result<Value, String> {
        let url = format!("{}{path}", self.base);
        let why = self.policy.blocked(&url);
        if !why.is_empty() {
            return Err(format!("error: the network policy refuses the home hub's address ({why}), so nothing was contacted."));
        }
        if let Some(until) = *self.down_until.lock().unwrap_or_else(|e| e.into_inner()) {
            if until > Instant::now() {
                return Err(format!(
                    "error: the home hub did not answer a moment ago, so it was not tried again for {label}. Nothing changed. Say that to him rather than calling again."
                ));
            }
        }
        let mut ask = if post { self.client.post(&url) } else { self.client.get(&url) };
        ask = ask.bearer_auth(&self.token);
        if let Some(body) = body {
            ask = ask.json(body);
        }
        let rest = || *self.down_until.lock().unwrap_or_else(|e| e.into_inner()) = Some(Instant::now() + COOLDOWN);
        // The error text of a bad header can carry the token, so it is not said.
        let Ok(answer) = ask.send().await else {
            rest();
            return Err(format!("error: the home hub did not answer for {label}, so nothing changed."));
        };
        let status = answer.status().as_u16();
        match status {
            401 | 403 => Err("error: the home hub refused the token, so nothing changed. The token needs replacing.".to_string()),
            404 => Err(format!("error: the home hub does not know {label}, so nothing changed. The id in home.entities may be wrong.")),
            400.. => {
                if status >= 500 {
                    rest();
                }
                Err(format!("error: the home hub answered {status} for {label}, so nothing changed."))
            }
            _ => Ok(answer.json().await.unwrap_or(Value::Null)),
        }
    }

    pub async fn state(&self, device: &str) -> Result<String, String> {
        let (id, label) = self.resolve(device)?;
        let data = self.request(false, &format!("/api/states/{id}"), None, &label).await?;
        let mut state: String = data
            .get("state")
            .and_then(Value::as_str)
            .unwrap_or("unknown")
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .chars()
            .take(40)
            .collect();
        let attrs = data.get("attributes").cloned().unwrap_or(Value::Null);
        if let Some(unit) = attrs.get("unit_of_measurement").and_then(Value::as_str).filter(|u| !u.is_empty() && u.len() <= 8) {
            state = format!("{state} {unit}");
        }
        let bits: Vec<String> = ["current_temperature", "temperature", "brightness", "humidity"]
            .iter()
            .filter_map(|key| {
                let value = attrs.get(*key).filter(|v| v.is_number())?;
                Some(format!("{} {value}", key.replace('_', " ")))
            })
            .collect();
        let tail = if bits.is_empty() { String::new() } else { format!(" ({})", bits.join(", ")) };
        Ok(format!("{label} is {state}{tail}"))
    }

    /// Check and word a change. `degrees` is `None` to switch `on`.
    pub fn change(&self, device: &str, on: bool, degrees: Option<f64>) -> Result<Change, String> {
        let (id, label) = self.resolve(device)?;
        let domain = id.split('.').next().unwrap_or("");
        let (service, body, says) = if let Some(t) = degrees {
            if domain != "climate" {
                return Err(format!("refused: {label} is not a thermostat, so its temperature cannot be set. Nothing changed."));
            }
            if !(0.0..=100.0).contains(&t) {
                return Err("error: a temperature between 0 and 100 is needed. Nothing changed.".to_string());
            }
            let t = (t * 10.0).round() / 10.0;
            ("set_temperature", json!({"entity_id": id, "temperature": t}), format!("Set {label} to {t} degrees"))
        } else {
            if !SWITCHABLE.contains(&domain) {
                return Err(format!("refused: {label} cannot be switched on or off. Nothing changed."));
            }
            let (service, word) = if on { ("turn_on", "Turn on") } else { ("turn_off", "Turn off") };
            (service, json!({"entity_id": id}), format!("{word} {label}"))
        };
        Ok(Change { path: format!("/api/services/{domain}/{service}"), body, label, says })
    }

    pub async fn send(&self, change: &Change) -> Result<String, String> {
        self.request(true, &change.path, Some(&change.body), &change.label).await?;
        let mut done = change.says.clone();
        if let Some(first) = done.get_mut(0..1) {
            first.make_ascii_lowercase();
        }
        Ok(format!("done: {done}."))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    async fn hub_that_answers(status: u16, body: &'static str) -> (String, Arc<Mutex<Vec<String>>>) {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let seen = Arc::new(Mutex::new(Vec::new()));
        let log = Arc::clone(&seen);
        tokio::spawn(async move {
            loop {
                let Ok((mut socket, _)) = listener.accept().await else { return };
                let mut buf = vec![0u8; 4096];
                let n = socket.read(&mut buf).await.unwrap_or(0);
                log.lock().unwrap().push(String::from_utf8_lossy(&buf[..n]).into_owned());
                let reply = format!(
                    "HTTP/1.1 {status} X\r\ncontent-type: application/json\r\ncontent-length: {}\r\nconnection: close\r\n\r\n{body}",
                    body.len()
                );
                let _ = socket.write_all(reply.as_bytes()).await;
            }
        });
        (base, seen)
    }

    fn devices() -> Vec<(String, String)> {
        vec![("light.hall".into(), "Hall light".into()), ("sensor.porch".into(), "porch".into())]
    }

    #[tokio::test]
    async fn reads_and_writes_only_what_is_configured() {
        let (base, seen) = hub_that_answers(200, r#"{"state":"on","attributes":{"brightness":120}}"#).await;
        let hub = Hub::new(&base, "hub-token\n", devices(), Policy::default()).unwrap();
        assert_eq!(hub.state("hall  LIGHT").await.unwrap(), "Hall light (light.hall) is on (brightness 120)");
        assert!(hub.change("lock.front_door", true, None).is_err());
        assert!(hub.change("porch", true, None).is_err(), "a sensor cannot be switched");
        assert!(hub.change("Hall light", true, Some(20.0)).is_err(), "not a thermostat");
        assert_eq!(seen.lock().unwrap().len(), 1, "refusals contact nothing");

        let change = hub.change("Hall light", false, None).unwrap();
        assert_eq!(change.says, "Turn off Hall light (light.hall)");
        assert_eq!(hub.send(&change).await.unwrap(), "done: turn off Hall light (light.hall).");
        let sent = seen.lock().unwrap().last().cloned().unwrap();
        assert!(sent.starts_with("POST /api/services/light/turn_off "), "{sent}");
        assert!(sent.contains("authorization: Bearer hub-token\r\n"), "{sent}");
    }

    #[tokio::test]
    async fn a_failing_hub_is_left_alone_and_blank_settings_mean_off() {
        let (base, seen) = hub_that_answers(500, "{}").await;
        let hub = Hub::new(&base, "t", devices(), Policy::default()).unwrap();
        assert!(hub.state("porch").await.unwrap_err().contains("500"));
        assert!(hub.state("porch").await.unwrap_err().contains("a moment ago"));
        assert_eq!(seen.lock().unwrap().len(), 1);
        assert!(Hub::new(&base, "", devices(), Policy::default()).is_none());
        assert!(Hub::new(&base, "t", Vec::new(), Policy::default()).is_none());
    }
}
