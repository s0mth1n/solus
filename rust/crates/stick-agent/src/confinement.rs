//! The confinement ladder: bubblewrap -> landlock -> firejail -> unconfined.
//! Ported from `backend/stick/confinement.py`.

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

use crate::landlock::{self, Rule, UnsafeWorkspace};
use crate::sandbox;
use crate::shellrun;

pub const RUNGS: &[&str] = &["bwrap", "landlock", "firejail"];
pub const UNCONFINED: &str = "unconfined";

#[derive(Clone, Debug)]
pub struct RungProof {
    pub rung: String,
    pub proven: bool,
    pub why: String,
    pub detail: String,
    pub launcher: String,
}

#[derive(Clone, Debug)]
pub struct Choice {
    pub rung: String,
    pub proven: bool,
    pub launcher: String,
    pub tried: Vec<RungProof>,
    pub refusal: String,
    pub note: String,
}

fn cache() -> &'static Mutex<HashMap<(String, String, String), RungProof>> {
    static C: OnceLock<Mutex<HashMap<(String, String, String), RungProof>>> = OnceLock::new();
    C.get_or_init(|| Mutex::new(HashMap::new()))
}

pub fn reset() {
    cache().lock().unwrap_or_else(|e| e.into_inner()).clear();
}

pub fn rung_name(rung: &str) -> &str {
    match rung {
        "bwrap" => "bubblewrap",
        "landlock" => "landlock",
        "firejail" => "firejail",
        other => other,
    }
}

fn key_for(rung: &str, workspace: &str, data_dir: &str) -> (String, String, String) {
    let ws = fs::canonicalize(workspace)
        .unwrap_or_else(|_| PathBuf::from(workspace))
        .to_string_lossy()
        .into_owned();
    let dd = if data_dir.is_empty() {
        String::new()
    } else {
        fs::canonicalize(data_dir)
            .unwrap_or_else(|_| PathBuf::from(data_dir))
            .to_string_lossy()
            .into_owned()
    };
    (rung.to_string(), ws, dd)
}

pub fn prove(rung: &str, workspace: &str, data_dir: &str, use_cache: bool) -> RungProof {
    let key = key_for(rung, workspace, data_dir);
    if use_cache {
        if let Some(hit) = cache()
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get(&key)
            .cloned()
        {
            return hit;
        }
    }
    let got = match rung {
        "bwrap" => prove_bwrap(),
        "landlock" => prove_landlock(),
        "firejail" => prove_firejail(workspace),
        _ => RungProof {
            rung: rung.to_string(),
            proven: false,
            why: format!("{rung} is not a confinement this product knows"),
            detail: String::new(),
            launcher: String::new(),
        },
    };
    if use_cache {
        cache()
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .insert(key, got.clone());
    }
    got
}

fn prove_bwrap() -> RungProof {
    let st = shellrun::sandbox_state();
    if st.state == "passed" {
        return RungProof {
            rung: "bwrap".to_string(),
            proven: true,
            why: String::new(),
            detail: String::new(),
            launcher: st.launcher,
        };
    }
    RungProof {
        rung: "bwrap".to_string(),
        proven: false,
        why: shellrun::sandbox_reason(),
        detail: st.detail,
        launcher: st.launcher,
    }
}

fn prove_landlock() -> RungProof {
    let st = landlock::probe();
    if !st.available {
        return RungProof {
            rung: "landlock".to_string(),
            proven: false,
            why: "landlock is not offered to this process by this kernel".to_string(),
            detail: st.why,
            launcher: String::new(),
        };
    }
    let got = landlock::probe_wall();
    if got.ruleset != "ok" {
        return RungProof {
            rung: "landlock".to_string(),
            proven: false,
            why: "a landlock wall could not be built here".to_string(),
            detail: got.ruleset,
            launcher: String::new(),
        };
    }
    if got.denied_outside != Some(true) || got.allowed_inside != Some(true) {
        return RungProof {
            rung: "landlock".to_string(),
            proven: false,
            why: "a landlock wall was built and did not stop a read outside itself".to_string(),
            detail: format!("inside={:?} outside_denied={:?}", got.allowed_inside, got.denied_outside),
            launcher: String::new(),
        };
    }
    RungProof {
        rung: "landlock".to_string(),
        proven: true,
        why: String::new(),
        detail: String::new(),
        launcher: String::new(),
    }
}

fn firejail_words(why: &str) -> String {
    match why {
        "launcher_missing" => "firejail is not installed",
        "probe_leaked" => "firejail was installed and did not hide a file outside the command's folder",
        "probe_net_open" => "firejail was installed and the command still reached the network",
        "probe_net_untested" => "firejail's check could not measure the network half, so it is not known to withhold it",
        "probe_no_write" => "firejail was installed and a command could not write in its own folder",
        "probe_could_not_run" => "firejail is installed but its jail could not be run here",
        "probe_failed" => "firejail's check could not be run",
        other if !other.is_empty() => other,
        _ => "firejail could not be shown to confine anything",
    }
    .to_string()
}

fn prove_firejail(workspace: &str) -> RungProof {
    let launcher = match sandbox::resolve_launcher("firejail", "", &[workspace.to_string()]) {
        Ok(l) => l,
        Err(e) => {
            let why = if e.reason == "launcher_missing" {
                "firejail is not installed".to_string()
            } else {
                format!("firejail is not usable here ({})", e.reason)
            };
            return RungProof {
                rung: "firejail".to_string(),
                proven: false,
                why,
                detail: String::new(),
                launcher: String::new(),
            };
        }
    };
    let (proven, why, detail) = sandbox::probe_firejail(workspace, &launcher, sandbox::PROBE_TIMEOUT_S, true);
    RungProof {
        rung: "firejail".to_string(),
        proven,
        why: if proven { String::new() } else { firejail_words(&why) },
        detail,
        launcher,
    }
}

