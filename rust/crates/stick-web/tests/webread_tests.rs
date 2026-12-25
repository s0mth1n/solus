mod common;

use common::{loopback_egress, Reply, Server};
use std::time::Duration;
use stick_web::webread::{
    blocked_reason, extract_readable, page_text, passages, read_page, status_reason,
    structured_text, tidy, unescape_html, Page, ReadOptions,
};

const ARTICLE: &str = r#"<html><head><title>NIM free tier limits</title></head><body>
<nav><a href="/">Home</a> <a href="/pricing">Pricing</a>
<a href="/docs">Docs</a></nav>
<div class="cookie-banner">This site keeps small files on your device to
remember your settings. Accept all to continue.</div>
<article>
<h1>NIM free tier limits</h1>
<p>The NIM free tier allows 40 requests per minute per account. The window
resets every sixty seconds, and a caller that exceeds it gets HTTP 429 until
the next window opens. Nothing else is throttled on the free plan.</p>
<p>Requests per day are not capped on the free tier. Only the per-minute
window is enforced, and each API key is metered separately from the others,
so a second key is a second budget. That is why a second account is worth
having: the two keys never share a window.</p>
</article>
<footer>Copyright 2026 Example Corp. All rights reserved. Privacy notice.</footer>
</body></html>"#;

fn local_opts() -> ReadOptions {
    ReadOptions {
        allowed: vec!["127.0.0.1".into()],
        timeout: Duration::from_secs(5),
        ..Default::default()
    }
}

#[test]
fn the_article_is_read_and_the_chrome_is_gone() {
    let (title, text, extractor) = extract_readable(ARTICLE, "https://limits.test/nim");
    assert_eq!(title, "NIM free tier limits");
    assert_eq!(extractor, "readability");
    assert!(text.contains("40 requests per minute"), "{text}");
    assert!(text.contains("second key is a second budget"), "{text}");
    assert!(!text.contains("Accept all"), "{text}");
    assert!(!text.contains("Copyright 2026 Example Corp"), "{text}");
    assert!(!text.contains("Pricing"), "{text}");
}

#[test]
fn a_script_built_page_reads_its_json_ld() {
    let body = r#"<html><head><title>Story</title></head><body>
    <div id="root"></div>
    <script type="application/ld+json">
    {"@context":"https://schema.org","@graph":[
      {"@type":"NewsArticle","articleBody":"The council met on Tuesday and agreed the new budget after a long debate. The vote was nine to four, and the works start in March, the chair said."}]}
    </script></body></html>"#;
    let (text, kind) = structured_text(body);
    assert_eq!(kind, "structured_data");
    assert!(text.contains("council met on Tuesday"), "{text}");
    let (title, out, how) = extract_readable(body, "https://news.test/x");
    assert_eq!(title, "Story");
    assert_eq!(how, "structured_data");
    assert!(out.contains("nine to four"), "{out}");
}

#[test]
fn a_page_with_only_a_meta_description_is_named_as_a_summary() {
    let body = r#"<html><head><title>Thing</title>
    <meta property="og:description" content="A short summary of the thing.">
    <meta name="description" content="A much longer summary of the thing, with more words in it than the other one has.">
    </head><body><div id="root"></div></body></html>"#;
    let (text, kind) = structured_text(body);
    assert_eq!(kind, "description");
    assert!(text.contains("much longer summary"), "{text}");
    // A description is a summary, not the page: extract_readable does not
    // promote it.
    let (_, out, how) = extract_readable(body, "");
    assert_eq!(how, "page_text");
    assert!(out.is_empty(), "{out}");
}

#[test]
fn page_text_keeps_one_line_per_block() {
    let body = "<html><head><title>T</title><script>x()</script></head><body>\
                <p>First &amp; one</p><div>Second <b>bold</b></div>\
                <table><tr><td>A2</td><td>5,999</td></tr></table></body></html>";
    let text = page_text(body);
    assert_eq!(text, "First & one\nSecond bold\nA2\n5,999");
    assert!(!text.contains('<'));
}

