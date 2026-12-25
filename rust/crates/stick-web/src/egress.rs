//! Egress: where an outbound connection may go.
//!
//! Ported from the guard half of `backend/stick/egress.py`. A host list is not
//! an inspector, so three things a list cannot see are checked here:
//!
//! - **A redirect.** Every hop is checked, and a hop the caller did not
//!   declare is refused.
//! - **A DNS answer.** A name that resolves to a link-local address
//!   (`169.254.169.254` and friends) or into a private network is a way to
//!   reach something that never agreed to be reachable.
//! - **The name changing between the check and the connect.** The address the
//!   check judged is the address the socket goes to, and the answer is checked
//!   once more after the body was read (the belt).
//!
//! Two rules decide the addresses: link-local, unspecified, multicast,
//! reserved and the metadata service are refused whatever was declared;
//! loopback and private ranges are refused unless the caller declared that
//! host. The record keeps what was asked for and what was refused - method,
//! host, path without its query, the reason - never a body, a query string or
//! a page.

use crate::netpolicy::{host_of, Policy};
use reqwest::header::{HeaderMap, HeaderName, HeaderValue};
use std::collections::{HashMap, HashSet};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, ToSocketAddrs};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// Where the cloud metadata service lives: never reachable, declared or not.
pub const METADATA_HOSTS: &[&str] = &[
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
    "metadata",
];
pub const METADATA_ADDRS: &[&str] = &["169.254.169.254", "fd00:ec2::254"];

const MAX_RECORDS: usize = 200;
const LOG_MAX_BYTES: u64 = 1 << 20;
const LOG_KEEP: usize = 3;

/// A connection that is not allowed, with the line the owner reads.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EgressRefused {
    pub text: String,
    pub why: String,
}

impl std::fmt::Display for EgressRefused {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.text)
    }
}

impl std::error::Error for EgressRefused {}

/// How a host is turned into addresses.
pub trait Resolver: Send + Sync {
    fn resolve(&self, host: &str) -> Vec<IpAddr>;
}

/// The box's own resolver, asked off the event loop.
#[derive(Debug, Default, Clone, Copy)]
pub struct SystemResolver;

impl Resolver for SystemResolver {
    fn resolve(&self, host: &str) -> Vec<IpAddr> {
        let mut seen = HashSet::new();
        let mut out = Vec::new();
        if let Ok(iter) = (host, 0u16).to_socket_addrs() {
            for addr in iter {
                if seen.insert(addr.ip()) {
                    out.push(addr.ip());
                }
            }
        }
        out
    }
}

/// A resolver that answers from a table, for tests and for a caller that
/// already knows the answer. An IP literal in the host is answered as itself.
#[derive(Debug, Default, Clone)]
pub struct StaticResolver {
    map: HashMap<String, Vec<IpAddr>>,
}

impl StaticResolver {
    pub fn new<I, S>(entries: I) -> Self
    where
        I: IntoIterator<Item = (S, Vec<IpAddr>)>,
        S: Into<String>,
    {
        let mut map = HashMap::new();
        for (k, v) in entries {
            map.insert(k.into().to_lowercase().trim_end_matches('.').to_string(), v);
        }
        Self { map }
    }

    pub fn set(&mut self, host: &str, addrs: Vec<IpAddr>) {
        self.map
            .insert(host.to_lowercase().trim_end_matches('.').to_string(), addrs);
    }
}

impl Resolver for StaticResolver {
    fn resolve(&self, host: &str) -> Vec<IpAddr> {
        let h = host.to_lowercase().trim_end_matches('.').to_string();
        if let Some(v) = self.map.get(&h) {
            return v.clone();
        }
        h.parse::<IpAddr>().map(|ip| vec![ip]).unwrap_or_default()
    }
}

/// One line of the egress record.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EgressRecord {
    pub method: String,
    pub url: String,
    pub host: String,
    pub verdict: String,
    pub why: String,
    pub hop: usize,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct EgressStats {
    pub checks: u64,
    pub refused: u64,
    pub resolved: u64,
    pub log_failures: u64,
}

/// The result of one guarded request.
#[derive(Debug, Clone)]
pub struct GuardedResponse {
    pub status: u16,
    pub final_url: String,
    pub headers: HeaderMap,
    pub body: Vec<u8>,
}

impl GuardedResponse {
    pub fn text(&self) -> String {
        String::from_utf8_lossy(&self.body).into_owned()
    }

    pub fn content_type(&self) -> String {
        self.headers
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_string()
    }
}

