//! Loopback HTTP/1.1 webhook listener for Meta WhatsApp Cloud API.
//!
//! Handles Meta's `GET` subscription challenge handshake and `POST` event
//! deliveries verified with `X-Hub-Signature-256` (HMAC-SHA256 over raw body).
//! Replies `200 EVENT_RECEIVED` before dispatching events so Meta never hits
//! its 5-second webhook timeout.

use crate::{signature_ok, WhatsAppClient, MAX_BODY, MAX_HEADER};
use serde_json::Value;
use std::collections::HashMap;
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::task::JoinHandle;

fn find_bytes(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack.windows(needle.len()).position(|w| w == needle)
}

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn percent_decode(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Some(hi), Some(lo)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                out.push((hi << 4) | lo);
                i += 3;
                continue;
            }
        } else if bytes[i] == b'+' {
            out.push(b' ');
            i += 1;
            continue;
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn parse_query(q: &str) -> HashMap<String, String> {
    let mut map = HashMap::new();
    for pair in q.split('&') {
        if pair.is_empty() {
            continue;
        }
        let (k, v) = pair.split_once('=').unwrap_or((pair, ""));
        map.insert(percent_decode(k), percent_decode(v));
    }
    map
}

fn reason_phrase(status: u16) -> &'static str {
    match status {
        200 => "OK",
        400 => "Bad Request",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        408 => "Request Timeout",
        413 => "Payload Too Large",
        _ => "Error",
    }
}

async fn send_response(sock: &mut TcpStream, status: u16, ctype: &str, data: &[u8]) {
    let head = format!(
        "HTTP/1.1 {status} {}\r\nContent-Type: {ctype}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        reason_phrase(status),
        data.len()
    );
    let _ = sock.write_all(head.as_bytes()).await;
    let _ = sock.write_all(data).await;
    let _ = sock.flush().await;
}

async fn read_request(
    sock: &mut TcpStream,
) -> Result<(String, String, HashMap<String, String>, Vec<u8>), (u16, &'static [u8])> {
    let mut buf = Vec::with_capacity(4096);
    let mut tmp = [0u8; 4096];
    let header_end = loop {
        let n = tokio::time::timeout(Duration::from_secs(30), sock.read(&mut tmp))
            .await
            .map_err(|_| (408, b"timeout".as_slice()))?
            .map_err(|_| (400, b"closed".as_slice()))?;
        if n == 0 {
            return Err((400, b"closed"));
        }
        buf.extend_from_slice(&tmp[..n]);
        if let Some(pos) = find_bytes(&buf, b"\r\n\r\n") {
            break pos + 4;
        }
        if buf.len() > MAX_HEADER {
            return Err((400, b"headers too large"));
        }
    };

    let head = String::from_utf8_lossy(&buf[..header_end - 4]);
    let mut lines = head.split("\r\n");
    let req_line = lines.next().unwrap_or("");
    let parts: Vec<&str> = req_line.split(' ').collect();
    if parts.len() != 3 {
        return Err((400, b"bad request line"));
    }
    let method = parts[0].to_ascii_uppercase();
    let target = parts[1].to_string();

    let mut headers = HashMap::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }

    let content_len: usize = match headers.get("content-length") {
        None => 0,
        Some(raw) => match raw.trim() {
            "" => 0,
            s => s
                .parse::<usize>()
                .map_err(|_| (400, b"bad content-length".as_slice()))?,
        },
    };
    if content_len > MAX_BODY {
        return Err((413, b"body too large"));
    }

    let mut body = buf[header_end..].to_vec();
    while body.len() < content_len {
        let want = (content_len - body.len()).min(65536);
        let mut chunk = vec![0u8; want];
        let n = tokio::time::timeout(Duration::from_secs(30), sock.read(&mut chunk))
            .await
            .map_err(|_| (408, b"timeout".as_slice()))?
            .map_err(|_| (400, b"closed".as_slice()))?;
        if n == 0 {
            return Err((400, b"closed"));
        }
        body.extend_from_slice(&chunk[..n]);
    }
    body.truncate(content_len);
    Ok((method, target, headers, body))
}

pub(crate) fn spawn_listener(client: Arc<WhatsAppClient>, listener: TcpListener) -> JoinHandle<()> {
    tokio::spawn(async move {
        loop {
            tokio::select! {
                _ = client.stop_notify.notified() => {
                    if client.is_stopping() {
                        break;
                    }
                }
                accepted = listener.accept() => {
                    match accepted {
                        Ok((sock, peer)) => {
                            let me = Arc::clone(&client);
                            tokio::spawn(async move {
                                handle_conn(me, sock, peer).await;
                            });
                        }
                        Err(_) => {
                            if client.is_stopping() {
                                break;
                            }
                        }
                    }
                }
            }
        }
    })
}

async fn handle_conn(client: Arc<WhatsAppClient>, mut sock: TcpStream, peer: SocketAddr) {
    let (method, target, headers, body) = match read_request(&mut sock).await {
        Ok(req) => req,
        Err((status, msg)) => {
            send_response(&mut sock, status, "text/plain", msg).await;
            return;
        }
    };

    let (path, query_str) = target.split_once('?').unwrap_or((target.as_str(), ""));
    if path.trim_end_matches('/') != client.path().trim_end_matches('/') {
        send_response(&mut sock, 404, "text/plain", b"not found").await;
        return;
    }

    if method == "GET" {
        let q = parse_query(query_str);
        let mode = q.get("hub.mode").map(String::as_str).unwrap_or("");
        let token = q.get("hub.verify_token").map(String::as_str).unwrap_or("");
        let challenge = q.get("hub.challenge").map(String::as_str).unwrap_or("");
        if mode != "subscribe" {
            send_response(&mut sock, 400, "text/plain", b"bad mode").await;
            return;
        }
        let expected = client.creds().verify_token.as_str();
        if expected.is_empty()
            || !stick_safety::crypto::constant_time_eq(token.as_bytes(), expected.as_bytes())
        {
            eprintln!("[whatsapp] handshake refused: verify token does not match");
            send_response(&mut sock, 403, "text/plain", b"bad token").await;
            return;
        }
        let reply = if challenge.is_empty() {
            b"ok".as_slice()
        } else {
            challenge.as_bytes()
        };
        send_response(&mut sock, 200, "text/plain", reply).await;
        return;
    }

    if method != "POST" {
        send_response(&mut sock, 405, "text/plain", b"method not allowed").await;
        return;
    }

    let sig = headers
        .get("x-hub-signature-256")
        .map(String::as_str)
        .unwrap_or("");
    if !signature_ok(&body, sig, &client.creds().app_secret) {
        client.note_bad_signature(&peer.ip().to_string());
        send_response(&mut sock, 403, "text/plain", b"bad signature").await;
        return;
    }

    let Ok(payload) = serde_json::from_slice::<Value>(&body) else {
        send_response(&mut sock, 400, "text/plain", b"bad json").await;
        return;
    };

    // Ack Meta first so a slow turn never triggers webhook retries.
    send_response(&mut sock, 200, "text/plain", b"EVENT_RECEIVED").await;
    client.note_webhook();

    let events = client.inbound(&payload);
    if !events.is_empty() {
        client.enqueue_inbound(events);
    }
}
