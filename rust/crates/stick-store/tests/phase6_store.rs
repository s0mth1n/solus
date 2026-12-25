use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use stick_core::Store;
use stick_store::SqliteStore;

static CTR: AtomicU64 = AtomicU64::new(1);

struct TempDir(PathBuf);
impl TempDir {
    fn new(name: &str) -> Self {
        let id = CTR.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!("stick-p6-store-{name}-{}-{id}", std::process::id()));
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

#[test]
fn watches_crud_search_cache_photo_cache_and_doc_replace() {
    let dir = TempDir::new("crud");
    let st = SqliteStore::open(&dir.0).unwrap();

    // Watches
    let wid = st
        .watch_add(
            "https://example.com/item",
            "rule",
            Some("price below 2000"),
            300,
            100.0,
            None,
            60,
            false,
            "url",
            Some("desk"),
            Some("Sponsored"),
            Some("price"),
            50.0,
        )
        .unwrap();
    assert_eq!(st.watches_active().unwrap().len(), 1);
    assert_eq!(st.watches_due(99.0).unwrap().len(), 0);
    assert_eq!(st.watches_due(100.0).unwrap().len(), 1);
    st.watch_update_state(wid, Some("fp1"), Some("Rs 2500"), 200, 0, 400.0, Some(100.0))
        .unwrap();
    let w = st.watch_get(wid).unwrap().unwrap();
    assert_eq!(w.state.as_deref(), Some("fp1"));
    assert_eq!(w.last_fired, 100.0);
    assert!(st.watch_stop(wid).unwrap());
    assert!(st.watches_active().unwrap().is_empty());

    // Search cache TTL + prune
    st.search_cache_put("old", "stale", 10.0).unwrap();
    st.search_cache_put("new", "fresh", 100.0).unwrap();
    assert_eq!(st.search_cache_get("old", 50.0).unwrap(), None);
    assert_eq!(st.search_cache_get("new", 50.0).unwrap().as_deref(), Some("fresh"));
    assert!(st.search_cache_prune(50.0, 10, 120.0).unwrap() >= 1);

    // Photo cache live-message protection lookup
    st.add_message("chat", "user", "look", Some(777), 100.0).unwrap();
    st.photo_cache_keep("/tmp/a.jpg", "chat", Some("777"), 1234, 10.0).unwrap();
    st.photo_cache_keep("/tmp/b.jpg", "chat", Some("999"), 1234, 10.0).unwrap();
    assert!(st.photo_message_live("777").unwrap());
    assert!(!st.photo_message_live("999").unwrap());
    assert_eq!(st.photo_cache_list(Some("chat")).unwrap().len(), 2);
    assert!(st.photo_cache_delete("/tmp/b.jpg").unwrap());
    assert_eq!(st.photo_cache_list(Some("chat")).unwrap().len(), 1);

    // Document chunk replacement
    st.add_document_chunk("memo.pdf", "/tmp/memo.pdf", 1, 0, "alpha beta", 10.0)
        .unwrap();
    assert_eq!(st.delete_document_chunks("memo.pdf").unwrap(), 1);
    assert!(st.recent_document_chunks("memo.pdf", 5).unwrap().is_empty());
}
