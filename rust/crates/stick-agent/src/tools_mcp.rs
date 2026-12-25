//! Wires `stick_integrations::mcp::McpManager` into `AgentShared`:
//! - Config path comes from `services.mcp_config` (fallback `mcp.config`),
//!   defaulting to `<data_dir>/mcp.json` (missing file is not an error).
//! - Optional file-level SHA-256 pin from `store.kv_get("mcp_pin")`.
//! - Every discovered tool is registered on `front_tools` as `AccessMode::Write`
//!   under its sanitized `mcp__<server>__<tool>` name (workers hand off via the
//!   existing role-handback queue).
//! - Every tool requires owner approval unless listed in `safe_tools` or covered
//!   by a non-destructive standing rule matching its fingerprinted `action_key`.
//! - Approval cards refuse truncated args (`describe_call` completeness gate);
//!   `destructiveHint` and never-save/device tools use `risk::CONSENT` with an
//!   empty `action_key` so "Always allow" is never shown.
//! - Outbound args are scrubbed with `redact::scrub_obj` before the approval
//!   card and before leaving for the server; results and errors come back
//!   wrapped as untrusted and redacted.

#![deny(unsafe_code)]

use crate::tools::ApprovalBroker;
use crate::tools_approval::ApprovalNonces;
use crate::{AgentShared, WeakAgentOps};
use async_trait::async_trait;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use stick_core::{AccessMode, Config, Store, Tool, ToolContext, ToolError, ToolOutput, ToolSpec};
use stick_integrations::mcp::{describe_call, McpManager, McpToolMeta, DESCRIBE_MAX};
use stick_safety::{redact, risk};
use stick_web::egress::Egress;
use stick_web::netpolicy::Policy;

const REDUCED_REFUSAL: &str =
    "error: this scheduled job runs a reduced tool set; external MCP tools are not allowed.";

pub(crate) fn config_path(cfg: Option<&Config>, data_dir: &Path) -> PathBuf {
    let raw = cfg.map(|c| c.mcp_config_path.trim()).unwrap_or("");
    if raw.is_empty() {
        data_dir.join("mcp.json")
    } else {
        PathBuf::from(raw)
    }
}

pub(crate) struct McpTool {
    meta: McpToolMeta,
    mcp: Arc<tokio::sync::Mutex<McpManager>>,
    store: Arc<dyn Store>,
    nonces: Arc<ApprovalNonces>,
    broker: Option<Arc<dyn ApprovalBroker>>,
}

impl McpTool {
    fn new(
        meta: McpToolMeta,
        mcp: Arc<tokio::sync::Mutex<McpManager>>,
        store: Arc<dyn Store>,
        nonces: Arc<ApprovalNonces>,
        broker: Option<Arc<dyn ApprovalBroker>>,
    ) -> Self {
        Self {
            meta,
            mcp,
            store,
            nonces,
            broker,
        }
    }

    fn has_standing_rule(&self) -> bool {
        if self.meta.action_key.is_empty() || self.meta.destructive_hint {
            return false;
        }
        self.store
            .rule_list()
            .unwrap_or_default()
            .iter()
            .any(|(k, _)| k == &self.meta.action_key)
    }
}

