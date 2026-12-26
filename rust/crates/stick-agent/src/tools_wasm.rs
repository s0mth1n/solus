//! `wasm_tool`: run a WebAssembly module as a sandboxed tool.
//!
//! A module has no syscalls, files or network of its own: it can only call
//! what the host hands it. This host hands it one log line. The import section
//! is read first and a module asking for anything else is refused by name. It
//! then runs under node inside the shell's sandbox, from a scratch copy, so
//! the folder it lives in is never the folder the sandbox opens.

#![deny(unsafe_code)]

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use async_trait::async_trait;
use serde_json::{json, Value};
use stick_core::{AccessMode, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};

use crate::tools::{run_shell_raw, ShellConfig};
use crate::tools_approval::str_arg;
use crate::tools_files::resolve_tool_path;
use crate::AgentShared;

const MAX_MODULE_BYTES: u64 = 4 * 1024 * 1024;
const TIMEOUT_S: u64 = 20;

const HOST_JS: &str = r#"
const fs = require('fs');
const src = fs.readFileSync(process.argv[2]);
const want = process.argv[3] || '';
const argJson = process.argv[4] || '[]';
const granted = JSON.parse(process.argv[5] || '[]');
let out = [];
const imports = {};
for (const name of granted) {
  const dot = name.indexOf('.');
  const mod = name.slice(0, dot), field = name.slice(dot + 1);
  imports[mod] = imports[mod] || {};
  imports[mod][field] = (x) => { if (out.length < 100) out.push(String(x)); };
}
WebAssembly.instantiate(src, imports).then(({ instance }) => {
  const name = want || ['run', 'main', '_start'].find(
    (n) => typeof instance.exports[n] === 'function');
  const fn = instance.exports[name];
  if (typeof fn !== 'function') {
    console.log(JSON.stringify({ error: 'no such export: ' + name }));
    return;
  }
  const value = fn(...JSON.parse(argJson));
  console.log(JSON.stringify({ value: typeof value === 'bigint' ? Number(value) : value,
                               logged: out }));
}).catch((e) => console.log(JSON.stringify({ error: String((e && e.message) || e) })));
"#;

fn uleb(blob: &[u8], i: &mut usize) -> Result<u64, String> {
    let mut value = 0u64;
    for shift in (0..64).step_by(7) {
        let byte = *blob.get(*i).ok_or("the module ends inside a length")?;
        *i += 1;
        value |= u64::from(byte & 0x7f) << shift;
        if byte & 0x80 == 0 {
            return Ok(value);
        }
    }
    Err("a length in the module is too long".to_string())
}

fn name_at(blob: &[u8], i: &mut usize) -> Result<String, String> {
    let len = uleb(blob, i)? as usize;
    let end = i.checked_add(len).filter(|e| *e <= blob.len());
    let end = end.ok_or("the module ends inside a name")?;
    let name = String::from_utf8_lossy(&blob[*i..end]).into_owned();
    *i = end;
    Ok(name)
}

/// Every import the module declares, as `module.field`.
fn imports(blob: &[u8]) -> Result<Vec<String>, String> {
    if blob.len() < 8 || &blob[..4] != b"\0asm" {
        return Err("not a WebAssembly module".to_string());
    }
    let mut i = 8;
    let mut out = Vec::new();
    while i < blob.len() {
        let section = blob[i];
        i += 1;
        let size = uleb(blob, &mut i)? as usize;
        let end = i.saturating_add(size).min(blob.len());
        if section == 2 {
            let count = uleb(blob, &mut i)?;
            for _ in 0..count {
                let module = name_at(blob, &mut i)?;
                let field = name_at(blob, &mut i)?;
                out.push(format!("{module}.{field}"));
                // Only a function import has a tail this can step over; the
                // other kinds are refused below, so nothing after them matters.
                let kind = *blob.get(i).ok_or("the module ends inside an import")?;
                i += 1;
                if kind != 0 {
                    return Err(format!(
                        "the module declares {module}.{field}, which is not a function, and this host grants only env.log"
                    ));
                }
                uleb(blob, &mut i)?;
            }
        }
        i = end;
    }
    Ok(out)
}

