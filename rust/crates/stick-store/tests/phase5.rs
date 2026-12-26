//! Phase 5 store behavioral tests:
//! - Reminders, schedules, run history caps/sweep/prune, incidents, held queue
//! - Usage accounting, per-dimension unpriced tracking, caps, notices, weekly digest,
//!   and fixed `report()` showing real yesterday (not tomorrow) + reset date/time (V66)
//! - Budget enforcement (dry-run non-mutating, rollups, memory protecting BOTH
//!   `pinned=1` AND `standing=1` + unindexing `memory_fts`, dir sweep, log rotation)
//! - Daily activity rollup (reading tokens from `usage` without double counting)
//! - Backups (`stick-*.db` + `pre-migration-*.db`, 3-state verdicts,
//!   online snapshot verification/deletion/rotation, 45 MiB upload cap, auto-restore
//!   skipping bad snapshots max 4, undoable named restore with safety copy, boot line)

use rusqlite::Connection;
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use stick_core::config::ProviderConfig;
use stick_core::{MemoryWriteRequest, RecallOptions, Store};
use stick_store::backup::{self, CorruptVerdict, IntegrityVerdict, SnapshotOutcome};
use stick_store::budget;
use stick_store::rollup;
use stick_store::usage;
use stick_store::SqliteStore;

static COUNTER: AtomicU64 = AtomicU64::new(7000);
// 2025-12-25 12:00:00 UTC
const NOW: f64 = 1_766_664_000.0;

struct TempDir(PathBuf);

