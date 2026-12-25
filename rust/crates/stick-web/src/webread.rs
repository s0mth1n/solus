//! Read one page the way a person does: the article, not the chrome.
//!
//! Ported from `backend/stick/webread.py`, with `pageparse.page_text` and
//! `browser.blocked_reason` (the two rules `read_page` asks on every page).
//!
//! One URL in, one record out: text when it was read, the reason when it was
//! not. A page that failed carries no text at all, so a caller cannot
//! accidentally quote it:
//!
//! 1. A page that did not answer is not a page that answered emptily.
//! 2. A wall, a consent interstitial and a script-built shell are named.
//! 3. Nothing is filled in.
//!
//! The stdlib fallback ports the block-scoring and sibling-merge rules of
//! Mozilla Readability. The Rust port has no trafilatura and no HTML5 parser:
//! the tokenizer below builds the small tree the scoring needs and nothing
//! else. That is the lean choice for a 1 core / 2 GB box, and it is why the
//! extractor is always the readability port or a page-text fallback.

use crate::egress::{Egress, EgressRefused, GetOptions};
use regex::Regex;
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;
use std::time::{Duration, Instant};

pub const VERSION: &str = "w1";
pub const UA: &str = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 \
                      (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";
/// Below this a page gave nothing readable.
pub const MIN_TEXT: usize = 120;
/// A page bigger than this is not an article.
pub const MAX_BYTES: usize = 4_000_000;
/// The whole call, retries included.
pub const FETCH_DEADLINE: Duration = Duration::from_secs(25);
pub const RETRY_DELAYS: [Duration; 2] = [Duration::from_millis(600), Duration::from_millis(1600)];

/// One URL, one record: what was read from it or why nothing was.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Page {
    pub url: String,
    pub final_url: String,
    pub status: u16,
    pub ok: bool,
    pub title: String,
    pub byline: String,
    pub published: String,
    pub text: String,
    pub extractor: String,
    pub reason: String,
    pub elapsed_ms: u64,
}

impl Page {
    pub fn new(url: &str) -> Self {
        Self {
            url: url.to_string(),
            ..Default::default()
        }
    }

    pub fn chars(&self) -> usize {
        self.text.chars().count()
    }

    /// One plain clause for a report: what this URL gave, or refused.
    pub fn why(&self) -> String {
        if self.ok {
            format!("read {} chars", self.chars())
        } else if self.reason.is_empty() {
            "nothing usable".into()
        } else {
            self.reason.clone()
        }
    }
}

/// What a caller may change about one read.
#[derive(Debug, Clone)]
pub struct ReadOptions {
    pub timeout: Duration,
    pub readable: bool,
    /// Hosts the caller names itself. Empty means the public-address rule, as
    /// the fetch path uses: a URL a model chose is not a declaration.
    pub allowed: Vec<String>,
}

impl Default for ReadOptions {
    fn default() -> Self {
        Self {
            timeout: Duration::from_secs(20),
            readable: true,
            allowed: Vec::new(),
        }
    }
}

/// The plain words for an HTTP status, as a report would say them.
pub fn status_reason(status: u16) -> String {
    let fixed = match status {
        401 => Some("the site wants a login (HTTP 401)"),
        403 => Some("the site refused the request (HTTP 403)"),
        404 => Some("the page is not there (HTTP 404)"),
        410 => Some("the page is gone (HTTP 410)"),
        429 => Some("the site is rate-limiting requests (HTTP 429)"),
        451 => Some("the page is blocked for legal reasons (HTTP 451)"),
        _ => None,
    };
    if let Some(t) = fixed {
        return t.into();
    }
    if (500..600).contains(&status) {
        return format!("the site failed on its side (HTTP {status})");
    }
    if (400..500).contains(&status) {
        return format!("the site answered HTTP {status}");
    }
    format!("HTTP {status}")
}