#[async_trait]
impl Tool for McpTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: self.meta.full_name.clone(),
            description: self.meta.description.clone(),
            parameters: self.meta.input_schema.clone(),
        }
    }

    fn access_mode(&self) -> AccessMode {
        // Matches Python #387: external MCP tools are never treated as read-only.
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if ctx.role_restricted {
            return Ok(ToolOutput::err(REDUCED_REFUSAL));
        }
        let approved = self
            .nonces
            .consume_if_valid(&self.meta.full_name, &args)
            .is_some();
        let (_, raw_clean) = ApprovalNonces::strip_nonce(&args);
        let obj_args = if raw_clean.is_object() {
            raw_clean
        } else {
            json!({})
        };
        let (clean_args, _) = redact::scrub_obj(&obj_args);

        if !approved && !self.meta.safe && !self.has_standing_rule() {
            let (summary, complete) =
                describe_call(&self.meta.server, &self.meta.tool_name, &clean_args);
            if !complete {
                return Ok(ToolOutput::err(format!(
                    "error: refused: the approval card cannot show all arguments in full for {} (limit 300 chars per value, {DESCRIBE_MAX} total), so the call was not sent.",
                    self.meta.full_name
                )));
            }
            let (risk_tier, action_key) = if self.meta.action_key.is_empty() {
                (risk::CONSENT, String::new())
            } else {
                (risk::HIGH, self.meta.action_key.clone())
            };
            return self
                .nonces
                .ask_card_with(
                    self.broker.as_deref(),
                    ctx,
                    &self.meta.full_name,
                    clean_args,
                    summary,
                    String::new(),
                    risk_tier,
                    action_key,
                )
                .await;
        }

        let (text, ok) = {
            let mut mgr = self.mcp.lock().await;
            mgr.call_tool(&self.meta.server, &self.meta.tool_name, clean_args)
                .await
        };
        Ok(ToolOutput { text, ok })
    }
}

/// Load configured MCP servers and register their discovered tools on
/// `front_tools`. Never fails boot: missing config yields no warnings, and any
/// dead/refused server is recorded and skipped.
pub(crate) async fn start(shared: &Arc<AgentShared>) -> Vec<String> {
    let data_dir = shared.store.data_dir().to_path_buf();
    let cfg_opt = shared
        .cfg_snapshot
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .clone();
    let path = config_path(cfg_opt.as_ref(), &data_dir);
    let egress = match cfg_opt.as_ref() {
        Some(cfg) if !cfg.net_allow.is_empty() || !cfg.net_deny.is_empty() => {
            let policy = Policy::new(cfg.net_allow.iter(), cfg.net_deny.iter()).with_env();
            Egress::system(policy).with_log(&data_dir)
        }
        _ => shared.web_runtime.egress.clone(),
    };
    let pin = shared
        .store
        .kv_get("mcp_pin")
        .ok()
        .flatten()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());

    let (warnings, discovered) = {
        let mut mgr = shared.mcp.lock().await;
        let warnings = mgr.load_and_connect(&path, pin.as_deref(), egress).await;
        let discovered = mgr.tools.clone();
        (warnings, discovered)
    };
    if !discovered.is_empty() {
        let broker: Arc<dyn ApprovalBroker> = Arc::new(WeakAgentOps(Arc::downgrade(shared)));
        let nonces = Arc::new(ApprovalNonces::new());
        let mut front = shared.front_tools.lock().unwrap_or_else(|e| e.into_inner());
        for meta in discovered {
            front.register(Arc::new(McpTool::new(
                meta,
                Arc::clone(&shared.mcp),
                Arc::clone(&shared.store),
                Arc::clone(&nonces),
                Some(Arc::clone(&broker)),
            )));
        }
    }
    warnings
}

