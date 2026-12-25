mod common;

use async_trait::async_trait;
use common::{loopback_egress, Reply, Server};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;
use stick_web::search::{
    ask_cover, ask_weights, bing_target, chain_providers, ddgs_variants, lines, parse_bing,
    parse_ddg, parse_ddg_lite, parse_searx_json, parse_wiki, rank_results, rescue_query,
    search_engines, top_result_url, DdgProvider, Engine, EngineState, KeenableProvider,
    RawResult, SearxngProvider, SearchCache, SearchChain, SearchConfig, SearchError,
    SearchProvider,
};

struct Fake {
    name: &'static str,
    lines: Vec<String>,
    down: bool,
    available: bool,
    calls: Arc<AtomicUsize>,
}

#[async_trait]
impl SearchProvider for Fake {
    fn name(&self) -> &'static str {
        self.name
    }
    fn available(&self, _cfg: &SearchConfig) -> bool {
        self.available
    }
    async fn search(&self, _q: &str, _cfg: &SearchConfig) -> Result<Vec<String>, SearchError> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        if self.down {
            Err(SearchError::Down(format!("{}: down", self.name)))
        } else if self.lines.is_empty() {
            Err(SearchError::Empty(format!("{}: empty", self.name)))
        } else {
            Ok(self.lines.clone())
        }
    }
}

fn fake(name: &'static str, lines: &[&str], down: bool, available: bool) -> (Arc<Fake>, Arc<AtomicUsize>) {
    let calls = Arc::new(AtomicUsize::new(0));
    (
        Arc::new(Fake {
            name,
            lines: lines.iter().map(|s| s.to_string()).collect(),
            down,
            available,
            calls: calls.clone(),
        }),
        calls,
    )
}

#[test]
fn the_chain_order_is_config() {
    let cfg = SearchConfig {
        chain: vec!["keenable".into(), "ddgs".into(), "nonsense".into()],
        ..Default::default()
    };
    assert_eq!(chain_providers(&cfg), vec!["keenable", "ddgs"]);
    assert_eq!(
        chain_providers(&SearchConfig::default()),
        vec!["ddgs", "keenable"]
    );
}

#[tokio::test]
async fn the_configured_order_is_the_order_tried() {
    let (a, a_calls) = fake("ddgs", &["- from ddgs: http://a"], false, true);
    let (b, b_calls) = fake("keenable", &["- from keenable: http://b"], false, true);
    let chain = SearchChain::with_providers(
        SearchConfig {
            chain: vec!["keenable".into(), "ddgs".into()],
            ..Default::default()
        },
        vec![a, b],
    );
    let (lines, who) = chain.search("q").await.unwrap();
    assert_eq!(who, "keenable");
    assert_eq!(lines, vec!["- from keenable: http://b"]);
    assert_eq!(b_calls.load(Ordering::SeqCst), 1);
    assert_eq!(a_calls.load(Ordering::SeqCst), 0);
}