/// Fetch one URL and return the record. Never raises for a page-level
/// failure.
pub async fn read_page(egress: &Egress, url: &str, opts: &ReadOptions) -> Page {
    let mut page = Page::new(url);
    // The check resolves the name; that is why the guard is asked off the
    // event loop.
    let check = egress.check_with(url, &opts.allowed).await;
    if !check.why.is_empty() {
        page.reason = format!("blocked by the domain policy: {}", check.why);
        return page;
    }
    let started = Instant::now();
    let fetched = tokio::time::timeout(
        FETCH_DEADLINE,
        get_with_retry(egress, url, opts.timeout, &opts.allowed),
    )
    .await;
    let resp = match fetched {
        Err(_) => {
            page.reason = format!(
                "it did not answer within {}s. That can be the site being slow or \
                 unreachable, or my own deadline running out first",
                FETCH_DEADLINE.as_secs()
            );
            return page;
        }
        Ok(Err(GetError::Refused(EgressRefused { why, .. }))) => {
            page.reason = format!("refused: {why}");
            return page;
        }
        Ok(Err(e)) => {
            page.reason = format!("it could not be reached ({})", e);
            return page;
        }
        Ok(Ok(r)) => r,
    };
    page.elapsed_ms = started.elapsed().as_millis() as u64;
    page.status = resp.status;
    page.final_url = if resp.final_url.is_empty() {
        url.to_string()
    } else {
        resp.final_url.clone()
    };
    if page.status >= 400 {
        page.reason = status_reason(page.status);
        return page;
    }
    let ctype = resp.content_type();
    if !ctype.is_empty() && !content_type_is_text(&ctype) {
        let short = ctype.split(';').next().unwrap_or("").trim().to_string();
        page.reason = format!("it is not a web page (content-type {short})");
        return page;
    }
    let mut body = resp.text();
    if body.len() > MAX_BYTES {
        body.truncate(char_boundary(&body, MAX_BYTES));
    }
    let whole = page_text(&body);
    let (title, text, extractor) = if opts.readable {
        extract_readable(&body, &page.final_url)
    } else {
        (title_of(&body), whole.clone(), "page_text".to_string())
    };
    page.title = if title.is_empty() {
        title_of(&body)
    } else {
        title
    };
    page.extractor = extractor;
    let wall = blocked_reason(&page.title, &page.final_url, &whole);
    if !wall.is_empty() {
        page.reason = format!("it is a challenge or consent wall ({wall}), not the page");
        return page;
    }
    if text.trim().is_empty() {
        page.reason =
            "it came back with no readable text (built by a script, or held behind a wall)".into();
        return page;
    }
    if text.trim().chars().count() < MIN_TEXT {
        page.reason = format!(
            "it came back with almost no readable text ({} chars)",
            text.trim().chars().count()
        );
        return page;
    }
    page.text = text;
    page.ok = true;
    page
}

async fn get_with_retry(
    egress: &Egress,
    url: &str,
    timeout: Duration,
    allowed: &[String],
) -> Result<crate::egress::GuardedResponse, GetError> {
    let opts = GetOptions {
        timeout,
        allowed: allowed.to_vec(),
        headers: vec![("User-Agent".into(), UA.into())],
        ..Default::default()
    };
    let mut last: Option<GetError> = None;
    for attempt in 0..=RETRY_DELAYS.len() {
        match egress.guarded_get(url, &opts).await {
            Ok(r) => {
                if matches!(r.status, 429 | 500 | 502 | 503 | 504) && attempt < RETRY_DELAYS.len() {
                    tokio::time::sleep(RETRY_DELAYS[attempt]).await;
                    continue;
                }
                return Ok(r);
            }
            Err(e) if e.why == "host" || e.why == "address" || e.why == "loop" || e.why == "hops" => {
                return Err(GetError::Refused(e));
            }
            Err(e) => {
                last = Some(GetError::Network(e.text));
                if attempt < RETRY_DELAYS.len() {
                    tokio::time::sleep(RETRY_DELAYS[attempt]).await;
                }
            }
        }
    }
    Err(last.unwrap_or_else(|| GetError::Network("it did not answer".into())))
}

#[derive(Debug)]
enum GetError {
    Refused(EgressRefused),
    Network(String),
}

impl std::fmt::Display for GetError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            GetError::Refused(e) => f.write_str(&e.text),
            GetError::Network(t) => f.write_str(t),
        }
    }
}

fn content_type_is_text(ctype: &str) -> bool {
    let c = ctype.to_lowercase();
    c.contains("text/") || c.contains("html") || c.contains("xml") || c.contains("json")
}

fn char_boundary(s: &str, mut i: usize) -> usize {
    if i >= s.len() {
        return s.len();
    }
    while i > 0 && !s.is_char_boundary(i) {
        i -= 1;
    }
    i
}

pub fn title_of(html: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"(?is)<title[^>]*>(.*?)</title>").unwrap());
    match re.captures(html) {
        Some(c) => unescape_html(&collapse_ws(&c[1])).trim().to_string(),
        None => String::new(),
    }
}

/// (title, text, extractor) for a page, or ("", "", "page_text") when
/// nothing could be read.
pub fn extract_readable(html: &str, _url: &str) -> (String, String, String) {
    let body = html;
    let title = title_of(body);
    let readable = tidy(&readability_text(body));
    if readable.chars().count() >= MIN_TEXT {
        return (title, readable, "readability".into());
    }
    let (sd, kind) = structured_text(body);
    if kind == "structured_data" && sd.chars().count() >= MIN_TEXT {
        return (title, sd, "structured_data".into());
    }
    (title, page_text(body), "page_text".into())
}

// ------------------------------------------------ structured data
fn ld_pattern() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r#"(?is)<script[^>]+type=["']?application/ld\+json[^>]*>(.*?)</script>"#)
            .unwrap()
    })
}

fn meta_pattern() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?is)<meta\b[^>]*>").unwrap())
}