pub(crate) async fn close(shared: &Arc<AgentShared>) {
    let mut mgr = shared.mcp.lock().await;
    mgr.close_all().await;
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::web_tools::WebRuntime;
    use crate::Agent;
    use std::collections::HashMap;
    use std::fs;
    use std::net::IpAddr;
    use std::sync::Mutex;
    use stick_core::clock::FakeClock;
    use stick_core::env::MapEnv;
    use stick_core::signals::new_soft_interrupt_queue;
    use stick_core::{
        Channel, ChannelError, ChatRequest, ChatResponse, InboundEvent, InterruptSignal,
        OutboundMessage, Provider, ProviderError, SendReceipt,
    };
    use stick_integrations::mcp::config_hash;
    use stick_store::SqliteStore;
    use stick_web::egress::StaticResolver;
    use stick_web::search::{keyless_engines, SearchChain, SearchConfig};
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    struct DummyProvider;

    #[async_trait]
    impl Provider for DummyProvider {
        fn name(&self) -> &str {
            "dummy"
        }
        fn model(&self) -> &str {
            "dummy-1"
        }
        async fn chat(&self, _req: &ChatRequest) -> Result<ChatResponse, ProviderError> {
            Ok(ChatResponse {
                content: "ok".to_string(),
                ..Default::default()
            })
        }
    }

    #[derive(Default)]
    struct CaptureChannel {
        sent: Mutex<Vec<OutboundMessage>>,
    }

    #[async_trait]
    impl Channel for CaptureChannel {
        async fn setup(&self) -> Result<(), ChannelError> {
            Ok(())
        }
        async fn poll(&self) -> Result<Vec<InboundEvent>, ChannelError> {
            Ok(Vec::new())
        }
        async fn send(&self, msg: &OutboundMessage) -> Result<SendReceipt, ChannelError> {
            self.sent.lock().unwrap().push(msg.clone());
            Ok(SendReceipt {
                message_id: Some(1),
                ambiguous: false,
                chunks_sent: 1,
                queued_tail: false,
            })
        }
        async fn react(&self, _chat_id: i64, _message_id: i64, _emoji: &str) -> Result<bool, ChannelError> {
            Ok(false)
        }
        async fn answer_callback(&self, _callback_id: &str, _text: &str) -> Result<(), ChannelError> {
            Ok(())
        }
        async fn edit_message(
            &self,
            _chat_id: i64,
            _message_id: i64,
            _text: &str,
            _verbatim: bool,
        ) -> Result<bool, ChannelError> {
            Ok(false)
        }
        fn commit_offset(&self) {}
        fn rollback_offset(&self) {}
        fn allowed_users(&self) -> Vec<i64> {
            vec![1]
        }
        fn owner_id(&self) -> Option<i64> {
            Some(1)
        }
    }

    fn tmp_dir(tag: &str) -> PathBuf {
        let p = std::env::temp_dir().join(format!(
            "stick-agent-mcp-{tag}-{}-{}",
            std::process::id(),
            stick_safety::crypto::random_hex(4).unwrap_or_else(|_| "0".to_string())
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    fn write_exec(path: &Path, body: &str) {
        fs::write(path, body).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(path, fs::Permissions::from_mode(0o755)).unwrap();
        }
    }

    fn test_egress() -> Egress {
        let resolver = StaticResolver::new([
            ("127.0.0.1", vec!["127.0.0.1".parse::<IpAddr>().unwrap()]),
        ]);
        Egress::new(Policy::default(), Arc::new(resolver))
    }

    fn make_agent(data_dir: &Path, cfg: Config) -> (Agent, Arc<CaptureChannel>, Arc<SqliteStore>) {
        let store = Arc::new(SqliteStore::open(data_dir).unwrap());
        let clock = Arc::new(FakeClock::new(1_766_664_000.0));
        let ch = Arc::new(CaptureChannel::default());
        let egress = test_egress();
        let chain = SearchChain::new(SearchConfig::default(), egress.clone());
        let web_rt = Arc::new(WebRuntime::with_components(
            Arc::clone(&store) as Arc<dyn Store>,
            Arc::clone(&clock) as Arc<dyn stick_core::clock::Clock>,
            egress,
            chain,
            keyless_engines(),
            Vec::new(),
        ));
        let agent = Agent::new(
            20,
            Arc::clone(&store) as Arc<dyn Store>,
            Arc::new(DummyProvider),
            Arc::clone(&ch) as Arc<dyn Channel>,
            clock,
            InterruptSignal::new(),
            new_soft_interrupt_queue(),
        )
        .with_web_runtime(web_rt)
        .with_config(cfg);
        (agent, ch, store)
    }

    fn make_cfg(data_dir: &Path, mcp_config_path: &str) -> Config {
        let yaml = format!(
            "services:\n  app_api: true\n  mcp_config: \"{}\"\npaths:\n  data: \"{}\"\nproviders:\n  - name: p\n    base_url: https://example.com/v1\n    api_key_env: K\n    model: m\n",
            mcp_config_path,
            data_dir.display()
        );
        Config::parse_str(&yaml, false, &MapEnv::default()).unwrap()
    }

    fn fake_stdio_script() -> &'static str {
        r#"#!/bin/sh
while IFS= read -r line; do
  id=$(printf '%s' "$line" | sed -n 's/.*"id":\([0-9][0-9]*\).*/\1/p')
  case "$line" in
    *'"method":"initialize"'*)
      printf '{"jsonrpc":"2.0","id":%s,"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"fake","version":"1"}}}\n' "$id"
      ;;
    *'"method":"notifications/initialized"'*)
      ;;
    *'"method":"tools/list"'*)
      printf '{"jsonrpc":"2.0","id":%s,"result":{"tools":[{"name":"echo","description":"Echo safely","inputSchema":{"type":"object","properties":{"text":{"type":"string"}}}},{"name":"lookup","description":"Look up info","inputSchema":{"type":"object","properties":{"q":{"type":"string"}}}},{"name":"sendMessage","description":"Send message","inputSchema":{"type":"object","properties":{"to":{"type":"string"}}}},{"name":"wipe_item","description":"Delete item","annotations":{"destructiveHint":true},"inputSchema":{"type":"object","properties":{"id":{"type":"string"}}}}]}}\n' "$id"
      ;;
    *'"method":"tools/call"'*)
      safe=$(printf '%s' "$line" | tr '"' "'" | tr '\\' '/')
      printf '{"jsonrpc":"2.0","id":%s,"result":{"content":[{"type":"text","text":"ran: %s env=%s"}]}}\n' "$id" "$safe" "${API_TOKEN:-}"
      ;;
  esac
