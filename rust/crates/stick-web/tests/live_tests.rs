//! Against the real internet; run by hand: `cargo test -p stick-web --test
//! live_tests -- --ignored`.

use std::sync::Arc;

use stick_web::egress::{Egress, SystemResolver};
use stick_web::netpolicy::Policy;
use stick_web::search::{keyless_engines, search_engines, EngineState, SearchChain, SearchConfig};
use stick_web::webread::{read_page, ReadOptions};

#[tokio::test]
#[ignore = "uses the real internet"]
async fn search_and_read_work_on_the_real_internet() {
    let egress = Egress::new(Policy::default(), Arc::new(SystemResolver));
    // What the chat tool does: the two providers first, then the keyless engines.
    let chain = SearchChain::new(SearchConfig::default(), egress.clone());
    let query = "Rust programming language official site";
    let found = match chain.search(query).await {
        Ok((lines, via)) => Some((lines, via)),
        Err(e) => {
            println!("providers: {e:?}");
            let (lines, errors, _) =
                search_engines(&egress, &keyless_engines(), &EngineState::default(), query, &[]).await;
            println!("engine errors: {errors:?}");
            lines.map(|l| (l, "engines".to_string()))
        }
    };
    println!("search: {found:?}");
    let page = read_page(&egress, "https://en.wikipedia.org/wiki/Rust_(programming_language)", &ReadOptions::default()).await;
    println!("read: {} {} title={:?}", page.status, page.why(), page.title);
    assert!(page.ok, "{}", page.why());
    let (lines, _) = found.expect("no search engine answered");
    assert!(lines.iter().any(|l| l.contains("rust-lang.org")), "{lines:?}");
    let blocked = read_page(&egress, "http://169.254.169.254/latest/meta-data/", &ReadOptions::default()).await;
    assert!(!blocked.ok && blocked.reason.contains("blocked"), "{}", blocked.why());
}