fn collect_ld_bodies(node: &Value, out: &mut Vec<String>) {
    match node {
        Value::Array(items) => {
            for item in items {
                collect_ld_bodies(item, out);
            }
        }
        Value::Object(map) => {
            if let Some(Value::String(body)) = map.get("articleBody") {
                if !body.trim().is_empty() {
                    out.push(body.clone());
                }
            }
            for key in ["@graph", "mainEntity", "mainEntityOfPage", "hasPart"] {
                if let Some(v) = map.get(key) {
                    if v.is_array() || v.is_object() {
                        collect_ld_bodies(v, out);
                    }
                }
            }
        }
        _ => {}
    }
}

/// (text, kind) a script-built page carries without running its script.
pub fn structured_text(html: &str) -> (String, String) {
    let body = html;
    let mut found: Vec<String> = Vec::new();
    for cap in ld_pattern().captures_iter(body) {
        if let Ok(v) = serde_json::from_str::<Value>(cap[1].trim()) {
            collect_ld_bodies(&v, &mut found);
        }
    }
    if !found.is_empty() {
        let best = found
            .into_iter()
            .max_by_key(|s| s.chars().count())
            .unwrap_or_default();
        static TAGS: OnceLock<Regex> = OnceLock::new();
        let tags = TAGS.get_or_init(|| Regex::new(r"<[^>]+>").unwrap());
        let plain = tags.replace_all(&best, " ");
        return (tidy(&unescape_html(&plain)), "structured_data".into());
    }
    let mut descs: Vec<String> = Vec::new();
    static NAME: OnceLock<Regex> = OnceLock::new();
    static CONTENT: OnceLock<Regex> = OnceLock::new();
    let name_re = NAME.get_or_init(|| {
        Regex::new(r#"(?i)\b(?:property|name)=["']([^"']+)"#).unwrap()
    });
    let content_re = CONTENT.get_or_init(|| {
        Regex::new(r#"(?is)\bcontent=("([^"]*)"|'([^']*)')"#).unwrap()
    });
    for tag in meta_pattern().find_iter(body) {
        let tag = tag.as_str();
        let Some(name) = name_re.captures(tag).map(|c| c[1].to_lowercase()) else {
            continue;
        };
        if !matches!(
            name.as_str(),
            "og:description" | "description" | "twitter:description"
        ) {
            continue;
        }
        if let Some(c) = content_re.captures(tag) {
            let raw = c.get(2).or_else(|| c.get(3)).map(|m| m.as_str()).unwrap_or("");
            descs.push(unescape_html(raw).trim().to_string());
        }
    }
    if !descs.is_empty() {
        let best = descs
            .into_iter()
            .max_by_key(|s| s.chars().count())
            .unwrap_or_default();
        return (best.split_whitespace().collect::<Vec<_>>().join(" "), "description".into());
    }
    (String::new(), String::new())
}

/// Line structure kept, runs of blank lines collapsed.
pub fn tidy(text: &str) -> String {
    let mut out: Vec<String> = Vec::new();
    let mut blank = 0usize;
    for line in text.replace("\r\n", "\n").replace('\r', "\n").split('\n') {
        let line = line.split_whitespace().collect::<Vec<_>>().join(" ");
        if line.is_empty() {
            blank += 1;
            if blank > 1 || out.is_empty() {
                continue;
            }
        } else {
            blank = 0;
        }
        out.push(line);
    }
    out.join("\n").trim().to_string()
}

// ------------------------------------------------ page text
const PAGE_BLOCK: &str = "p|div|li|ul|ol|tr|td|th|table|thead|tbody|h[1-6]|section|\
article|header|footer|nav|br|hr|dd|dt|dl|option|label|form|figure|figcaption|\
blockquote|pre|main|aside|time|span";

fn page_text_re() -> &'static [Regex; 5] {
    static RE: OnceLock<[Regex; 5]> = OnceLock::new();
    RE.get_or_init(|| {
        [
            Regex::new(r"(?is)<!--.*?-->").unwrap(),
            Regex::new(r"(?is)<(?:script|style|noscript|head)\b[^>]*>.*?</(?:script|style|noscript|head)\s*>")
                .unwrap(),
            Regex::new(r"(?is)<head\b[^>]*/?>").unwrap(),
            Regex::new(&format!(r"(?is)</?(?:{PAGE_BLOCK})\b[^>]*>")).unwrap(),
            Regex::new(r"(?s)<[^>]+>").unwrap(),
        ]
    })
}

/// The page's text in the shape a browser gives for it: one line per block,
/// no tags, no scripts, no comments, and nothing from the head.
pub fn page_text(html: &str) -> String {
    let [comments, raw, head, block, tags] = page_text_re();
    let mut body = comments.replace_all(html, " ").into_owned();
    body = raw.replace_all(&body, " ").into_owned();
    body = head.replace_all(&body, " ").into_owned();
    body = block.replace_all(&body, "\n").into_owned();
    body = tags.replace_all(&body, "").into_owned();
    let body = unescape_html(&body);
    body.lines()
        .map(|l| l.split_whitespace().collect::<Vec<_>>().join(" "))
        .filter(|l| !l.is_empty())
        .collect::<Vec<_>>()
        .join("\n")
}

// ------------------------------------------------ bot walls
pub fn blocked_reason(title: &str, url: &str, text: &str) -> String {
    static BLOCK_TITLE: OnceLock<Regex> = OnceLock::new();
    static BLOCK_TEXT: OnceLock<Regex> = OnceLock::new();
    static EMPTY_TITLE: OnceLock<Regex> = OnceLock::new();
    static LOGIN_URL: OnceLock<Regex> = OnceLock::new();
    let bt = BLOCK_TITLE.get_or_init(|| {
        Regex::new(
            r"(?i)^\s*(log ?in|sign ?in|just a moment|attention required|access denied|are you a (human|robot)|verify you are|robot check|captcha|before you continue|consent|403|forbidden|too many requests|security check|checking your browser)\b",
        )
        .unwrap()
    });
    let bx = BLOCK_TEXT.get_or_init(|| {
        Regex::new(
            r"(?i)(bots use|unusual traffic|verify (that )?you are (a )?human|complete the (captcha|security check)|i'?m not a robot|enable javascript and cookies|automated queries|access (to this page )?has been denied|please solve|cf-browser-verification|ddos protection by|accept (all )?cookies to continue|we use cookies and similar)",
        )
        .unwrap()
    });
    let et = EMPTY_TITLE.get_or_init(|| {
        Regex::new(r"(?i)captcha|robot|challenge|denied|sorry").unwrap()
    });
    let lu = LOGIN_URL.get_or_init(|| {
        Regex::new(r"(?i)/(login|signin|sign-in|captcha|challenge|consent)\b").unwrap()
    });
    let t = title.trim();
    if bt.is_match(t) {
        return format!("title \"{}\"", truncate_chars(t, 60));
    }
    if text.trim().chars().count() < 25 && et.is_match(t) {
        return format!("empty page titled \"{}\"", truncate_chars(t, 60));
    }
    if url.contains("/sorry") && text.chars().count() < 1500 {
        return "search engine challenge address".into();
    }
    let head: String = text.chars().take(1500).collect();
    if let Some(m) = bx.find(&head) {
        if text.chars().count() < 3000 {
            return format!("page says \"{}\"", truncate_chars(m.as_str(), 50));
        }
    }
    if lu.is_match(url) && text.chars().count() < 1500 {
        return "login or challenge address".into();
    }
    String::new()
}

fn truncate_chars(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

// ------------------------------------------------ readability port
const VOID: &[&str] = &[
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
    "track", "wbr",
];
const SKIP: &[&str] = &[
    "script", "style", "noscript", "template", "iframe", "svg", "canvas", "form", "button",
    "select", "option", "textarea", "head",
];
const DROP: &[&str] = &["nav", "footer", "aside", "menu"];
const BLOCK: &[&str] = &[
    "p", "div", "article", "section", "td", "pre", "blockquote", "li", "main", "figure",
    "figcaption", "dd", "dt",
];
const MIN_CANDIDATE: usize = 25;

fn neg_pattern() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(?:^|[-_ ])(nav|navbar|menu|footer|sidebar|comment|share|social|promo|banner|cookie|consent|newsletter|subscribe|related|advert|ads?|breadcrumb|pagination|popup|modal|masthead|toolbar|skip|paywall|signup|login|widget|disqus|outbrain|taboola)(?:$|[-_ ])",
        )
        .unwrap()
    })
}

