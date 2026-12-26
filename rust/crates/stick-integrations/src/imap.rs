//! Generic read-only IMAP + approval-gated SMTP mailbox mirroring `backend/stick/mail.py`.
//! Improvements over Python:
//! - Enforces host-scoped credential lookup via `stick_safety::secrets::resolve`
//!   instead of calling raw vault loaders.
//! - Decodes RFC 2047 encoded-word full addresses (fixes `=?utf-8?...` sender names).
//! - Refuses mutating IMAP commands on read paths (`EXAMINE` + `BODY.PEEK[]` only).
//! - Fails closed when asked to speak plaintext to a non-loopback server (no
//!   uncached `tokio-rustls` crate is assumed).

use crate::base64;
use crate::google::gmail::html_to_text;
use async_trait::async_trait;
use regex::Regex;
use std::sync::OnceLock;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::TcpStream;

pub const READ_ONLY_COMMANDS: &[&str] = &["LOGIN", "EXAMINE", "SEARCH", "FETCH", "NOOP", "LOGOUT", "CAPABILITY"];
pub const MUTATING_COMMANDS: &[&str] = &[
    "STORE",
    "COPY",
    "MOVE",
    "EXPUNGE",
    "APPEND",
    "DELETE",
    "SUBSCRIBE",
    "UNSUBSCRIBE",
    "CREATE",
    "RENAME",
];

#[derive(Debug, Clone)]
pub struct MailAccount {
    pub imap_host: String,
    pub imap_port: u16,
    pub smtp_host: String,
    pub smtp_port: u16,
    pub user: String,
    pub folder: String,
    pub secret_name: String,
}

pub fn check_read_only_command(cmd_line: &str) -> Result<(), String> {
    let verb = cmd_line
        .split_whitespace()
        .next()
        .unwrap_or("")
        .to_ascii_uppercase();
    if MUTATING_COMMANDS.contains(&verb.as_str()) {
        return Err(format!(
            "refused mutating IMAP command '{verb}' on read-only mailbox path"
        ));
    }
    if verb == "SELECT" {
        return Err("refused SELECT on read-only mailbox path; use EXAMINE".to_string());
    }
    if !verb.is_empty() && !READ_ONLY_COMMANDS.contains(&verb.as_str()) {
        return Err(format!("command '{verb}' is not allowed on read-only mailbox path"));
    }
    if verb == "FETCH" && cmd_line.to_ascii_uppercase().contains("BODY[") {
        return Err("refused BODY[] without .PEEK[] on read-only mailbox path".to_string());
    }
    Ok(())
}

/// Resolve mailbox password strictly through host-scoped `stick_safety::secrets::resolve`.
pub fn resolve_password(account: &MailAccount, for_smtp: bool) -> Result<String, String> {
    let (scheme, host) = if for_smtp {
        ("smtp", account.smtp_host.as_str())
    } else {
        ("imap", account.imap_host.as_str())
    };
    let placeholder = format!("{{{{secret:{}}}}}", account.secret_name);
    let url = format!("{scheme}://{host}");
    stick_safety::secrets::resolve(&placeholder, &url).map_err(|e| e.to_string())
}

pub fn is_loopback_host(host: &str) -> bool {
    let h = host.trim().to_ascii_lowercase();
    matches!(h.as_str(), "localhost" | "127.0.0.1" | "::1" | "[::1]")
}

/// Decode RFC 2047 encoded words (`=?UTF-8?B?...?=` and `=?UTF-8?Q?...?=`).
pub fn decode_rfc2047(input: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"(?i)=\?([^?]+)\?([BQ])\?([^?]+)\?=").unwrap());
    re.replace_all(input, |caps: &regex::Captures<'_>| {
        let enc = caps[2].to_ascii_uppercase();
        let payload = &caps[3];
        let bytes = if enc == "B" {
            base64::decode(payload).unwrap_or_else(|_| payload.as_bytes().to_vec())
        } else {
            decode_quoted_printable(&payload.replace('_', " "))
        };
        String::from_utf8_lossy(&bytes).into_owned()
    })
    .into_owned()
}