/// What a request may ask for.
#[derive(Debug, Clone)]
pub struct GetOptions {
    /// Hosts the caller named itself. A rule covers its subdomains.
    pub allowed: Vec<String>,
    pub timeout: Duration,
    pub headers: Vec<(String, String)>,
    pub max_hops: usize,
    pub max_bytes: Option<usize>,
}

impl Default for GetOptions {
    fn default() -> Self {
        Self {
            allowed: Vec::new(),
            timeout: Duration::from_secs(15),
            headers: Vec::new(),
            max_hops: 5,
            max_bytes: None,
        }
    }
}

/// The check and the answer it judged - one resolution, two uses.
#[derive(Debug, Clone, Default)]
pub struct AddressCheck {
    pub why: String,
    pub host: String,
    pub declared: bool,
    pub answers: Vec<IpAddr>,
}

struct Inner {
    policy: Policy,
    resolver: Arc<dyn Resolver>,
    records: Mutex<Vec<EgressRecord>>,
    stats: Mutex<EgressStats>,
    log_path: Mutex<Option<PathBuf>>,
    log_broken: Mutex<bool>,
}

/// The guard. Clone it freely; the record is shared.
#[derive(Clone)]
pub struct Egress {
    inner: Arc<Inner>,
}

impl std::fmt::Debug for Egress {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Egress")
            .field("policy", &self.inner.policy)
            .finish_non_exhaustive()
    }
}

impl Egress {
    pub fn new(policy: Policy, resolver: Arc<dyn Resolver>) -> Self {
        Self {
            inner: Arc::new(Inner {
                policy,
                resolver,
                records: Mutex::new(Vec::new()),
                stats: Mutex::new(EgressStats::default()),
                log_path: Mutex::new(None),
                log_broken: Mutex::new(false),
            }),
        }
    }

    /// The production guard: the box's resolver and the configured policy.
    pub fn system(policy: Policy) -> Self {
        Self::new(policy, Arc::new(SystemResolver))
    }

    pub fn policy(&self) -> &Policy {
        &self.inner.policy
    }

    /// Append each record to a JSONL file under `data_dir`, 0600.
    pub fn with_log(self, data_dir: impl AsRef<Path>) -> Self {
        let d = data_dir.as_ref();
        let path = if d.as_os_str().is_empty() {
            None
        } else {
            Some(d.join("egress.jsonl"))
        };
        *self.inner.log_path.lock().unwrap() = path;
        self
    }

    pub fn log_path(&self) -> Option<PathBuf> {
        self.inner.log_path.lock().unwrap().clone()
    }

    pub fn records(&self) -> Vec<EgressRecord> {
        self.inner.records.lock().unwrap().clone()
    }

    pub fn stats(&self) -> EgressStats {
        *self.inner.stats.lock().unwrap()
    }

    /// Forget the in-memory record and the counters. The file is untouched.
    pub fn reset(&self) {
        self.inner.records.lock().unwrap().clear();
        *self.inner.stats.lock().unwrap() = EgressStats::default();
    }

    fn bump_resolved(&self, n: usize) {
        self.inner.stats.lock().unwrap().resolved += n as u64;
    }

    fn bump_checks(&self) {
        self.inner.stats.lock().unwrap().checks += 1;
    }

    /// `''` when this URL may be fetched, else the plain reason it may not.
    pub async fn check(&self, url: &str) -> String {
        self.check_with(url, &[]).await.why
    }

    /// `check` against a tool's own host list.
    pub async fn check_with(&self, url: &str, allowed: &[String]) -> AddressCheck {
        self.check_addresses(url, allowed).await
    }

    /// (`why`, host, declared, answers) for a URL.
    pub async fn check_addresses(&self, url: &str, allowed: &[String]) -> AddressCheck {
        let u = url.trim();
        let lower = u.to_ascii_lowercase();
        if !lower.starts_with("http://") && !lower.starts_with("https://") {
            return AddressCheck {
                why: "that is not an http(s) address".into(),
                ..Default::default()
            };
        }
        self.bump_checks();
        let blocked = self.inner.policy.blocked(u);
        if !blocked.is_empty() {
            return AddressCheck {
                why: blocked,
                ..Default::default()
            };
        }
        let host = host_of(u);
        let declared = is_declared(&host, allowed);
        // ONE RESOLUTION, TWO USES: the answers the verdict was made on are
        // the answers the socket is pinned to.
        let (answers, why) = self.resolve_addresses(&host, declared).await;
        if !why.is_empty() {
            return AddressCheck {
                why,
                host,
                declared,
                answers,
            };
        }
        if !allowed.is_empty() && !declared {
            return AddressCheck {
                why: format!(
                    "{host} is not one of the hosts this tool declared ({})",
                    {
                        let mut a: Vec<&str> = allowed.iter().map(|s| s.as_str()).collect();
                        a.sort_unstable();
                        a.join(", ")
                    }
                ),
                host,
                declared,
                answers,
            };
        }
        AddressCheck {
            why: String::new(),
            host,
            declared,
            answers,
        }
    }

