//! His tools, lent to another agent program on this machine (MCP over HTTP).
//! Off unless `STICK_MCP_TOKEN` is set and `mcp_server.tools` names some. It
//! listens on loopback only, wants the token on every request, refuses anything
//! a web page sends, and what it is given to run is read-only.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use async_trait::async_trait;
use serde_json::{json, Value};
use stick_safety::crypto::constant_time_eq;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

const MAX_HEAD: usize = 16 * 1024;
const MAX_BODY: usize = 1024 * 1024;
const TIMEOUT: Duration = Duration::from_secs(90);
/// A token shorter than this is a guess away from everything he lends.
const MIN_TOKEN: usize = 16;

/// What the agent lends: the list, and running one of them.
#[async_trait]
pub trait LendTools: Send + Sync {
    /// (name, description, JSON schema of the arguments)
    fn lent(&self) -> Vec<(String, String, Value)>;
    /// (text, is_error)
    async fn run(&self, name: &str, args: Value) -> (String, bool);
}

pub struct McpServe {
    token: String,
    tools: Arc<dyn LendTools>,
}

impl McpServe {
    pub fn new(token: &str, tools: Arc<dyn LendTools>) -> Result<Arc<Self>, String> {
        let token = token.trim().to_string();
        if token.len() < MIN_TOKEN {
            return Err(format!("STICK_MCP_TOKEN needs at least {MIN_TOKEN} characters; tool lending stays off"));
        }
        Ok(Arc::new(Self { token, tools }))
    }

    /// Listen on loopback until the returned task is stopped.
    pub async fn serve(self: Arc<Self>, port: u16) -> Result<(SocketAddr, tokio::task::JoinHandle<()>), String> {
        let listener = TcpListener::bind(("127.0.0.1", port)).await.map_err(|e| format!("tool lending on port {port}: {e}"))?;
        let addr = listener.local_addr().map_err(|e| e.to_string())?;
        let task = tokio::spawn(async move {
            let slots = Arc::new(tokio::sync::Semaphore::new(8));
            loop {
                let Ok((socket, _)) = listener.accept().await else {
                    tokio::time::sleep(Duration::from_secs(1)).await;
                    continue;
                };
                let Ok(slot) = Arc::clone(&slots).try_acquire_owned() else { continue };
                let server = Arc::clone(&self);
                tokio::spawn(async move {
                    let _ = tokio::time::timeout(TIMEOUT, server.connection(socket)).await;
                    drop(slot);
                });
            }
        });
        Ok((addr, task))
    }

