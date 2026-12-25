//! A tiny fake HTTP server for tests. It runs on the loopback address only,
//! so no test opens a socket to the outside world.

#![allow(dead_code)]

use std::net::IpAddr;
use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use stick_web::egress::{Egress, Resolver, StaticResolver};
use stick_web::Policy;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

#[derive(Clone)]
pub struct Reply {
    pub status: u16,
    pub headers: Vec<(String, String)>,
    pub body: String,
}

impl Reply {
    pub fn ok(body: &str) -> Self {
        Self {
            status: 200,
            headers: vec![("Content-Type".into(), "text/html; charset=utf-8".into())],
            body: body.to_string(),
        }
    }

    pub fn with_status(status: u16, body: &str) -> Self {
        Self {
            status,
            headers: vec![("Content-Type".into(), "text/html; charset=utf-8".into())],
            body: body.to_string(),
        }
    }

    pub fn redirect(location: &str) -> Self {
        Self {
            status: 302,
            headers: vec![("Location".into(), location.to_string())],
            body: String::new(),
        }
    }
}

pub struct Server {
    pub host: String,
    pub port: u16,
    state: Arc<Mutex<Reply>>,
    routes: Arc<Mutex<HashMap<String, Reply>>>,
    queue: Arc<Mutex<VecDeque<Reply>>>,
    hits: Arc<AtomicUsize>,
    paths: Arc<Mutex<Vec<String>>>,
    requests: Arc<Mutex<Vec<(String, String)>>>,
    task: tokio::task::JoinHandle<()>,
}

impl Server {
    pub async fn start(bind: &str) -> Self {
        let listener = TcpListener::bind((bind, 0)).await.unwrap();
        let addr = listener.local_addr().unwrap();
        let state = Arc::new(Mutex::new(Reply::with_status(404, "not found")));
        let routes: Arc<Mutex<HashMap<String, Reply>>> = Arc::new(Mutex::new(HashMap::new()));
        let queue: Arc<Mutex<VecDeque<Reply>>> = Arc::new(Mutex::new(VecDeque::new()));
        let hits = Arc::new(AtomicUsize::new(0));
        let paths = Arc::new(Mutex::new(Vec::new()));
        let requests: Arc<Mutex<Vec<(String, String)>>> = Arc::new(Mutex::new(Vec::new()));
        let st = state.clone();
        let rt = routes.clone();
        let qu = queue.clone();
        let h = hits.clone();
        let p = paths.clone();
        let rq = requests.clone();
        let task = tokio::spawn(async move {
            loop {
                let Ok((mut sock, _)) = listener.accept().await else {
                    break;
                };
                let st = st.clone();
                let rt = rt.clone();
                let qu = qu.clone();
                let h = h.clone();
                let p = p.clone();
                let rq = rq.clone();
                tokio::spawn(async move {
                    let mut buf = Vec::new();
                    let mut tmp = [0u8; 4096];
                    // Read headers.
                    let mut header_end = None;
                    while header_end.is_none() {
                        match sock.read(&mut tmp).await {
                            Ok(0) | Err(_) => break,
                            Ok(n) => {
                                buf.extend_from_slice(&tmp[..n]);
                                if let Some(pos) = find(&buf, b"\r\n\r\n") {
                                    header_end = Some(pos + 4);
                                }
                            }
                        }
                    }
                    let Some(end) = header_end else { return };
                    let head = String::from_utf8_lossy(&buf[..end]).to_string();
                    let first = head.lines().next().unwrap_or("");
                    let path = first.split_whitespace().nth(1).unwrap_or("").to_string();
                    h.fetch_add(1, Ordering::SeqCst);
                    p.lock().unwrap().push(path.clone());
                    // Drain a declared body so a POST client can finish writing.
                    let mut length = 0usize;
                    for line in head.lines() {
                        let lower = line.to_lowercase();
                        if let Some(v) = lower.strip_prefix("content-length:") {
                            length = v.trim().parse().unwrap_or(0);
                        }
                    }
                    while buf.len() < end + length {
                        match sock.read(&mut tmp).await {
                            Ok(0) | Err(_) => break,
                            Ok(n) => buf.extend_from_slice(&tmp[..n]),
                        }
                    }
                    rq.lock().unwrap().push((
                        head.clone(),
                        String::from_utf8_lossy(&buf[end..]).to_string(),
                    ));
                    let bare = path.split('?').next().unwrap_or("").to_string();
                    let queued = qu.lock().unwrap().pop_front();
                    let reply = match queued {
                        Some(r) => r,
                        None => match rt.lock().unwrap().get(&bare) {
                            Some(r) => r.clone(),
                            None => st.lock().unwrap().clone(),
                        },
                    };
                    let mut out = format!("HTTP/1.1 {} Test\r\n", reply.status);
                    let mut has_length = false;
                    for (k, v) in &reply.headers {
                        if k.eq_ignore_ascii_case("content-length") {
                            has_length = true;
                        }
                        out.push_str(&format!("{k}: {v}\r\n"));
                    }
                    if !has_length {
                        out.push_str(&format!("Content-Length: {}\r\n", reply.body.len()));
                    }
                    out.push_str("Connection: close\r\n\r\n");
                    out.push_str(&reply.body);
                    let _ = sock.write_all(out.as_bytes()).await;
                    let _ = sock.shutdown().await;
                });
            }
        });
        Self {
            host: bind.to_string(),
            port: addr.port(),
            state,
            routes,
            queue,
            hits,
            paths,
            requests,
            task,
        }
    }

    pub fn set_reply(&self, reply: Reply) {
        *self.state.lock().unwrap() = reply;
    }

    /// Answer one path with one reply; other paths use the default reply.
    pub fn route(&self, path: &str, reply: Reply) {
        self.routes.lock().unwrap().insert(path.to_string(), reply);
    }

    /// Answer the next requests in order, then fall back to the routes.
    pub fn queue(&self, replies: Vec<Reply>) {
        let mut q = self.queue.lock().unwrap();
        q.clear();
        for r in replies {
            q.push_back(r);
        }
    }

    pub fn hits(&self) -> usize {
        self.hits.load(Ordering::SeqCst)
    }

    pub fn paths(&self) -> Vec<String> {
        self.paths.lock().unwrap().clone()
    }

    /// Every request as (headers, body), in order.
    pub fn requests(&self) -> Vec<(String, String)> {
        self.requests.lock().unwrap().clone()
    }

    pub fn url(&self, path: &str) -> String {
        format!("http://{}:{}{}", self.host, self.port, path)
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        self.task.abort();
    }
}

fn find(hay: &[u8], needle: &[u8]) -> Option<usize> {
    hay.windows(needle.len()).position(|w| w == needle)
}

/// An egress that resolves the loopback IP as itself and does not touch DNS.
pub fn loopback_egress() -> Egress {
    let resolver = StaticResolver::default();
    Egress::new(Policy::default(), Arc::new(resolver) as Arc<dyn Resolver>)
}

pub fn ip(s: &str) -> IpAddr {
    s.parse().unwrap()
}