#[tokio::test]
async fn failover_order_and_cooldown() {
    let (a, a_calls) = fake("ddgs", &[], true, true);
    let (b, b_calls) = fake("keenable", &["- t: http://x - s"], false, true);
    let chain = SearchChain::with_providers(
        SearchConfig::default(),
        vec![a.clone(), b.clone()],
    );
    let (lines, who) = chain.search("q").await.unwrap();
    assert_eq!(who, "keenable");
    assert_eq!(lines, vec!["- t: http://x - s"]);
    assert_eq!(a_calls.load(Ordering::SeqCst), 1);
    assert_eq!(b_calls.load(Ordering::SeqCst), 1);
    // ddgs is now on cooldown: a second search goes straight to keenable.
    let (_, who) = chain.search("q").await.unwrap();
    assert_eq!(who, "keenable");
    assert_eq!(a_calls.load(Ordering::SeqCst), 1);
    assert_eq!(b_calls.load(Ordering::SeqCst), 2);
    // A reset makes it eligible again.
    chain.reset_cooldowns();
    let _ = chain.search("q").await;
    assert_eq!(a_calls.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn every_provider_down_is_a_down_error() {
    let (a, _) = fake("ddgs", &[], true, true);
    let (b, _) = fake("keenable", &[], true, true);
    let chain = SearchChain::with_providers(SearchConfig::default(), vec![a, b]);
    let err = chain.search("q").await.unwrap_err();
    assert!(matches!(err, SearchError::Down(_)), "{err:?}");
}

#[tokio::test]
async fn an_empty_answer_never_cools_a_provider() {
    let (a, a_calls) = fake("ddgs", &[], false, true);
    let (b, b_calls) = fake("keenable", &[], false, true);
    let chain = SearchChain::with_providers(SearchConfig::default(), vec![a, b]);
    let err = chain.search("obscure").await.unwrap_err();
    assert!(err.is_empty_answer(), "{err:?}");
    assert!(err.to_string().contains("ddgs: empty"), "{err}");
    let _ = chain.search("obscure").await;
    assert_eq!(a_calls.load(Ordering::SeqCst), 2);
    assert_eq!(b_calls.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn unavailable_providers_are_skipped() {
    let (a, a_calls) = fake("ddgs", &["- x: http://x"], false, false);
    let chain = SearchChain::with_providers(
        SearchConfig {
            chain: vec!["ddgs".into()],
            ..Default::default()
        },
        vec![a],
    );
    assert!(chain.search("q").await.is_err());
    assert_eq!(a_calls.load(Ordering::SeqCst), 0);
}

#[test]
fn ddgs_variants_and_line_formatting() {
    let vs = ddgs_variants("best budget phone under twenty thousand", 2);
    assert_eq!(vs[0], "best budget phone under twenty thousand");
    assert_eq!(vs.len(), 3);
    assert!(vs[1].contains("\"budget\""), "{:?}", vs);
    let out = lines(&[
        RawResult {
            title: "T".repeat(200),
            url: "http://a".into(),
            snippet: "s".repeat(400),
        },
        RawResult {
            title: String::new(),
            url: "http://b".into(),
            snippet: String::new(),
        },
        RawResult {
            title: "x".into(),
            url: String::new(),
            snippet: String::new(),
        },
    ]);
    assert_eq!(out.len(), 1);
    assert!(out[0].starts_with("- "));
    let title_part = out[0].split(": http://a").next().unwrap();
    assert_eq!(title_part.chars().count(), 2 + 140);
    assert_eq!(out[0].chars().count(), 2 + 140 + ": http://a - ".len() + 300);
}

#[tokio::test]
async fn keenable_sends_its_title_header_and_parses_results() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply {
        status: 200,
        headers: vec![("Content-Type".into(), "application/json".into())],
        body: r#"{"query":"q","results":[
            {"title":"A","url":"http://a","snippet":"sa"},
            {"title":"B","url":"http://b","description":"d"}]}"#
            .into(),
    });
    let cfg = SearchConfig {
        keenable_url: srv.url("/v1/search/public"),
        budget: Duration::from_secs(3),
        ..Default::default()
    };
    let p = KeenableProvider::new(loopback_egress());
    assert!(p.available(&cfg));
    let got = p.search("q", &cfg).await.unwrap();
    assert_eq!(got, vec!["- A: http://a - sa", "- B: http://b"]);
    let reqs = srv.requests();
    assert_eq!(reqs.len(), 1);
    let (head, body) = &reqs[0];
    assert!(head.starts_with("POST /v1/search/public"), "{head}");
    assert!(head.to_lowercase().contains("x-keenable-title: stick"), "{head}");
    assert!(body.contains("\"query\":\"q\""), "{body}");
    assert!(body.contains("\"max_results\":6"), "{body}");
}

#[tokio::test]
async fn keenable_deterministic_errors_hop_without_retry() {
    for status in [400u16, 402, 403] {
        let srv = Server::start("127.0.0.1").await;
        srv.set_reply(Reply::with_status(status, "no"));
        let cfg = SearchConfig {
            keenable_url: srv.url("/search"),
            budget: Duration::from_secs(3),
            ..Default::default()
        };
        let err = KeenableProvider::new(loopback_egress())
            .search("q", &cfg)
            .await
            .unwrap_err();
        assert!(matches!(err, SearchError::Down(_)), "{err:?}");
        assert!(err.to_string().contains("deterministic"), "{err}");
        assert_eq!(srv.hits(), 1);
    }
}

