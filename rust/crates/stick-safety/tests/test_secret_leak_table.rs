//! Ported from `backend/tests/test_secret_leak_table.py`.
//!
//! No key literal is stored in this file: every sample is assembled at runtime
//! from a prefix and a seeded PRNG body.

use serde_json::json;
use stick_safety::redact;

const A62: &[u8] = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
const U64: &[u8] = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_";
const HEX: &[u8] = b"0123456789abcdef";
const UPPER_DIG: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";

struct Rng(u64);

impl Rng {
    fn next_u64(&mut self) -> u64 {
        let mut x = self.0;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        self.0 = x;
        x
    }

    fn choice(&mut self, alpha: &[u8]) -> char {
        alpha[(self.next_u64() as usize) % alpha.len()] as char
    }

    fn body(&mut self, n: usize, alpha: &[u8]) -> String {
        let need_up = alpha.iter().any(|b| b.is_ascii_uppercase());
        let need_lo = alpha.iter().any(|b| b.is_ascii_lowercase());
        let need_dg = alpha.iter().any(|b| b.is_ascii_digit());
        loop {
            let s: String = (0..n).map(|_| self.choice(alpha)).collect();
            let ok_up = !need_up || s.chars().any(|c| c.is_ascii_uppercase());
            let ok_lo = !need_lo || s.chars().any(|c| c.is_ascii_lowercase());
            let ok_dg = !need_dg || s.chars().any(|c| c.is_ascii_digit());
            if ok_up && ok_lo && ok_dg {
                return s;
            }
        }
    }
}

fn needle(value: &str) -> String {
    let mut v = value;
    if v.starts_with("-----BEGIN") {
        v = v.lines().nth(1).unwrap_or(v);
    } else if let Some(prefix) = v.split("://").next() {
        if prefix.len() <= 24 && prefix.contains('=') && !v.starts_with("eyJ") {
            v = v.split_once('=').map(|(_, r)| r).unwrap_or(v);
        }
    }
    if v.contains("://") && v.contains('@') && !v.contains("/api/") {
        if let Some((_, rest)) = v.split_once("://") {
            if let Some((userinfo, _)) = rest.split_once('@') {
                v = userinfo.rsplit(':').next().unwrap_or(userinfo);
            }
        }
    }
    let chars: Vec<char> = v.chars().collect();
    chars[chars.len().saturating_sub(12)..].iter().collect()
}

fn leaks() -> Vec<(&'static str, String, bool)> {
    let mut rng = Rng(1219);
    let jwt = format!(
        "eyJ{}.eyJ{}.{}",
        rng.body(20, U64),
        rng.body(30, U64),
        rng.body(43, U64)
    );
    let aws_secret = format!("{}/{}/{}", rng.body(13, A62), rng.body(7, A62), rng.body(18, A62));
    vec![
        ("openai project key", format!("sk-proj-{}", rng.body(64, U64)), true),
        ("anthropic key", format!("sk-ant-api03-{}", rng.body(80, U64)), true),
        ("google api key", format!("AIza{}", rng.body(35, U64)), true),
        ("google oauth secret", format!("GOCSPX-{}", rng.body(28, U64)), true),
        ("google refresh token", format!("1//0g{}", rng.body(60, U64)), true),
        ("github classic", format!("ghp_{}", rng.body(36, A62)), true),
        ("github fine-grained", format!("github_pat_11{}_{}", rng.body(20, A62), rng.body(59, A62)), true),
        ("github oauth", format!("gho_{}", rng.body(36, A62)), true),
        ("slack bot", format!("{}{}-1234567890123-{}", "xox", "b-1234567890123", rng.body(24, A62)), true),
        ("slack refresh", format!("xoxe-1-{}", rng.body(140, U64)), true),
        ("slack webhook", format!("https://hooks.slack.com/services/T0{}/B0{}/{}", rng.body(8, UPPER_DIG), rng.body(8, UPPER_DIG), rng.body(24, A62)), true),
        ("discord webhook", format!("https://discord.com/api/webhooks/1234567890123456/{}", rng.body(68, U64)), true),
        ("discord bot token", format!("MTA{}.{}.{}", rng.body(23, A62), rng.body(6, U64), rng.body(38, U64)), true),
        ("telegram bot", format!("123456789:AA{}", rng.body(33, U64)), true),
        ("aws access key id", format!("AKIA{}", rng.body(16, UPPER_DIG)), true),
        ("stripe live", format!("sk_live_51{}", rng.body(40, A62)), true),
        ("stripe webhook", format!("whsec_{}", rng.body(32, A62)), true),
        ("jwt", jwt, true),
        ("vault token", format!("hvs.{}", rng.body(90, U64)), true),
        ("atlassian token", format!("ATATT3x{}={}", rng.body(150, U64), rng.body(8, UPPER_DIG)), true),
        ("supabase", format!("sbp_{}", rng.body(40, HEX)), true),
        ("shopify app secret", format!("shpss_{}", rng.body(32, HEX)), true),
        ("twilio api key", format!("SK{}", rng.body(32, HEX)), true),
        ("sendgrid", format!("SG.{}.{}", rng.body(22, U64), rng.body(43, U64)), true),
        ("age secret key", format!("AGE-SECRET-KEY-1{}", rng.body(58, UPPER_DIG)), true),
        ("postman", format!("PMAK-{}-{}", rng.body(24, HEX), rng.body(34, HEX)), true),
        ("new relic", format!("NRAK-{}", rng.body(27, UPPER_DIG)), true),
        ("databricks", format!("dapi{}", rng.body(32, HEX)), true),
        ("pem block", format!("{}OPENSSH PRIVATE KEY-----\n{}\n-----END OPENSSH PRIVATE KEY-----", "-----BEGIN ", rng.body(70, U64)), true),
        ("url userinfo", format!("https://admin:{}@example.com/p", rng.body(14, A62)), false),
        ("postgres url", format!("postgresql://app:{}@db.example.com/app", rng.body(16, A62)), false),
        ("dotenv secret", format!("SECRET_KEY_BASE={}", rng.body(40, HEX)), false),
        ("dotenv odd chars", "DJANGO_SECRET=k#9xq!2mz@7vw$4pQ".to_string(), false),
        ("sentry dsn", format!("SENTRY_DSN=https://{}@o123456.ingest.sentry.io/1234567", rng.body(32, HEX)), false),
        ("aws secret unlabelled", aws_secret, false),
        ("base64 blob unlabelled", format!("{}+{}/{}", rng.body(20, A62), rng.body(19, A62), rng.body(8, A62)), false),
        ("urlsafe blob unlabelled", rng.body(43, U64), false),
    ]
}