#[test]
fn tidy_keeps_line_structure_and_collapses_blank_runs() {
    assert_eq!(tidy("  a  b \n\n\n\n c \r\nd\r\n"), "a b\n\nc\nd");
}

#[test]
fn the_title_is_unescaped_and_collapsed() {
    let (title, _, _) = extract_readable("<html><head><title>A &amp;  B</title></head><body></body></html>", "");
    assert_eq!(title, "A & B");
}

#[test]
fn an_article_text_decodes_entities_as_the_page_printed_them() {
    let html = "<article><p>A &amp; B open the caf&eacute;, with commas, and a long \
                sentence that scores as a paragraph in the reader.</p><p>Another \
                paragraph, with commas, and enough words to be scored as text.</p></article>";
    let (_, text, extractor) = extract_readable(html, "");
    assert_eq!(extractor, "readability");
    assert!(text.contains("A & B open the café"), "{text}");
    assert!(!text.contains("&amp;"), "{text}");
}

#[test]
fn named_entities_a_page_prints_are_read() {
    assert_eq!(unescape_html("caf&eacute; &amp; na&iuml;ve"), "café & naïve");
    assert_eq!(unescape_html("&pound;5 &euro;6 &copy; 2026"), "£5 €6 © 2026");
    assert_eq!(unescape_html("caf&#233; &#x2014; bar"), "café — bar");
    // An unknown name is left as written, not dropped.
    assert_eq!(unescape_html("a &notanentity; b"), "a &notanentity; b");
}

#[test]
fn statuses_say_what_they_mean() {
    assert_eq!(status_reason(401), "the site wants a login (HTTP 401)");
    assert_eq!(status_reason(403), "the site refused the request (HTTP 403)");
    assert_eq!(status_reason(404), "the page is not there (HTTP 404)");
    assert_eq!(status_reason(410), "the page is gone (HTTP 410)");
    assert!(status_reason(429).contains("rate-limiting"));
    assert_eq!(status_reason(451), "the page is blocked for legal reasons (HTTP 451)");
    assert_eq!(status_reason(503), "the site failed on its side (HTTP 503)");
    assert_eq!(status_reason(418), "the site answered HTTP 418");
}

#[test]
fn walls_and_consent_pages_are_named() {
    assert!(blocked_reason("Just a moment...", "https://x.test/a", "").contains("title"));
    assert!(blocked_reason("", "https://x.test/sorry?x", "short").contains("challenge address"));
    assert!(blocked_reason(
        "Shop",
        "https://x.test/",
        "Please verify you are a human to continue."
    )
    .contains("page says"));
    assert!(blocked_reason("Shop", "https://x.test/login", "tiny").contains("login"));
    assert_eq!(blocked_reason("Article", "https://x.test/a", &"good words ".repeat(100)), "");
}

#[test]
fn passages_pick_the_answer_and_stay_verbatim() {
    let text = "Opening line about the weather in Pune this week.\n\n\
                The free tier allows 40 requests per minute per account.\n\n\
                A closing line about something else entirely.";
    let got = passages(text, "how many requests per minute on the free tier", 3000, 6);
    assert!(!got.is_empty());
    assert!(got[0].text.contains("40 requests per minute"), "{:?}", got);
    for p in &got {
        assert!(text.contains(&p.text), "not a slice: {:?}", p.text);
    }
}

#[test]
fn passages_keep_the_lede_when_nothing_matches() {
    let text = "The opening block is still the page's own text and a reader wants it.\n\n\
                Another block about a different subject entirely.";
    let got = passages(text, "zebra quantum", 3000, 6);
    assert_eq!(got.len(), 1);
    assert!(got[0].text.starts_with("The opening block"));
    assert_eq!(got[0].start, 0);
}

#[tokio::test]
async fn a_read_that_succeeds_returns_the_article() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok(ARTICLE));
    let page = read_page(&loopback_egress(), &srv.url("/nim"), &local_opts()).await;
    assert!(page.ok, "{}", page.reason);
    assert_eq!(page.status, 200);
    assert_eq!(page.title, "NIM free tier limits");
    assert!(page.extractor == "readability" || page.extractor == "page_text");
    assert!(page.text.contains("40 requests per minute"));
    assert_eq!(page.chars(), page.text.chars().count());
    assert!(page.why().starts_with("read "));
}

