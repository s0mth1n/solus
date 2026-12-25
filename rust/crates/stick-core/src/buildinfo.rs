//! Build identity and `.running-build` boot record matching
//! `backend/stick/buildinfo.py` and `backend/stick/runningbuild.py`.

use std::fs;
use std::path::{Path, PathBuf};

pub const RUNNING_BUILD_FILE: &str = ".running-build";

pub fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

pub fn sha() -> &'static str {
    match option_env!("STICK_BUILD_SHA") {
        Some(s) if !s.trim().is_empty() => s.trim(),
        _ => "dev",
    }
}

pub fn running_build_path(data_dir: &Path) -> PathBuf {
    data_dir.join(RUNNING_BUILD_FILE)
}

/// Parse field 22 (start time in clock ticks) from `/proc/<pid>/stat` text.
/// Anchors on the last `)` because `comm` may itself contain parentheses.
pub fn parse_start_ticks(stat_line: &str) -> Option<String> {
    let idx = stat_line.rfind(')')?;
    let rest = stat_line.get(idx + 2..)?;
    rest.split_whitespace().nth(19).map(ToString::to_string)
}

pub fn start_ticks(pid: u32) -> String {
    fs::read_to_string(format!("/proc/{pid}/stat"))
        .ok()
        .and_then(|raw| parse_start_ticks(&raw))
        .unwrap_or_default()
}

pub fn write_running_build(data_dir: &Path, pid: Option<u32>) -> std::io::Result<String> {
    let me = pid.unwrap_or_else(std::process::id);
    let line = format!("{} {me} {}", sha(), start_ticks(me));
    fs::create_dir_all(data_dir)?;
    fs::write(running_build_path(data_dir), format!("{line}\n"))?;
    Ok(line)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RunningBuild {
    pub build: String,
    pub pid: u32,
    pub ticks: String,
    pub live: bool,
}

pub fn read_running_build(data_dir: &Path) -> Option<RunningBuild> {
    let text = fs::read_to_string(running_build_path(data_dir)).ok()?;
    let parts: Vec<&str> = text.split_whitespace().collect();
    if parts.len() != 3 {
        return None;
    }
    let build = parts[0].to_string();
    let pid: u32 = parts[1].parse().ok()?;
    let ticks = parts[2].to_string();
    let live = !ticks.is_empty()
        && Path::new(&format!("/proc/{pid}")).is_dir()
        && start_ticks(pid) == ticks;
    Some(RunningBuild {
        build,
        pid,
        ticks,
        live,
    })
}

pub fn remove_running_build(data_dir: &Path) {
    let _ = fs::remove_file(running_build_path(data_dir));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_proc_stat_with_parens_in_comm() {
        let mut fields = vec!["S"];
        for _ in 0..18 {
            fields.push("0");
        }
        fields.push("123456");
        let line = format!("42 (stick (test)) {}", fields.join(" "));
        assert_eq!(parse_start_ticks(&line).as_deref(), Some("123456"));
    }

    #[test]
    fn writes_and_reads_running_build_record() {
        let dir = std::env::temp_dir().join(format!("stick-bi-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let written = write_running_build(&dir, Some(std::process::id())).unwrap();
        assert!(written.starts_with(sha()));
        let rec = read_running_build(&dir).unwrap();
        assert_eq!(rec.build, sha());
        assert_eq!(rec.pid, std::process::id());
        if Path::new(&format!("/proc/{}", std::process::id())).is_dir() {
            assert!(rec.live);
        }
        remove_running_build(&dir);
        assert!(read_running_build(&dir).is_none());
        let _ = fs::remove_dir_all(&dir);
    }
}