fn pos_pattern() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)(article|body|content|entry|hentry|main|page|post|text|blog|story|read)")
            .unwrap()
    })
}

#[derive(Debug)]
enum Child {
    Text(String),
    Node(usize),
}

#[derive(Debug)]
struct Node {
    tag: String,
    attrs: Vec<(String, String)>,
    children: Vec<Child>,
    parent: Option<usize>,
}

impl Node {
    fn classes(&self) -> String {
        let get = |name: &str| {
            self.attrs
                .iter()
                .find(|(k, _)| k == name)
                .map(|(_, v)| v.as_str())
                .unwrap_or("")
        };
        format!("{} {}", get("class"), get("id"))
            .trim()
            .to_string()
    }
}

struct Tree {
    nodes: Vec<Node>,
    stack: Vec<usize>,
    skip: usize,
}

fn is_void(tag: &str) -> bool {
    VOID.contains(&tag)
}

impl Tree {
    fn new() -> Self {
        Self {
            nodes: vec![Node {
                tag: "#root".into(),
                attrs: Vec::new(),
                children: Vec::new(),
                parent: None,
            }],
            stack: vec![0],
            skip: 0,
        }
    }

    fn current(&mut self) -> usize {
        *self.stack.last().unwrap()
    }

    fn add_text(&mut self, text: &str) {
        if self.skip > 0 || text.trim().is_empty() {
            return;
        }
        let cur = self.current();
        if let Some(Child::Text(existing)) = self.nodes[cur].children.last_mut() {
            existing.push_str(text);
        } else {
            self.nodes[cur].children.push(Child::Text(text.to_string()));
        }
    }

