//! The WhatsApp door against a fake Meta on loopback.

use serde_json::{json, Value};
use std::sync::{Arc, Mutex};
use stick_core::clock::SystemClock;
use stick_core::{Channel, OutboundMessage, Store};
use stick_store::SqliteStore;
use stick_whatsapp::{sign_body, Credentials, WhatsAppClient};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

const SECRET: &str = "app-secret-for-tests";
const OWNER: &str = "919800000001";

/// Accepts Graph API sends and keeps their bodies.
async fn fake_meta() -> (String, Arc<Mutex<Vec<Value>>>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let seen: Arc<Mutex<Vec<Value>>> = Arc::default();
    let kept = Arc::clone(&seen);
    tokio::spawn(async move {
        loop {
            let Ok((mut sock, _)) = listener.accept().await else {
                return;
            };
            let mut buf = Vec::new();
            let mut chunk = [0u8; 4096];
            loop {
                let n = sock.read(&mut chunk).await.unwrap_or(0);
                if n == 0 {
                    break;
                }
                buf.extend_from_slice(&chunk[..n]);
                let text = String::from_utf8_lossy(&buf);
                let Some((head, body)) = text.split_once("\r\n\r\n") else {
                    continue;
                };
                let want = head
                    .lines()
                    .find_map(|l| l.to_ascii_lowercase().strip_prefix("content-length:").map(str::trim).map(str::to_string))
                    .and_then(|v| v.parse::<usize>().ok())
                    .unwrap_or(0);
                if body.len() >= want {
                    break;
                }
            }
            let text = String::from_utf8_lossy(&buf);
            if let Some((_, body)) = text.split_once("\r\n\r\n") {
                if let Ok(v) = serde_json::from_str::<Value>(body) {
                    kept.lock().unwrap().push(v);
                }
            }
            let reply = br#"{"messages":[{"id":"wamid.OUT1"}]}"#;
            let head = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                reply.len()
            );
            let _ = sock.write_all(head.as_bytes()).await;
            let _ = sock.write_all(reply).await;
        }
    });
    (base, seen)
}

fn delivery(from: &str, id: &str, text: &str) -> Vec<u8> {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs();
    json!({"entry": [{"changes": [{"value": {"messages": [{
        "from": from, "id": id, "timestamp": now.to_string(),
        "type": "text", "text": {"body": text}
    }]}}]}]})
    .to_string()
    .into_bytes()
}

#[tokio::test]
async fn only_signed_messages_from_his_number_get_in() {
    let dir = std::env::temp_dir().join(format!("stick-wa-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&dir).unwrap());
    let (graph, sent) = fake_meta().await;
    let wa = Arc::new(
        WhatsAppClient::new(
            Credentials {
                phone_number_id: "111".to_string(),
                access_token: "access-token-for-tests".to_string(),
                app_secret: SECRET.to_string(),
                verify_token: "verify-me".to_string(),
                allowed: vec![OWNER.to_string()],
            },
            graph,
            "v20.0",
            "127.0.0.1",
            0,
            "/webhook",
            store,
            Arc::new(SystemClock),
        )
        .unwrap(),
    );
    assert!(wa.start_guarded().await);
    let url = format!("http://127.0.0.1:{}/webhook", wa.port());
    let http = reqwest::Client::new();

    // Meta's subscription check is answered only with the right token.
    let good = http
        .get(format!("{url}?hub.mode=subscribe&hub.verify_token=verify-me&hub.challenge=42"))
        .send()
        .await
        .unwrap();
    assert_eq!(good.text().await.unwrap(), "42");
    let bad = http
        .get(format!("{url}?hub.mode=subscribe&hub.verify_token=guess&hub.challenge=42"))
        .send()
        .await
        .unwrap();
    assert_eq!(bad.status().as_u16(), 403);

    let post = |body: Vec<u8>, secret: &str| {
        let sig = sign_body(&body, secret);
        http.post(&url).header("X-Hub-Signature-256", sig).body(body).send()
    };
    // A forged delivery and a stranger's are both kept out.
    let forged = post(delivery(OWNER, "wamid.F", "rm everything"), "not-the-secret").await.unwrap();
    assert_eq!(forged.status().as_u16(), 403);
    let stranger = post(delivery("15550000000", "wamid.S", "hello"), SECRET).await.unwrap();
    assert_eq!(stranger.status().as_u16(), 200);
    let mine = post(delivery(OWNER, "wamid.M", "what is up"), SECRET).await.unwrap();
    assert_eq!(mine.status().as_u16(), 200);

    let got = tokio::time::timeout(std::time::Duration::from_secs(5), wa.poll())
        .await
        .unwrap()
        .unwrap();
    let texts: Vec<&str> = got.iter().map(|e| e.text.as_str()).collect();
    assert_eq!(texts, vec!["what is up"]);

    // The reply goes to that number through the Graph API.
    wa.send(&OutboundMessage::plain(got[0].chat_id, "All quiet.", None)).await.unwrap();
    let out = sent.lock().unwrap();
    assert_eq!(out.len(), 1, "{out:?}");
    assert_eq!(out[0]["to"], OWNER);
    assert!(out[0].to_string().contains("All quiet."), "{out:?}");
    let _ = std::fs::remove_dir_all(&dir);
}