fn has_node() -> bool {
    std::env::var_os("PATH")
        .is_some_and(|p| std::env::split_paths(&p).any(|d| d.join("node").is_file()))
}

fn quote(s: &str) -> String {
    format!("'{}'", s.replace('\'', r"'\''"))
}

struct Scratch(PathBuf);

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

async fn run_module(
    module: &Path,
    export: &str,
    args: &Value,
    data_dir: &Path,
    cfg: &ShellConfig,
) -> Result<Value, String> {
    let size = fs::metadata(module).map_err(|_| "there is no module there".to_string())?.len();
    if size > MAX_MODULE_BYTES {
        return Err("that module is larger than 4 MB".to_string());
    }
    let blob = fs::read(module).map_err(|e| format!("I could not read the module: {e}"))?;
    let declared = imports(&blob)?;
    let denied: Vec<&str> = declared
        .iter()
        .map(String::as_str)
        .filter(|n| *n != "env.log")
        .collect();
    if !denied.is_empty() {
        return Err(format!(
            "the module declares {}, which this host does not grant (it grants: env.log)",
            denied.join(", ")
        ));
    }
    if !has_node() {
        return Err("this box has no WebAssembly runtime (node is not installed), so a wasm tool cannot run here".to_string());
    }
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let here = Scratch(std::env::temp_dir().join(format!("stick-wasm-{}-{nanos}", std::process::id())));
    fs::create_dir(&here.0).map_err(|e| e.to_string())?;
    let copy = here.0.join("module.wasm");
    let host = here.0.join("host.js");
    fs::write(&copy, &blob).map_err(|e| e.to_string())?;
    fs::write(&host, HOST_JS).map_err(|e| e.to_string())?;
    // Bare and relative names: the folder is the scratch copy, and the runner
    // moves absolute paths it does not know.
    let command = [
        "node",
        "--max-old-space-size=256",
        // the module's own memory is outside that heap: 4096 pages is 256 MB
        "--wasm-max-mem-pages=4096",
        "./host.js",
        "./module.wasm",
        export,
        &args.to_string(),
        &serde_json::to_string(&declared).unwrap_or_else(|_| "[]".to_string()),
    ]
    .map(quote)
    .join(" ");
    // Always confined and offline. Node reserves far more address space than
    // it uses, so the shell's address-space cap would stop it before line one.
    let mut boxed = cfg.clone();
    boxed.sandbox = true;
    boxed.network_unsandboxed = Some(false);
    boxed.mem_mb = 0;
    let out = run_shell_raw(&command, &here.0, data_dir, &boxed, "wasm", false, TIMEOUT_S).await;
    let said = out.text.lines().rev().find_map(|l| {
        serde_json::from_str::<Value>(l.trim())
            .ok()
            .filter(Value::is_object)
    });
    match said {
        Some(got) if out.ok => Ok(got),
        _ => Err(format!("the module did not run: {}", out.text.trim())),
    }
}

struct WasmTool {
    cfg: ShellConfig,
}

#[async_trait]
impl Tool for WasmTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "wasm_tool".to_string(),
            description: "Run a WebAssembly module as a sandboxed tool: no filesystem, no network, only the value it returns. Give the module's path in my folder, the export to call, and its arguments as a JSON list.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "export": {"type": "string"},
                    "args": {"type": "array"}
                },
                "required": ["path"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let raw = str_arg(&args, "path");
        if !raw.to_lowercase().ends_with(".wasm") {
            return Ok(ToolOutput::err("error: give the path of a .wasm module in my folder"));
        }
        let path = resolve_tool_path(raw, ctx, self.cfg.deny_cfg.as_ref(), true)?;
        let call_args = match args.get("args") {
            Some(Value::Array(a)) => Value::Array(a.clone()),
            _ => json!([]),
        };
        match run_module(&path, str_arg(&args, "export"), &call_args, &ctx.data_dir, &self.cfg).await {
            Ok(got) => {
                if let Some(why) = got.get("error").and_then(Value::as_str) {
                    return Ok(ToolOutput::err(format!("error: {why}")));
                }
                let mut text = format!(
                    "the module returned {}",
                    got.get("value").unwrap_or(&Value::Null)
                );
                if let Some(logged) = got.get("logged").and_then(Value::as_array) {
                    if !logged.is_empty() {
                        text.push_str(&format!("\nit logged {}", Value::Array(logged.clone())));
                    }
                }
                Ok(ToolOutput::ok(text))
            }
            Err(e) => Ok(ToolOutput::err(format!("error: {e}"))),
        }
    }
}