    fn start_tag(&mut self, raw: &str, self_closing: bool) {
        let (name, attrs) = parse_tag(raw);
        let tag = name.to_lowercase();
        if tag.is_empty() {
            return;
        }
        let parent = self.current();
        let idx = self.nodes.len();
        self.nodes.push(Node {
            tag: tag.clone(),
            attrs,
            children: Vec::new(),
            parent: Some(parent),
        });
        self.nodes[parent].children.push(Child::Node(idx));
        if SKIP.contains(&tag.as_str()) {
            self.skip += 1;
        }
        if !is_void(&tag) && !self_closing {
            self.stack.push(idx);
        }
    }

    fn end_tag(&mut self, name: &str) {
        let tag = name.to_lowercase();
        if tag.is_empty() {
            return;
        }
        if SKIP.contains(&tag.as_str()) {
            self.skip = self.skip.saturating_sub(1);
        }
        if let Some(pos) = self.stack.iter().rposition(|i| self.nodes[*i].tag == tag) {
            if pos > 0 {
                self.stack.truncate(pos);
            }
        }
    }

    fn feed(&mut self, html: &str) {
        let bytes = html.as_bytes();
        let mut i = 0usize;
        while i < bytes.len() {
            if bytes[i] != b'<' {
                let start = i;
                while i < bytes.len() && bytes[i] != b'<' {
                    i += 1;
                }
                self.add_text(&html[start..i]);
                continue;
            }
            let rest = &html[i..];
            if rest.starts_with("<!--") {
                match rest.find("-->") {
                    Some(end) => {
                        i += end + 3;
                        continue;
                    }
                    None => break,
                }
            }
            if rest.starts_with("<!") || rest.starts_with("<?") {
                match rest.find('>') {
                    Some(end) => {
                        i += end + 1;
                        continue;
                    }
                    None => break,
                }
            }
            let Some(end) = find_tag_end(rest) else { break };
            let raw = &rest[1..end];
            if let Some(closing) = raw.strip_prefix('/') {
                let name = closing
                    .split(|c: char| c.is_whitespace() || c == '>')
                    .next()
                    .unwrap_or("");
                self.end_tag(name);
            } else {
                let self_closing = raw.trim_end().ends_with('/');
                self.start_tag(raw.trim_end().trim_end_matches('/'), self_closing);
            }
            i += end + 1;
        }
    }
}

fn find_tag_end(rest: &str) -> Option<usize> {
    let bytes = rest.as_bytes();
    let mut quote: Option<u8> = None;
    for (i, b) in bytes.iter().enumerate().skip(1) {
        match quote {
            Some(q) => {
                if *b == q {
                    quote = None;
                }
            }
            None => {
                if *b == b'"' || *b == b'\'' {
                    quote = Some(*b);
                } else if *b == b'>' {
                    return Some(i);
                }
            }
        }
    }
    None
}

fn parse_tag(raw: &str) -> (String, Vec<(String, String)>) {
    let mut chars = raw.char_indices().peekable();
    let mut name = String::new();
    while let Some((_, c)) = chars.peek().copied() {
        if c.is_whitespace() || c == '/' {
            break;
        }
        name.push(c);
        chars.next();
    }
    let mut attrs = Vec::new();
    let rest = &raw[chars.peek().map(|(i, _)| *i).unwrap_or(raw.len())..];
    let rb = rest.as_bytes();
    let mut i = 0usize;
    while i < rb.len() {
        while i < rb.len() && (rb[i] as char).is_whitespace() {
            i += 1;
        }
        if i >= rb.len() || rb[i] == b'/' {
            break;
        }
        let start = i;
        while i < rb.len()
            && !(rb[i] as char).is_whitespace()
            && rb[i] != b'='
            && rb[i] != b'/'
        {
            i += 1;
        }
        if start == i {
            i += 1;
            continue;
        }
        let key = rest[start..i].to_lowercase();
        while i < rb.len() && (rb[i] as char).is_whitespace() {
            i += 1;
        }
        let mut value = String::new();
        if i < rb.len() && rb[i] == b'=' {
            i += 1;
            while i < rb.len() && (rb[i] as char).is_whitespace() {
                i += 1;
            }
            if i < rb.len() && (rb[i] == b'"' || rb[i] == b'\'') {
                let q = rb[i];
                i += 1;
                let vstart = i;
                while i < rb.len() && rb[i] != q {
                    i += 1;
                }
                value = rest[vstart..i.min(rb.len())].to_string();
                if i < rb.len() {
                    i += 1;
                }
            } else {
                let vstart = i;
                while i < rb.len() && !(rb[i] as char).is_whitespace() && rb[i] != b'/' {
                    i += 1;
                }
                value = rest[vstart..i].to_string();
            }
        }
        attrs.push((key, value));
    }
    (name, attrs)
}

