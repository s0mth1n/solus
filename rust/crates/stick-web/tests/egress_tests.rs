mod common;

use common::{ip, loopback_egress, Reply, Server};
use std::sync::Arc;
use std::time::Duration;
use stick_web::egress::{
    addr_verdict, plain_url, CountingResolver, Egress, FlipResolver, GetOptions, Resolver,
    StaticResolver,
};
use stick_web::Policy;

fn opts(allowed: &[&str]) -> GetOptions {
    GetOptions {
        allowed: allowed.iter().map(|s| s.to_string()).collect(),
        timeout: Duration::from_secs(5),
        ..Default::default()
    }
}

#[tokio::test]
async fn private_literal_is_refused_without_a_declaration() {
    let eg = loopback_egress();
    for url in [
        "http://10.1.2.3/x",
        "http://192.168.1.1/",
        "http://127.0.0.1:8080/admin",
        "http://[::1]/x",
        "http://169.254.169.254/latest/meta-data/",
        "http://0.0.0.0/",
        "http://224.0.0.1/",
        "http://[fe80::1]/",
    ] {
        let why = eg.check(url).await;
        assert!(!why.is_empty(), "{url} was allowed");
    }
    assert_eq!(eg.check_with("http://10.1.2.3/x", &["10.1.2.3".into()]).await.why, "");
}

#[tokio::test]
async fn metadata_is_refused_even_when_declared() {
    let eg = loopback_egress();
    let why = eg
        .check_with("http://169.254.169.254/latest/meta-data/", &["169.254.169.254".into()])
        .await
        .why;
    assert!(why.contains("metadata") || why.contains("link-local"), "{why}");
    let why = eg
        .check_with("http://[fd00:ec2::254]/x", &["fd00:ec2::254".into()])
        .await
        .why;
    assert!(why.contains("metadata"), "{why}");
}

#[tokio::test]
async fn a_name_that_resolves_to_metadata_is_refused() {
    let resolver = StaticResolver::new([("news.example", vec![ip("169.254.169.254")])]);
    let eg = Egress::new(Policy::default(), Arc::new(resolver));
    let why = eg
        .check_with("http://news.example/x", &["news.example".into()])
        .await
        .why;
    assert!(why.contains("169.254.169.254") && why.contains("metadata"), "{why}");
}

#[tokio::test]
async fn a_name_that_resolves_privately_is_refused_and_a_public_one_is_not() {
    let resolver = StaticResolver::new([
        ("internal.example", vec![ip("10.1.2.3")]),
        ("public.example", vec![ip("93.184.216.34")]),
        ("metadata.google.internal", vec![ip("93.184.216.34")]),
    ]);
    let eg = Egress::new(Policy::default(), Arc::new(resolver));
    let why = eg.check("http://internal.example/x").await;
    assert!(why.contains("10.1.2.3") && why.contains("private"), "{why}");
    assert_eq!(eg.check("http://public.example/x").await, "");
    // The metadata host name is refused by name whatever the resolver says.
    let why = eg
        .check_with("http://metadata.google.internal/x", &["metadata.google.internal".into()])
        .await
        .why;
    assert!(why.contains("metadata"), "{why}");
}

#[tokio::test]
async fn a_tool_declaring_one_host_and_reaching_another_is_refused() {
    let resolver = StaticResolver::new([("evil.example", vec![ip("93.184.216.34")])]);
    let eg = Egress::new(Policy::default(), Arc::new(resolver));
    let check = eg.check_with("http://evil.example/x", &["good.example".into()]).await;
    assert!(check.why.contains("evil.example") && check.why.contains("good.example"));
    assert!(check.why.contains("not one of the hosts this tool declared"));
}

#[tokio::test]
async fn the_policy_is_asked_before_any_connection() {
    let resolver = StaticResolver::new([("blocked.example", vec![ip("93.184.216.34")])]);
    let eg = Egress::new(
        Policy::new(Vec::<String>::new(), ["blocked.example"]),
        Arc::new(resolver),
    );
    let err = eg
        .guarded_get("http://blocked.example/x", &opts(&["blocked.example"]))
        .await
        .unwrap_err();
    assert!(err.text.contains("blocked list"), "{}", err.text);
}