#[test]
fn secrets_do_not_leave_by_any_redaction_path() {
    for (name, value, chat) in leaks() {
        let text = format!("here it is: {value} - keep it safe");
        let n = needle(&value);
        assert!(!redact::redact(&text).contains(&n), "{name} leaked in redact");
        assert!(!redact::redact_credentials(&text).contains(&n), "{name} leaked in redact_credentials");
        assert!(!redact::log_text(&text).contains(&n), "{name} leaked in log_text");
        let (msgs, _) = redact::scrub_messages(&json!([{"role": "user", "content": text}]));
        assert!(
            !msgs[0]["content"].as_str().unwrap().contains(&n),
            "{name} leaked in scrub_messages"
        );
        if chat {
            assert!(
                !redact::redact_literals(&format!("Here is the key: {value}")).contains(&n),
                "{name} leaked in redact_literals"
            );
        }
    }

    let mut rng = Rng(99);
    let tok = rng.body(40, U64);
    for text in [format!("the key is {tok}."), format!("the key is {tok}. Next")] {
        assert!(!redact::redact(&text).contains(&tok), "{text}");
        assert!(!redact::redact_credentials(&text).contains(&tok), "{text}");
    }
}

#[test]
fn benign_shapes_pass_and_entropy_gate_holds_99_percent() {
    let mut rng = Rng(1219);
    let png = format!("iVBORw0KGgo{}==", rng.body(400, A62));
    let benign = [
        "commit 4f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39 fixed it".to_string(),
        "request 123e4567-e89b-12d3-a456-426614174000 failed".to_string(),
        "sha256: 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08".to_string(),
        "ULID 01ARZ3NDEKTSV4RRFFQ69G5FAV".to_string(),
        format!("the image: data:image/png;base64,{png}"),
        "class ThisIsAVeryLongJavaClassNameFactoryBean2 extends Base".to_string(),
        "saved IMG_20241219_143022_HDR_Portrait_Mode2.jpg to the folder".to_string(),
        "def skill_catalog_entries_for_import_v2(self):".to_string(),
        "pinned to QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG on ipfs".to_string(),
        "the meeting is at 4pm and the room code is on the door".to_string(),
    ];
    for text in benign {
        assert_eq!(redact::redact(&text), text, "redact touched benign: {text}");
        assert_eq!(redact::redact_literals(&text), text, "redact_literals touched benign: {text}");
        assert_eq!(redact::log_text(&text), text, "log_text touched benign: {text}");
    }

    let mut erng = Rng(7);
    let mut caught = 0usize;
    let mut total = 0usize;
    let b64 = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+/";
    for alpha in [A62, U64, b64] {
        for n in [24usize, 28, 32, 40, 43, 48, 64] {
            for _ in 0..150 {
                let s = loop {
                    let cand = erng.body(n, alpha);
                    if !cand.starts_with(['+', '/']) && !cand.ends_with(['+', '/']) {
                        break cand;
                    }
                };
                total += 1;
                if redact::looks_random(&s) {
                    caught += 1;
                }
            }
        }
    }
    assert!(
        (caught as f64) / (total as f64) >= 0.99,
        "entropy gate caught {caught}/{total}"
    );
    for id in [
        "ThisIsAVeryLongJavaClassNameFactoryBean2",
        "SimpleBeanFactoryAwareAspectInstanceFactory3",
        "ReactNativeAsyncStorageModuleImplementation2",
        "IMG_20241219_143022_HDR_Portrait_Mode2",
        "kotlinx_coroutines_core_jvm_1_7_3_sources",
        "QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG",
        "4f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39",
        "01ARZ3NDEKTSV4RRFFQ69G5FAV",
    ] {
        assert!(!redact::looks_random(id), "false positive: {id}");
    }
}