#[tokio::test]
async fn a_404_is_an_answer_with_a_reason_and_no_text() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::with_status(404, "<html><body>Not Found</body></html>"));
    let page = read_page(&loopback_egress(), &srv.url("/missing"), &local_opts()).await;
    assert!(!page.ok);
    assert_eq!(page.status, 404);
    assert!(page.text.is_empty());
    assert!(page.reason.contains("HTTP 404") && page.reason.contains("not there"));
}

#[tokio::test]
async fn a_wall_is_not_content() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok(
        "<html><head><title>Just a moment...</title></head><body>\
         <p>Checking your browser before accessing the site.</p></body></html>",
    ));
    let page = read_page(&loopback_egress(), &srv.url("/article"), &local_opts()).await;
    assert!(!page.ok);
    assert!(page.text.is_empty());
    assert!(page.reason.contains("wall"), "{}", page.reason);
}

#[tokio::test]
async fn a_script_shell_is_not_a_read() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok(
        "<html><head><title>App</title></head><body><div id=\"root\"></div>\
         <script>boot()</script></body></html>",
    ));
    let page = read_page(&loopback_egress(), &srv.url("/app"), &local_opts()).await;
    assert!(!page.ok);
    assert!(page.reason.contains("no readable text"), "{}", page.reason);
}

#[tokio::test]
async fn a_page_with_almost_no_text_says_how_little_it_gave() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok("<html><body><p>hi</p></body></html>"));
    let page = read_page(&loopback_egress(), &srv.url("/tiny"), &local_opts()).await;
    assert!(!page.ok);
    assert!(page.reason.contains("almost no readable text"), "{}", page.reason);
    assert!(page.reason.contains("2 chars"), "{}", page.reason);
}

#[tokio::test]
async fn a_non_html_content_type_is_not_a_page() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply {
        status: 200,
        headers: vec![("Content-Type".into(), "application/pdf".into())],
        body: "%PDF-1.4".into(),
    });
    let page = read_page(&loopback_egress(), &srv.url("/file"), &local_opts()).await;
    assert!(!page.ok);
    assert!(page.reason.contains("not a web page"), "{}", page.reason);
    assert!(page.reason.contains("application/pdf"), "{}", page.reason);
}

#[tokio::test]
async fn a_redirect_bounce_to_the_metadata_address_is_refused() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::redirect("http://169.254.169.254/latest/meta-data/"));
    let page = read_page(&loopback_egress(), &srv.url("/start"), &local_opts()).await;
    assert!(!page.ok);
    assert!(page.reason.starts_with("refused:"), "{}", page.reason);
    assert_eq!(srv.hits(), 1);
}

#[tokio::test]
async fn a_private_url_is_refused_before_any_fetch() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok(ARTICLE));
    let page = read_page(&loopback_egress(), &srv.url("/x"), &ReadOptions::default()).await;
    assert!(!page.ok);
    assert!(page.reason.contains("domain policy"), "{}", page.reason);
    assert!(page.reason.contains("private"), "{}", page.reason);
    assert_eq!(srv.hits(), 0);
}

#[tokio::test]
async fn an_unreadable_route_keeps_the_whole_page_text() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok(
        "<html><body><p>Alpha</p><p>Beta</p><p>Gamma</p></body></html>",
    ));
    let opts = ReadOptions {
        readable: false,
        ..local_opts()
    };
    let page = read_page(&loopback_egress(), &srv.url("/plain"), &opts).await;
    // Too short to be a read, but the extractor still ran the page-text route.
    assert_eq!(page.extractor, "page_text");
    assert!(!page.ok);
}

#[test]
fn a_page_record_with_no_reason_says_nothing_usable() {
    let page = Page::new("https://x.test/");
    assert_eq!(page.why(), "nothing usable");
}
