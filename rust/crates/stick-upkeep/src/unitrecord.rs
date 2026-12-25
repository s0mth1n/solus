//! What systemd recorded about the last main process exit, mirroring
//! `backend/stick/unitrecord.py`.

#![deny(unsafe_code)]

use std::collections::HashMap;
use std::io::Read;
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

pub const UNIT: &str = "stick";
pub const FIELDS: &[&str] = &["Result", "ExecMainCode", "ExecMainStatus"];

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct UnitRecord {
    pub ok: bool,
    pub result: String,
    pub code: String,
    pub status: Option<i32>,
    pub why: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Cause {
    pub kind: String,
    pub signal: Option<i32>,
    pub status: Option<i32>,
    pub result: String,
    pub code: String,
    pub why: String,
}

fn named_code(code: &str) -> &str {
    match code {
        "0" | "exited" => "exited",
        "1" | "killed" => "killed",
        "2" | "dumped" => "dumped",
        other => other,
    }
}

pub fn parse(text: &str) -> HashMap<String, String> {
    let mut got = HashMap::new();
    for line in text.lines() {
        let Some((key, value)) = line.split_once('=') else {
            continue;
        };
        let k = key.trim();
        if FIELDS.contains(&k) {
            got.insert(k.to_string(), value.trim().to_string());
        }
    }
    got
}

/// Run `systemctl show <unit> -p Result -p ExecMainCode -p ExecMainStatus` with
/// a bounded timeout. Never panics; unreadable record returns `ok: false`.
pub fn read(unit: &str, timeout: Duration) -> UnitRecord {
    let mut cmd = Command::new("systemctl");
    cmd.args(["show", unit]);
    for field in FIELDS {
        cmd.args(["-p", field]);
    }
    cmd.stdout(Stdio::piped()).stderr(Stdio::piped());

    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => {
            let why = if e.kind() == std::io::ErrorKind::NotFound {
                "systemctl is not on this box".to_string()
            } else {
                e.to_string().chars().take(120).collect()
            };
            return UnitRecord {
                why,
                ..Default::default()
            };
        }
    };

    let deadline = Instant::now() + timeout;
    let status = loop {
        match child.try_wait() {
            Ok(Some(st)) => break st,
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return UnitRecord {
                        why: format!("systemctl did not answer in {:.1}s", timeout.as_secs_f64()),
                        ..Default::default()
                    };
                }
                thread::sleep(Duration::from_millis(10));
            }
            Err(e) => {
                return UnitRecord {
                    why: e.to_string().chars().take(120).collect(),
                    ..Default::default()
                };
            }
        }
    };

    let mut stdout = String::new();
    let mut stderr = String::new();
    if let Some(mut out) = child.stdout.take() {
        let _ = out.read_to_string(&mut stdout);
    }
    if let Some(mut err) = child.stderr.take() {
        let _ = err.read_to_string(&mut stderr);
    }

    if !status.success() {
        let why = stderr
            .trim()
            .lines()
            .last()
            .map(ToString::to_string)
            .unwrap_or_else(|| {
                format!(
                    "systemctl exited {}",
                    status.code().unwrap_or(-1)
                )
            });
        return UnitRecord {
            why: why.chars().take(120).collect(),
            ..Default::default()
        };
    }

    let got = parse(&stdout);
    if got.is_empty() {
        return UnitRecord {
            why: "systemctl printed no unit record".to_string(),
            ..Default::default()
        };
    }
    let parsed_status = got
        .get("ExecMainStatus")
        .and_then(|s| s.parse::<i32>().ok());
    UnitRecord {
        ok: true,
        result: got.get("Result").cloned().unwrap_or_default(),
        code: got.get("ExecMainCode").cloned().unwrap_or_default(),
        status: parsed_status,
        why: String::new(),
    }
}

fn signal_name(n: i32) -> Option<&'static str> {
    Some(match n {
        1 => "SIGHUP",
        2 => "SIGINT",
        3 => "SIGQUIT",
        4 => "SIGILL",
        5 => "SIGTRAP",
        6 => "SIGABRT",
        7 => "SIGBUS",
        8 => "SIGFPE",
        9 => "SIGKILL",
        10 => "SIGUSR1",
        11 => "SIGSEGV",
        12 => "SIGUSR2",
        13 => "SIGPIPE",
        14 => "SIGALRM",
        15 => "SIGTERM",
        17 => "SIGCHLD",
        18 => "SIGCONT",
        19 => "SIGSTOP",
        20 => "SIGTSTP",
        21 => "SIGTTIN",
        22 => "SIGTTOU",
        _ => return None,
    })
}

pub fn signal_words(n: Option<i32>) -> String {
    match n {
        None => "an unnamed signal".to_string(),
        Some(num) => match signal_name(num) {
            Some(name) => format!("signal {num} ({name})"),
            None => format!("signal {num}"),
        },
    }
}