#[tokio::test]
async fn keenable_rate_limit_is_a_down_error() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::with_status(429, "slow down"));
    let cfg = SearchConfig {
        keenable_url: srv.url("/search"),
        budget: Duration::from_secs(3),
        ..Default::default()
    };
    let err = KeenableProvider::new(loopback_egress())
        .search("q", &cfg)
        .await
        .unwrap_err();
    assert!(matches!(err, SearchError::Down(_)), "{err:?}");
}

#[tokio::test]
async fn searxng_parses_its_json_and_reports_empty() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply {
        status: 200,
        headers: vec![("Content-Type".into(), "application/json".into())],
        body: r#"{"results":[{"title":"T","url":"https://t.test","content":"snip"}]}"#.into(),
    });
    let cfg = SearchConfig {
        searxng_url: srv.url("/"),
        budget: Duration::from_secs(3),
        ..Default::default()
    };
    let p = SearxngProvider::new(loopback_egress());
    assert!(p.available(&cfg));
    let got = p.search("hello world", &cfg).await.unwrap();
    assert_eq!(got, vec!["- T: https://t.test - snip"]);
    assert_eq!(srv.paths()[0], "/search?format=json&q=hello%20world");
    srv.set_reply(Reply {
        status: 200,
        headers: vec![("Content-Type".into(), "application/json".into())],
        body: r#"{"results":[]}"#.into(),
    });
    let err = p.search("x", &cfg).await.unwrap_err();
    assert!(err.is_empty_answer());
}

#[tokio::test]
async fn the_ddg_provider_reads_the_html_endpoint() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok(
        r##"<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fp&amp;rut=x">Example &amp; Co</a>
           <a class="result__snippet" href="#">A short snippet</a>"##,
    ));
    let cfg = SearchConfig {
        ddgs_retry_variants: 0,
        budget: Duration::from_secs(3),
        ..Default::default()
    };
    let p = DdgProvider::new(loopback_egress()).with_endpoint(&srv.url("/html/"));
    assert!(p.available(&cfg));
    let got = p.search("pune weather", &cfg).await.unwrap();
    assert_eq!(got, vec!["- Example & Co: https://example.com/p - A short snippet"]);
    assert_eq!(srv.paths()[0], "/html?q=pune+weather");
}

#[tokio::test]
async fn a_ddg_rate_limit_is_a_down_error_not_an_empty_answer() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::with_status(429, "slow down"));
    let cfg = SearchConfig {
        ddgs_retry_variants: 0,
        budget: Duration::from_secs(3),
        ..Default::default()
    };
    let p = DdgProvider::new(loopback_egress()).with_endpoint(&srv.url("/html/"));
    let err = p.search("q", &cfg).await.unwrap_err();
    assert!(matches!(err, SearchError::Down(_)), "{err:?}");
    assert!(err.to_string().contains("429"), "{err}");
}

#[tokio::test]
async fn a_json_engine_that_refuses_json_is_held_for_an_hour() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok("<html>not json</html>"));
    let engines = vec![Engine {
        name: "js".into(),
        url_template: format!("{}/?q={{q}}", srv.url("/")),
        parser: |t| {
            if serde_json::from_str::<serde_json::Value>(t).is_ok() {
                Some(Vec::new())
            } else {
                None
            }
        },
    }];
    let state = EngineState::new();
    let (lines, errors, empty) =
        search_engines(&loopback_egress(), &engines, &state, "q", &["127.0.0.1".into()]).await;
    assert!(lines.is_none());
    assert!(errors[0].contains("no-json"), "{errors:?}");
    assert!(!empty);
    let before = srv.hits();
    let _ = search_engines(&loopback_egress(), &engines, &state, "q", &["127.0.0.1".into()]).await;
    assert_eq!(srv.hits(), before);
}