    /// Every answer for `host` and why they may not be used.
    ///
    /// The host itself is judged first, as in Python: a metadata name is
    /// refused without asking the resolver for it.
    pub async fn resolve_addresses(&self, host: &str, declared: bool) -> (Vec<IpAddr>, String) {
        if host.is_empty() {
            return (Vec::new(), "that address has no host".into());
        }
        if METADATA_HOSTS.contains(&host.to_lowercase().as_str()) {
            return (Vec::new(), format!("{host} is the cloud metadata service"));
        }
        let resolver = self.inner.resolver.clone();
        let h = host.to_string();
        let answers = tokio::task::spawn_blocking(move || resolver.resolve(&h))
            .await
            .unwrap_or_default();
        self.bump_resolved(answers.len());
        let why = address_list_verdict(host, &answers, declared);
        (answers, why)
    }

    /// GET one URL, checking the URL and every redirect hop before it is
    /// fetched.
    pub async fn guarded_get(
        &self,
        url: &str,
        opts: &GetOptions,
    ) -> Result<GuardedResponse, EgressRefused> {
        self.guarded("GET", url, None, opts).await
    }

    /// POST a JSON body, under the same guard as a GET.
    pub async fn guarded_post_json(
        &self,
        url: &str,
        body: Vec<u8>,
        opts: &GetOptions,
    ) -> Result<GuardedResponse, EgressRefused> {
        self.guarded("POST", url, Some(body), opts).await
    }

