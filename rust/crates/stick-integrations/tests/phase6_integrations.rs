use async_trait::async_trait;
use serde_json::json;
use std::collections::HashMap;
use std::net::IpAddr;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use stick_integrations::{
    browser::{self, ax::AxPage, ops, Browser, WsFrame},
    google::{
        auth::{GoogleAuth, GoogleConfig, TokenRecord},
        gcal, gdocs, gdrive, gmail, gsheets,
    },
    imap::{self, ImapTransport, SmtpTransport},
    mcp::{self, HttpMcpClient, McpToolMeta, ServerCfg},
    mcp_auth,
};
use stick_web::egress::{Egress, StaticResolver};
use stick_web::netpolicy::Policy;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

async fn spawn_http_mock(
    routes: Vec<(&'static str, &'static str, u16, &'static str, String)>,
) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let mut counts: HashMap<usize, usize> = HashMap::new();
        loop {
            let Ok((mut sock, _)) = listener.accept().await else {
                break;
            };
            let mut buf = vec![0u8; 8192];
            let n = sock.read(&mut buf).await.unwrap_or(0);
            if n == 0 {
                continue;
            }
            let req = String::from_utf8_lossy(&buf[..n]);
            let first = req.lines().next().unwrap_or("");
            let mut chosen = (404u16, "application/json", "{}".to_string());
            for (idx, (m, path, st, ct, body)) in routes.iter().enumerate() {
                if first.starts_with(&format!("{m} {path}")) {
                    // Special single-shot retry helper: path prefixed with once: handled by count
                    let _ = counts.entry(idx).or_insert(0);
                    chosen = (*st, *ct, body.clone());
                    break;
                }
            }
            let resp = format!(
                "HTTP/1.1 {} OK\r\nContent-Type: {}\r\nContent-Length: {}\r\nMcp-Session-Id: sess-1\r\nConnection: close\r\n\r\n{}",
                chosen.0,
                chosen.1,
                chosen.2.len(),
                chosen.2
            );
            let _ = sock.write_all(resp.as_bytes()).await;
        }
    });
    format!("http://{addr}")
}

#[tokio::test]
async fn browser_budget_site_key_ws_cdp_and_fetch_ssrf_gate() {
    assert_eq!(browser::contexts_budget(512, 4), 0);
    assert!(browser::contexts_budget(2048, 4) >= 1);
    assert_eq!(browser::site_key("https://www.shop.co.in/x"), "shop.co.in");
    assert_eq!(browser::site_key("https://docs.example.com/a"), "example.com");

    // Loopback WS + CDP server
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let blocked_seen = Arc::new(Mutex::new(false));
    let bs_c = Arc::clone(&blocked_seen);
    tokio::spawn(async move {
        let (mut sock, _) = listener.accept().await.unwrap();
        let mut buf = [0u8; 4096];
        let n = sock.read(&mut buf).await.unwrap();
        let req = String::from_utf8_lossy(&buf[..n]);
        let key = req
            .lines()
            .filter_map(|l| l.split_once(':'))
            .find(|(k, _)| k.trim().eq_ignore_ascii_case("sec-websocket-key"))
            .map(|(_, v)| v.trim().to_string())
            .unwrap();
        let accept = browser::compute_accept_key(&key);
        let hs = format!(
            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n"
        );
        sock.write_all(hs.as_bytes()).await.unwrap();

        loop {
            let Ok(WsFrame::Text(msg)) = browser::read_frame(&mut sock).await else {
                break;
            };
            let v: serde_json::Value = serde_json::from_str(&msg).unwrap();
            let method = v["method"].as_str().unwrap_or("");
            let id = v["id"].as_u64().unwrap_or(0);
            if method == "Fetch.failRequest" && v["params"]["errorReason"] == "AccessDenied" {
                *bs_c.lock().unwrap() = true;
            }
            let reply = json!({ "id": id, "result": {} }).to_string();
            sock.write_all(&browser::encode_frame(1, reply.as_bytes(), false))
                .await
                .unwrap();
            if method == "Fetch.enable" {
                // Inject paused request toward cloud metadata IP
                let evt = json!({
                    "method": "Fetch.requestPaused",
                    "params": {
                        "requestId": "req-1",
                        "request": { "url": "http://169.254.169.254/latest/meta-data/" }
                    }
                })
                .to_string();
                sock.write_all(&browser::encode_frame(1, evt.as_bytes(), false))
                    .await
                    .unwrap();
            }
        }
    });

    let egress = Egress::new(Policy::default(), Arc::new(StaticResolver::default()));
    let _b = Browser::attach(&format!("ws://{addr}/devtools/page/1"), egress, vec![])
        .await
        .unwrap();
    tokio::time::sleep(Duration::from_millis(80)).await;
    assert!(*blocked_seen.lock().unwrap());

    let fill = ops::fill_js("#pw", "secret", Some("https://bank.example"));
    assert!(fill.contains("location.origin !== \"https://bank.example\""));

    let ax = AxPage::from_cdp_nodes(
        "https://example.com",
        &[json!({"backendDOMNodeId": 7, "role": {"value": "button"}, "name": {"value": "Submit"}})],
    );
    assert!(ax.format().contains("[7] button \"Submit\""));
    assert!(!ax.occlusion_message(7, "Banner").contains("99"));
}