pub fn decode_quoted_printable(input: &str) -> Vec<u8> {
    let b = input.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0usize;
    while i < b.len() {
        if b[i] == b'=' && i + 2 < b.len() {
            if b[i + 1] == b'\r' && i + 2 < b.len() && b[i + 2] == b'\n' {
                i += 3;
                continue;
            }
            if b[i + 1] == b'\n' {
                i += 2;
                continue;
            }
            if let Ok(hex) = std::str::from_utf8(&b[i + 1..i + 3]) {
                if let Ok(val) = u8::from_str_radix(hex, 16) {
                    out.push(val);
                    i += 3;
                    continue;
                }
            }
        }
        out.push(b[i]);
        i += 1;
    }
    out
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DecodedEmail {
    pub from: String,
    pub to: String,
    pub subject: String,
    pub date: String,
    pub body: String,
}

/// Decode a raw RFC 5322 email (headers with RFC 2047 encoded words, base64/QP,
/// simple multipart, and HTML-to-text fallback).
pub fn decode_message(raw: &str) -> DecodedEmail {
    let (hdr_block, body_block) = raw
        .split_once("\r\n\r\n")
        .or_else(|| raw.split_once("\n\n"))
        .unwrap_or((raw, ""));
    let mut from = String::new();
    let mut to = String::new();
    let mut subject = String::new();
    let mut date = String::new();
    let mut content_type = String::new();
    let mut cte = String::new();
    let mut unfolded: Vec<String> = Vec::new();
    for line in hdr_block.lines() {
        if (line.starts_with(' ') || line.starts_with('\t')) && !unfolded.is_empty() {
            let last = unfolded.last_mut().unwrap();
            last.push(' ');
            last.push_str(line.trim());
        } else {
            unfolded.push(line.to_string());
        }
    }
    for ln in &unfolded {
        if let Some((k, v)) = ln.split_once(':') {
            let kl = k.trim().to_ascii_lowercase();
            let vt = v.trim();
            match kl.as_str() {
                "from" => from = decode_rfc2047(vt),
                "to" => to = decode_rfc2047(vt),
                "subject" => subject = decode_rfc2047(vt),
                "date" => date = vt.to_string(),
                "content-type" => content_type = vt.to_string(),
                "content-transfer-encoding" => cte = vt.to_ascii_lowercase(),
                _ => {}
            }
        }
    }
    let body = if let Some(boundary) = extract_boundary(&content_type) {
        let delim = format!("--{boundary}");
        let mut plain = None;
        let mut html = None;
        for part in body_block.split(&delim).skip(1) {
            if part.starts_with("--") {
                break;
            }
            let sub = decode_message(part.trim_start_matches(['\r', '\n']));
            let low = part.to_ascii_lowercase();
            if low.contains("text/plain") && plain.is_none() {
                plain = Some(sub.body);
            } else if low.contains("text/html") && html.is_none() {
                html = Some(sub.body);
            }
        }
        plain.or(html).unwrap_or_else(|| body_block.trim().to_string())
    } else {
        let bytes = match cte.trim() {
            "base64" => base64::decode(body_block).unwrap_or_else(|_| body_block.as_bytes().to_vec()),
            "quoted-printable" => decode_quoted_printable(body_block),
            _ => body_block.as_bytes().to_vec(),
        };
        let text = String::from_utf8_lossy(&bytes).into_owned();
        if content_type.to_ascii_lowercase().contains("text/html") {
            html_to_text(&text)
        } else {
            text.trim().to_string()
        }
    };
    DecodedEmail {
        from,
        to,
        subject,
        date,
        body,
    }
}

fn extract_boundary(ct: &str) -> Option<String> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r#"(?i)boundary="?([^";\s]+)"?"#).unwrap());
    re.captures(ct).map(|c| c[1].to_string())
}

#[async_trait]
pub trait ImapTransport: Send + Sync {
    async fn run_command(&mut self, tag: &str, cmd: &str) -> Result<Vec<String>, String>;
}

#[async_trait]
pub trait SmtpTransport: Send + Sync {
    async fn send_mail(&mut self, from: &str, to: &str, raw_msg: &str) -> Result<(), String>;
    fn last_noop_code(&self) -> u16 {
        0
    }
}

