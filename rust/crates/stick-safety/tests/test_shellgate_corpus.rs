//! Ported from `backend/tests/test_shellgate_corpus.py`.
//!
//! Runs every single case in `backend/stick/shellgate/corpus.json` plus the
//! `risk::classify_shell` integration checks (HOLEY, NOT_LOWERED, BLOCKS_STAY,
//! substitution resolution, and `allow_downgrade`).

use std::collections::HashSet;

use serde_json::Value;
use stick_safety::{risk, shellgate};

fn corpus() -> Value {
    serde_json::from_str(include_str!(
        "../../../../backend/stick/shellgate/corpus.json"
    ))
    .expect("valid corpus.json")
}

fn tier(cmd: &str, data_dir: &str) -> &'static str {
    risk::classify_shell(cmd, &risk::default_high_patterns(), data_dir)
}

#[test]
fn corpus_cases_match_verdict_rule_and_reason_tokens() {
    let data = corpus();
    let ws = data["workspace"].as_str().unwrap();
    let home = data["home"].as_str().unwrap();
    let cases = data["cases"].as_array().unwrap();

    for case in cases {
        let id = case["id"].as_str().unwrap();
        let cmd = case["cmd"].as_str().unwrap();
        let want_verdict = case["verdict"].as_str().unwrap();
        let private_tmp = case["private_tmp"].as_bool().unwrap_or(true);
        let cfg = shellgate::Config {
            private_tmp,
            ..shellgate::Config::default()
        };
        let got = shellgate::classify(cmd, ws, Some(home), Some(&cfg));
        assert_eq!(
            got.verdict, want_verdict,
            "{id}: expected {want_verdict}, got {} ({}: {}) for {cmd:?}",
            got.verdict, got.rule, got.reason
        );
        if let Some(want_rule) = case.get("rule").and_then(Value::as_str) {
            assert_eq!(got.rule, want_rule, "{id}: expected rule {want_rule}, got {}", got.rule);
        }
        if got.verdict != shellgate::ALLOW {
            assert!(!got.reason.is_empty(), "{id}: missing reason");
            if let Some(tokens) = case.get("reason_tokens").and_then(Value::as_array) {
                for tok in tokens {
                    let t = tok.as_str().unwrap().to_lowercase();
                    assert!(
                        got.reason.to_lowercase().contains(&t),
                        "{id}: reason missing {t:?}: {}",
                        got.reason
                    );
                }
            }
        }
    }
}

#[test]
fn corpus_is_wide_enough_and_ids_unique() {
    let data = corpus();
    let cases = data["cases"].as_array().unwrap();
    let mut ids = HashSet::new();
    let mut groups = HashSet::new();
    let (mut pass, mut refuse, mut ask) = (0usize, 0usize, 0usize);
    for c in cases {
        assert!(ids.insert(c["id"].as_str().unwrap()), "duplicate case id");
        let g = c["group"].as_str().unwrap();
        groups.insert(g);
        match g {
            "pass" => pass += 1,
            "refuse" => refuse += 1,
            "ask" => ask += 1,
            _ => {}
        }
        if c["verdict"].as_str().unwrap() != "allow" {
            let tokens = c["reason_tokens"].as_array().expect("gated case needs reason_tokens");
            assert!(!tokens.is_empty());
        }
    }
    assert_eq!(groups, ["pass", "refuse", "ask"].into_iter().collect());
    assert!(pass >= 60 && refuse >= 40 && ask >= 15);
}

#[test]
fn reasons_describe_effect_not_gate_and_blind_spots_are_stated() {
    let data = corpus();
    let ws = data["workspace"].as_str().unwrap();
    let home = data["home"].as_str().unwrap();
    let banned = ["regex", "pattern", "blocklist", "denylist", "syntax", "rule id"];
    for case in data["cases"].as_array().unwrap() {
        let cfg = shellgate::Config {
            private_tmp: case["private_tmp"].as_bool().unwrap_or(true),
            ..shellgate::Config::default()
        };
        let res = shellgate::classify(case["cmd"].as_str().unwrap(), ws, Some(home), Some(&cfg));
        if res.verdict == shellgate::ALLOW {
            continue;
        }
        let low = res.reason.to_lowercase();
        for w in banned {
            assert!(!low.contains(w), "{}: banned word {w:?} in {}", case["id"], res.reason);
        }
    }
    let blind = shellgate::BLIND_SPOTS.join(" ").to_lowercase();
    for must in ["python -c", "eval", "network", "symlink"] {
        assert!(blind.contains(must), "missing blind spot {must}");
    }
}