fn node_text(nodes: &[Node], idx: usize) -> String {
    let mut parts = String::new();
    for child in &nodes[idx].children {
        match child {
            // Python's HTMLParser converts character references as it reads
            // them; the text a reader gets says "café", not "caf&eacute;".
            Child::Text(t) => {
                let plain = unescape_html(t);
                parts.push_str(&plain.split_whitespace().collect::<Vec<_>>().join(" "))
            }
            Child::Node(ci) => {
                let inner = node_text(nodes, *ci);
                if inner.is_empty() {
                    continue;
                }
                let tag = nodes[*ci].tag.as_str();
                if BLOCK.contains(&tag)
                    || matches!(tag, "h1" | "h2" | "h3" | "h4" | "h5" | "h6" | "br" | "tr" | "table")
                {
                    parts.push('\n');
                    parts.push_str(&inner);
                    parts.push('\n');
                } else {
                    parts.push_str(&inner);
                }
            }
        }
    }
    collapse_tabs(&parts)
}

fn collapse_tabs(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut in_run = false;
    for c in s.chars() {
        if c == ' ' || c == '\t' {
            if !in_run {
                out.push(' ');
                in_run = true;
            }
        } else {
            out.push(c);
            in_run = false;
        }
    }
    out
}

fn link_chars(nodes: &[Node], idx: usize) -> usize {
    let mut total = 0usize;
    if nodes[idx].tag == "a" {
        return node_text(nodes, idx).chars().count();
    }
    for child in &nodes[idx].children {
        if let Child::Node(ci) = child {
            total += link_chars(nodes, *ci);
        }
    }
    total
}

fn prune(nodes: &mut [Node], idx: usize) {
    let mut children = std::mem::take(&mut nodes[idx].children);
    let mut keep = Vec::with_capacity(children.len());
    let mut recurse = Vec::new();
    for child in children.drain(..) {
        match child {
            Child::Text(_) => keep.push(child),
            Child::Node(ci) => {
                let tag = nodes[ci].tag.as_str();
                if DROP.contains(&tag) {
                    continue;
                }
                let cls = nodes[ci].classes();
                if !cls.is_empty()
                    && neg_pattern().is_match(&cls)
                    && !pos_pattern().is_match(&cls)
                {
                    continue;
                }
                recurse.push(ci);
                keep.push(child);
            }
        }
    }
    nodes[idx].children = keep;
    for ci in recurse {
        prune(nodes, ci);
    }
}

fn walk(nodes: &[Node], idx: usize, order: &mut Vec<usize>) {
    order.push(idx);
    for child in &nodes[idx].children {
        if let Child::Node(ci) = child {
            walk(nodes, *ci, order);
        }
    }
}

fn block_score(nodes: &[Node], idx: usize) -> f64 {
    let text = node_text(nodes, idx);
    let len = text.chars().count();
    if len < MIN_CANDIDATE {
        return 0.0;
    }
    let mut score =
        1.0 + text.matches(',').count() as f64 + text.matches('\u{3002}').count() as f64;
    score += (len as f64 / 100.0).min(3.0);
    let links = link_chars(nodes, idx);
    if links > 0 {
        score *= (1.0 - (links as f64 / len as f64).min(1.0)).max(0.0);
    }
    score
}

/// The best-scoring container and its qualifying siblings, as text.
pub fn readability_text(html: &str) -> String {
    let mut tree = Tree::new();
    tree.feed(html);
    let nodes = &mut tree.nodes;
    prune(nodes, 0);
    let mut order = Vec::new();
    walk(nodes, 0, &mut order);
    let mut scores: HashMap<usize, f64> = HashMap::new();
    let mut first_seen: Vec<usize> = Vec::new();
    for idx in order {
        if !BLOCK.contains(&nodes[idx].tag.as_str()) {
            continue;
        }
        let score = block_score(nodes, idx);
        if score == 0.0 {
            continue;
        }
        let parent = nodes[idx].parent;
        let grand = parent.and_then(|p| nodes[p].parent);
        for (target, weight) in [(parent, 1.0), (grand, 0.5)] {
            let Some(t) = target else { continue };
            if !scores.contains_key(&t) {
                first_seen.push(t);
            }
            *scores.entry(t).or_insert(0.0) += score * weight;
        }
    }
    // Python's `max` keeps the FIRST key on a tie, because dict order is
    // insertion order. `max_by` keeps the last, so the winner is chosen here
    // with a strict comparison.
    let Some(best_id) = first_seen.iter().copied().reduce(|best, x| {
        if scores[&x] > scores[&best] {
            x
        } else {
            best
        }
    }) else {
        return String::new();
    };
    let top = scores[&best_id];
    let mut chunks = vec![node_text(nodes, best_id)];
    if let Some(parent) = nodes[best_id].parent {
        let floor = 10.0f64.max(top * 0.2);
        let siblings: Vec<usize> = nodes[parent]
            .children
            .iter()
            .filter_map(|c| match c {
                Child::Node(ci) if *ci != best_id => Some(*ci),
                _ => None,
            })
            .collect();
        for sib in siblings {
            if scores.get(&sib).copied().unwrap_or(0.0) >= floor {
                chunks.push(node_text(nodes, sib));
            }
        }
    }
    tidy(&chunks.join("\n\n"))
}

