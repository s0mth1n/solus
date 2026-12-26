//! A fresh install is set up by talking to the bot (VISION V76): the real
//! binary against a fake Telegram.

use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const OWNER: i64 = 4242;
const STRANGER: i64 = 666;

#[derive(Default)]
struct Telegram {
    updates: Vec<Value>,
    sent: Vec<(i64, String)>,
    next: i64,
}

impl Telegram {
    fn say(&mut self, from: i64, text: &str) {
        self.next += 1;
        self.updates.push(json!({"update_id": self.next, "message": {
            "message_id": self.next, "text": text,
            "from": {"id": from, "is_bot": false, "first_name": "x"},
            "chat": {"id": from, "type": "private"}}}));
    }
}

fn answer(tg: &Mutex<Telegram>, method: &str, body: &Value) -> Value {
    match method {
        "getMe" => json!({"id": 1, "is_bot": true, "username": "b"}),
        "getUpdates" => {
            let offset = body["offset"].as_i64().unwrap_or(0);
            let ready: Vec<Value> = tg
                .lock()
                .unwrap()
                .updates
                .iter()
                .filter(|u| u["update_id"].as_i64().unwrap() >= offset)
                .cloned()
                .collect();
            if ready.is_empty() {
                std::thread::sleep(Duration::from_millis(50));
            }
            json!(ready)
        }
        "sendMessage" => {
            let mut t = tg.lock().unwrap();
            let chat = body["chat_id"].as_i64().unwrap_or(0);
            t.sent.push((chat, body["text"].as_str().unwrap_or("").to_string()));
            json!({"message_id": 1000 + t.sent.len()})
        }
        _ => json!(true),
    }
}

fn fake_telegram() -> (String, Arc<Mutex<Telegram>>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let tg = Arc::new(Mutex::new(Telegram::default()));
    let shared = Arc::clone(&tg);
    std::thread::spawn(move || {
        for sock in listener.incoming().flatten() {
            let tg = Arc::clone(&shared);
            std::thread::spawn(move || {
                let mut reader = BufReader::new(sock);
                let mut first = String::new();
                if reader.read_line(&mut first).is_err() {
                    return;
                }
                let mut len = 0usize;
                loop {
                    let mut line = String::new();
                    if reader.read_line(&mut line).unwrap_or(0) == 0 || line == "\r\n" {
                        break;
                    }
                    if let Some(v) = line.to_ascii_lowercase().strip_prefix("content-length:") {
                        len = v.trim().parse().unwrap_or(0);
                    }
                }
                let mut raw = vec![0; len];
                let _ = reader.read_exact(&mut raw);
                let body = serde_json::from_slice(&raw).unwrap_or(Value::Null);
                let path = first.split_whitespace().nth(1).unwrap_or("");
                let method = path.rsplit('/').next().unwrap_or("");
                let out = json!({"ok": true, "result": answer(&tg, method, &body)}).to_string();
                let _ = write!(
                    reader.get_mut(),
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{out}",
                    out.len()
                );
            });
        }
    });
    (url, tg)
}

struct Box_ {
    dir: PathBuf,
    config: PathBuf,
    url: String,
    tg: Arc<Mutex<Telegram>>,
    child: Option<Child>,
}

