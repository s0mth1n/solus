use serde_json::json;
use std::fs;
use std::net::IpAddr;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use stick_agent::{
    compact,
    delivery::{self, DeliveryBatch},
    watches,
    web_tools::WebRuntime,
};
use stick_core::{FakeClock, Store};
use stick_store::SqliteStore;
use stick_web::egress::{Egress, StaticResolver};
use stick_web::netpolicy::Policy;
use stick_web::search::{Engine, SearchChain, SearchConfig};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

static CTR: AtomicU64 = AtomicU64::new(1);

struct TempDir(PathBuf);
impl TempDir {
    fn new(name: &str) -> Self {
        let id = CTR.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!("stick-p6-agent-{name}-{}-{id}", std::process::id()));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        Self(p)
    }
}
impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

async fn start_loopback_server(html_page: &'static str, json_search: &'static str) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        loop {
            let Ok((mut sock, _)) = listener.accept().await else {
                break;
            };
            let mut buf = [0u8; 4096];
            let n = sock.read(&mut buf).await.unwrap_or(0);
            if n == 0 {
                continue;
            }
            let req = String::from_utf8_lossy(&buf[..n]);
            let first = req.lines().next().unwrap_or("");
            let (ct, body) = if first.contains("/search") {
                ("application/json", json_search.replace("HOST", &addr.to_string()))
            } else {
                ("text/html; charset=utf-8", html_page.to_string())
            };
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: {ct}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = sock.write_all(resp.as_bytes()).await;
        }
    });
    format!("http://{addr}")
}

#[tokio::test]
async fn live_stick_web_search_cache_fetch_and_research() {
    let dir = TempDir::new("web");
    let st = Arc::new(SqliteStore::open(&dir.0).unwrap());
    let clk = Arc::new(FakeClock::new(1_000.0));
    let article = "<html><head><title>Standing Desk Guide</title></head><body><article><p>Standing desks help posture and energy. The top pick is the Apex Desk at Rs 18500 with dual motors and a five year warranty.</p><p>Assembly takes about thirty minutes with included hex keys and sturdy steel legs.</p></article></body></html>";
    let search_json = r#"{"results":[{"title":"Standing Desk Guide","url":"http://HOST/desk"}]}"#;
    let base = start_loopback_server(article, search_json).await;
    let host = stick_web::host_of(&base);
    let ip: IpAddr = "127.0.0.1".parse().unwrap();
    let egress = Egress::new(
        Policy::default(),
        Arc::new(StaticResolver::new(vec![(host.clone(), vec![ip])])),
    );
    let cfg = SearchConfig {
        chain: vec![], // force fallback to loopback HTML/JSON engine
        ..Default::default()
    };
    let chain = SearchChain::with_providers(cfg, vec![]);
    let engine = Engine {
        name: "local-searx".into(),
        url_template: format!("{base}/search?q={{q}}"),
        parser: |t| Some(stick_web::search::parse_searx_json(t)),
    };
    let rt = WebRuntime::with_components(st, clk, egress, chain, vec![engine], vec![host]);

    let (lines, via, _) = rt.search("standing desk").await.unwrap();
    assert_eq!(via, "engines");
    assert!(lines[0].contains("Standing Desk Guide"));

    // Second call hits cache
    let (_, via2, _) = rt.search("standing desk").await.unwrap();
    assert_eq!(via2, "cache");

    // Research fetches the page and formats per V47
    let brief = rt.research("standing desk price", &["standing desk".into()], 2).await;
    let out = stick_agent::research::format_research_answer(&brief);
    assert!(out.contains("What I read (1): Standing Desk Guide."));
    assert!(out.contains("Pick: Standing Desk Guide."));
    assert!(out.contains(&format!("{base}/desk")));
}

