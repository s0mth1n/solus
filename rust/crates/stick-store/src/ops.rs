//! SQLite implementations for Phase 5: reminders, schedules, schedule runs,
//! schedule incidents, quiet-hours held queue, usage rows, agent jobs, and
//! prefix kv queries matching `backend/stick/store.py` tables verbatim.

use crate::SqliteStore;
use rusqlite::{params, Connection, OptionalExtension};
use stick_core::redact::redact_literals;
use stick_core::{
    HeldMessageRow, ReminderRow, ScheduleIncidentRow, ScheduleRow, ScheduleRunRow, StoreError,
    UsageDayRow, UsageDayTotal, UsageProviderRow,
};

pub const SCHEDULE_RUNS_KEPT: i64 = 50;
pub const SCHEDULE_RUNS_TOTAL: i64 = 500;
pub const SCHEDULE_RUNS_DAYS: f64 = 90.0;

fn map_reminder(r: &rusqlite::Row<'_>) -> rusqlite::Result<ReminderRow> {
    Ok(ReminderRow {
        id: r.get(0)?,
        due: r.get(1)?,
        msg_id: r.get(2)?,
        text: r.get(3)?,
        fired: r.get::<_, i64>(4)? != 0,
        attempts: r.get(5)?,
        last_try: r.get(6)?,
    })
}

fn map_schedule(r: &rusqlite::Row<'_>) -> rusqlite::Result<ScheduleRow> {
    Ok(ScheduleRow {
        id: r.get(0)?,
        every_seconds: r.get(1)?,
        next_due: r.get(2)?,
        last_run_at: r.get(3)?,
        last_status: r.get(4)?,
        delete_after_run: r.get::<_, i64>(5)? != 0,
        cron: r.get(6)?,
        text: r.get(7)?,
        active: r.get::<_, i64>(8)? != 0,
        creator: r.get(9)?,
        time_from: r.get(10)?,
        full_tools: r.get::<_, i64>(11)? != 0,
        fires_today: r.get(12)?,
        fires_day: r.get(13)?,
        fired_pending: r.get::<_, i64>(14)? != 0,
        precheck: r.get(15)?,
        deliver: r.get(16)?,
    })
}

const SCHED_COLS: &str = "id, every_seconds, next_due, last_run_at, last_status, delete_after_run, cron, text, active, creator, time_from, full_tools, fires_today, fires_day, fired_pending, precheck, deliver";

fn map_schedule_run(r: &rusqlite::Row<'_>) -> rusqlite::Result<ScheduleRunRow> {
    Ok(ScheduleRunRow {
        id: r.get(0)?,
        schedule_id: r.get(1)?,
        ts: r.get(2)?,
        status: r.get(3)?,
        ms: r.get(4)?,
        note: r.get(5)?,
    })
}

fn map_incident(r: &rusqlite::Row<'_>) -> rusqlite::Result<ScheduleIncidentRow> {
    Ok(ScheduleIncidentRow {
        id: r.get(0)?,
        schedule_id: r.get(1)?,
        sig: r.get(2)?,
        state: r.get(3)?,
        failure_type: r.get(4)?,
        first_seen: r.get(5)?,
        last_seen: r.get(6)?,
        count: r.get(7)?,
        acked: r.get(8)?,
        closed: r.get(9)?,
        error: r.get(10)?,
    })
}

fn prune_runs_conn(c: &Connection, schedule_id: i64) {
    let _ = c.execute(
        "DELETE FROM schedule_runs WHERE schedule_id=? AND id NOT IN \
         (SELECT id FROM schedule_runs WHERE schedule_id=? ORDER BY id DESC LIMIT ?)",
        params![schedule_id, schedule_id, SCHEDULE_RUNS_KEPT],
    );
    let _ = c.execute(
        "DELETE FROM schedule_runs WHERE id NOT IN \
         (SELECT id FROM schedule_runs ORDER BY id DESC LIMIT ?)",
        [SCHEDULE_RUNS_TOTAL],
    );
}