impl Drop for Box_ {
    fn drop(&mut self) {
        self.stop();
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

impl Box_ {
    /// The config the installer writes, with or without an owner id.
    fn new(label: &str, allowed: &str, key_env: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("stick-pair-{label}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("data")).unwrap();
        let config = dir.join("config.yaml");
        std::fs::write(
            &config,
            format!(
                "paths:\n  data: {}\ntelegram:\n  enabled: true\n  token_env: STICK_TG_TOKEN\n  allowed_users: [{allowed}]\nservices:\n  app_api: false\nproviders:\n  - name: test\n    base_url: http://127.0.0.1:1/v1\n    api_key_env: {key_env}\n    model: m\n",
                dir.join("data").display()
            ),
        )
        .unwrap();
        let (url, tg) = fake_telegram();
        Self { dir, config, url, tg, child: None }
    }

    fn command(&self) -> Command {
        let mut c = Command::new(env!("CARGO_BIN_EXE_stick"));
        c.env_clear()
            .env("PATH", std::env::var_os("PATH").unwrap_or_default())
            .env("HOME", &self.dir)
            .env("STICK_TG_API", &self.url)
            .env("STICK_TG_TOKEN", "test-token")
            .env("STICK_TEST_KEY", "test")
            .current_dir(&self.dir);
        c
    }

    fn run(&self, args: &[&str]) -> (bool, String) {
        let out = self.command().args(args).arg(&self.config).output().unwrap();
        let said = [out.stdout, out.stderr].concat();
        (out.status.success(), String::from_utf8_lossy(&said).into_owned())
    }

    fn start(&mut self) {
        let log = std::fs::File::create(self.dir.join("log")).unwrap();
        let child = self
            .command()
            .arg(&self.config)
            .stdout(Stdio::null())
            .stderr(log)
            .spawn()
            .unwrap();
        self.child = Some(child);
    }

    fn stop(&mut self) {
        if let Some(mut c) = self.child.take() {
            let _ = c.kill();
            let _ = c.wait();
        }
    }

    fn log(&self) -> String {
        std::fs::read_to_string(self.dir.join("log")).unwrap_or_default()
    }

    fn until<T>(&self, what: &str, mut look: impl FnMut() -> Option<T>) -> T {
        let end = Instant::now() + Duration::from_secs(30);
        loop {
            if let Some(v) = look() {
                return v;
            }
            assert!(
                Instant::now() < end,
                "never saw {what}; sent {:?}; log {}",
                self.tg.lock().unwrap().sent,
                self.log()
            );
            std::thread::sleep(Duration::from_millis(30));
        }
    }

    fn say(&self, from: i64, text: &str) {
        self.tg.lock().unwrap().say(from, text);
    }

    /// Say something as the owner and wait for the reply containing `want`.
    fn ask(&self, text: &str, want: &str) {
        let before = self.tg.lock().unwrap().sent.len();
        self.say(OWNER, text);
        self.until(want, || {
            let t = self.tg.lock().unwrap();
            t.sent[before..].iter().any(|(c, s)| *c == OWNER && s.contains(want)).then_some(())
        });
    }

    fn sent_to(&self, who: i64) -> Vec<String> {
        let t = self.tg.lock().unwrap();
        t.sent.iter().filter(|(c, _)| *c == who).map(|(_, s)| s.clone()).collect()
    }

    /// The code as the operator reads it from the log.
    fn code(&self) -> String {
        self.until("the code in the log", || {
            let log = self.log();
            let line = log.lines().find(|l| l.contains("within an hour: "))?;
            Some(line.rsplit(' ').next()?.to_string())
        })
    }

    fn owner_file(&self) -> Option<String> {
        std::fs::read_to_string(self.dir.join("data/owner.json")).ok()
    }
}

fn exists(dir: &Path, name: &str) -> bool {
    dir.join("data").join(name).exists()
}

#[test]
fn a_fresh_install_is_paired_and_set_up_from_the_chat() {
    let mut b = Box_::new("fresh", "", "STICK_TEST_KEY");
    let installed = std::fs::read_to_string(&b.config).unwrap();
    let (ok, said) = b.run(&["--check"]);
    assert!(ok, "the installer's preflight must pass: {said}");
    b.start();
    let code = b.code();
    let (_, health) = b.run(&["health"]);
    assert!(health.contains(&code), "{health}");

    // A stranger gets instructions at most, and nothing else from them counts.
    b.say(STRANGER, "/start");
    b.say(STRANGER, "stop");
    b.say(STRANGER, "AAAAA-AAAAA");
    b.say(STRANGER, "4242");
    b.until("the notice", || (!b.sent_to(STRANGER).is_empty()).then_some(()));
    b.ask("/start", "no owner yet");
    assert_eq!(b.owner_file(), None);
    for line in b.sent_to(STRANGER) {
        assert!(line.contains("no owner yet") && !line.contains(&code), "{line}");
    }

    b.ask(&format!("/start {code}"), "What should I call you?");
    assert!(b.owner_file().unwrap().contains(&OWNER.to_string()));
    assert!(!exists(&b.dir, "pairing.json"), "a used code is thrown away");
    let strangers = b.sent_to(STRANGER).len();
    b.say(STRANGER, &code);
    b.say(STRANGER, "Mallory");
    // `/start` again is not taken for a name.
    b.ask("/start", "What should I call you?");

    // Restarted half way, it carries on with the same owner.
    b.stop();
    let (ok, said) = b.run(&["--check"]);
    assert!(ok, "{said}");
    b.start();
    b.ask("Sam", "timezone");
    b.ask("Europe/London", "quiet");
    b.ask("1-6", "ask before I act");
    b.ask("smart", "Setup done");
    b.ask("stop", "Nothing is running.");
    b.say(STRANGER, "stop");
    b.ask("stop", "Nothing is running.");
    assert_eq!(b.sent_to(STRANGER).len(), strangers, "a stranger is never answered again");

    assert_eq!(std::fs::read_to_string(&b.config).unwrap(), installed, "the installed config is left alone");
    let user = std::fs::read_to_string(b.dir.join("data/USER.md")).unwrap();
    assert!(user.contains("Call the owner Sam.") && !user.contains("Mallory"), "{user}");

    // Unpaired from the server, it asks for a new code and only that.
    b.stop();
    std::fs::remove_file(b.dir.join("data/owner.json")).unwrap();
    // Listened for from before the start: a message redelivered after the kill
    // may be answered first, and the notice is only sent once.
    let before = b.tg.lock().unwrap().sent.len();
    b.start();
    let again = b.code();
    assert_ne!(again, code);
    b.say(OWNER, "stop");
    b.until("no owner yet", || {
        let t = b.tg.lock().unwrap();
        t.sent[before..].iter().any(|(c, s)| *c == OWNER && s.contains("no owner yet")).then_some(())
    });
    b.ask(&again, "you are my owner now");
    b.ask("stop", "Nothing is running.");
}

#[test]
fn a_fresh_install_without_a_model_key_asks_for_one() {
    let mut b = Box_::new("nokey", "", "STICK_UNSET_KEY");
    b.start();
    let code = b.code();
    b.ask(&code, "Which model provider?");
    b.ask("groq", "Paste the API key");
    b.ask(&"k".repeat(32), "call you");
    b.ask("Sam", "timezone");
    b.ask("ok", "quiet");
    b.ask("ok", "ask before I act");
    b.ask("smart", "Setup done");
    b.ask("stop", "Nothing is running.");
    b.stop();
    let (ok, said) = b.run(&["--check"]);
    assert!(ok, "the saved key must still count after a restart: {said}");
}

#[test]
fn an_owner_id_given_at_install_means_no_pairing() {
    let mut b = Box_::new("given", &OWNER.to_string(), "STICK_TEST_KEY");
    b.start();
    b.say(STRANGER, "/start");
    b.ask("stop", "Nothing is running.");
    assert!(b.sent_to(STRANGER).is_empty());
    assert!(!exists(&b.dir, "pairing.json") && !exists(&b.dir, "setup.json"));
    assert!(!b.log().contains("no owner yet"));
}