    async fn guarded(
        &self,
        method: &str,
        url: &str,
        body: Option<Vec<u8>>,
        opts: &GetOptions,
    ) -> Result<GuardedResponse, EgressRefused> {
        let mut hop = 0usize;
        let mut seen: HashSet<String> = HashSet::new();
        let mut target = url.to_string();
        loop {
            let check = self.check_addresses(&target, &opts.allowed).await;
            if !check.why.is_empty() {
                return Err(self.refuse(method, &target, &check.why, hop));
            }
            self.record(method, &target, "allowed", "", hop);
            if !seen.insert(target.clone()) {
                return Err(EgressRefused {
                    text: format!(
                        "I stopped following redirects: {} sent me back to a page I had already checked.",
                        host_of(&target)
                    ),
                    why: "loop".into(),
                });
            }
            let pin = pin_list(&check.answers);
            if pin.is_empty() {
                return Err(self.refuse(
                    method,
                    &target,
                    "could not pin the address it resolved to",
                    hop,
                ));
            }
            let resp = self
                .fetch_once(method, &target, &check.host, &pin, body.as_deref(), hop, opts)
                .await?;
            let (again, _why) = self.resolve_addresses(&check.host, check.declared).await;
            if set_of(&again) != set_of(&check.answers) {
                return Err(self.refuse(
                    method,
                    &target,
                    &format!(
                        "changed address while I was reading it ({} then {})",
                        join_ips(&check.answers),
                        join_ips(&again)
                    ),
                    hop,
                ));
            }
            if matches!(resp.status, 301 | 302 | 303 | 307 | 308) {
                let next = resp
                    .headers
                    .get(reqwest::header::LOCATION)
                    .and_then(|v| v.to_str().ok())
                    .unwrap_or("")
                    .trim()
                    .to_string();
                if next.is_empty() {
                    return Ok(resp);
                }
                hop += 1;
                if hop > opts.max_hops {
                    self.record(method, &target, "refused", "too many redirects", hop);
                    return Err(EgressRefused {
                        text: format!(
                            "I stopped following redirects: more than {} hops from {}.",
                            opts.max_hops,
                            host_of(url)
                        ),
                        why: "hops".into(),
                    });
                }
                target = join_url(&target, &next);
                continue;
            }
            return Ok(resp);
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn fetch_once(
        &self,
        method: &str,
        target: &str,
        host: &str,
        pin: &[IpAddr],
        body: Option<&[u8]>,
        hop: usize,
        opts: &GetOptions,
    ) -> Result<GuardedResponse, EgressRefused> {
        let mut headers = HeaderMap::new();
        for (k, v) in &opts.headers {
            if let (Ok(name), Ok(value)) = (
                HeaderName::from_bytes(k.as_bytes()),
                HeaderValue::from_str(v),
            ) {
                headers.insert(name, value);
            }
        }
        let mut builder = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(opts.timeout)
            .connect_timeout(Duration::from_secs(10))
            .default_headers(headers);
        if !host.is_empty() {
            // THE PIN: the judged addresses replace the resolver's answer for
            // this name; the Host header and TLS name stay the hostname.
            let addrs: Vec<SocketAddr> = pin
                .iter()
                .map(|ip| SocketAddr::new(*ip, 0))
                .collect();
            builder = builder.resolve_to_addrs(host, &addrs);
        }
        let client = builder.build().map_err(|e| EgressRefused {
            text: format!("I did not connect: {host} {}.", words(&e)),
            why: "client".into(),
        })?;
        let request = if method.eq_ignore_ascii_case("POST") {
            let mut r = client.post(target);
            if let Some(b) = body {
                r = r
                    .header(reqwest::header::CONTENT_TYPE, "application/json")
                    .body(b.to_vec());
            }
            r
        } else {
            client.get(target)
        };
        let mut resp = request.send().await.map_err(|e| EgressRefused {
            text: format!("I did not connect: {host} {}.", words(&e)),
            why: if e.is_timeout() { "timeout" } else { "network" }.into(),
        })?;
        let status = resp.status().as_u16();
        let final_url = resp.url().to_string();
        let resp_headers = resp.headers().clone();
        let mut body = Vec::new();
        if let Some(cap) = opts.max_bytes {
            loop {
                match resp.chunk().await {
                    Ok(Some(chunk)) => {
                        body.extend_from_slice(&chunk);
                        if body.len() > cap {
                            self.record(
                                method,
                                target,
                                "refused",
                                "body over the size cap",
                                hop,
                            );
                            return Err(self.refuse(
                                method,
                                target,
                                &format!("the body is larger than {cap} bytes"),
                                hop,
                            ));
                        }
                    }
                    Ok(None) => break,
                    Err(e) => {
                        return Err(EgressRefused {
                            text: format!("I did not connect: {host} {}.", words(&e)),
                            why: "network".into(),
                        })
                    }
                }
            }
        } else {
            body = resp.bytes().await.map(|b| b.to_vec()).map_err(|e| EgressRefused {
                text: format!("I did not connect: {host} {}.", words(&e)),
                why: "network".into(),
            })?;
        }
        Ok(GuardedResponse {
            status,
            final_url,
            headers: resp_headers,
            body,
        })
    }

    fn refuse(&self, method: &str, url: &str, why: &str, hop: usize) -> EgressRefused {
        // THE METHOD IS THE CALLER'S: a refused POST recorded as a GET is a
        // record of a request that never happened.
        self.record(method, url, "refused", why, hop);
        let host = {
            let h = host_of(url);
            if h.is_empty() {
                plain_url(url)
            } else {
                h
            }
        };
        let text = if hop > 0 {
            format!("I did not follow that redirect (hop {hop}): {host} {why}.")
        } else {
            format!("I did not connect: {host} {why}.")
        };
        EgressRefused {
            text,
            why: if why.contains("resolve") {
                "address".into()
            } else {
                "host".into()
            },
        }
    }

    /// One line: what was asked for and what happened. Never the contents.
    pub fn record(&self, method: &str, url: &str, verdict: &str, why: &str, hop: usize) {
        let entry = EgressRecord {
            method: if method.is_empty() {
                "GET".into()
            } else {
                method.to_uppercase()
            },
            url: plain_url(url),
            host: host_of(url),
            verdict: verdict.into(),
            why: why.into(),
            hop,
        };
        {
            let mut records = self.inner.records.lock().unwrap();
            records.push(entry.clone());
            if records.len() > MAX_RECORDS {
                let drop_n = records.len() - MAX_RECORDS;
                records.drain(..drop_n);
            }
        }
        self.append_line(&entry);
        if verdict == "refused" {
            self.inner.stats.lock().unwrap().refused += 1;
        }
    }

    fn append_line(&self, entry: &EgressRecord) {
        let path = match self.inner.log_path.lock().unwrap().clone() {
            Some(p) => p,
            None => return,
        };
        if *self.inner.log_broken.lock().unwrap() {
            return;
        }
        let line = serde_json::json!({
            "method": entry.method,
            "url": entry.url,
            "host": entry.host,
            "verdict": entry.verdict,
            "why": entry.why,
            "hop": entry.hop,
            "ts": now_unix(),
        })
        .to_string()
            + "\n";
        let data = line.as_bytes();
        let result = (|| -> std::io::Result<()> {
            if let Some(parent) = path.parent() {
                std::fs::create_dir_all(parent)?;
            }
            if path.exists()
                && std::fs::metadata(&path)?.len() + data.len() as u64 > LOG_MAX_BYTES
            {
                rotate(&path);
            }
            use std::io::Write;
            let mut f = std::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(&path)?;
            f.write_all(data)?;
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                let _ = std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600));
            }
            Ok(())
        })();
        if result.is_err() {
            *self.inner.log_broken.lock().unwrap() = true;
            self.inner.stats.lock().unwrap().log_failures += 1;
        }
    }
}