#[test]
fn the_html_parsers_read_their_engines() {
    let ddg = r#"<a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fa.test%2Fx&rut=1">A <b>title</b></a>"#;
    assert_eq!(parse_ddg(ddg), vec!["- A title: https://a.test/x"]);

    let lite = r#"<a rel="nofollow" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fb.test%2F" class="result-link">B title</a>"#;
    assert_eq!(parse_ddg_lite(lite), vec!["- B title: https://b.test/"]);

    // Bing wraps its target in base64url after u=a1.
    let target = bing_target("https://www.bing.com/ck/a?u=a1aHR0cHM6Ly9jLnRlc3QvcA&ntb=1");
    assert_eq!(target, "https://c.test/p");
    let bing = r#"<li class="b_algo"><h2><a href="https://www.bing.com/ck/a?u=a1aHR0cHM6Ly9jLnRlc3QvcA">C title</a></h2></li>"#;
    assert_eq!(parse_bing(bing), vec!["- C title: https://c.test/p"]);

    let wiki = r#"{"query":{"search":[{"title":"Pune","snippet":"<span>city</span> in India"}]}}"#;
    assert_eq!(
        parse_wiki(wiki),
        vec!["- Pune: https://en.wikipedia.org/wiki/Pune - city in India"]
    );
    assert!(parse_wiki("not json").is_empty());

    let searx = r#"{"results":[{"title":" S ","url":"https://s.test"},{"title":"no url"}]}"#;
    assert_eq!(parse_searx_json(searx), vec!["- S: https://s.test"]);
    assert!(parse_searx_json("<html>").is_empty());
}

#[test]
fn ranking_drops_generic_titles_and_flags_weak_or_off_topic_hits() {
    let results = vec![
        "- Login: https://login.test/".to_string(),
        "- Pune weather today: https://w.test/pune - forecast".to_string(),
        "- Delhi news: https://n.test/delhi - other".to_string(),
    ];
    let (kept, note) = rank_results("pune weather", results.clone());
    assert_eq!(kept[0], results[1]);
    assert!(!kept.iter().any(|l| l.contains("Login")));
    assert_eq!(note, "");

    let (_, note) = rank_results("zebra quantum", results.clone());
    assert!(note.starts_with("OFF-TOPIC"), "{note}");

    let (_, note) = rank_results("pune weather humidity tomorrow", results);
    assert!(note.starts_with("WEAK MATCH"), "{note}");
    assert!(note.contains("IT IS PROBABLY OFF-TOPIC"));
}

#[test]
fn ask_weights_and_coverage() {
    let w = ask_weights("Pune flight price");
    assert!(w.iter().any(|(k, v)| k == "pune" && *v == 1.0));
    assert!(w.iter().any(|(k, v)| k == "flight" && *v == 0.25));
    assert!(ask_cover("Pune to Delhi flights", "Pune flight") > 0.0);
    assert_eq!(ask_cover("", "Pune"), 0.0);
}

#[test]
fn the_rescue_query_broadens_once_and_never_loops() {
    assert_eq!(
        rescue_query("site:example.com \"best phone\" under 20000 -refurbished"),
        "best phone under 20000"
    );
    assert_eq!(
        rescue_query("what is the best budget phone under twenty thousand"),
        "budget phone under twenty thousand"
    );
    assert_eq!(rescue_query("pune"), "");
    assert_eq!(rescue_query(""), "");
}

#[test]
fn the_first_url_in_a_block_is_the_top_result() {
    assert_eq!(
        top_result_url("note\n- A: https://a.test/x. - snippet"),
        "https://a.test/x"
    );
    assert_eq!(top_result_url("no url here"), "");
}