impl SqliteStore {
    pub(crate) fn reminder_add_impl(
        &self,
        due: f64,
        text: &str,
        msg_id: Option<i64>,
    ) -> Result<i64, StoreError> {
        let safe = redact_literals(text);
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO reminders(due, msg_id, text, fired, attempts, last_try) VALUES (?, ?, ?, 0, 0, 0)",
                params![due, msg_id, safe],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    pub(crate) fn reminders_due_impl(&self, now: f64) -> Result<Vec<ReminderRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, due, msg_id, text, fired, attempts, last_try FROM reminders \
                     WHERE fired=0 AND due <= ? ORDER BY due ASC, id ASC",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([now], map_reminder)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn reminders_upcoming_impl(
        &self,
        limit: usize,
    ) -> Result<Vec<ReminderRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, due, msg_id, text, fired, attempts, last_try FROM reminders \
                     WHERE fired=0 ORDER BY due ASC, id ASC LIMIT ?",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([limit as i64], map_reminder)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn reminder_mark_fired_impl(&self, id: i64) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute("UPDATE reminders SET fired=1 WHERE id=?", [id])
                .map(|_| ())
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn reminder_attempt_failed_impl(
        &self,
        id: i64,
        now: f64,
    ) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute(
                "UPDATE reminders SET attempts=attempts+1, last_try=? WHERE id=?",
                params![now, id],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn reminder_delete_impl(&self, id: i64) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            c.execute("DELETE FROM reminders WHERE id=? AND fired=0", [id])
                .map(|n| n > 0)
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn reminder_move_impl(&self, id: i64, due: f64) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            c.execute(
                "UPDATE reminders SET due=?, attempts=0, last_try=0 WHERE id=? AND fired=0",
                params![due, id],
            )
            .map(|n| n > 0)
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn schedule_set_cadence_impl(
        &self,
        id: i64,
        every_seconds: Option<i64>,
        cron: Option<&str>,
        next_due: f64,
    ) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            c.execute(
                "UPDATE schedules SET every_seconds=?, cron=?, next_due=?, delete_after_run=0 WHERE id=?",
                params![every_seconds, cron, next_due, id],
            )
            .map(|n| n > 0)
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn schedule_add_impl(
        &self,
        every_seconds: Option<i64>,
        next_due: f64,
        text: &str,
        cron: Option<&str>,
        delete_after_run: bool,
        creator: &str,
        time_from: &str,
        full_tools: bool,
    ) -> Result<i64, StoreError> {
        let safe = redact_literals(text);
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO schedules(every_seconds, next_due, delete_after_run, cron, text, active, creator, time_from, full_tools, precheck, deliver) \
                 VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, '', 'chat')",
                params![
                    every_seconds,
                    next_due,
                    if delete_after_run { 1i64 } else { 0i64 },
                    cron,
                    safe,
                    creator,
                    time_from,
                    if full_tools { 1i64 } else { 0i64 },
                ],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    pub(crate) fn schedule_get_impl(&self, id: i64) -> Result<Option<ScheduleRow>, StoreError> {
        self.with_conn(|c| {
            let sql = format!("SELECT {SCHED_COLS} FROM schedules WHERE id=?");
            c.query_row(&sql, [id], map_schedule)
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn schedules_active_impl(&self) -> Result<Vec<ScheduleRow>, StoreError> {
        self.with_conn(|c| {
            let sql = format!("SELECT {SCHED_COLS} FROM schedules WHERE active=1 ORDER BY next_due ASC, id ASC");
            let mut stmt = c.prepare(&sql).map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], map_schedule)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn schedules_due_impl(&self, now: f64) -> Result<Vec<ScheduleRow>, StoreError> {
        self.with_conn(|c| {
            let sql = format!(
                "SELECT {SCHED_COLS} FROM schedules WHERE active=1 AND next_due <= ? ORDER BY next_due ASC, id ASC"
            );
            let mut stmt = c.prepare(&sql).map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([now], map_schedule)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn schedule_set_options_impl(
        &self,
        id: i64,
        precheck: &str,
        deliver: &str,
    ) -> Result<bool, StoreError> {
        if !matches!(deliver, "chat" | "silent") {
            return Err(StoreError::Sqlite(
                "deliver must be 'chat' or 'silent'".to_string(),
            ));
        }
        self.with_conn(|c| {
            let n = c
                .execute(
                    "UPDATE schedules SET precheck=?, deliver=? WHERE id=?",
                    params![precheck, deliver, id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n > 0)
        })
    }

    pub(crate) fn schedule_advance_impl(
        &self,
        id: i64,
        next_due: f64,
        last_run_at: f64,
        last_status: &str,
        fired_pending: bool,
    ) -> Result<(), StoreError> {
        let st: String = redact_literals(last_status).chars().take(200).collect();
        self.with_conn(|c| {
            c.execute(
                "UPDATE schedules SET next_due=?, last_run_at=?, last_status=?, fired_pending=? WHERE id=?",
                params![next_due, last_run_at, st, if fired_pending { 1i64 } else { 0i64 }, id],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn schedule_deactivate_impl(
        &self,
        id: i64,
        last_status: &str,
        now: f64,
    ) -> Result<(), StoreError> {
        let st: String = redact_literals(last_status).chars().take(200).collect();
        self.with_conn(|c| {
            c.execute(
                "UPDATE schedules SET active=0, last_run_at=?, last_status=?, fired_pending=0 WHERE id=?",
                params![now, st, id],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn schedule_record_fire_impl(
        &self,
        id: i64,
        day: &str,
    ) -> Result<i64, StoreError> {
        self.with_conn(|c| {
            let cur: Option<(i64, String)> = c
                .query_row(
                    "SELECT fires_today, fires_day FROM schedules WHERE id=?",
                    [id],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .optional()
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let Some((count, prev_day)) = cur else {
                return Ok(0);
            };
            let next = if prev_day == day { count + 1 } else { 1 };
            c.execute(
                "UPDATE schedules SET fires_today=?, fires_day=? WHERE id=?",
                params![next, day, id],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(next)
        })
    }

    pub(crate) fn schedule_run_start_impl(
        &self,
        schedule_id: i64,
        ts: f64,
    ) -> Result<i64, StoreError> {
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO schedule_runs(schedule_id, ts, status, ms, note) VALUES (?, ?, 'running', 0, '')",
                params![schedule_id, ts],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let id = c.last_insert_rowid();
            prune_runs_conn(c, schedule_id);
            Ok(id)
        })
    }

    pub(crate) fn schedule_run_finish_impl(
        &self,
        run_id: i64,
        status: &str,
        note: &str,
        ms: i64,
    ) -> Result<(), StoreError> {
        let st: String = redact_literals(status).chars().take(120).collect();
        let nt: String = redact_literals(note).chars().take(400).collect();
        self.with_conn(|c| {
            c.execute(
                "UPDATE schedule_runs SET status=?, note=?, ms=? WHERE id=?",
                params![st, nt, ms.max(0), run_id],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn schedule_run_add_impl(
        &self,
        schedule_id: i64,
        status: &str,
        note: &str,
        ms: i64,
        ts: f64,
    ) -> Result<i64, StoreError> {
        let st: String = redact_literals(status).chars().take(120).collect();
        let nt: String = redact_literals(note).chars().take(400).collect();
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO schedule_runs(schedule_id, ts, status, ms, note) VALUES (?, ?, ?, ?, ?)",
                params![schedule_id, ts, st, ms.max(0), nt],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let id = c.last_insert_rowid();
            prune_runs_conn(c, schedule_id);
            Ok(id)
        })
    }

    pub(crate) fn schedule_runs_impl(
        &self,
        schedule_id: i64,
        limit: usize,
    ) -> Result<Vec<ScheduleRunRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, schedule_id, ts, status, ms, note FROM schedule_runs \
                     WHERE schedule_id=? ORDER BY id DESC LIMIT ?",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map(params![schedule_id, limit as i64], map_schedule_run)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn schedule_run_sweep_impl(&self) -> Result<usize, StoreError> {
        self.with_conn(|c| {
            let n = c
                .execute(
                    "UPDATE schedule_runs SET status='interrupted', note='cut off by a restart' WHERE status='running'",
                    [],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n)
        })
    }

    /// Prune schedule runs older than `SCHEDULE_RUNS_DAYS` (used by nightly maintenance).
    pub fn prune_old_schedule_runs(&self, now: f64) -> Result<usize, StoreError> {
        let cutoff = now - SCHEDULE_RUNS_DAYS * 86_400.0;
        self.with_conn(|c| {
            let n = c
                .execute("DELETE FROM schedule_runs WHERE ts < ?", [cutoff])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n)
        })
    }

    pub(crate) fn incident_record_impl(
        &self,
        schedule_id: i64,
        sig: &str,
        failure_type: &str,
        error: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        let safe_err: String = redact_literals(error).chars().take(240).collect();
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO schedule_incidents(schedule_id, sig, state, failure_type, first_seen, last_seen, count, error) \
                 VALUES (?, ?, 'detected', ?, ?, ?, 1, ?) \
                 ON CONFLICT(schedule_id, sig) DO UPDATE SET \
                 state='detected', last_seen=excluded.last_seen, count=count+1, error=excluded.error, closed=NULL",
                params![schedule_id, sig, failure_type, now, now, safe_err],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let id: i64 = c
                .query_row(
                    "SELECT id FROM schedule_incidents WHERE schedule_id=? AND sig=?",
                    params![schedule_id, sig],
                    |r| r.get(0),
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(id)
        })
    }

    pub(crate) fn incidents_open_impl(&self) -> Result<Vec<ScheduleIncidentRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT id, schedule_id, sig, state, failure_type, first_seen, last_seen, count, acked, closed, error \
                     FROM schedule_incidents WHERE state='detected' ORDER BY last_seen DESC, id DESC",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], map_incident)
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn incident_ack_impl(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let n = c
                .execute("UPDATE schedule_incidents SET acked=? WHERE id=?", params![now, id])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n > 0)
        })
    }

    pub(crate) fn incident_close_impl(&self, id: i64, now: f64) -> Result<bool, StoreError> {
        self.with_conn(|c| {
            let n = c
                .execute(
                    "UPDATE schedule_incidents SET state='closed', closed=? WHERE id=?",
                    params![now, id],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n > 0)
        })
    }

    pub(crate) fn held_add_impl(
        &self,
        text: &str,
        reply_to: Option<i64>,
        kind: &str,
        now: f64,
    ) -> Result<i64, StoreError> {
        let safe = redact_literals(text);
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO held_messages(ts, text, reply_to, kind) VALUES (?, ?, ?, ?)",
                params![now, safe, reply_to, kind],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(c.last_insert_rowid())
        })
    }

    pub(crate) fn held_all_impl(&self) -> Result<Vec<HeldMessageRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare("SELECT id, ts, text, reply_to, kind FROM held_messages ORDER BY id ASC")
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([], |r| {
                    Ok(HeldMessageRow {
                        id: r.get(0)?,
                        ts: r.get(1)?,
                        text: r.get(2)?,
                        reply_to: r.get(3)?,
                        kind: r.get(4)?,
                    })
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn held_clear_impl(&self) -> Result<usize, StoreError> {
        self.with_conn(|c| {
            let n = c
                .execute("DELETE FROM held_messages", [])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n)
        })
    }

    pub(crate) fn held_drop_impl(&self, ids: &[i64]) -> Result<usize, StoreError> {
        if ids.is_empty() {
            return Ok(0);
        }
        self.with_conn(|c| {
            let mut total = 0usize;
            for id in ids {
                total += c
                    .execute("DELETE FROM held_messages WHERE id=?", [id])
                    .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            }
            Ok(total)
        })
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn usage_record_impl(
        &self,
        day: &str,
        provider: &str,
        task_id: Option<i64>,
        owner: bool,
        prompt: i64,
        completion: i64,
        cost: f64,
        unpriced: bool,
        estimated: bool,
        prune_before_day: Option<&str>,
    ) -> Result<(), StoreError> {
        let tid = task_id.unwrap_or(0);
        let own = if owner { 1i64 } else { 0i64 };
        let unp = if unpriced { 1i64 } else { 0i64 };
        let est = if estimated { 1i64 } else { 0i64 };
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO usage(day, provider, task_id, owner, calls, prompt, completion, cost, unpriced, estimated) \
                 VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?) \
                 ON CONFLICT(day, provider, task_id, owner) DO UPDATE SET \
                 calls=calls+1, prompt=prompt+excluded.prompt, completion=completion+excluded.completion, \
                 cost=cost+excluded.cost, unpriced=unpriced+excluded.unpriced, estimated=estimated+excluded.estimated",
                params![day, provider, tid, own, prompt.max(0), completion.max(0), cost.max(0.0), unp, est],
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            if let Some(before) = prune_before_day {
                let last_pruned: Option<String> = c
                    .query_row("SELECT v FROM kv WHERE k='usage_pruned'", [], |r| r.get(0))
                    .optional()
                    .unwrap_or(None);
                if last_pruned.as_deref() != Some(day) {
                    let _ = c.execute("DELETE FROM usage WHERE day < ?", [before]);
                    let _ = c.execute(
                        "INSERT INTO kv(k, v) VALUES('usage_pruned', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                        [day],
                    );
                }
            }
            Ok(())
        })
    }

    pub(crate) fn usage_day_total_impl(&self, day: &str) -> Result<UsageDayTotal, StoreError> {
        self.usage_span_total_impl(day, day)
    }

    pub(crate) fn usage_span_total_impl(
        &self,
        start_day: &str,
        end_day: &str,
    ) -> Result<UsageDayTotal, StoreError> {
        self.with_conn(|c| {
            c.query_row(
                "SELECT COALESCE(SUM(calls),0), COALESCE(SUM(prompt),0), COALESCE(SUM(completion),0), \
                 COALESCE(SUM(cost),0.0), COALESCE(SUM(unpriced),0), COALESCE(SUM(estimated),0) \
                 FROM usage WHERE day >= ? AND day <= ?",
                params![start_day, end_day],
                |r| {
                    let prompt: i64 = r.get(1)?;
                    let completion: i64 = r.get(2)?;
                    let cost: f64 = r.get(3)?;
                    Ok(UsageDayTotal {
                        calls: r.get(0)?,
                        prompt,
                        completion,
                        tokens: prompt + completion,
                        cost: (cost * 1_000_000.0).round() / 1_000_000.0,
                        unpriced: r.get(4)?,
                        estimated: r.get(5)?,
                    })
                },
            )
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn usage_by_day_impl(&self, since_day: &str) -> Result<Vec<UsageDayRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT day, SUM(calls), SUM(prompt), SUM(completion), SUM(cost) \
                     FROM usage WHERE day >= ? GROUP BY day ORDER BY day DESC",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([since_day], |r| {
                    let prompt: i64 = r.get(2)?;
                    let completion: i64 = r.get(3)?;
                    let cost: f64 = r.get(4)?;
                    Ok(UsageDayRow {
                        day: r.get(0)?,
                        calls: r.get(1)?,
                        prompt,
                        completion,
                        tokens: prompt + completion,
                        cost: (cost * 1_000_000.0).round() / 1_000_000.0,
                    })
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn usage_by_provider_impl(
        &self,
        since_day: &str,
    ) -> Result<Vec<UsageProviderRow>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare(
                    "SELECT provider, SUM(calls), SUM(prompt), SUM(completion), SUM(cost) \
                     FROM usage WHERE day >= ? GROUP BY provider ORDER BY (SUM(prompt)+SUM(completion)) DESC",
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([since_day], |r| {
                    let prompt: i64 = r.get(2)?;
                    let completion: i64 = r.get(3)?;
                    let cost: f64 = r.get(4)?;
                    Ok(UsageProviderRow {
                        provider: r.get(0)?,
                        calls: r.get(1)?,
                        prompt,
                        completion,
                        tokens: prompt + completion,
                        cost: (cost * 1_000_000.0).round() / 1_000_000.0,
                    })
                })
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn usage_unpriced_providers_impl(
        &self,
        day: &str,
    ) -> Result<Vec<String>, StoreError> {
        self.with_conn(|c| {
            let mut stmt = c
                .prepare("SELECT DISTINCT provider FROM usage WHERE day=? AND unpriced > 0 ORDER BY provider")
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([day], |r| r.get::<_, String>(0))
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn usage_prune_impl(&self, before_day: &str) -> Result<usize, StoreError> {
        self.with_conn(|c| {
            let n = c
                .execute("DELETE FROM usage WHERE day < ?", [before_day])
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n)
        })
    }

    pub(crate) fn agent_job_get_impl(
        &self,
        name: &str,
    ) -> Result<Option<(Option<f64>, Option<String>, f64, Option<f64>)>, StoreError> {
        self.with_conn(|c| {
            c.query_row(
                "SELECT interval_s, cron, grace_s, last_run FROM agent_jobs WHERE name=?",
                [name],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )
            .optional()
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn agent_job_mark_run_impl(
        &self,
        name: &str,
        interval_s: Option<f64>,
        cron: Option<&str>,
        grace_s: f64,
        last_run: f64,
    ) -> Result<(), StoreError> {
        self.with_conn(|c| {
            c.execute(
                "INSERT INTO agent_jobs(name, interval_s, cron, grace_s, last_run) VALUES (?, ?, ?, ?, ?) \
                 ON CONFLICT(name) DO UPDATE SET interval_s=excluded.interval_s, cron=excluded.cron, \
                 grace_s=excluded.grace_s, last_run=excluded.last_run",
                params![name, interval_s, cron, grace_s, last_run],
            )
            .map(|_| ())
            .map_err(|e| StoreError::Sqlite(e.to_string()))
        })
    }

    pub(crate) fn kv_prefix_impl(&self, prefix: &str) -> Result<Vec<(String, String)>, StoreError> {
        let like = format!("{prefix}%");
        self.with_conn(|c| {
            let mut stmt = c
                .prepare("SELECT k, v FROM kv WHERE k LIKE ? ORDER BY k ASC")
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let rows = stmt
                .query_map([like], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            let mut out = Vec::new();
            for r in rows {
                out.push(r.map_err(|e| StoreError::Sqlite(e.to_string()))?);
            }
            Ok(out)
        })
    }

    pub(crate) fn kv_del_prefix_before_impl(
        &self,
        prefix: &str,
        before_suffix: &str,
    ) -> Result<usize, StoreError> {
        let like = format!("{prefix}%");
        let cut = format!("{prefix}{before_suffix}");
        self.with_conn(|c| {
            let n = c
                .execute(
                    "DELETE FROM kv WHERE k LIKE ? AND k < ?",
                    params![like, cut],
                )
                .map_err(|e| StoreError::Sqlite(e.to_string()))?;
            Ok(n)
        })
    }
}

// ---- Read-only inspection helpers for `stick health` and `stick doctor` ----

/// Open `stick.db` strictly read-only without creating `-wal`/`-shm` sidecars
/// when the database is quiet (matches `store.py::_open_read_only`).
pub fn open_readonly(data_dir: &std::path::Path) -> Result<Connection, StoreError> {
    let db_path = data_dir.join("stick.db");
    let shm = std::path::PathBuf::from(format!("{}-shm", db_path.display()));
    let wal = std::path::PathBuf::from(format!("{}-wal", db_path.display()));
    let wal_bytes = std::fs::metadata(&wal).map(|m| m.len()).unwrap_or(0);
    let uri = if shm.exists() || wal_bytes > 0 {
        format!("file:{}?mode=ro", db_path.display())
    } else {
        format!("file:{}?immutable=1", db_path.display())
    };
    let flags = rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY | rusqlite::OpenFlags::SQLITE_OPEN_URI;
    let con = Connection::open_with_flags(&uri, flags)
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    let _ = con.execute_batch("PRAGMA busy_timeout=2000");
    Ok(con)
}

pub fn ro_kv_get(data_dir: &std::path::Path, key: &str) -> Option<String> {
    let con = open_readonly(data_dir).ok()?;
    con.query_row("SELECT v FROM kv WHERE k=?", [key], |r| r.get(0))
        .optional()
        .ok()
        .flatten()
}

pub fn ro_kv_prefix(data_dir: &std::path::Path, prefix: &str) -> Vec<(String, String)> {
    let Ok(con) = open_readonly(data_dir) else {
        return Vec::new();
    };
    let like = format!("{prefix}%");
    let Ok(mut stmt) = con.prepare("SELECT k, v FROM kv WHERE k LIKE ? ORDER BY k ASC") else {
        return Vec::new();
    };
    let Ok(rows) = stmt.query_map([like], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))) else {
        return Vec::new();
    };
    rows.flatten().collect()
}

pub fn ro_quick_check(data_dir: &std::path::Path) -> Result<String, StoreError> {
    let con = open_readonly(data_dir)?;
    con.query_row("PRAGMA quick_check(1)", [], |r| r.get::<_, String>(0))
        .map_err(|e| StoreError::Sqlite(e.to_string()))
}

pub fn ro_schema_status(data_dir: &std::path::Path) -> Result<(i64, Vec<String>), StoreError> {
    let con = open_readonly(data_dir)?;
    let ver = crate::migrations::version(&con)?;
    let missing = crate::migrations::missing_columns(&con, crate::schema::SCHEMA)?;
    Ok((ver, missing))
}

pub fn ro_audit_counts(data_dir: &std::path::Path) -> Result<(i64, i64, i64), StoreError> {
    let con = open_readonly(data_dir)?;
    con.query_row(
        "SELECT COUNT(*), COALESCE(SUM(actor IS NULL OR actor=''), 0), COALESCE(SUM(action IS NULL OR action=''), 0) FROM audit",
        [],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    )
    .map_err(|e| StoreError::Sqlite(e.to_string()))
}

pub fn ro_store_can_read_kv(data_dir: &std::path::Path) -> Result<(), StoreError> {
    let con = open_readonly(data_dir)?;
    let _: Option<i64> = con
        .query_row("SELECT 1 FROM kv LIMIT 1", [], |r| r.get(0))
        .optional()
        .map_err(|e| StoreError::Sqlite(e.to_string()))?;
    Ok(())
}

pub fn ro_rollup_summary(
    data_dir: &std::path::Path,
    tz_name: &str,
    now: f64,
    days_n: i64,
) -> String {
    let Ok(con) = open_readonly(data_dir) else {
        return "no readable database yet".to_string();
    };
    let mut turns = 0u64;
    let mut done = 0u64;
    let mut failed = 0u64;
    let mut tin = 0i64;
    let mut tout = 0i64;
    for i in 0..days_n.max(1) {
        let day = stick_core::tz::day_offset(tz_name, now, i)
            .unwrap_or_else(|_| stick_core::tz::day_offset("UTC", now, i).unwrap());
        if let Ok(Some(raw)) = con
            .query_row("SELECT v FROM kv WHERE k=?", [format!("rollup:{day}")], |r| {
                r.get::<_, String>(0)
            })
            .optional()
        {
            if let Ok(c) = serde_json::from_str::<crate::rollup::RollupCounts>(&raw) {
                turns += c.turns;
                done += c.tasks_done;
                failed += c.tasks_failed;
            }
        }
        if let Ok((p, o)) = con.query_row(
            "SELECT COALESCE(SUM(prompt),0), COALESCE(SUM(completion),0) FROM usage WHERE day=?",
            [&day],
            |r| Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?)),
        ) {
            tin += p;
            tout += o;
        }
    }
    format!("Last {days_n} days: {turns} turns, {done} tasks done, {failed} failed; tokens {tin} in, {tout} out.")
}