fn now_unix() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn rotate(path: &Path) {
    let oldest = PathBuf::from(format!("{}.{}", path.display(), LOG_KEEP - 1));
    let _ = std::fs::remove_file(oldest);
    for i in (1..LOG_KEEP - 1).rev() {
        let src = PathBuf::from(format!("{}.{}", path.display(), i));
        if src.exists() {
            let dst = PathBuf::from(format!("{}.{}", path.display(), i + 1));
            let _ = std::fs::rename(src, dst);
        }
    }
    let _ = std::fs::rename(path, PathBuf::from(format!("{}.1", path.display())));
}

/// The URL as it may be recorded: no query, no fragment, no credentials.
pub fn plain_url(url: &str) -> String {
    let mut u = url.trim().to_string();
    if let Some(idx) = u.find("://") {
        let rest = &u[idx + 3..];
        if let Some(at) = rest.find('@') {
            let end = rest.find(|c| c == '/' || c == '?' || c == '#');
            if end.map(|e| at < e).unwrap_or(true) {
                u = format!("{}{}", &u[..idx + 3], &rest[at + 1..]);
            }
        }
    }
    let u = u.split('#').next().unwrap_or("");
    u.split('?').next().unwrap_or("").to_string()
}

fn is_declared(host: &str, allowed: &[String]) -> bool {
    let h = host.to_lowercase();
    let h = h.trim_end_matches('.');
    allowed.iter().any(|rule| {
        let r = rule
            .trim()
            .trim_start_matches(|c| c == '*' || c == '.')
            .trim_end_matches('.')
            .to_lowercase();
        !r.is_empty() && (h == r || h.ends_with(&format!(".{r}")))
    })
}

/// `''` when this answer may be used, else why not.
pub fn addr_verdict(ip: IpAddr, declared: bool) -> String {
    let text = ip.to_string();
    if METADATA_ADDRS.contains(&text.as_str()) {
        return format!("resolves to {text}, the cloud metadata address");
    }
    match ip {
        IpAddr::V4(v4) => {
            if v4.is_link_local() {
                return format!("resolves to {text}, a link-local address");
            }
            if v4.is_unspecified() || v4.is_multicast() || v4.is_broadcast() {
                return format!("resolves to {text}, an address I never connect to");
            }
            if v4.is_loopback() || is_private_v4(v4) {
                if declared {
                    return String::new();
                }
                return format!(
                    "resolves to {text}, a private address, and this call did not declare it"
                );
            }
            if v4.octets()[0] >= 224 {
                return format!("resolves to {text}, an address I never connect to");
            }
        }
        IpAddr::V6(v6) => {
            if v6.is_unspecified() || v6.is_multicast() {
                return format!("resolves to {text}, an address I never connect to");
            }
            let seg = v6.segments();
            if seg[0] == 0x0064 && seg[1] == 0xff9b {
                // 64:ff9b::/96, the NAT64 prefix: reserved in Python's table.
                return format!("resolves to {text}, an address I never connect to");
            }
            if is_private_v6(v6) {
                if declared {
                    return String::new();
                }
                return format!(
                    "resolves to {text}, a private address, and this call did not declare it"
                );
            }
        }
    }
    String::new()
}