#[tokio::test]
async fn a_local_page_is_read_when_declared_and_the_record_keeps_no_query() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok("hello page"));
    let eg = loopback_egress();
    let r = eg
        .guarded_get(&(srv.url("/page") + "?token=SECRET-VALUE"), &opts(&["127.0.0.1"]))
        .await
        .unwrap();
    assert_eq!(r.status, 200);
    assert_eq!(r.text(), "hello page");
    let records = eg.records();
    assert_eq!(records[0].verdict, "allowed");
    assert_eq!(records[0].url, srv.url("/page"));
    assert_eq!(records[0].host, "127.0.0.1");
    let blob = format!("{records:?}");
    assert!(!blob.contains("SECRET-VALUE"));
    assert!(blob.contains("/page"));
    // Without the declaration the same URL is refused before a connection.
    let before = srv.hits();
    let err = eg.guarded_get(&srv.url("/page"), &opts(&[])).await.unwrap_err();
    assert!(err.text.contains("127.0.0.1") && err.text.contains("private"), "{}", err.text);
    assert_eq!(srv.hits(), before);
    assert_eq!(eg.stats().refused, 1);
}

#[tokio::test]
async fn a_redirect_to_the_metadata_address_is_refused_and_never_fetched() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::redirect("http://169.254.169.254/latest/meta-data/"));
    let eg = loopback_egress();
    let err = eg
        .guarded_get(&srv.url("/page"), &opts(&["127.0.0.1"]))
        .await
        .unwrap_err();
    assert!(err.text.contains("redirect") && err.text.contains("169.254.169.254"), "{}", err.text);
    assert!(err.text.contains("metadata") || err.text.contains("link-local"), "{}", err.text);
    assert_eq!(srv.hits(), 1);
    let verdicts: Vec<(usize, String)> = eg
        .records()
        .iter()
        .map(|r| (r.hop, r.verdict.clone()))
        .collect();
    assert!(verdicts.contains(&(0, "allowed".into())), "{verdicts:?}");
    assert!(verdicts.contains(&(1, "refused".into())), "{verdicts:?}");
}

#[tokio::test]
async fn a_redirect_to_an_undeclared_host_is_refused() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::redirect("https://elsewhere.example/landing"));
    let eg = loopback_egress();
    let err = eg
        .guarded_get(&srv.url("/page"), &opts(&["127.0.0.1"]))
        .await
        .unwrap_err();
    assert!(
        err.text.contains("elsewhere.example")
            && err.text.contains("not one of the hosts this tool declared"),
        "{}",
        err.text
    );
}

#[tokio::test]
async fn a_redirect_to_another_declared_local_page_is_followed() {
    let a = Server::start("127.0.0.1").await;
    let b = Server::start("127.0.0.1").await;
    a.set_reply(Reply::redirect(&b.url("/landing")));
    b.set_reply(Reply::ok("landed"));
    let eg = loopback_egress();
    let r = eg
        .guarded_get(&a.url("/start"), &opts(&["127.0.0.1"]))
        .await
        .unwrap();
    assert_eq!(r.text(), "landed");
    assert_eq!(r.final_url, b.url("/landing"));
    assert_eq!(b.hits(), 1);
}

#[tokio::test]
async fn a_relative_location_is_resolved_against_the_current_page() {
    let srv = Server::start("127.0.0.1").await;
    srv.route("/start", Reply::redirect("/next"));
    srv.route("/next", Reply::ok("next page"));
    let eg = loopback_egress();
    let r = eg
        .guarded_get(&srv.url("/start"), &opts(&["127.0.0.1"]))
        .await
        .unwrap();
    assert_eq!(r.final_url, srv.url("/next"));
    assert_eq!(srv.paths(), vec!["/start".to_string(), "/next".to_string()]);
}