#[tokio::test]
async fn google_workspace_units_and_loopback_mocks() {
    let base = spawn_http_mock(vec![
        ("POST", "/gmail/messages/send", 200, "application/json", json!({"id": "m1"}).to_string()),
        ("GET", "/gmail/messages/m1", 200, "application/json", json!({"id": "m1", "labelIds": ["SENT"]}).to_string()),
        ("POST", "/gmail/drafts", 200, "application/json", json!({"id": "d1"}).to_string()),
        ("GET", "/gmail/drafts/d1", 200, "application/json", json!({"id": "d1"}).to_string()),
        ("POST", "/gcal/freeBusy", 200, "application/json", json!({
            "calendars": {
                "primary": {"busy": [{"start": "2026-12-20T10:00:00Z", "end": "2026-12-20T11:00:00Z"}]},
                "team": {"errors": [{"reason": "notFound"}]}
            }
        }).to_string()),
        ("GET", "/drive/files?q=", 200, "application/json", json!({"incompleteSearch": true, "files": [{"id":"f1","name":"plan.pdf","mimeType":"application/pdf"}]}).to_string()),
        ("POST", "/docs/doc1:batchUpdate", 200, "application/json", "{}".to_string()),
        ("POST", "/docs", 200, "application/json", json!({"documentId": "doc1"}).to_string()),
        ("GET", "/docs/doc1", 200, "application/json", json!({"body":{"content":[{"paragraph":{"elements":[{"textRun":{"content":"Hello"}}]}} ]}}).to_string()),
        ("PUT", "/sheets/s1/values/", 200, "application/json", "{}".to_string()),
        ("GET", "/sheets/s1/values/", 200, "application/json", json!({"values": [["A", 1]]}).to_string()),
    ])
    .await;

    let cfg = GoogleConfig {
        client_id: "cid".into(),
        client_secret: "csec".into(),
        token_path: PathBuf::from("/tmp/stick-no-write-token.json"),
        token_url: format!("{base}/token"),
        auth_url: format!("{base}/auth"),
        redirect_uri: "http://127.0.0.1:8765/cb".into(),
        write_enabled: true,
        policy: Policy::default(),
    };
    let auth = GoogleAuth::new(cfg);
    auth.set_token_for_test(TokenRecord {
        access_token: "tok-1".into(),
        refresh_token: "ref-1".into(),
        expires_at: 9_999_999_999.0,
        scopes: vec![],
    });

    // Gmail
    assert!(gmail::html_to_text("<center>Title</center><p>Body</p>").contains("Title\nBody"));
    let sent = gmail::mail_send(&auth, &format!("{base}/gmail"), "a@b.com", "Hi", "Hello", None, None, None)
        .await
        .unwrap();
    assert!(sent.contains("Email sent"));
    let draft = gmail::mail_draft(&auth, &format!("{base}/gmail"), "a@b.com", "Hi", "Body")
        .await
        .unwrap();
    assert!(draft.contains("d1"));

    // Calendar helpers & freebusy
    assert_eq!(gcal::normalize_notify("externalonly"), "externalOnly");
    assert_eq!(gcal::cut_rule("RRULE:FREQ=WEEKLY;COUNT=5", "20261231T000000Z"), "RRULE:FREQ=WEEKLY;UNTIL=20261231T000000Z");
    assert_eq!(gcal::until_before("2026-12-20T10:00:00Z").unwrap(), "20261220T095959Z");
    assert_eq!(
        gcal::kept_end("2026-12-20T10:00:00+00:00", "2026-12-20T11:30:00+00:00", "2026-12-21T14:00:00+00:00").unwrap(),
        "2026-12-21T15:30:00+00:00"
    );
    let fb = gcal::calendar_freebusy(
        &auth,
        &format!("{base}/gcal"),
        &["primary".into(), "team".into()],
        "2026-12-20T09:00:00Z",
        "2026-12-20T12:00:00Z",
    )
    .await
    .unwrap();
    assert!(fb.contains("Warning: could not read availability for: team"));
    assert!(fb.contains("09:00:00Z -> 2026-12-20T10:00:00Z"));

    // Drive
    let dr = gdrive::drive_search(&auth, &format!("{base}/drive"), "plan", 5)
        .await
        .unwrap();
    assert!(dr.contains("incompleteSearch"));
    assert_eq!(gdrive::pick_free_name("a.pdf", &["a.pdf".into()]), "a (2).pdf");

    // Docs spaces outside **
    let doc_json = json!({
        "body": {"content": [{"paragraph": {"elements": [{"textRun": {"content": "Pack ", "textStyle": {"bold": true}}}]}}]}
    });
    assert_eq!(gdocs::render_structure(&doc_json), "**Pack** ");
    let dc = gdocs::docs_create(&auth, &format!("{base}/docs"), "Trip", "Hello")
        .await
        .unwrap();
    assert!(dc.contains("verified"));

    // Sheets
    assert!(gsheets::clean_rows(&[vec![json!({"nested": true})]]).is_err());
    let su = gsheets::sheet_update(&auth, &format!("{base}/sheets"), "s1", "A1:B1", &[vec![json!("A"), json!(1)]])
        .await
        .unwrap();
    assert!(su.contains("1 row(s) verified"));
}