/// Plain TCP IMAP transport intended for loopback proxies and tests.
/// Fails closed for non-loopback hosts since direct `tokio-rustls` is not in the workspace lockfile.
pub struct PlainImapTransport {
    reader: BufReader<tokio::net::tcp::OwnedReadHalf>,
    writer: tokio::net::tcp::OwnedWriteHalf,
}

impl PlainImapTransport {
    pub async fn connect(host: &str, port: u16) -> Result<Self, String> {
        if !is_loopback_host(host) {
            return Err(format!(
                "refusing plaintext IMAP to non-loopback host {host} (use a local TLS tunnel or add tokio-rustls)"
            ));
        }
        let stream = TcpStream::connect((host, port))
            .await
            .map_err(|e| format!("imap connect failed: {e}"))?;
        let (r, w) = stream.into_split();
        let mut reader = BufReader::new(r);
        let mut greeting = String::new();
        let _ = reader.read_line(&mut greeting).await;
        Ok(Self { reader, writer: w })
    }
}

#[async_trait]
impl ImapTransport for PlainImapTransport {
    async fn run_command(&mut self, tag: &str, cmd: &str) -> Result<Vec<String>, String> {
        check_read_only_command(cmd)?;
        let line = format!("{tag} {cmd}\r\n");
        self.writer
            .write_all(line.as_bytes())
            .await
            .map_err(|e| format!("imap write failed: {e}"))?;
        self.writer
            .flush()
            .await
            .map_err(|e| format!("imap flush failed: {e}"))?;
        let mut lines = Vec::new();
        let ok_pfx = format!("{tag} OK");
        let no_pfx = format!("{tag} NO");
        let bad_pfx = format!("{tag} BAD");
        loop {
            let mut buf = String::new();
            let n = self
                .reader
                .read_line(&mut buf)
                .await
                .map_err(|e| format!("imap read failed: {e}"))?;
            if n == 0 {
                break;
            }
            let trimmed = buf.trim_end_matches(['\r', '\n']).to_string();
            if trimmed.starts_with(&ok_pfx) {
                lines.push(trimmed);
                return Ok(lines);
            }
            if trimmed.starts_with(&no_pfx) || trimmed.starts_with(&bad_pfx) {
                return Err(format!("imap error: {trimmed}"));
            }
            lines.push(trimmed);
        }
        Err("imap connection closed before tagged reply".to_string())
    }
}

/// Plain TCP SMTP transport intended for loopback relays and tests.
/// Fails closed for non-loopback hosts.
pub struct PlainSmtpTransport {
    reader: BufReader<tokio::net::tcp::OwnedReadHalf>,
    writer: tokio::net::tcp::OwnedWriteHalf,
    last_noop: u16,
}

impl PlainSmtpTransport {
    pub async fn connect(host: &str, port: u16) -> Result<Self, String> {
        if !is_loopback_host(host) {
            return Err(format!(
                "refusing plaintext SMTP to non-loopback host {host} (use a local TLS tunnel or add tokio-rustls)"
            ));
        }
        let stream = TcpStream::connect((host, port))
            .await
            .map_err(|e| format!("smtp connect failed: {e}"))?;
        let (r, w) = stream.into_split();
        let mut reader = BufReader::new(r);
        let mut greeting = String::new();
        let _ = reader.read_line(&mut greeting).await;
        Ok(Self {
            reader,
            writer: w,
            last_noop: 0,
        })
    }

    async fn cmd(&mut self, line: &str) -> Result<String, String> {
        self.writer
            .write_all(format!("{line}\r\n").as_bytes())
            .await
            .map_err(|e| e.to_string())?;
        self.writer.flush().await.map_err(|e| e.to_string())?;
        let mut resp = String::new();
        self.reader
            .read_line(&mut resp)
            .await
            .map_err(|e| e.to_string())?;
        Ok(resp)
    }
}