// ------------------------------------------------ passages
const STOP: &[&str] = &[
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from", "had", "has", "have",
    "how", "i", "if", "in", "into", "is", "it", "its", "me", "my", "no", "not", "of", "on", "or",
    "our", "so", "than", "that", "the", "their", "them", "then", "there", "these", "they", "this",
    "to", "was", "we", "were", "what", "when", "where", "which", "who", "why", "will", "with",
    "you", "your", "about", "does", "do", "did", "can", "could", "should", "would", "vs", "versus",
    "tell", "give", "show", "find",
];

/// The content words a question is asking about.
pub fn terms(text: &str) -> Vec<String> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"[a-z0-9][a-z0-9+._-]{1,}").unwrap());
    re.find_iter(&text.to_lowercase())
        .map(|m| m.as_str().to_string())
        .filter(|w| w.chars().count() >= 3 && !STOP.contains(&w.as_str()))
        .collect()
}

/// One part of the page that answers the question, with where it sits.
#[derive(Debug, Clone, PartialEq)]
pub struct Passage {
    pub text: String,
    pub start: usize,
    pub score: f64,
}

/// The parts of a page that answer the question, each a contiguous slice of
/// the page's own text.
pub fn passages(text: &str, question: &str, budget: usize, max_n: usize) -> Vec<Passage> {
    let blocks = blocks(text);
    if blocks.is_empty() {
        return Vec::new();
    }
    let want: HashSet<String> = terms(question).into_iter().collect();
    let n = blocks.len();
    let mut df: HashMap<String, usize> = HashMap::new();
    let block_terms: Vec<Vec<String>> = blocks.iter().map(|b| terms(b)).collect();
    for ts in &block_terms {
        for w in ts.iter().collect::<HashSet<_>>() {
            *df.entry(w.clone()).or_insert(0) += 1;
        }
    }
    let mut scored: Vec<(f64, usize, &String)> = Vec::new();
    for (i, b) in blocks.iter().enumerate() {
        let mut hits = 0.0f64;
        for w in &block_terms[i] {
            if want.contains(w) {
                hits += 1.0 + (n as f64 / (*df.get(w).unwrap_or(&1)).max(1) as f64) / 10.0;
            }
        }
        scored.push((hits, i, b));
    }
    let mut picked: Vec<(f64, usize, &String)> = scored.into_iter().filter(|s| s.0 > 0.0).collect();
    picked.sort_by(|a, b| {
        b.0.partial_cmp(&a.0)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(a.1.cmp(&b.1))
    });
    picked.truncate(max_n);
    let mut chosen = picked;
    chosen.sort_by_key(|s| s.1);
    if chosen.is_empty() {
        chosen.push((0.0, 0, &blocks[0]));
    }
    let mut out = Vec::new();
    let mut used = 0usize;
    let per = 300.max(budget / chosen.len().max(1));
    for (score, i, b) in chosen {
        if used >= budget {
            break;
        }
        let cut_len = per.min(budget - used);
        let cut: String = b.chars().take(cut_len).collect();
        used += cut.chars().count();
        out.push(Passage {
            text: cut,
            start: i,
            score: (score * 100.0).round() / 100.0,
        });
    }
    out
}

/// Paragraph-sized pieces: blank lines separate, and consecutive short lines
/// (a list, a table) stay together so a row is never split.
pub fn blocks(text: &str) -> Vec<String> {
    let raw: Vec<&str> = text.split('\n').map(|l| l.trim()).collect();
    let mut out: Vec<String> = Vec::new();
    let mut cur: Vec<&str> = Vec::new();
    for line in raw {
        if line.is_empty() {
            if !cur.is_empty() {
                out.push(cur.join(" "));
                cur.clear();
            }
            continue;
        }
        if line.chars().count() < 60
            && !cur.is_empty()
            && cur.last().map(|l| l.chars().count()).unwrap_or(0) < 60
        {
            cur.push(line);
            continue;
        }
        if !cur.is_empty() {
            out.push(cur.join(" "));
        }
        cur = vec![line];
    }
    if !cur.is_empty() {
        out.push(cur.join(" "));
    }
    out.into_iter().filter(|b| b.chars().count() >= 20).collect()
}