#[tokio::test]
async fn the_keyless_engine_layer_answers_and_cools_a_dead_engine() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok("- Local hit: https://local.test/x"));
    let engines = vec![Engine {
        name: "local".into(),
        url_template: format!("{}/?q={{q}}", srv.url("/search")),
        parser: |t| Some(t.lines().map(|l| l.to_string()).collect()),
    }];
    let state = EngineState::new();
    let eg = loopback_egress();
    let (lines, errors, empty) =
        search_engines(&eg, &engines, &state, "q", &["127.0.0.1".into()]).await;
    assert_eq!(lines.unwrap(), vec!["- Local hit: https://local.test/x"]);
    assert!(errors.is_empty() && !empty);

    // A 403 puts the engine on a short hold.
    srv.set_reply(Reply::with_status(403, "no"));
    let (lines, errors, _) =
        search_engines(&eg, &engines, &state, "q", &["127.0.0.1".into()]).await;
    assert!(lines.is_none());
    assert!(errors[0].contains("local:403"), "{errors:?}");
    let before = srv.hits();
    let (_, _, _) = search_engines(&eg, &engines, &state, "q", &["127.0.0.1".into()]).await;
    assert_eq!(srv.hits(), before, "a held engine must not be fetched");
}

#[tokio::test]
async fn an_engine_that_answers_emptily_is_not_a_failure() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok(""));
    let engines = vec![Engine {
        name: "empty".into(),
        url_template: format!("{}/?q={{q}}", srv.url("/")),
        parser: |_| Some(Vec::new()),
    }];
    let state = EngineState::new();
    let (lines, errors, empty) =
        search_engines(&loopback_egress(), &engines, &state, "q", &["127.0.0.1".into()]).await;
    assert!(lines.is_none());
    assert!(errors.is_empty());
    assert!(empty);
}

#[tokio::test]
async fn an_engine_that_resolves_to_metadata_is_refused_and_held() {
    use stick_web::egress::{Egress, Resolver, StaticResolver};
    use stick_web::Policy;
    let resolver = StaticResolver::new([("bad.test", vec!["169.254.169.254".parse().unwrap()])]);
    let eg = Egress::new(Policy::default(), Arc::new(resolver) as Arc<dyn Resolver>);
    let engines = vec![Engine {
        name: "bad".into(),
        url_template: "http://bad.test/?q={q}".into(),
        parser: |_| Some(vec!["- should not appear: http://bad.test".into()]),
    }];
    let state = EngineState::new();
    let (lines, errors, _) = search_engines(&eg, &engines, &state, "q", &[]).await;
    assert!(lines.is_none());
    assert!(errors[0].contains("refused"), "{errors:?}");
    assert!(errors[0].contains("metadata") || errors[0].contains("link-local"));
    // The second pass skips it without a check.
    let checks = eg.stats().checks;
    let _ = search_engines(&eg, &engines, &state, "q", &[]).await;
    assert_eq!(eg.stats().checks, checks);
}

#[tokio::test]
async fn the_cache_answers_within_its_ttl_and_forgets_after() {
    let cache = SearchCache::new(Duration::from_millis(30), 2);
    cache.put("k", "v");
    assert_eq!(cache.get("k").as_deref(), Some("v"));
    tokio::time::sleep(Duration::from_millis(50)).await;
    assert_eq!(cache.get("k"), None);
    cache.clear();
    cache.put("a", "1");
    cache.put("b", "2");
    cache.put("c", "3");
    assert_eq!(cache.get("c").as_deref(), Some("3"));
    // The bound holds: at most two entries are kept.
    let kept = ["a", "b", "c"].iter().filter(|k| cache.get(k).is_some()).count();
    assert_eq!(kept, 2);
}

#[tokio::test]
async fn two_identical_queries_take_the_gate_in_turn() {
    let cache = Arc::new(SearchCache::new(Duration::from_secs(60), 8));
    let runs = Arc::new(AtomicUsize::new(0));
    let mut tasks = Vec::new();
    for _ in 0..2 {
        let cache = cache.clone();
        let runs = runs.clone();
        tasks.push(tokio::spawn(async move {
            let gate = cache.gate("same q");
            let _held = gate.lock().await;
            if let Some(hit) = cache.get("same q") {
                return hit;
            }
            runs.fetch_add(1, Ordering::SeqCst);
            tokio::time::sleep(Duration::from_millis(20)).await;
            cache.put("same q", "RESULT");
            "RESULT".to_string()
        }));
    }
    let mut got = Vec::new();
    for t in tasks {
        got.push(t.await.unwrap());
    }
    assert_eq!(got, vec!["RESULT", "RESULT"]);
    assert_eq!(runs.load(Ordering::SeqCst), 1);
}