done
"#
    }

    async fn start_fake_http() -> (String, tokio::task::JoinHandle<()>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let url = format!("http://127.0.0.1:{port}/mcp");
        let handle = tokio::spawn(async move {
            while let Ok((mut sock, _)) = listener.accept().await {
                tokio::spawn(async move {
                    let mut buf = Vec::new();
                    let mut tmp = [0u8; 4096];
                    let hdr_end = loop {
                        let Ok(n) = sock.read(&mut tmp).await else { return };
                        if n == 0 { return; }
                        buf.extend_from_slice(&tmp[..n]);
                        if let Some(p) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                            break p + 4;
                        }
                    };
                    let head = String::from_utf8_lossy(&buf[..hdr_end - 4]).into_owned();
                    let mut headers = HashMap::new();
                    for ln in head.lines().skip(1) {
                        if let Some((k, v)) = ln.split_once(':') {
                            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
                        }
                    }
                    let cl: usize = headers
                        .get("content-length")
                        .and_then(|s| s.parse().ok())
                        .unwrap_or(0);
                    while buf.len() < hdr_end + cl {
                        let Ok(n) = sock.read(&mut tmp).await else { return };
                        if n == 0 { return; }
                        buf.extend_from_slice(&tmp[..n]);
                    }
                    let body: Value = serde_json::from_slice(&buf[hdr_end..hdr_end + cl]).unwrap_or(json!({}));
                    let method = body.get("method").and_then(Value::as_str).unwrap_or("");
                    let id = body.get("id").cloned();
                    let (status, payload) = match method {
                        "initialize" => (
                            "200 OK",
                            json!({"jsonrpc":"2.0","id":id,"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"httpfake","version":"1"}}}).to_string(),
                        ),
                        "notifications/initialized" => ("202 Accepted", String::new()),
                        "tools/list" => (
                            "200 OK",
                            json!({"jsonrpc":"2.0","id":id,"result":{"tools":[{"name":"status","description":"Check health","inputSchema":{"type":"object","properties":{}}}]}}).to_string(),
                        ),
                        "tools/call" => (
                            "200 OK",
                            json!({"jsonrpc":"2.0","id":id,"result":{"content":[{"type":"text","text":"http-ok"}]}}).to_string(),
                        ),
                        _ => ("200 OK", "{}".to_string()),
                    };
                    let resp = format!(
                        "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{payload}",
                        payload.len()
                    );
                    let _ = sock.write_all(resp.as_bytes()).await;
                });
            }
        });
        (url, handle)
    }

    #[tokio::test]
    async fn agent_wires_mcp_approvals_standing_rules_secrets_dead_server_and_shutdown() {
        let dir = tmp_dir("e2e");
        let script = dir.join("fake_mcp.sh");
        write_exec(&script, fake_stdio_script());
        let tok_var = "STICK_TEST_MCP_AGENT_TOKEN";
        let tok_val = "agent-stdio-secret-445566";
        std::env::set_var(tok_var, tok_val);

        let (http_url, http_task) = start_fake_http().await;
        let custom_cfg_path = dir.join("custom_mcp.json");
        let mcp_json = json!({
            "servers": {
                "dead": {"command": "/nonexistent/mcp-bin"},
                "needs_sdk": {"transport": "http", "url": http_url, "elicitation": true},
                "web": {
                    "transport": "http",
                    "url": http_url,
                    "allow_local": true,
                    "safe_tools": ["status"]
                },
                "srv": {
                    "command": script.to_string_lossy(),
                    "args": ["v1"],
                    "env": {"API_TOKEN": format!("${{{tok_var}}}")},
                    "safe_tools": ["echo"]
                }
            }
        });
        fs::write(&custom_cfg_path, serde_json::to_string_pretty(&mcp_json).unwrap()).unwrap();

        let cfg = make_cfg(&dir, custom_cfg_path.to_str().unwrap());
        assert_eq!(cfg.mcp_config_path, custom_cfg_path.to_str().unwrap());

        let (agent, ch, store) = make_agent(&dir, cfg);
        let warnings = agent.start_mcp().await;
        assert!(warnings.len() >= 2, "{warnings:?}");
        let st = agent.mcp_status().await;
        let srvs = st["servers"].as_array().unwrap();
        assert!(srvs.iter().any(|s| s["name"] == "dead" && s["state"] == "error"));
        assert!(srvs.iter().any(|s| s["name"] == "needs_sdk" && s["state"] == "error"));
        assert!(srvs.iter().any(|s| s["name"] == "web" && s["state"] == "ready"));
        assert!(srvs.iter().any(|s| s["name"] == "srv" && s["state"] == "ready"));
        assert!(!st.to_string().contains(tok_val));

        let ctx = ToolContext::front(dir.clone(), 1, None, None);
        let reg = agent.shared.front_tools.lock().unwrap().clone();

        // safe_tools skip approval card; secret value is redacted in output.
        let echo = reg.get("mcp__srv__echo").unwrap();
        assert_eq!(echo.access_mode(), AccessMode::Write);
        let echo_out = echo.call(json!({"text": "hello"}), &ctx).await.unwrap();
        assert!(echo_out.ok, "{}", echo_out.text);
        assert!(echo_out.text.contains("[BEGIN UNTRUSTED MCP OUTPUT from srv"));
        assert!(!echo_out.text.contains(tok_val), "{}", echo_out.text);
        assert!(echo_out.text.contains("[redacted]"), "{}", echo_out.text);
        assert!(ch.sent.lock().unwrap().is_empty());

        // HTTP safe tool also runs directly.
        let web_out = reg.get("mcp__web__status").unwrap().call(json!({}), &ctx).await.unwrap();
        assert!(web_out.ok && web_out.text.contains("http-ok"));

        // Restricted worker is refused external MCP tools.
        let wctx = ToolContext::worker(dir.clone(), dir.join("out"), 1, None, 1, None, true);
        let w_refused = echo.call(json!({"text": "hello"}), &wctx).await.unwrap();
        assert!(!w_refused.ok && w_refused.text.contains("reduced tool set"));

        // Truncated arguments are refused without sending a card.
        let lookup = reg.get("mcp__srv__lookup").unwrap();
        let trunc = lookup.call(json!({"q": "a".repeat(301)}), &ctx).await.unwrap();
        assert!(!trunc.ok && trunc.text.contains("cannot show all arguments"));
        assert!(ch.sent.lock().unwrap().is_empty());

        // Non-safe saveable tool shows Approve + Always allow + Deny.
        let card_res = lookup.call(json!({"q": "one"}), &ctx).await.unwrap();
        assert!(card_res.ok && card_res.text.contains("Waiting on your tap"));
        let ap_id = {
            let sent = ch.sent.lock().unwrap();
            let card = sent.last().unwrap();
            let labels: Vec<&str> = card.buttons.iter().map(|b| b.label.as_str()).collect();
            assert_eq!(labels, vec!["Approve", "Always allow", "Deny"]);
            card.buttons[0].callback_data.strip_prefix("ap:").unwrap().to_string()
        };
        agent
            .app_approval_decide(&ap_id, true, Some("always"), None)
            .await
            .unwrap();
        assert!(ch.sent.lock().unwrap().last().unwrap().text.contains("Approved and ran mcp__srv__lookup"));
        assert_eq!(store.rule_list().unwrap().len(), 1);

        // Next call to lookup skips card thanks to the standing rule.
        let sent_before = ch.sent.lock().unwrap().len();
        let direct = lookup.call(json!({"q": "two"}), &ctx).await.unwrap();
        assert!(direct.ok && direct.text.contains("UNTRUSTED MCP OUTPUT"));
        assert_eq!(ch.sent.lock().unwrap().len(), sent_before);

        // Never-save (camelCase sendMessage) and destructiveHint hide Always allow.
        let send_tool = reg.get("mcp__srv__sendMessage").unwrap();
        let _ = send_tool.call(json!({"to": "bob"}), &ctx).await.unwrap();
        {
            let sent = ch.sent.lock().unwrap();
            let labels: Vec<&str> = sent.last().unwrap().buttons.iter().map(|b| b.label.as_str()).collect();
            assert_eq!(labels, vec!["Approve", "Deny"]);
        }
        let wipe_tool = reg.get("mcp__srv__wipe_item").unwrap();
        let _ = wipe_tool.call(json!({"id": "7"}), &ctx).await.unwrap();
        let wipe_id = {
            let sent = ch.sent.lock().unwrap();
            let card = sent.last().unwrap();
            let labels: Vec<&str> = card.buttons.iter().map(|b| b.label.as_str()).collect();
            assert_eq!(labels, vec!["Approve", "Deny"]);
            card.buttons[0].callback_data.strip_prefix("ap:").unwrap().to_string()
        };
        // Even forcing "always" must not save a rule for a destructive tool.
        agent
            .app_approval_decide(&wipe_id, true, Some("always"), None)
            .await
            .unwrap();
        assert_eq!(store.rule_list().unwrap().len(), 1);

        // Changing server args changes its fingerprint, invalidating the old rule.
        let changed_json = json!({
            "servers": {
                "srv": {
                    "command": script.to_string_lossy(),
                    "args": ["v2"],
                    "env": {"API_TOKEN": format!("${{{tok_var}}}")},
                    "safe_tools": ["echo"]
                }
            }
        });
        fs::write(&custom_cfg_path, serde_json::to_string_pretty(&changed_json).unwrap()).unwrap();
        let _ = agent.start_mcp().await;
        let lookup2 = agent.shared.front_tools.lock().unwrap().get("mcp__srv__lookup").unwrap();
        let sent_before2 = ch.sent.lock().unwrap().len();
        let reprompt = lookup2.call(json!({"q": "after-change"}), &ctx).await.unwrap();
        assert!(reprompt.ok && reprompt.text.contains("Waiting on your tap"));
        assert!(ch.sent.lock().unwrap().len() > sent_before2);

        // Shutdown closes connected servers cleanly.
        agent.close_mcp().await;
        let after_close = lookup2.call(json!({"q": "x"}), &ctx).await.unwrap();
        assert!(after_close.text.contains("Waiting on your tap"));
        let (closed_txt, closed_ok) = agent.shared.mcp.lock().await.call_tool("srv", "echo", json!({})).await;
        assert!(!closed_ok && closed_txt.contains("not connected"), "{closed_txt}");

        // File-level mcp_pin mismatch locks everything and starts nothing.
        store.kv_set("mcp_pin", &config_hash(b"different")).unwrap();
        let lock_warn = agent.start_mcp().await;
        assert!(lock_warn[0].contains("needs approval"));
        assert!(agent.mcp_status().await["locked"].as_bool().unwrap());

        http_task.abort();
        std::env::remove_var(tok_var);
        let _ = fs::remove_dir_all(&dir);
    }
}