// ------------------------------------------------ small helpers
fn collapse_ws(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// The named and numeric character references a page actually uses.
pub fn unescape_html(s: &str) -> String {
    if !s.contains('&') {
        return s.to_string();
    }
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"&(#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[a-zA-Z][a-zA-Z0-9]{1,31});").unwrap());
    re.replace_all(s, |c: &regex::Captures| {
        let ent = &c[1];
        if let Some(num) = ent.strip_prefix('#') {
            let code = if let Some(hex) = num.strip_prefix('x').or_else(|| num.strip_prefix('X')) {
                u32::from_str_radix(hex, 16).ok()
            } else {
                num.parse::<u32>().ok()
            };
            return code
                .and_then(char::from_u32)
                .map(|ch| ch.to_string())
                .unwrap_or_else(|| c[0].to_string());
        }
        let ch = match ent {
            "amp" => "&",
            "lt" => "<",
            "gt" => ">",
            "quot" => "\"",
            "apos" => "'",
            "nbsp" => "\u{a0}",
            "ndash" => "\u{2013}",
            "mdash" => "\u{2014}",
            "hellip" => "\u{2026}",
            "lsquo" => "\u{2018}",
            "rsquo" => "\u{2019}",
            "ldquo" => "\u{201c}",
            "rdquo" => "\u{201d}",
            "sbquo" => "\u{201a}",
            "bdquo" => "\u{201e}",
            "dagger" => "\u{2020}",
            "Dagger" => "\u{2021}",
            "permil" => "\u{2030}",
            "laquo" => "\u{ab}",
            "raquo" => "\u{bb}",
            "copy" => "\u{a9}",
            "reg" => "\u{ae}",
            "trade" => "\u{2122}",
            "euro" => "\u{20ac}",
            "pound" => "\u{a3}",
            "yen" => "\u{a5}",
            "cent" => "\u{a2}",
            "curren" => "\u{a4}",
            "deg" => "\u{b0}",
            "middot" => "\u{b7}",
            "bull" => "\u{2022}",
            "times" => "\u{d7}",
            "divide" => "\u{f7}",
            "sect" => "\u{a7}",
            "para" => "\u{b6}",
            "plusmn" => "\u{b1}",
            "micro" => "\u{b5}",
            "frac12" => "\u{bd}",
            "frac14" => "\u{bc}",
            "frac34" => "\u{be}",
            "sup1" => "\u{b9}",
            "sup2" => "\u{b2}",
            "sup3" => "\u{b3}",
            "ordf" => "\u{aa}",
            "ordm" => "\u{ba}",
            "iexcl" => "\u{a1}",
            "iquest" => "\u{bf}",
            // Latin-1 letters: pages carrying an accent are common, and an
            // entity left raw is text the owner reads that the page did not
            // print.
            "agrave" => "\u{e0}",
            "aacute" => "\u{e1}",
            "acirc" => "\u{e2}",
            "atilde" => "\u{e3}",
            "auml" => "\u{e4}",
            "aring" => "\u{e5}",
            "aelig" => "\u{e6}",
            "ccedil" => "\u{e7}",
            "egrave" => "\u{e8}",
            "eacute" => "\u{e9}",
            "ecirc" => "\u{ea}",
            "euml" => "\u{eb}",
            "igrave" => "\u{ec}",
            "iacute" => "\u{ed}",
            "icirc" => "\u{ee}",
            "iuml" => "\u{ef}",
            "eth" => "\u{f0}",
            "ntilde" => "\u{f1}",
            "ograve" => "\u{f2}",
            "oacute" => "\u{f3}",
            "ocirc" => "\u{f4}",
            "otilde" => "\u{f5}",
            "ouml" => "\u{f6}",
            "oslash" => "\u{f8}",
            "ugrave" => "\u{f9}",
            "uacute" => "\u{fa}",
            "ucirc" => "\u{fb}",
            "uuml" => "\u{fc}",
            "yacute" => "\u{fd}",
            "thorn" => "\u{fe}",
            "yuml" => "\u{ff}",
            "szlig" => "\u{df}",
            "Agrave" => "\u{c0}",
            "Aacute" => "\u{c1}",
            "Acirc" => "\u{c2}",
            "Atilde" => "\u{c3}",
            "Auml" => "\u{c4}",
            "Aring" => "\u{c5}",
            "AElig" => "\u{c6}",
            "Ccedil" => "\u{c7}",
            "Egrave" => "\u{c8}",
            "Eacute" => "\u{c9}",
            "Ecirc" => "\u{ca}",
            "Euml" => "\u{cb}",
            "Igrave" => "\u{cc}",
            "Iacute" => "\u{cd}",
            "Icirc" => "\u{ce}",
            "Iuml" => "\u{cf}",
            "Ntilde" => "\u{d1}",
            "Ograve" => "\u{d2}",
            "Oacute" => "\u{d3}",
            "Ocirc" => "\u{d4}",
            "Otilde" => "\u{d5}",
            "Ouml" => "\u{d6}",
            "Oslash" => "\u{d8}",
            "Ugrave" => "\u{d9}",
            "Uacute" => "\u{da}",
            "Ucirc" => "\u{db}",
            "Uuml" => "\u{dc}",
            "Yacute" => "\u{dd}",
            "THORN" => "\u{de}",
            _ => return c[0].to_string(),
        };
        ch.to_string()
    })
    .into_owned()
}