pub(crate) fn register(shared: &Arc<AgentShared>) {
    let tool: Arc<dyn Tool> = Arc::new(WasmTool {
        cfg: shared.shell_config(),
    });
    for set in [&shared.front_tools, &shared.worker_tools] {
        set.lock()
            .unwrap_or_else(|e| e.into_inner())
            .register(Arc::clone(&tool));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const ADD: &[u8] = &[
        0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00, 0x01, 0x07, 0x01, 0x60, 0x02, 0x7f, 0x7f,
        0x01, 0x7f, 0x03, 0x02, 0x01, 0x00, 0x07, 0x07, 0x01, 0x03, 0x61, 0x64, 0x64, 0x00, 0x00,
        0x0a, 0x09, 0x01, 0x07, 0x00, 0x20, 0x00, 0x20, 0x01, 0x6a, 0x0b,
    ];

    fn ctx_with(label: &str, blob: &[u8]) -> ToolContext {
        let data = std::env::temp_dir().join(format!("stick-wasmt-{label}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&data);
        fs::create_dir_all(data.join("out")).unwrap();
        fs::write(data.join("out/m.wasm"), blob).unwrap();
        ToolContext::front(data, 7, None, None)
    }

    async fn run(ctx: &ToolContext, args: Value) -> ToolOutput {
        let tool = WasmTool {
            cfg: ShellConfig::default(),
        };
        tool.call(args, ctx).await.unwrap()
    }

    #[tokio::test]
    async fn a_module_runs_and_returns_its_value() {
        if !has_node() {
            return;
        }
        let ctx = ctx_with("add", ADD);
        let out = run(&ctx, json!({"path": "out/m.wasm", "export": "add", "args": [2, 40]})).await;
        assert!(out.ok && out.text.contains("returned 42"), "{}", out.text);
        let out = run(&ctx, json!({"path": "out/m.wasm", "export": "nope"})).await;
        assert!(!out.ok && out.text.contains("no such export"), "{}", out.text);
    }

    #[tokio::test]
    async fn a_module_that_wants_more_than_a_log_line_is_refused_by_name() {
        // imports wasi.fd_write
        let blob = b"\0asm\x01\0\0\0\x02\x11\x01\x04wasi\x08fd_write\0\0";
        let ctx = ctx_with("deny", blob);
        let out = run(&ctx, json!({"path": "out/m.wasm"})).await;
        assert!(!out.ok && out.text.contains("wasi.fd_write"), "{}", out.text);
    }

    #[tokio::test]
    async fn a_module_cannot_take_all_the_memory() {
        if !has_node() {
            return;
        }
        // () -> i32: memory.grow(5000 pages), which answers -1 when refused
        let blob = b"\0asm\x01\0\0\0\x01\x05\x01\x60\0\x01\x7f\x03\x02\x01\0\x05\x03\x01\0\x01\x07\x07\x01\x03run\0\0\x0a\x09\x01\x07\0\x41\x88\x27\x40\0\x0b";
        let ctx = ctx_with("grow", blob);
        let out = run(&ctx, json!({"path": "out/m.wasm"})).await;
        assert!(out.ok && out.text.contains("returned -1"), "{}", out.text);
    }
}