#[tokio::test]
async fn watches_noise_mask_rule_trigger_and_stop_by_words() {
    let dir = TempDir::new("watch");
    let st = SqliteStore::open(&dir.0).unwrap();
    let wid = st
        .watch_add(
            "https://example.com/item",
            "rule",
            Some("price below 2000"),
            60,
            100.0,
            None,
            0,
            false,
            "url",
            Some("chair"),
            None,
            None,
            50.0,
        )
        .unwrap();
    let w0 = st.watch_get(wid).unwrap().unwrap();
    // Baseline silent
    let (a0, fp0, txt0, f0) = watches::evaluate_watch(
        &w0,
        200,
        "<p>Price: Rs 2500</p><p>Updated 2 minutes ago</p><p>12 people viewing</p>",
        100.0,
    );
    assert!(a0.is_none() && !f0);
    st.watch_update_state(wid, Some(&fp0), Some(&txt0), 200, 0, 160.0, None)
        .unwrap();

    // Noise-only change stays silent
    let w1 = st.watch_get(wid).unwrap().unwrap();
    let (a1, _, _, f1) = watches::evaluate_watch(
        &w1,
        200,
        "<p>Price: Rs 2500</p><p>Updated 9 minutes ago</p><p>44 people viewing</p>",
        200.0,
    );
    assert!(a1.is_none() && !f1);

    // Price drop triggers deterministic rule
    let (a2, _, _, f2) = watches::evaluate_watch(&w1, 200, "<p>Price: Rs 1800</p>", 300.0);
    assert!(f2);
    assert!(a2.unwrap().contains("1800"));

    assert_eq!(watches::match_stop_watch("stop watching chair.", false).as_deref(), Some("chair"));
    assert!(watches::match_stop_watch("stop watching chair", true).is_none());
    let stopped = watches::stop_matching_watches(&st, "chair");
    assert_eq!(stopped.len(), 1);
    assert!(st.watches_active().unwrap().is_empty());
}

#[test]
fn delivery_rules_v59_v60_v61_v62() {
    let dir = TempDir::new("deliv");
    let work = dir.0.join("out").join("w34");
    fs::create_dir_all(&work).unwrap();
    let real_doc = work.join("budget.pdf");
    let scratch_doc = work.join("tmp_1234.txt");
    let photo1 = work.join("a.jpg");
    let photo2 = work.join("b.png");
    let outside = dir.0.join("secret.txt");
    for p in [&real_doc, &scratch_doc, &photo1, &photo2, &outside] {
        fs::write(p, b"data").unwrap();
    }

    // V59: keep real name; rename only junk scratch names
    assert_eq!(delivery::display_filename(&real_doc, "Q4 Plan"), "budget.pdf");
    assert_eq!(delivery::display_filename(&scratch_doc, "Q4 Plan"), "q4-plan.txt");

    // V60: docs one per message, photos grouped in one album, every item has caption
    let batches = delivery::plan_file_delivery(
        &[real_doc.clone(), scratch_doc.clone(), photo1.clone(), photo2.clone()],
        &work,
        "Q4 Plan",
        "Here are your files.",
        false,
    )
    .unwrap();
    assert_eq!(batches.len(), 3);
    assert!(matches!(batches[0], DeliveryBatch::Document { .. }));
    assert!(matches!(batches[1], DeliveryBatch::Document { .. }));
    assert!(matches!(batches[2], DeliveryBatch::PhotoAlbum { ref items, .. } if items.len() == 2));

    // V60: zip only when asked
    let zipped = delivery::plan_file_delivery(&[real_doc.clone(), scratch_doc], &work, "Q4 Plan", "Zipped.", true)
        .unwrap();
    assert_eq!(zipped.len(), 1);
    assert!(matches!(zipped[0], DeliveryBatch::Zip { .. }));

    // V61: refuse files outside working folder and scrub relative paths from speech
    assert!(delivery::plan_file_delivery(&[outside], &work, "Q4 Plan", "x", false).is_err());
    let spoken = delivery::spoken_safe("I saved it at out/w34/r.md and /tmp/x/y.pdf.");
    assert!(!spoken.contains("out/w34/r.md"));
    assert!(!spoken.contains("/tmp/x/y.pdf"));

    // V62: failed send never writes sent_files
    let st = SqliteStore::open(&dir.0).unwrap();
    let err = delivery::finalize_file_delivery(
        &st,
        "document",
        "budget.pdf",
        &real_doc,
        Err("network timed out".into()),
        Some(34),
        10.0,
    )
    .unwrap_err();
    assert!(err.contains("Could not send budget.pdf"));
    assert!(st.recent_sent_files(5).unwrap().is_empty());
}

#[test]
fn jcode_image_compaction_token_cost_and_error_recovery() {
    assert_eq!(compact::IMAGE_TOKEN_COST, 1600);
    assert!(compact::is_image_rejection_error("HTTP 400: invalid image format"));
    assert!(!compact::is_image_rejection_error("rate limit exceeded"));

    let mut msgs = vec![
        json!({"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAAAA"}}]}),
        json!({"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,BBBBBB"}}]}),
    ];
    // 413 emergency strip drops oldest and keeps newest
    let stripped = compact::emergency_strip_large_images(&mut msgs, 40);
    assert_eq!(stripped, 1);
    assert!(msgs[0]["content"][0]["text"].as_str().unwrap().contains("older image"));
    assert!(msgs[1]["content"][0]["type"] == "image_url");

    // 400 rejection strips remaining images
    let stripped_all = compact::strip_all_images_in_values(&mut msgs);
    assert_eq!(stripped_all, 1);
}