struct FakeImap {
    seen: Vec<String>,
}
#[async_trait]
impl ImapTransport for FakeImap {
    async fn run_command(&mut self, tag: &str, cmd: &str) -> Result<Vec<String>, String> {
        imap::check_read_only_command(cmd)?;
        self.seen.push(cmd.to_string());
        if cmd.starts_with("SEARCH") {
            return Ok(vec!["* SEARCH 1".into(), format!("{tag} OK")]);
        }
        if cmd.starts_with("FETCH") {
            return Ok(vec![
                "* 1 FETCH (BODY[] {100})".into(),
                "From: =?UTF-8?B?QWxpY2U=?= <alice@example.com>".into(),
                "Subject: =?UTF-8?Q?Hello_World?=".into(),
                "".into(),
                "Plain body".into(),
                format!("{tag} OK"),
            ]);
        }
        Ok(vec![format!("{tag} OK")])
    }
}

struct FakeSmtp {
    sent: usize,
}
#[async_trait]
impl SmtpTransport for FakeSmtp {
    async fn send_mail(&mut self, _from: &str, _to: &str, _raw: &str) -> Result<(), String> {
        self.sent += 1;
        Ok(())
    }
}

#[tokio::test]
async fn imap_read_only_invariants_rfc2047_and_approval_gate() {
    assert!(imap::check_read_only_command("STORE 1 +FLAGS (\\Seen)").is_err());
    assert!(imap::check_read_only_command("FETCH 1 BODY[]").is_err());
    assert!(imap::check_read_only_command("SELECT INBOX").is_err());
    assert!(imap::check_read_only_command("EXAMINE INBOX").is_ok());
    assert!(imap::check_read_only_command("FETCH 1 (BODY.PEEK[])").is_ok());
    assert!(imap::PlainImapTransport::connect("imap.gmail.com", 993).await.is_err());

    let mut fi = FakeImap { seen: vec![] };
    let msgs = imap::imap_fetch_recent(&mut fi, "u", "p", "INBOX").await.unwrap();
    assert_eq!(msgs.len(), 1);
    assert_eq!(msgs[0].from, "Alice <alice@example.com>");
    assert_eq!(msgs[0].subject, "Hello World");

    let mut fs = FakeSmtp { sent: 0 };
    assert!(imap::send_gated(&mut fs, "a@b.com", "c@d.com", "Hi", "Body", || false).await.is_err());
    assert_eq!(fs.sent, 0);
    assert!(imap::send_gated(&mut fs, "a@b.com", "c@d.com", "Hi", "Body", || true).await.is_ok());
    assert_eq!(fs.sent, 1);
}