#[tokio::test]
async fn a_redirect_loop_is_stopped_and_named() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::redirect("/page"));
    let eg = loopback_egress();
    let err = eg
        .guarded_get(&srv.url("/page"), &opts(&["127.0.0.1"]))
        .await
        .unwrap_err();
    assert!(err.text.contains("already checked"), "{}", err.text);
    assert_eq!(err.why, "loop");
    assert_eq!(srv.hits(), 1);
}

#[tokio::test]
async fn too_many_hops_are_stopped() {
    let srv = Server::start("127.0.0.1").await;
    srv.queue(vec![
        Reply::redirect("/b"),
        Reply::redirect("/c"),
        Reply::redirect("/d"),
        Reply::redirect("/e"),
    ]);
    let eg = loopback_egress();
    let mut o = opts(&["127.0.0.1"]);
    o.max_hops = 2;
    let err = eg.guarded_get(&srv.url("/start"), &o).await.unwrap_err();
    assert!(err.text.contains("more than 2 hops"), "{}", err.text);
    assert!(srv.hits() <= 4);
}

#[tokio::test]
async fn the_body_cap_refuses_instead_of_truncating() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok(&"x".repeat(200)));
    let eg = loopback_egress();
    let mut o = opts(&["127.0.0.1"]);
    o.max_bytes = Some(50);
    let err = eg.guarded_get(&srv.url("/big"), &o).await.unwrap_err();
    assert!(err.text.contains("larger than 50 bytes"), "{}", err.text);
    assert!(eg.records().iter().any(|r| r.why == "body over the size cap"));
}

#[tokio::test]
async fn a_name_that_changes_address_mid_read_is_refused_but_the_pin_reached_the_judged_one() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok("pinned page"));
    let flip = Arc::new(FlipResolver::new("rebind.test", vec![ip("127.0.0.1")], vec![ip("10.9.9.9")]));
    let eg = Egress::new(Policy::default(), flip.clone());
    let err = eg
        .guarded_get(
            &format!("http://rebind.test:{}/x", srv.port),
            &opts(&["rebind.test"]),
        )
        .await
        .unwrap_err();
    assert!(err.text.contains("changed address"), "{}", err.text);
    assert!(err.text.contains("10.9.9.9"), "{}", err.text);
    // The socket went to the address the check judged, once.
    assert_eq!(srv.hits(), 1);
    assert!(flip.calls() >= 2);
}

#[tokio::test]
async fn a_stable_answer_is_read_normally() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok("steady"));
    let flip = Arc::new(FlipResolver::new("steady.test", vec![ip("127.0.0.1")], vec![ip("127.0.0.1")]));
    let eg = Egress::new(Policy::default(), flip);
    let r = eg
        .guarded_get(
            &format!("http://steady.test:{}/x", srv.port),
            &opts(&["steady.test"]),
        )
        .await
        .unwrap();
    assert_eq!(r.status, 200);
    assert_eq!(r.text(), "steady");
}

#[tokio::test]
async fn a_second_address_is_tried_when_the_first_one_refuses() {
    // The server listens on 127.0.0.1. The first judged answer is 127.0.0.2,
    // which has nothing on this port, so the connect must fall through to the
    // second judged answer.
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok("second answer"));
    let resolver = StaticResolver::new([(
        "multi.test",
        vec![ip("127.0.0.2"), ip("127.0.0.1")],
    )]);
    let eg = Egress::new(Policy::default(), Arc::new(resolver));
    let r = eg
        .guarded_get(
            &format!("http://multi.test:{}/page", srv.port),
            &opts(&["multi.test"]),
        )
        .await
        .unwrap();
    assert_eq!(r.status, 200);
    assert_eq!(r.text(), "second answer");
}