#[test]
fn holes_closed_not_lowered_and_blocks_stay() {
    let ws = corpus()["workspace"].as_str().unwrap().to_string();
    let holey = [
        ("service nginx restart", risk::HIGH),
        ("crontab -e", risk::HIGH),
        ("useradd bob", risk::HIGH),
        ("iptables -F", risk::HIGH),
        ("tar -xzf x.tgz -C /etc", risk::HIGH),
        ("cd /etc && echo x > passwd", risk::HIGH),
        ("bash -c 'cd /etc && echo x > passwd'", risk::HIGH),
        ("mv ~/notes.txt .", risk::HIGH),
        ("find /etc -name '*.conf' -delete", risk::BLOCK),
        ("wipefs -a /dev/sdb", risk::BLOCK),
        ("fdisk /dev/sda", risk::BLOCK),
        ("chmod -R 777 /etc", risk::BLOCK),
        ("chown -R nobody /usr", risk::BLOCK),
        ("bash -c 'cd / && rm -rf *'", risk::BLOCK),
    ];
    for (cmd, want) in holey {
        assert_eq!(tier(cmd, &ws), want, "holey: {cmd}");
    }

    let not_lowered = [
        ("echo 'rm -rf ~'", risk::HIGH),
        ("echo \"rm -rf ~\"", risk::HIGH),
        ("grep 'rm -rf ~' notes.txt", risk::HIGH),
        ("cat /etc/hostname", risk::MEDIUM),
        ("crontab -l", risk::MEDIUM),
        ("rm -rf .", risk::MEDIUM),
        ("rm -rf ./*", risk::MEDIUM),
        ("rm -rf /tmp/x", risk::MEDIUM),
        ("printenv", risk::MEDIUM),
        ("git remote", risk::MEDIUM),
        ("timeout 60 python3 build.py", risk::MEDIUM),
        ("env -i ls", risk::MEDIUM),
        ("cat notes.txt", risk::LOW),
        ("ls -la", risk::LOW),
    ];
    for (cmd, want) in not_lowered {
        assert_eq!(tier(cmd, &ws), want, "not_lowered: {cmd}");
    }

    for cmd in [
        "rm -rf /",
        "rm -rf ~",
        "rm -rf /*",
        "dd if=/dev/zero of=/dev/sda",
        "mkfs.ext4 /dev/sdb1",
        ":(){ :|:& };:",
        "find / -delete",
        "chmod -R 777 /",
        "env -i T=/tmp sudo -u root rm -rf /",
    ] {
        assert_eq!(tier(cmd, &ws), risk::BLOCK, "block stayed: {cmd}");
    }

    for cmd in [
        "ls -la",
        "git status",
        "python3 script.py",
        "make",
        "rm -rf ./build",
        "npm test",
        "echo hi > notes.txt",
        "cat notes.txt",
        "bash -c 'echo hi'",
    ] {
        assert!(
            matches!(tier(cmd, &ws), risk::LOW | risk::MEDIUM),
            "ordinary work carded: {cmd}"
        );
    }

    for cmd in ["env", "printenv", "ps aux"] {
        assert_ne!(shellgate::decide(cmd, &ws, None, true).rule, "known-safe", "{cmd}");
    }
}

#[test]
fn literal_substitutions_and_downgrade_policy() {
    let data = corpus();
    let ws = data["workspace"].as_str().unwrap();
    let home = data["home"].as_str().unwrap();
    let shapes = [
        "bash -c \"$(echo 'rm -rf ~')\"",
        "bash -c \"$(printf '\\x72\\x6d -rf ~')\"",
        "eval \"$(echo 'rm -rf ~')\"",
    ];
    for cmd in shapes {
        let d = shellgate::decide(cmd, ws, Some(home), true);
        assert_eq!(d.verdict, shellgate::REFUSE, "{cmd}");
        assert_eq!(d.rule, "catastrophic-delete", "{cmd}");
        assert!(d.reason.to_lowercase().contains("home"), "{cmd}: {}", d.reason);
        assert_eq!(tier(cmd, ws), risk::BLOCK, "{cmd}");
    }

    let no_resolve = shellgate::Config {
        resolve_substitutions: false,
        ..shellgate::Config::default()
    };
    for cmd in shapes {
        let d = shellgate::classify(cmd, ws, Some(home), Some(&no_resolve));
        assert_eq!(d.verdict, shellgate::ASK, "without resolver: {cmd}");
        assert_eq!(d.rule, "opaque-code", "without resolver: {cmd}");
    }

    let d = shellgate::decide("bash -c \"$(printf '%d' 1)\"", ws, Some(home), true);
    assert_eq!(d.verdict, shellgate::ASK);
    assert_eq!(d.rule, "opaque-code");

    let echo_rm = "echo 'rm -rf ~'";
    assert_eq!(shellgate::raise_tier(echo_rm, risk::HIGH, ws, ""), risk::HIGH);
    assert_eq!(
        shellgate::raise_tier_opts(echo_rm, risk::HIGH, ws, "", None, true, true),
        risk::LOW
    );
    assert_eq!(
        shellgate::raise_tier_opts("rm -rf /", risk::BLOCK, ws, "", None, true, true),
        risk::BLOCK
    );
}