fn his_folder() -> Vec<String> {
    if shellrun::workspace_ready() {
        vec![shellrun::workspace_root()]
    } else {
        Vec::new()
    }
}

fn split_without_scratch(folder: &Path, scratch_real: &Path, depth: usize, out: &mut Vec<String>) {
    let real = fs::canonicalize(folder).unwrap_or_else(|_| folder.to_path_buf());
    if real == *scratch_real {
        return;
    }
    if !scratch_real.starts_with(&real) {
        out.push(folder.to_string_lossy().into_owned());
        return;
    }
    if depth > 6 || !real.is_dir() {
        return;
    }
    let Ok(entries) = fs::read_dir(&real) else {
        return;
    };
    let mut names: Vec<_> = entries.flatten().map(|e| e.file_name()).collect();
    names.sort();
    for name in names {
        split_without_scratch(&real.join(name), scratch_real, depth + 1, out);
    }
}

/// Owner's folder as writable paths, excluding `.stick-out` when `workspace`
/// is itself inside the scratch root (so sibling jobs cannot write each other).
pub fn his_folder_without_the_scratch(workspace: &str) -> Vec<String> {
    let folders = his_folder();
    if folders.is_empty() {
        return Vec::new();
    }
    let scratch_real = fs::canonicalize(shellrun::scratch_root())
        .unwrap_or_else(|_| PathBuf::from(shellrun::scratch_root()));
    let here = fs::canonicalize(workspace).unwrap_or_else(|_| PathBuf::from(workspace));
    if !(here == scratch_real || here.starts_with(&scratch_real)) {
        return folders;
    }
    let mut out = Vec::new();
    for folder in folders {
        split_without_scratch(Path::new(&folder), &scratch_real, 0, &mut out);
    }
    out
}

pub fn landlock_rules(workspace: &str, data_dir: &str) -> Result<Vec<Rule>, UnsafeWorkspace> {
    let extra = his_folder_without_the_scratch(workspace);
    landlock::allow_list(data_dir, workspace, &extra)
}

pub fn firejail_argv(
    cmd: &str,
    cwd: &str,
    shell: &str,
    net: bool,
    launcher: &str,
    data_dir: &str,
    extra_rw: &[String],
) -> Vec<String> {
    let mut blacklist = Vec::new();
    if !data_dir.is_empty() && Path::new(data_dir).exists() {
        blacklist.push(data_dir.to_string());
    }
    if let Ok(env_file) = std::env::var("STICK_ENV_FILE") {
        let t = env_file.trim();
        if !t.is_empty() {
            if let Some(parent) = Path::new(t).parent() {
                if parent.exists() {
                    blacklist.push(parent.to_string_lossy().into_owned());
                }
            }
        }
    }
    sandbox::firejail_argv(cmd, cwd, cwd, launcher, net, shell, extra_rw, &blacklist)
}

fn summarize_tried(tried: &[RungProof]) -> String {
    let mut parts = Vec::new();
    for row in tried {
        let name = rung_name(&row.rung);
        let mut why = row.why.trim().trim_end_matches('.');
        if why.to_lowercase().starts_with(&name.to_lowercase()) {
            why = why[name.len()..].trim_start_matches([' ', ':']);
        }
        if why.is_empty() {
            parts.push(name.to_string());
        } else {
            parts.push(format!("{name} {why}"));
        }
    }
    if parts.is_empty() {
        "no confinement was available".to_string()
    } else {
        parts.join("; ")
    }
}

pub fn unconfined_note(tried: &[RungProof]) -> String {
    format!(
        "no sandbox on this box ({}): nothing confined this command, and its network is the host's own",
        summarize_tried(tried)
    )
}

pub fn refusal(tried: &[RungProof]) -> String {
    format!(
        "nothing on this box can confine a shell command, so it would run as me with my keys: {}. Nothing was run. Installing bubblewrap or firejail, or running on a kernel that offers landlock, is what gives the command a sandbox again.",
        summarize_tried(tried)
    )
}

pub fn choose(workspace: &str, data_dir: &str, use_cache: bool, allow_unconfined: bool) -> Choice {
    let mut tried = Vec::new();
    for rung in RUNGS {
        let got = prove(rung, workspace, data_dir, use_cache);
        let proven = got.proven;
        let launcher = got.launcher.clone();
        tried.push(got);
        if proven {
            return Choice {
                rung: (*rung).to_string(),
                proven: true,
                launcher,
                tried,
                refusal: String::new(),
                note: String::new(),
            };
        }
    }
    if allow_unconfined {
        let note = unconfined_note(&tried);
        Choice {
            rung: UNCONFINED.to_string(),
            proven: false,
            launcher: String::new(),
            tried,
            refusal: String::new(),
            note,
        }
    } else {
        let ref_msg = refusal(&tried);
        Choice {
            rung: String::new(),
            proven: false,
            launcher: String::new(),
            tried,
            refusal: ref_msg,
            note: String::new(),
        }
    }
}

pub fn line(choice: &Choice) -> &'static str {
    if !choice.proven {
        return "No shell confinement is available on this box: bubblewrap, landlock and firejail were each tried and none of them confined a canary.";
    }
    match choice.rung.as_str() {
        "bwrap" => "Shell commands are confined by bubblewrap.",
        "landlock" => "Shell commands are confined by a landlock wall (bubblewrap is not available here).",
        _ => "Shell commands are confined by firejail (bubblewrap is not available here).",
    }
}