#[tokio::test]
async fn the_durable_log_is_jsonl_and_never_holds_the_query() {
    let dir = std::env::temp_dir().join(format!("stick-web-egress-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok("logged"));
    let eg = loopback_egress().with_log(&dir);
    eg.guarded_get(&(srv.url("/p") + "?q=PRIVATE"), &opts(&["127.0.0.1"]))
        .await
        .unwrap();
    let text = std::fs::read_to_string(eg.log_path().unwrap()).unwrap();
    assert!(text.contains("\"verdict\":\"allowed\""), "{text}");
    assert!(text.contains("/p"));
    assert!(!text.contains("PRIVATE"));
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn plain_url_drops_credentials_fragment_and_query() {
    assert_eq!(
        plain_url("https://user:pw@example.com/p?token=x#frag"),
        "https://example.com/p"
    );
    assert_eq!(plain_url("http://example.com?x=1"), "http://example.com");
}

#[tokio::test]
async fn a_url_that_is_not_ascii_is_judged_without_a_panic() {
    let eg = loopback_egress();
    // Hosts are unicode here; what matters is that the scheme check slices
    // nothing and the check returns a reason or an empty string.
    let _ = eg.check("http://é.test/ü").await;
    let _ = eg.check("https://例え.test/x").await;
    assert!(eg.check("ftp://example.com/x").await.contains("not an http(s)"));
}

#[test]
fn address_verdicts_and_helpers() {
    assert!(addr_verdict(ip("169.254.169.254"), true).contains("metadata"));
    assert!(addr_verdict(ip("fd00:ec2::254"), true).contains("metadata"));
    assert!(addr_verdict(ip("127.0.0.1"), false).contains("private"));
    assert_eq!(addr_verdict(ip("127.0.0.1"), true), "");
    assert!(addr_verdict(ip("fec0::1"), false).contains("private"));
    // The documentation and benchmark ranges are private, as in Python.
    for doc in [
        "192.0.2.1",
        "198.18.0.1",
        "198.51.100.7",
        "203.0.113.9",
        "0.1.2.3",
        "2001:db8::1",
        "100::1",
    ] {
        assert!(addr_verdict(ip(doc), false).contains("private"), "{doc}");
    }
    assert!(addr_verdict(ip("64:ff9b::1"), false).contains("never connect"));
    assert!(addr_verdict(ip("93.184.216.34"), false).is_empty());
    let r: Arc<dyn Resolver> = Arc::new(StaticResolver::default());
    assert_eq!(r.resolve("127.0.0.1"), vec![ip("127.0.0.1")]);
    assert!(r.resolve("nothing.invalid").is_empty());
}

#[tokio::test]
async fn a_refused_post_is_recorded_as_a_post() {
    let eg = loopback_egress();
    let err = eg
        .guarded_post_json("http://10.1.2.3/hook", b"{}".to_vec(), &opts(&[]))
        .await
        .unwrap_err();
    assert!(err.text.contains("did not connect"), "{}", err.text);
    let rec = eg.records().last().cloned().unwrap();
    assert_eq!(rec.method, "POST");
    assert_eq!(rec.verdict, "refused");
}

#[tokio::test]
async fn a_metadata_name_is_refused_without_asking_the_resolver() {
    let resolver = Arc::new(CountingResolver::new(StaticResolver::default()));
    let eg = Egress::new(Policy::default(), resolver.clone());
    let (answers, why) = eg.resolve_addresses("metadata", false).await;
    assert!(answers.is_empty());
    assert!(why.contains("metadata service"), "{why}");
    assert_eq!(resolver.calls(), 0, "the metadata name was resolved");
    let counting = eg.check("http://metadata.google.internal/x").await;
    assert!(counting.contains("metadata service"), "{counting}");
}

#[tokio::test]
async fn reset_forgets_the_memory_record_and_stats() {
    let srv = Server::start("127.0.0.1").await;
    srv.set_reply(Reply::ok("x"));
    let eg = loopback_egress();
    eg.guarded_get(&srv.url("/"), &opts(&["127.0.0.1"])).await.unwrap();
    assert!(!eg.records().is_empty());
    eg.reset();
    assert!(eg.records().is_empty());
    assert_eq!(eg.stats().checks, 0);
}