fn is_private_v4(v4: Ipv4Addr) -> bool {
    let o = v4.octets();
    o[0] == 10
        || (o[0] == 172 && (16..=31).contains(&o[1]))
        || (o[0] == 192 && o[1] == 168)
        || (o[0] == 100 && (64..=127).contains(&o[1]))
        || o[0] == 0
        || (o[0] == 169 && o[1] == 254)
        // Python's ipaddress.is_private covers the documentation and
        // benchmark ranges too, so a page pointing at one is refused.
        || (o[0] == 192 && o[1] == 0 && (o[2] == 0 || o[2] == 2))
        || (o[0] == 198 && (o[1] == 18 || o[1] == 19))
        || (o[0] == 198 && o[1] == 51 && o[2] == 100)
        || (o[0] == 203 && o[1] == 0 && o[2] == 113)
}

fn is_private_v6(v6: Ipv6Addr) -> bool {
    let seg = v6.segments();
    (seg[0] & 0xfe00) == 0xfc00 // fc00::/7 unique local
        || (seg[0] & 0xffc0) == 0xfe80 // fe80::/10 link local
        || (seg[0] & 0xffc0) == 0xfec0 // fec0::/10 site local
        || (seg[0] == 0x0100 && seg[1] == 0) // 100::/64 discard-only
        || (seg[0] == 0x2001 && seg[1] == 0x0db8) // 2001:db8::/32 documentation
        || v6.is_loopback()
}

fn address_list_verdict(_host: &str, answers: &[IpAddr], declared: bool) -> String {
    for ip in answers {
        let why = addr_verdict(*ip, declared);
        if !why.is_empty() {
            return why;
        }
    }
    String::new()
}

/// Every judged address, IPv4 first, in the order they will be tried.
pub fn pin_list(answers: &[IpAddr]) -> Vec<IpAddr> {
    let mut v4: Vec<IpAddr> = answers.iter().copied().filter(|ip| ip.is_ipv4()).collect();
    let mut v6: Vec<IpAddr> = answers.iter().copied().filter(|ip| ip.is_ipv6()).collect();
    v4.append(&mut v6);
    v4
}

fn set_of(ips: &[IpAddr]) -> HashSet<IpAddr> {
    ips.iter().copied().collect()
}

fn join_ips(ips: &[IpAddr]) -> String {
    if ips.is_empty() {
        "nothing".into()
    } else {
        ips.iter()
            .map(|ip| ip.to_string())
            .collect::<Vec<_>>()
            .join(", ")
    }
}

/// The exception's own words, without its class name.
pub fn words(e: &dyn std::error::Error) -> String {
    let said = e.to_string();
    let said = said.trim();
    if said.is_empty() {
        "it did not say why".into()
    } else {
        said.chars().take(200).collect()
    }
}

fn join_url(base: &str, next: &str) -> String {
    match url::Url::parse(base) {
        Ok(b) => match b.join(next) {
            Ok(u) => u.to_string(),
            Err(_) => next.to_string(),
        },
        Err(_) => next.to_string(),
    }
}

/// A counter a test can use to prove the resolver was asked twice.
#[derive(Debug, Default)]
pub struct CountingResolver {
    inner: StaticResolver,
    calls: AtomicUsize,
}

impl CountingResolver {
    pub fn new(inner: StaticResolver) -> Self {
        Self {
            inner,
            calls: AtomicUsize::new(0),
        }
    }

    pub fn calls(&self) -> usize {
        self.calls.load(Ordering::SeqCst)
    }
}

impl Resolver for CountingResolver {
    fn resolve(&self, host: &str) -> Vec<IpAddr> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        self.inner.resolve(host)
    }
}

/// A resolver that answers one address first and another from then on.
#[derive(Debug)]
pub struct FlipResolver {
    host: String,
    first: Vec<IpAddr>,
    later: Vec<IpAddr>,
    calls: AtomicUsize,
}

impl FlipResolver {
    pub fn new(host: &str, first: Vec<IpAddr>, later: Vec<IpAddr>) -> Self {
        Self {
            host: host.to_lowercase(),
            first,
            later,
            calls: AtomicUsize::new(0),
        }
    }

    pub fn calls(&self) -> usize {
        self.calls.load(Ordering::SeqCst)
    }
}

impl Resolver for FlipResolver {
    fn resolve(&self, host: &str) -> Vec<IpAddr> {
        if host.to_lowercase().trim_end_matches('.') != self.host {
            return StaticResolver::default().resolve(host);
        }
        let n = self.calls.fetch_add(1, Ordering::SeqCst);
        if n == 0 {
            self.first.clone()
        } else {
            self.later.clone()
        }
    }
}

/// A monotonic clock in seconds, for callers that time a fetch.
pub fn elapsed_secs(start: Instant) -> f64 {
    start.elapsed().as_secs_f64()
}