impl TempDir {
    fn new(label: &str) -> Self {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!(
            "stick-p5-store-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        Self(p)
    }

    fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn mk_provider(name: &str, price_in: f64, price_out: f64, from_cat: bool) -> ProviderConfig {
    ProviderConfig {
        name: name.to_string(),
        base_url: "http://127.0.0.1/v1".to_string(),
        api_key_env: "KEY".to_string(),
        model: "m1".to_string(),
        max_tokens: 256,
        vision: false,
        cooldown_429: 60,
        cooldown_5xx: 30,
        timeout: 10,
        first_byte_timeout: 5,
        light: false,
        rpm: 0,
        tpm: 0,
        rpd: 0,
        tpd: 0,
        price_in,
        price_out,
        price_from_catalog: from_cat,
        keyless: false,
        context: 16_000,
        max_inflight: 0,
        account: String::new(),
        enabled: true,
        reasoning_levels: vec![],
        catalog: false,
        auth_style: "bearer".to_string(),
        extra_headers: BTreeMap::new(),
        models: vec![],
    }
}

#[test]
fn reminders_schedules_runs_incidents_and_held_queue() {
    let dir = TempDir::new("ops");
    let st = SqliteStore::open(dir.path()).unwrap();

    // Reminders: due vs future, failed attempt, fired mark.
    let r1 = st.reminder_add(NOW - 10.0, "call dentist", Some(11)).unwrap();
    let _r2 = st.reminder_add(NOW + 3600.0, "water plants", Some(12)).unwrap();
    assert_eq!(st.reminders_due(NOW).unwrap().len(), 1);
    assert_eq!(st.reminders_upcoming(10).unwrap().len(), 2);
    st.reminder_attempt_failed(r1, NOW).unwrap();
    assert_eq!(st.reminders_due(NOW).unwrap()[0].attempts, 1);
    st.reminder_mark_fired(r1).unwrap();
    assert!(st.reminders_due(NOW).unwrap().is_empty());

    // Schedules: start/finish preserves fire ts; sweep marks running interrupted.
    let sid = st
        .schedule_add(Some(3600), NOW - 5.0, "check backup", None, false, "owner", "owner", false)
        .unwrap();
    assert!(st.schedule_set_options(sid, "", "silent").unwrap());
    assert!(st.schedule_set_options(sid, "", "bogus").is_err());
    assert_eq!(st.schedule_get(sid).unwrap().unwrap().deliver, "silent");

    let run1 = st.schedule_run_start(sid, NOW - 5.0).unwrap();
    assert_eq!(st.schedule_run_sweep().unwrap(), 1);
    let after_sweep = st.schedule_runs(sid, 1).unwrap();
    assert_eq!(after_sweep[0].id, run1);
    assert_eq!(after_sweep[0].status, "interrupted");
    assert_eq!(after_sweep[0].ts, NOW - 5.0);

    let run2 = st.schedule_run_start(sid, NOW).unwrap();
    st.schedule_run_finish(run2, "ok", "all clear", 2400).unwrap();
    let finished = st.schedule_runs(sid, 1).unwrap();
    assert_eq!(finished[0].status, "ok");
    assert_eq!(finished[0].ms, 2400);
    assert_eq!(finished[0].ts, NOW);

    // Per-schedule cap (50) and 90-day prune.
    for i in 0..60 {
        st.schedule_run_add(sid, "ok", &format!("r{i}"), 10, NOW - (100.0 * 86_400.0) + i as f64)
            .unwrap();
    }
    assert_eq!(st.schedule_runs(sid, 100).unwrap().len(), 50);
    let pruned = st.prune_old_schedule_runs(NOW).unwrap();
    assert!(pruned >= 40);

    // Daily fire counter resets on a new day.
    assert_eq!(st.schedule_record_fire(sid, "2025-12-25").unwrap(), 1);
    assert_eq!(st.schedule_record_fire(sid, "2025-12-25").unwrap(), 2);
    assert_eq!(st.schedule_record_fire(sid, "2025-12-26").unwrap(), 1);

    // Incidents: upsert increments count, ack sets acked, close removes from open.
    let inc1 = st
        .incident_record(sid, "provider_error", "error", "timeout", NOW)
        .unwrap();
    let inc2 = st
        .incident_record(sid, "provider_error", "error", "502", NOW + 60.0)
        .unwrap();
    assert_eq!(inc1, inc2);
    let open = st.incidents_open().unwrap();
    assert_eq!(open.len(), 1);
    assert_eq!(open[0].count, 2);
    assert!(st.incident_ack(inc1, NOW + 70.0).unwrap());
    assert!(st.incidents_open().unwrap()[0].acked.is_some());
    assert!(st.incident_close(inc1, NOW + 80.0).unwrap());
    assert!(st.incidents_open().unwrap().is_empty());

    // Held quiet-hours queue.
    st.held_add("watch alert", Some(7), "watch", NOW).unwrap();
    st.held_add("task done", None, "task", NOW + 1.0).unwrap();
    assert_eq!(st.held_all().unwrap().len(), 2);
    assert_eq!(st.held_clear().unwrap(), 2);
    assert!(st.held_all().unwrap().is_empty());
}

#[test]
fn usage_caps_unpriced_notices_digest_and_yesterday_fix_v66() {
    let dir = TempDir::new("usage");
    let st = SqliteStore::open(dir.path()).unwrap();

    // Per-dimension unpriced tracking.
    let partial = mk_provider("partial", 1.0, 0.0, true);
    let (cost, unp) = usage::cost_of(&partial, 1_000_000, 500_000, None);
    assert!((cost - 1.0).abs() < 1e-6);
    assert!(unp, "missing output rate must flag unpriced");

    // Explicit free-by-config is NOT unpriced or blind.
    let free = mk_provider("free_local", 0.0, 0.0, false);
    assert!(!usage::cost_of(&free, 1000, 1000, None).1);
    assert_eq!(usage::free_by_config(&[free.clone()]), vec!["free_local"]);

    let blind = mk_provider("mystery", 0.0, 0.0, true);
    let priced = mk_provider("paid", 2.0, 4.0, true);

    // Non-finite / negative caps rejected.
    assert!(usage::set_budget(&st, Some(f64::NAN), None).is_err());
    assert!(usage::set_budget(&st, Some(f64::INFINITY), None).is_err());
    assert!(usage::set_budget(&st, Some(-1.0), None).is_err());
    usage::set_budget(&st, Some(1.0), None).unwrap();

    // Blind warning fires when USD cap is active and an enabled provider has no price.
    let three = [free.clone(), blind.clone(), priced.clone()];
    assert!(usage::blind_warning_due(&st, &three, None).is_some_and(|w| w.contains("mystery")));
    assert_eq!(usage::blind_warning_due(&st, &three, None), None, "said once");
    assert_eq!(usage::blind_warning_due(&st, &[free.clone(), priced.clone()], None), None);
    assert!(usage::blind_warning_due(&st, &three, None).is_some(), "owed again");
    let warn = usage::blind_warning(&st, &[free.clone(), blind.clone(), priced.clone()], None);
    assert!(warn.contains("mystery"), "{warn}");
    assert!(!warn.contains("free_local"), "{warn}");

    // Seed yesterday (2025-12-24) and tomorrow (2025-12-26) to prove report()
    // reads real yesterday (fixing Python's `today(-1)` tomorrow bug!).
    usage::record_call(&st, &priced, 10_000, 5_000, None, true, false, "UTC", NOW - 86_400.0, None)
        .unwrap();
    usage::record_call(&st, &priced, 999_000, 999_000, None, true, false, "UTC", NOW + 86_400.0, None)
        .unwrap();
    // Prior week row for weekly digest.
    usage::record_call(
        &st,
        &priced,
        50_000,
        25_000,
        None,
        true,
        false,
        "UTC",
        NOW - 9.0 * 86_400.0,
        None,
    )
    .unwrap();

    // Today hits 85% -> "80" emitted once.
    usage::record_call(&st, &priced, 225_000, 100_000, None, true, false, "UTC", NOW, None)
        .unwrap(); // 0.45 + 0.40 = $0.85
    assert!(!usage::paused_for(&st, false, "UTC", NOW));
    assert_eq!(usage::pending_notices(&st, "UTC", NOW), vec!["80"]);
    assert!(usage::pending_notices(&st, "UTC", NOW).is_empty());

    // Push past 100% -> "cap" pauses background only; owner still runs.
    usage::record_call(&st, &priced, 100_000, 50_000, None, true, false, "UTC", NOW, None)
        .unwrap(); // +$0.40 = $1.25
    assert!(usage::paused_for(&st, false, "UTC", NOW));
    assert!(!usage::paused_for(&st, true, "UTC", NOW));
    assert_eq!(usage::pending_notices(&st, "UTC", NOW), vec!["cap"]);
    assert!(usage::pending_notices(&st, "UTC", NOW).is_empty());

    // On a fresh day jumping straight over 100%, "cap" suppresses "80".
    let next_day = NOW + 2.0 * 86_400.0;
    usage::record_call(&st, &priced, 500_000, 0, None, true, false, "UTC", next_day, None).unwrap();
    assert_eq!(usage::pending_notices(&st, "UTC", next_day), vec!["cap"]);
    assert!(usage::pending_notices(&st, "UTC", next_day).is_empty());

    // Exact dated report (V66) shows real yesterday (15,000 tokens), NOT tomorrow (1,998,000).
    let rep = usage::report(&st, &[free, blind, priced], "UTC", NOW, None);
    assert!(rep.contains("Today (2025-12-25)"), "{rep}");
    assert!(rep.contains("resets 2025-12-26 00:00 UTC"), "{rep}");
    assert!(rep.contains("Yesterday: 1 call(s), 15000 tokens"), "{rep}");
    assert!(!rep.contains("1998000"), "must not show tomorrow as yesterday: {rep}");
    assert!(rep.contains("Free by your config: free_local"), "{rep}");
    assert!(rep.contains("Unpriced routes: mystery"), "{rep}");

    let digest = usage::weekly_digest(&st, "UTC", NOW);
    assert!(digest.contains("Weekly spend:") && digest.contains("Top driver: paid"), "{digest}");
}

#[test]
fn budget_dry_run_rollups_memory_standing_protection_fts_and_logs() {
    let dir = TempDir::new("budget");
    let st = SqliteStore::open(dir.path()).unwrap();

    // Seed old message, audit, usage, schedule_run.
    let old_ts = NOW - 120.0 * 86_400.0;
    st.add_message("chat", "user", "old hello", Some(1), old_ts).unwrap();
    st.audit_add("owner", "test_action", Some("detail"), true, old_ts).unwrap();
    st.with_conn(|c| {
        c.execute(
            "INSERT INTO usage(day, provider, task_id, owner, calls, prompt, completion, cost) VALUES ('2020-01-01', 'p1', 0, 1, 2, 100, 50, 0.5)",
            [],
        )
        .unwrap();
        Ok(())
    })
    .unwrap();
    let sid = st
        .schedule_add(Some(3600), NOW, "s", None, false, "owner", "owner", false)
        .unwrap();
    st.schedule_run_add(sid, "ok", "old", 10, old_ts).unwrap();

    // Seed 1 standing fact (undated obligation/money), 1 pinned fact, and > MAX_MEMORY_ROWS ordinary rows.
    let standing_res = st
        .remember(&MemoryWriteRequest::owner_fact("I owe Rahul 5000 rupees", NOW))
        .unwrap();
    let standing_id = standing_res.stored_id().unwrap();
    assert!(st.memory_get(standing_id).unwrap().unwrap().standing);

    let pinned_res = st
        .remember(&MemoryWriteRequest::owner_fact("favorite color is blue", NOW))
        .unwrap();
    let pinned_id = pinned_res.stored_id().unwrap();
    st.memory_pin(pinned_id, true).unwrap();

    let total_ordinary = budget::MAX_MEMORY_ROWS + 40;
    st.with_conn(|c| {
        let tx = c.unchecked_transaction().unwrap();
        for i in 0..total_ordinary {
            let txt = format!("ordinary note number {i} uniquetok{i}");
            tx.execute(
                "INSERT INTO memory(kind, status, text, ts, pinned, standing) VALUES ('fact', 'confirmed', ?, ?, 0, 0)",
                rusqlite::params![txt, NOW - 10.0 + i as f64 * 0.001],
            )
            .unwrap();
            let rid = tx.last_insert_rowid();
            tx.execute(
                "INSERT INTO memory_fts(rowid, text) VALUES (?, ?)",
                rusqlite::params![rid, txt],
            )
            .unwrap();
        }
        tx.commit().unwrap();
        Ok(())
    })
    .unwrap();

    // Seed an old file in `out/` and an oversized `log.jsonl`.
    let old_file = dir.path().join("out").join("ancient.txt");
    fs::write(&old_file, b"stale").unwrap();
    let big_log = dir.path().join("log.jsonl");
    fs::write(&big_log, vec![b'x'; (budget::LOG_MAX_BYTES + 1024) as usize]).unwrap();

    // Dry run must NOT mutate anything.
    let dry_actions = budget::enforce(&st, NOW + 30.0 * 86_400.0, true);
    assert!(dry_actions.iter().any(|a| a.store == "messages"));
    assert!(dry_actions.iter().any(|a| a.store == "memory"));
    assert!(dry_actions.iter().any(|a| a.store == "log"));
    assert!(old_file.exists());
    assert!(st.memory_get(standing_id).unwrap().is_some());
    assert!(st.kv_get(&format!("{}memory", budget::KV_ROLLED)).unwrap().is_none());

    // Real enforce deletes old rows, rolls counts, protects standing + pinned,
    // unindexes deleted rows from memory_fts, sweeps old out file, rotates log.
    let real_actions = budget::enforce(&st, NOW + 30.0 * 86_400.0, false);
    assert!(!real_actions.is_empty());
    assert!(st.kv_get(&format!("{}messages", budget::KV_ROLLED)).unwrap().is_some());
    assert!(st.kv_get(&format!("{}audit", budget::KV_ROLLED)).unwrap().is_some());
    assert!(st.kv_get(&format!("{}usage", budget::KV_ROLLED)).unwrap().is_some());
    assert!(st.kv_get(&format!("{}schedule_runs", budget::KV_ROLLED)).unwrap().is_some());
    assert!(st.kv_get(&format!("{}memory", budget::KV_ROLLED)).unwrap().is_some());

    // Both standing and pinned rows MUST survive compaction.
    assert!(st.memory_get(standing_id).unwrap().is_some(), "standing fact lost");
    assert!(st.memory_get(pinned_id).unwrap().is_some(), "pinned fact lost");

    // Deleted ordinary row must also be gone from memory_fts (no dangling hits).
    let (hits, _) = st.memory_recall("uniquetok0", &RecallOptions::new(NOW)).unwrap();
    assert!(hits.is_empty(), "deleted row leaked via memory_fts: {hits:?}");

    // Out file cleaned check: mtime is fresh now, so test cleaned_lookup via future `now`.
    let future_now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs_f64()
        + (budget::OUT_MAX_AGE_D + 2.0) * 86_400.0;
    budget::enforce(&st, future_now, false);
    assert!(!old_file.exists());
    assert!(budget::cleaned_lookup(&st, "ancient.txt").is_some());

    // Log rotated.
    assert!(dir.path().join("log.jsonl.1").exists());
    assert!(fs::metadata(&big_log).unwrap().len() == 0);
    assert!(!budget::report(&st, NOW).is_empty());
}

#[test]
fn rollup_counts_without_double_counting_usage_tokens() {
    let dir = TempDir::new("rollup");
    let st = SqliteStore::open(dir.path()).unwrap();
    let p = mk_provider("p1", 0.0, 0.0, false);

    rollup::note(&st, "turn_start", None, None, None, "UTC", NOW);
    rollup::note(&st, "turn_start", None, None, None, "UTC", NOW);
    rollup::note(&st, "task_finish", Some("done"), None, None, "UTC", NOW);
    rollup::note(&st, "task_finish", Some("failed"), None, None, "UTC", NOW);
    rollup::note(&st, "tool_call", None, Some(false), Some("web_fetch"), "UTC", NOW);
    rollup::note(&st, "provider_error", None, None, Some("p1"), "UTC", NOW);
    usage::record_call(&st, &p, 120, 30, None, true, false, "UTC", NOW, None).unwrap();

    // Old day should be pruned.
    let old = NOW - 40.0 * 86_400.0;
    rollup::note(&st, "turn_start", None, None, None, "UTC", old);
    rollup::flush(&st);
    assert_eq!(rollup::prune(&st, "UTC", NOW, 30), 1);

    let sum = rollup::summary(&st, "UTC", NOW, 7);
    assert!(sum.contains("2 turns"), "{sum}");
    assert!(sum.contains("1 tasks done"), "{sum}");
    assert!(sum.contains("1 failed"), "{sum}");
    assert!(sum.contains("web_fetch 1"), "{sum}");
    assert!(sum.contains("p1 1"), "{sum}");
    assert!(sum.contains("tokens 120 in, 30 out"), "{sum}");
}

#[test]
fn backups_classify_verdicts_rotate_restore_and_boot_line() {
    let dir = TempDir::new("backup");
    let mut st = SqliteStore::open(dir.path()).unwrap();
    st.add_message("chat", "user", "keep this fact", Some(1), NOW).unwrap();

    // Missing backup emits boot_line once per day.
    let first_boot = backup::boot_line(&st, dir.path(), NOW, backup::STALE_DAYS);
    assert!(first_boot.contains("none has been taken yet"), "{first_boot}");
    assert!(backup::boot_line(&st, dir.path(), NOW, backup::STALE_DAYS).is_empty());

    // Take 5 weekly snapshots -> rotates to KEEP_WEEKLY (4), preserving pre-migration copy.
    let bdir = dir.path().join("backups");
    fs::create_dir_all(&bdir).unwrap();
    let premig = bdir.join("pre-migration-v6-20251201-000000.db");
    fs::copy(st.db_path(), &premig).unwrap();

    let mut last_name = String::new();
    for i in 0..5 {
        let ts = NOW + (i as f64) * 3600.0;
        match st.take_backup_snapshot(ts).unwrap() {
            SnapshotOutcome::Ok {
                name,
                upload_allowed,
                kept,
                ..
            } => {
                assert!(upload_allowed);
                assert!(kept <= backup::KEEP_WEEKLY);
                last_name = name;
            }
            other => panic!("expected Ok snapshot, got {other:?}"),
        }
    }
    assert!(premig.exists(), "pre-migration backup must never be rotated away");
    assert_eq!(backup::snapshots(dir.path()).unwrap().len(), backup::KEEP_WEEKLY);

    // 3-state integrity & corrupt verdicts distinguish bad DB from unreadable path.
    let corrupt_file = bdir.join("stick-20251228-000000.db");
    fs::write(&corrupt_file, b"not a sqlite database at all").unwrap();
    assert!(matches!(backup::integrity_verdict(&corrupt_file), IntegrityVerdict::Failed(_)));
    assert!(matches!(backup::corrupt_verdict(&corrupt_file), CorruptVerdict::Corrupt(_)));
    let missing_file = bdir.join("stick-missing.db");
    assert!(matches!(backup::integrity_verdict(&missing_file), IntegrityVerdict::Unchecked(_)));
    assert!(matches!(backup::corrupt_verdict(&missing_file), CorruptVerdict::Unknown(_)));

    // Verify reads newest good snapshot if explicit path passed.
    let v = backup::verify(dir.path(), Some(&bdir.join(&last_name)), NOW + 10.0 * 3600.0);
    assert!(v.ok, "{v:?}");
    assert_eq!(v.rows.messages, 1);
    assert!(backup::format_line(&v).contains("passes its own integrity check"));

    // Auto-restore on corrupt DB skips the bad newest snapshots and picks the good one.
    drop(st);
    fs::write(dir.path().join("stick.db"), b"corrupt garbage bytes").unwrap();
    // Put a second corrupt file ahead of good ones (total 2 corrupt -> still within max 4).
    let corrupt_file2 = bdir.join("stick-20251229-000000.db");
    fs::write(&corrupt_file2, b"also corrupt").unwrap();
    let mut reopened = SqliteStore::open(dir.path()).unwrap();
    assert!(reopened.recovered_from.is_some());
    assert_eq!(reopened.restored_backup.as_deref(), Some(last_name.as_str()));
    assert_eq!(reopened.history("chat", 10).unwrap().len(), 1);

    // Sanity check: a freshly created Connection on the restored DB passes quick_check.
    let con = Connection::open(reopened.db_path()).unwrap();
    let qc: String = con.query_row("PRAGMA quick_check(1)", [], |r| r.get(0)).unwrap();
    assert_eq!(qc, "ok");
    drop(con);

    // Undoable named restore creates a before-restore safety copy.
    reopened
        .add_message("chat", "user", "after snapshot", Some(2), NOW + 20_000.0)
        .unwrap();
    let (from, safety) = reopened.restore_from_point(&last_name).unwrap();
    assert_eq!(from, last_name);
    assert!(safety.starts_with("pre-migration-before-restore-"));
    assert_eq!(reopened.history("chat", 10).unwrap().len(), 1);

    // Verify stale threshold helper.
    let old_v = backup::verify(dir.path(), Some(&bdir.join(&last_name)), NOW + 20.0 * 86_400.0);
    assert!(backup::late(&old_v, backup::STALE_DAYS));
    let _ = Duration::from_secs(1);
}