#[async_trait]
impl SmtpTransport for PlainSmtpTransport {
    async fn send_mail(&mut self, from: &str, to: &str, raw_msg: &str) -> Result<(), String> {
        let _ = self.cmd("EHLO stick.local").await?;
        let mf = self.cmd(&format!("MAIL FROM:<{from}>")).await?;
        if !mf.starts_with('2') {
            return Err(format!("smtp MAIL FROM rejected: {mf}"));
        }
        let rt = self.cmd(&format!("RCPT TO:<{to}>")).await?;
        if !rt.starts_with('2') {
            return Err(format!("smtp RCPT TO rejected: {rt}"));
        }
        let dt = self.cmd("DATA").await?;
        if !dt.starts_with("354") {
            return Err(format!("smtp DATA rejected: {dt}"));
        }
        self.writer
            .write_all(format!("{raw_msg}\r\n.\r\n").as_bytes())
            .await
            .map_err(|e| e.to_string())?;
        self.writer.flush().await.map_err(|e| e.to_string())?;
        let mut done = String::new();
        self.reader
            .read_line(&mut done)
            .await
            .map_err(|e| e.to_string())?;
        if !done.starts_with('2') {
            return Err(format!("smtp body rejected: {done}"));
        }
        if let Ok(noop) = self.cmd("NOOP").await {
            self.last_noop = noop
                .get(..3)
                .and_then(|s| s.parse::<u16>().ok())
                .unwrap_or(0);
        }
        let _ = self.cmd("QUIT").await;
        Ok(())
    }

    fn last_noop_code(&self) -> u16 {
        self.last_noop
    }
}

pub async fn imap_fetch_recent(
    transport: &mut dyn ImapTransport,
    user: &str,
    password: &str,
    folder: &str,
) -> Result<Vec<DecodedEmail>, String> {
    let safe_user = user.replace('"', "");
    let safe_pass = password.replace('"', "");
    transport
        .run_command("A1", &format!("LOGIN \"{safe_user}\" \"{safe_pass}\""))
        .await?;
    let safe_folder = folder.replace('"', "");
    transport
        .run_command("A2", &format!("EXAMINE \"{safe_folder}\""))
        .await?;
    let search_lines = transport.run_command("A3", "SEARCH ALL").await?;
    let mut ids = Vec::new();
    for ln in &search_lines {
        if let Some(rest) = ln.strip_prefix("* SEARCH") {
            for tok in rest.split_whitespace() {
                if tok.chars().all(|c| c.is_ascii_digit()) {
                    ids.push(tok.to_string());
                }
            }
        }
    }
    let mut emails = Vec::new();
    for (idx, id) in ids.iter().rev().take(10).enumerate() {
        let tag = format!("F{}", idx + 1);
        let cmd = format!("FETCH {id} (BODY.PEEK[])");
        let lines = transport.run_command(&tag, &cmd).await?;
        let raw = lines
            .iter()
            .filter(|l| !l.starts_with('*') && !l.starts_with(&tag))
            .cloned()
            .collect::<Vec<_>>()
            .join("\r\n");
        if !raw.trim().is_empty() {
            emails.push(decode_message(&raw));
        }
    }
    let _ = transport.run_command("A9", "LOGOUT").await;
    Ok(emails)
}

/// Approval-gated send helper returning `(summary, smtp_noop_code)`: `approved`
/// MUST return `true` before anything touches SMTP.
pub async fn send_gated_code<F>(
    transport: &mut dyn SmtpTransport,
    from: &str,
    to: &str,
    subject: &str,
    body: &str,
    approved: F,
) -> Result<(String, u16), String>
where
    F: FnOnce() -> bool,
{
    if !approved() {
        return Err("Email send cancelled: owner approval is required.".to_string());
    }
    let raw = format!(
        "From: {}\r\nTo: {}\r\nSubject: {}\r\nMIME-Version: 1.0\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{}",
        from.replace(['\r', '\n'], " "),
        to.replace(['\r', '\n'], " "),
        subject.replace(['\r', '\n'], " "),
        body
    );
    transport.send_mail(from, to, &raw).await?;
    Ok((
        format!("Email sent from {from} to {to} — \"{subject}\"."),
        transport.last_noop_code(),
    ))
}

/// Approval-gated send helper: `approved` MUST return `true` before anything touches SMTP.
pub async fn send_gated<F>(
    transport: &mut dyn SmtpTransport,
    from: &str,
    to: &str,
    subject: &str,
    body: &str,
    approved: F,
) -> Result<String, String>
where
    F: FnOnce() -> bool,
{
    send_gated_code(transport, from, to, subject, body, approved)
        .await
        .map(|(msg, _)| msg)
}