    async fn connection(&self, mut socket: TcpStream) {
        let (status, body) = self.answer(&mut socket).await;
        let reason = match status {
            200 => "OK",
            202 => "Accepted",
            400 => "Bad Request",
            401 => "Unauthorized",
            403 => "Forbidden",
            404 => "Not Found",
            405 => "Method Not Allowed",
            _ => "Payload Too Large",
        };
        let reply = format!(
            "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        );
        let _ = socket.write_all(reply.as_bytes()).await;
    }

    async fn answer(&self, socket: &mut TcpStream) -> (u16, String) {
        let bad = (400, String::new());
        let mut data = Vec::new();
        let mut chunk = [0u8; 4096];
        let head_end = loop {
            if let Some(at) = data.windows(4).position(|w| w == b"\r\n\r\n") {
                break at;
            }
            match socket.read(&mut chunk).await {
                Ok(n) if n > 0 && data.len() + n <= MAX_HEAD => data.extend_from_slice(&chunk[..n]),
                _ => return bad,
            }
        };
        let head = String::from_utf8_lossy(&data[..head_end]).into_owned();
        let mut lines = head.split("\r\n");
        let mut first = lines.next().unwrap_or("").split(' ');
        let (method, path) = (first.next().unwrap_or(""), first.next().unwrap_or(""));
        let header = |name: &str| {
            head.split("\r\n")
                .skip(1)
                .filter_map(|l| l.split_once(':'))
                .find(|(k, _)| k.trim().eq_ignore_ascii_case(name))
                .map(|(_, v)| v.trim().to_string())
        };
        // a browser always says where it is from; an agent program does not
        if header("origin").is_some() {
            return (403, String::new());
        }
        let given = header("authorization").unwrap_or_default();
        let given = given.strip_prefix("Bearer ").unwrap_or("");
        if !constant_time_eq(given.as_bytes(), self.token.as_bytes()) {
            return (401, String::new());
        }
        if path.trim_end_matches('/') != "/mcp" {
            return (404, String::new());
        }
        if method != "POST" {
            return (405, String::new());
        }
        let Some(declared) = header("content-length").and_then(|n| n.parse::<usize>().ok()) else {
            return bad;
        };
        if declared > MAX_BODY {
            return (413, String::new());
        }
        let mut body = data[head_end + 4..].to_vec();
        while body.len() < declared {
            match socket.read(&mut chunk).await {
                Ok(n) if n > 0 => body.extend_from_slice(&chunk[..n]),
                _ => return bad,
            }
        }
        body.truncate(declared);
        match serde_json::from_slice::<Value>(&body) {
            Ok(message) => match self.dispatch(&message).await {
                Some(reply) => (200, reply.to_string()),
                None => (202, String::new()),
            },
            Err(_) => bad,
        }
    }

    /// One JSON-RPC message; a notification gets no reply.
    async fn dispatch(&self, message: &Value) -> Option<Value> {
        let id = message.get("id")?.clone();
        let params = message.get("params").cloned().unwrap_or(Value::Null);
        let result = match message.get("method").and_then(Value::as_str).unwrap_or("") {
            "initialize" => json!({
                "protocolVersion": crate::mcp::PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "stick", "version": env!("CARGO_PKG_VERSION")},
            }),
            "ping" => json!({}),
            "tools/list" => json!({"tools": self.tools.lent().into_iter()
                .map(|(name, description, schema)| json!({"name": name, "description": description, "inputSchema": schema}))
                .collect::<Vec<_>>()}),
            "tools/call" => {
                let name = params.get("name").and_then(Value::as_str).unwrap_or("");
                let args = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
                let (text, is_error) = self.tools.run(name, args).await;
                json!({"content": [{"type": "text", "text": text}], "isError": is_error})
            }
            other => {
                return Some(json!({"jsonrpc": "2.0", "id": id, "error": {"code": -32601, "message": format!("no such method: {other}")}}));
            }
        };
        Some(json!({"jsonrpc": "2.0", "id": id, "result": result}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct One;

    #[async_trait]
    impl LendTools for One {
        fn lent(&self) -> Vec<(String, String, Value)> {
            vec![("recall".to_string(), "find a note".to_string(), json!({"type": "object"}))]
        }
        async fn run(&self, name: &str, _args: Value) -> (String, bool) {
            (format!("ran {name}"), false)
        }
    }

    async fn ask(addr: SocketAddr, headers: &str, body: &str) -> String {
        let mut s = TcpStream::connect(addr).await.unwrap();
        let req = format!("POST /mcp HTTP/1.1\r\nHost: x\r\n{headers}Content-Length: {}\r\n\r\n{body}", body.len());
        s.write_all(req.as_bytes()).await.unwrap();
        let mut out = String::new();
        s.read_to_string(&mut out).await.unwrap();
        out
    }

    #[tokio::test]
    async fn only_the_token_gets_in_and_a_web_page_never_does() {
        assert!(McpServe::new("short", Arc::new(One)).is_err());
        let token = "t".repeat(24);
        let (addr, task) = McpServe::new(&token, Arc::new(One)).unwrap().serve(0).await.unwrap();
        let auth = format!("Authorization: Bearer {token}\r\n");
        let list = r#"{"jsonrpc":"2.0","id":1,"method":"tools/list"}"#;
        assert!(ask(addr, "", list).await.starts_with("HTTP/1.1 401"));
        assert!(ask(addr, "Authorization: Bearer wrong\r\n", list).await.starts_with("HTTP/1.1 401"));
        let page = format!("{auth}Origin: http://evil.example\r\n");
        assert!(ask(addr, &page, list).await.starts_with("HTTP/1.1 403"));
        assert!(ask(addr, &auth, list).await.contains("find a note"));
        let call = r#"{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"recall","arguments":{}}}"#;
        assert!(ask(addr, &auth, call).await.contains("ran recall"));
        let note = r#"{"jsonrpc":"2.0","method":"notifications/initialized"}"#;
        assert!(ask(addr, &auth, note).await.starts_with("HTTP/1.1 202"));
        task.abort();
    }
}