pub fn cause(rec: Option<&UnitRecord>) -> Cause {
    let Some(rec) = rec else {
        return Cause {
            kind: "unknown".to_string(),
            why: "no unit record".to_string(),
            ..Default::default()
        };
    };
    if !rec.ok {
        let why = if rec.why.is_empty() {
            "no unit record".to_string()
        } else {
            rec.why.chars().take(120).collect()
        };
        return Cause {
            kind: "unknown".to_string(),
            why,
            ..Default::default()
        };
    }
    // A unit with no exit on record answers success, code 0, status 0.
    if rec.code == "0" && rec.result == "success" {
        return Cause {
            kind: "unknown".to_string(),
            why: "no exit is on record".to_string(),
            ..Default::default()
        };
    }
    let named = named_code(&rec.code);
    let signal = if matches!(named, "killed" | "dumped") {
        rec.status
    } else {
        None
    };
    // Result before code so Result=oom-kill + ExecMainCode=killed reads as oom.
    let kind = if rec.result == "core-dump" || named == "dumped" {
        "core"
    } else if rec.result == "oom-kill" {
        "oom"
    } else if rec.result == "watchdog" {
        "watchdog"
    } else if rec.result == "timeout" {
        "timeout"
    } else if rec.result == "signal" || named == "killed" {
        "signal"
    } else if matches!(rec.result.as_str(), "exit-code" | "success") || named == "exited" {
        "exit"
    } else {
        "unknown"
    };
    Cause {
        kind: kind.to_string(),
        signal,
        status: rec.status,
        result: rec.result.clone(),
        code: rec.code.clone(),
        why: String::new(),
    }
}

/// Plain sentence describing a known cause; returns `Err` for `"unknown"` so
/// callers cannot silently emit a fabricated explanation.
pub fn line(rec: Option<&UnitRecord>, restarts_in_hour: usize) -> Result<String, String> {
    let c = cause(rec);
    let mut said = match c.kind.as_str() {
        "core" => format!(
            "I restarted because the operating system killed me: {} crashed me and the process dumped core. That is a fault in me or in this box, not in anything you asked for.",
            signal_words(c.signal)
        ),
        "signal" => format!(
            "I restarted because the operating system killed me with {}. Nothing you asked for caused it.",
            signal_words(c.signal)
        ),
        "oom" => "I restarted because the box ran out of memory and the kernel killed me. Nothing you asked for caused it.".to_string(),
        "watchdog" => "I restarted because the service manager decided I had stopped answering and killed me.".to_string(),
        "timeout" => "I restarted because the service manager's timeout ran out and it killed me.".to_string(),
        "exit" => {
            let st = c
                .status
                .map(|n| n.to_string())
                .unwrap_or_else(|| "None".to_string());
            format!(
                "I restarted after the process exited with status {st} without running my shutdown, so nothing was saved on the way out. The record shows the exit and not who asked for it: a service manager's stop produces a status too, so I cannot tell you whether it ended by itself."
            )
        }
        _ => {
            return Err(
                "unitrecord.line: unknown cause - the caller resolves the box's own record before asking for a sentence"
                    .to_string(),
            );
        }
    };
    if restarts_in_hour >= 3 {
        said.push_str(&format!(
            " That is {restarts_in_hour} restarts in the last hour, so something is wrong with me rather than with the box."
        ));
    }
    Ok(said)
}

pub fn killed_line(restarts_in_hour: usize) -> String {
    let mut said = "I was killed from outside: my last run was cut off before it could shut down and it left no crash note, so it did not exit and nothing I could catch went wrong.".to_string();
    if restarts_in_hour >= 3 {
        said.push_str(&format!(
            " That is {restarts_in_hour} restarts in the last hour, so something is wrong with me rather than with the box."
        ));
    }
    said
}

pub fn short_line(kind: &str) -> &'static str {
    match kind {
        "core" => "The operating system killed me with a crash, not you;",
        "signal" => "The operating system killed me, not you;",
        "oom" => "The box ran out of memory and killed me, not you;",
        "watchdog" => "The service manager killed me for not answering, not you;",
        "timeout" => "The service manager's timeout killed me, not you;",
        "exit" => "I ended on my own without a shutdown, not you;",
        "killed" => "I was killed from outside, not you;",
        _ => "I could not read why I stopped, and I will not guess;",
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_causes_prioritizes_oom_and_refuses_unknown_line() {
        let parsed = parse("Result=oom-kill\nExecMainCode=killed\nExecMainStatus=9\nOther=x\n");
        assert_eq!(parsed.get("Result").map(String::as_str), Some("oom-kill"));
        assert!(!parsed.contains_key("Other"));

        let oom = UnitRecord {
            ok: true,
            result: "oom-kill".to_string(),
            code: "killed".to_string(),
            status: Some(9),
            why: String::new(),
        };
        assert_eq!(cause(Some(&oom)).kind, "oom");
        assert!(line(Some(&oom), 3).unwrap().contains("3 restarts in the last hour"));

        let bus = UnitRecord {
            ok: true,
            result: "core-dump".to_string(),
            code: "2".to_string(),
            status: Some(7),
            why: String::new(),
        };
        let bus_line = line(Some(&bus), 0).unwrap();
        assert!(bus_line.contains("signal 7 (SIGBUS)"), "{bus_line}");

        assert!(line(None, 0).is_err());
        assert!(killed_line(0).contains("killed from outside"));
        assert_eq!(short_line("killed"), "I was killed from outside, not you;");
    }

    #[test]
    fn a_record_with_no_exit_on_it_claims_none() {
        let empty = UnitRecord {
            ok: true,
            result: "success".to_string(),
            code: "0".to_string(),
            status: Some(0),
            why: String::new(),
        };
        assert_eq!(cause(Some(&empty)).kind, "unknown");
        assert!(line(Some(&empty), 0).is_err());
    }
}
