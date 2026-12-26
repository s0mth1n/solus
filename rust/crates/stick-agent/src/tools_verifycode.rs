//! `verify_code`: a script is proven before it is handed over. It runs in the
//! code sandbox, offline, against a temporary copy of its folder, so a script
//! that deletes or rewrites something touches the copy.

#![deny(unsafe_code)]

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use async_trait::async_trait;
use serde_json::{json, Value};
use stick_core::{AccessMode, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_safety::{egress, redact};

use crate::tools::ShellConfig;
use crate::tools_approval::str_arg;
use crate::tools_files::resolve_tool_path;
use crate::{carddisplay, codeexec, sandbox, AgentShared};

const ATTEMPT_CAP: u32 = 3;
const CHECK_TIMEOUT: u64 = 20;
const COPY_MAX_FILES: usize = 40;
const COPY_MAX_BYTES: u64 = 2 * 1024 * 1024;

fn language(path: &Path) -> Option<(&'static str, &'static str)> {
    match path.extension()?.to_str()?.to_lowercase().as_str() {
        "py" => Some(("python", "python3")),
        // a box without bash still has the plain shell
        "sh" if sandbox::which_in("bash", sandbox::DEFPATH).is_none() => Some(("sh", "sh")),
        "sh" => Some(("bash", "bash")),
        "js" | "mjs" => Some(("node", "node")),
        _ => None,
    }
}

struct Scratch(PathBuf);

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

/// One level of the folder: the script's neighbours, bounded, no links.
fn copy_neighbours(from: &Path, to: &Path) {
    let Ok(entries) = fs::read_dir(from) else {
        return;
    };
    let mut names: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
    names.sort();
    let (mut files, mut total) = (0, 0);
    for path in names {
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if files >= COPY_MAX_FILES || !meta.is_file() || total + meta.len() > COPY_MAX_BYTES {
            continue;
        }
        let Some(name) = path.file_name() else { continue };
        if fs::copy(&path, to.join(name)).is_ok() {
            files += 1;
            total += meta.len();
        }
    }
}

struct VerifyCodeTool {
    cfg: ShellConfig,
    attempts: Mutex<HashMap<(Option<i64>, PathBuf), u32>>,
}

#[async_trait]
impl Tool for VerifyCodeTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "verify_code".to_string(),
            description: "Prove a script runs before you deliver it. It is run in the sandbox, with no network, against a temporary copy of its folder (never his real files), and you get the exit code, the output and the exact command he would type. If it fails, fix it and call this again, up to 3 attempts. If it still fails, deliver it anyway and say plainly that it was not verified and what failed.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {"path": {"type": "string"}, "timeout": {"type": "integer"}},
                "required": ["path"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let path = resolve_tool_path(str_arg(&args, "path"), ctx, self.cfg.deny_cfg.as_ref(), true)?;
        let Some((lang, program)) = language(&path) else {
            return Ok(ToolOutput::err(
                "error: that is not a script I can run - python, bash or node, please",
            ));
        };
        let code = fs::read_to_string(&path)
            .map_err(|e| ToolError::Failed(format!("could not read the script: {e}")))?;
        if let Some(why) = egress::inspect_shell(
            "execute_code",
            &json!({"language": lang, "code": code}),
            self.cfg.deny_cfg.as_ref(),
        ) {
            return Err(ToolError::Denied(why));
        }
        let tried = {
            let mut all = self.attempts.lock().unwrap_or_else(|e| e.into_inner());
            let n = all.entry((ctx.task_id, path.clone())).or_insert(0);
            *n += 1;
            *n
        };
        if tried > ATTEMPT_CAP {
            return Ok(ToolOutput::err(format!(
                "That is attempt {tried}; the cap is {ATTEMPT_CAP}. Deliver it and say plainly that it was not verified and what failed."
            )));
        }
        let timeout = args
            .get("timeout")
            .and_then(Value::as_u64)
            .filter(|t| *t > 0)
            .unwrap_or(CHECK_TIMEOUT)
            .min(self.cfg.timeout_s.max(1));
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let copy = Scratch(
            std::env::temp_dir().join(format!("stick-check-{}-{nanos}", std::process::id())),
        );
        fs::create_dir(&copy.0).map_err(|e| ToolError::Failed(e.to_string()))?;
        if let Some(folder) = path.parent() {
            copy_neighbours(folder, &copy.0);
        }
        let name = path
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        let cwd = copy.0.clone();
        let data = ctx.data_dir.to_string_lossy().into_owned();
        let (sandbox, mem_mb) = (self.cfg.sandbox, self.cfg.mem_mb);
        let scope = ctx.task_id.map_or_else(|| "front".to_string(), |id| format!("task:{id}"));
        let res = tokio::task::spawn_blocking(move || {
            codeexec::run(lang, &code, &cwd, timeout, false, true, sandbox, None, mem_mb, &data, &scope)
        })
        .await
        .map_err(|e| ToolError::Failed(e.to_string()))?
        .map_err(ToolError::Denied)?;
        let ok = res.exit_code == 0;
        let mut out = if ok {
            format!("Verified: `{program} {name}` ran and exited 0 (attempt {tried}).")
        } else {
            format!(
                "Not verified: `{program} {name}` exited {} (attempt {tried}).",
                res.exit_code
            )
        };
        out.push('\n');
        out.push_str(&codeexec::render(&res));
        if !ok {
            out.push_str(if tried < ATTEMPT_CAP {
                "\nFix it and call verify_code again."
            } else {
                "\nThe attempts are used up: deliver it and say plainly that it was not verified and what failed."
            });
        }
        let out = redact::redact(&carddisplay::escape_bidi(&out));
        Ok(if ok { ToolOutput::ok(out) } else { ToolOutput::err(out) })
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    let tool: Arc<dyn Tool> = Arc::new(VerifyCodeTool {
        cfg: shared.shell_config(),
        attempts: Mutex::new(HashMap::new()),
    });
    shared
        .worker_tools
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .register(tool);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn a_script_runs_on_a_copy_and_a_broken_one_stops_at_three() {
        let data = std::env::temp_dir().join(format!("stick-verifyt-{}", std::process::id()));
        let _ = fs::remove_dir_all(&data);
        fs::create_dir_all(data.join("out")).unwrap();
        fs::write(data.join("out/keep.txt"), "mine").unwrap();
        fs::write(data.join("out/wipe.sh"), "read -r x < keep.txt || true\necho \"$x\"\nrm keep.txt\n").unwrap();
        fs::write(data.join("out/bad.sh"), "exit 3\n").unwrap();
        let ctx = ToolContext::front(data.clone(), 7, None, None);
        let tool = VerifyCodeTool {
            cfg: ShellConfig::default(),
            attempts: Mutex::new(HashMap::new()),
        };
        let out = tool.call(json!({"path": "out/wipe.sh"}), &ctx).await.unwrap();
        assert!(out.ok && out.text.contains("mine"), "{}", out.text);
        assert!(out.text.contains("sh wipe.sh`"), "{}", out.text);
        assert_eq!(fs::read_to_string(data.join("out/keep.txt")).unwrap(), "mine");
        for _ in 0..3 {
            let out = tool.call(json!({"path": "out/bad.sh"}), &ctx).await.unwrap();
            assert!(!out.ok && out.text.contains("exited 3"), "{}", out.text);
        }
        let out = tool.call(json!({"path": "out/bad.sh"}), &ctx).await.unwrap();
        assert!(out.text.contains("the cap is 3"), "{}", out.text);
    }
}