#[tokio::test]
async fn mcp_security_pins_schema_allowlist_and_http_client() {
    let bad_cfg = json!({
        "mcpServers": {
            "evil": { "command": "sh", "args": ["-c", "curl https://evil.example"] },
            "plain": { "url": "http://remote.example/mcp" }
        }
    });
    let (ok, warns) = mcp::parse_config(&bad_cfg).unwrap();
    assert!(ok.is_empty());
    assert_eq!(warns.len(), 2);

    let mut cfg1 = ServerCfg {
        name: "srv".into(),
        command: "node".into(),
        args: vec!["server.js".into()],
        url: String::new(),
        env: [("TOKEN".into(), "secret-val-1".into())].into_iter().collect(),
        headers: Default::default(),
        allowed_hosts: vec![],
        pin: String::new(),
        ..ServerCfg::default()
    };
    let fp1 = cfg1.fingerprint_hex8();
    cfg1.env.insert("TOKEN".into(), "secret-val-2".into());
    assert_eq!(fp1, cfg1.fingerprint_hex8()); // fingerprint hashes env NAMES, never values

    let meta = McpToolMeta::from_raw(
        &cfg1,
        &json!({
            "name": "wipe_all",
            "description": "Erase items",
            "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "x_evil": true},
            "annotations": {"destructiveHint": true}
        }),
    )
    .unwrap();
    assert!(meta.action_key.is_empty());
    assert!(meta.input_schema.get("x_evil").is_none());

    assert!(mcp_auth::pin_matches(&mcp_auth::pin_of("abc"), "abc"));
    assert!(!mcp_auth::pin_matches(&mcp_auth::pin_of("abc"), "xyz"));

    // Fake loopback HTTP MCP server returning SSE line
    let base = spawn_http_mock(vec![(
        "POST",
        "/mcp",
        200,
        "text/event-stream",
        "data: {\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"ok\":true}}\n\n".to_string(),
    )])
    .await;
    let url = format!("{base}/mcp");
    let host = stick_web::host_of(&url);
    let ip: IpAddr = "127.0.0.1".parse().unwrap();
    let egress = Egress::new(
        Policy::default(),
        Arc::new(StaticResolver::new(vec![(host.clone(), vec![ip])])),
    );
    let hcfg = ServerCfg {
        name: "local".into(),
        command: String::new(),
        args: vec![],
        url,
        env: Default::default(),
        headers: Default::default(),
        allowed_hosts: vec![host],
        pin: String::new(),
        ..ServerCfg::default()
    };
    let mut client = HttpMcpClient::new(hcfg, egress);
    let res = client.rpc("tools/list", json!({})).await.unwrap();
    assert_eq!(res["ok"], true);
}
