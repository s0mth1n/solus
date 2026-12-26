//! WhatsApp chat export import: parsed in code, staged in the database, then
//! read a batch at a time. The export is other people's words: data only.

use crate::open_db;
use regex::Regex;
use rusqlite::{params, Connection, OptionalExtension};
use std::sync::OnceLock;
use stick_core::tz::Zone;
use stick_core::Store;

const MAX_MESSAGES: usize = 500_000;
const MAX_LINE: usize = 4000;
const MAX_CONTINUED: usize = 200;

#[derive(Debug, Clone, PartialEq)]
pub struct Msg {
    pub ts: Option<f64>,
    pub sender: String,
    pub text: String,
    /// The date and time as written, so a day/month choice can be redone.
    raw: String,
}

#[derive(Debug, Default)]
pub struct Parsed {
    pub messages: Vec<Msg>,
    /// "dmy", "mdy" or "ymd".
    pub order: String,
    /// False when every date fits both readings, or the lines disagree.
    pub certain: bool,
    pub system: usize,
    pub skipped: usize,
}

fn line_re() -> &'static [Regex; 2] {
    static RE: OnceLock<[Regex; 2]> = OnceLock::new();
    RE.get_or_init(|| {
        let date = r"(\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4})";
        let time = r"(\d{1,2}[:.]\d{2}(?::\d{2})?)\s*([APap]\.?\s?[Mm]\.?)?";
        [
            Regex::new(&format!(r"^{date},?\s+{time}\s+-\s+(.*)$")).expect("fixed"),
            Regex::new(&format!(r"^\[{date},?\s+{time}\]\s+(.*)$")).expect("fixed"),
        ]
    })
}

fn placeholder_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)^(<media omitted>|<attached: .*>|.*\b(image|video|audio|sticker|gif|document|contact card) omitted|this message was deleted|you deleted this message|null|missed (voice|video) call)\.?$")
            .expect("fixed")
    })
}

/// The export's text from its bytes: UTF-8 or UTF-16, else byte for byte.
pub fn decode(data: &[u8]) -> String {
    let utf16 = |big: bool| {
        let units: Vec<u16> = data[2..]
            .chunks_exact(2)
            .map(|c| if big { u16::from_be_bytes([c[0], c[1]]) } else { u16::from_le_bytes([c[0], c[1]]) })
            .collect();
        String::from_utf16_lossy(&units)
    };
    if data.starts_with(&[0xff, 0xfe]) {
        return utf16(false);
    }
    if data.starts_with(&[0xfe, 0xff]) {
        return utf16(true);
    }
    let data = data.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(data);
    match std::str::from_utf8(data) {
        Ok(text) => text.to_string(),
        Err(_) => data.iter().map(|&b| b as char).collect(),
    }
}

fn numbers(text: &str) -> Vec<u32> {
    text.split(|c: char| !c.is_ascii_digit()).filter_map(|p| p.parse().ok()).collect()
}

fn epoch(raw: &str, order: &str, zone: &Zone) -> Option<f64> {
    let mut parts = raw.splitn(3, '|');
    let date = numbers(parts.next()?);
    let time = numbers(parts.next()?);
    let half = parts.next().unwrap_or("").to_ascii_lowercase();
    if date.len() != 3 || time.len() < 2 {
        return None;
    }
    let (year, month, day) = match order {
        _ if date[0] > 31 => (date[0], date[1], date[2]),
        "mdy" => (date[2], date[0], date[1]),
        _ => (date[2], date[1], date[0]),
    };
    let year = if year < 100 { year + 2000 } else { year };
    let mut hour = time[0];
    if half.starts_with('p') && hour < 12 {
        hour += 12;
    }
    if half.starts_with('a') && hour == 12 {
        hour = 0;
    }
    let second = time.get(2).copied().unwrap_or(0);
    ((1..=12).contains(&month) && (1..=31).contains(&day) && hour < 24 && time[1] < 60)
        .then(|| zone.to_unix(i64::from(year), month, day, hour, time[1], second))
}

/// Never fails on odd input: a line that is not a new message continues the
/// one before it.
pub fn parse(text: &str, default_order: &str, zone: &Zone) -> Parsed {
    let mut raw: Vec<(String, String, Vec<String>)> = Vec::new();
    for line in text.lines() {
        let line = line
            .replace(['\u{202f}', '\u{a0}'], " ")
            .replace(['\u{200e}', '\u{200f}', '\u{feff}'], "");
        let line = line.trim_end_matches('\r');
        if let Some(c) = line_re().iter().find_map(|re| re.captures(line)) {
            let at = |i| c.get(i).map_or("", |m: regex::Match| m.as_str());
            raw.push((format!("{}|{}|{}", at(1), at(2), at(3)), at(4).to_string(), Vec::new()));
        } else if let Some(last) = raw.last_mut() {
            if !line.trim().is_empty() && last.2.len() < MAX_CONTINUED {
                last.2.push(line.to_string());
            }
        }
        if raw.len() > MAX_MESSAGES {
            break;
        }
    }
    let dates: Vec<Vec<u32>> = raw
        .iter()
        .map(|r| numbers(r.0.split('|').next().unwrap_or("")))
        .filter(|d| d.len() == 3 && d[0] <= 31)
        .collect();
    let day_first = dates.iter().any(|d| d[0] > 12);
    let month_first = dates.iter().any(|d| d[1] > 12);
    let fallback = if default_order == "mdy" { "mdy" } else { "dmy" };
    let (order, certain) = match (day_first, month_first) {
        _ if dates.is_empty() && !raw.is_empty() => ("ymd", true),
        (true, false) => ("dmy", true),
        (false, true) => ("mdy", true),
        _ => (fallback, false),
    };
    let mut out = Parsed { order: order.to_string(), certain, ..Parsed::default() };
    for (stamp, rest, more) in raw {
        // joins, subject changes and the encryption notice have no sender
        let Some((sender, body)) = rest.split_once(": ") else {
            out.system += 1;
            continue;
        };
        let sender: String = sender.trim().chars().take(80).collect();
        let mut body = body.to_string();
        for line in more {
            body.push('\n');
            body.push_str(&line);
        }
        let body: String = body.trim().chars().take(MAX_LINE).collect();
        if sender.is_empty() || body.is_empty() || placeholder_re().is_match(&body) {
            out.skipped += 1;
            continue;
        }
        out.messages.push(Msg { ts: epoch(&stamp, order, zone), sender, text: body, raw: stamp });
    }
    out
}

/// Stable across builds, so a second import of a chat finds its old lines.
fn line_hash(m: &Msg) -> String {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for b in [m.sender.as_str(), m.raw.as_str(), m.text.as_str()].join("|").bytes() {
        h = (h ^ u64::from(b)).wrapping_mul(0x0000_0100_0000_01b3);
    }
    format!("{h:016x}")
}

#[derive(Debug)]
pub struct Staged {
    pub id: i64,
    pub total: usize,
    pub duplicates: usize,
    pub senders: Vec<(String, usize)>,
}

#[derive(Debug, Clone)]
pub struct Import {
    pub id: i64,
    pub name: String,
    pub owner: String,
    pub status: String,
    pub total: i64,
    pub done: i64,
    pub facts: i64,
    pub error: String,
    pub order: String,
    pub certain: bool,
}

fn sql<T>(r: rusqlite::Result<T>) -> Result<T, String> {
    r.map_err(|e| e.to_string())
}

/// The dry run: nothing is written to memory. Lines imported before are left out.
pub fn stage(store: &dyn Store, name: &str, parsed: &Parsed, now: f64) -> Result<Staged, String> {
    if parsed.messages.is_empty() {
        return Err("I found no messages in it. Is it a WhatsApp chat export?".to_string());
    }
    let mut conn = open_db(store)?;
    let tx = sql(conn.transaction())?;
    sql(tx.execute(
        "INSERT INTO imports(name, status, date_order, order_certain, created, updated) VALUES (?,'staged',?,?,?,?)",
        params![name.chars().take(120).collect::<String>(), parsed.order, parsed.certain, now, now],
    ))?;
    let id = tx.last_insert_rowid();
    let mut fresh = 0i64;
    let mut duplicates = 0;
    let mut senders: std::collections::BTreeMap<&str, usize> = Default::default();
    let mut seen = std::collections::HashSet::new();
    for m in &parsed.messages {
        let h = line_hash(m);
        let known: Option<i64> = sql(tx
            .query_row("SELECT 1 FROM import_seen WHERE h=?", [&h], |r| r.get(0))
            .optional())?;
        if known.is_some() || !seen.insert(h.clone()) {
            duplicates += 1;
            continue;
        }
        sql(tx.execute(
            "INSERT INTO import_msgs(import_id, idx, ts, sender, text, raw_date, h) VALUES (?,?,?,?,?,?,?)",
            params![id, fresh, m.ts, m.sender, m.text, m.raw, h],
        ))?;
        *senders.entry(m.sender.as_str()).or_default() += 1;
        fresh += 1;
    }
    sql(tx.execute("UPDATE imports SET total=? WHERE id=?", params![fresh, id]))?;
    sql(tx.commit())?;
    let mut senders: Vec<(String, usize)> = senders.into_iter().map(|(k, v)| (k.to_string(), v)).collect();
    senders.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
    Ok(Staged { id, total: fresh as usize, duplicates, senders })
}

fn row(conn: &Connection, filter: &str) -> Result<Option<Import>, String> {
    let query = format!(
        "SELECT id, coalesce(name,''), coalesce(owner_name,''), status, total, cursor, facts, coalesce(error,''), \
         coalesce(date_order,''), order_certain FROM imports {filter} LIMIT 1"
    );
    sql(conn
        .query_row(&query, [], |r| {
            Ok(Import {
                id: r.get(0)?,
                name: r.get(1)?,
                owner: r.get(2)?,
                status: r.get(3)?,
                total: r.get(4)?,
                done: r.get(5)?,
                facts: r.get(6)?,
                error: r.get(7)?,
                order: r.get(8)?,
                certain: r.get(9)?,
            })
        })
        .optional())
}

/// The newest import not finished or dropped, else the newest.
pub fn latest(store: &dyn Store) -> Result<Option<Import>, String> {
    let conn = open_db(store)?;
    let open = row(&conn, "WHERE status NOT IN ('done','cancelled') ORDER BY id DESC")?;
    match open {
        Some(i) => Ok(Some(i)),
        None => row(&conn, "ORDER BY id DESC"),
    }
}

pub fn running(store: &dyn Store) -> Option<Import> {
    let conn = open_db(store).ok()?;
    row(&conn, "WHERE status='running' ORDER BY id").ok().flatten()
}

/// His go-ahead: who he is in the chat, and how to read unclear dates.
pub fn start(store: &dyn Store, id: i64, owner: &str, order: Option<&str>, zone: &Zone, now: f64) -> Result<(), String> {
    let conn = open_db(store)?;
    let Some(imp) = row(&conn, &format!("WHERE id={id}"))? else {
        return Err("there is no such import".to_string());
    };
    if !matches!(imp.status.as_str(), "staged" | "paused") {
        return Err(format!("that import is already {}", imp.status));
    }
    let owner = if owner.trim().is_empty() { imp.owner.as_str() } else { owner.trim() };
    let theirs: Option<i64> = sql(conn
        .query_row("SELECT 1 FROM import_msgs WHERE import_id=? AND sender=? LIMIT 1", params![id, owner], |r| r.get(0))
        .optional())?;
    if theirs.is_none() {
        return Err("say which of the names in the chat is you, exactly as it is written there".to_string());
    }
    if !imp.certain {
        let Some(order @ ("dmy" | "mdy")) = order else {
            return Err("the dates fit both day-first and month-first: which is it (dmy or mdy)?".to_string());
        };
        let stamps: Vec<(i64, String)> = {
            let mut q = sql(conn.prepare("SELECT idx, raw_date FROM import_msgs WHERE import_id=?"))?;
            let got = sql(q.query_map([id], |r| Ok((r.get(0)?, r.get(1)?))))?;
            sql(got.collect())?
        };
        for (idx, stamp) in stamps {
            sql(conn.execute(
                "UPDATE import_msgs SET ts=? WHERE import_id=? AND idx=?",
                params![epoch(&stamp, order, zone), id, idx],
            ))?;
        }
        sql(conn.execute("UPDATE imports SET date_order=?, order_certain=1 WHERE id=?", params![order, id]))?;
    }
    sql(conn.execute(
        "UPDATE imports SET status='running', owner_name=?, error=NULL, updated=? WHERE id=?",
        params![owner, now, id],
    ))?;
    Ok(())
}

/// Pause, or drop with its staged lines.
pub fn set_status(store: &dyn Store, id: i64, status: &str, error: &str, now: f64) -> Result<(), String> {
    let conn = open_db(store)?;
    sql(conn.execute(
        "UPDATE imports SET status=?, error=?, updated=? WHERE id=? AND status NOT IN ('done','cancelled')",
        params![status, error, now, id],
    ))?;
    if status == "cancelled" {
        sql(conn.execute("DELETE FROM import_msgs WHERE import_id=?", [id]))?;
    }
    Ok(())
}

/// The next staged lines, oldest first, as (index, time, sender, text).
pub fn next_lines(store: &dyn Store, id: i64, from: i64, limit: usize) -> Result<Vec<(i64, Option<f64>, String, String)>, String> {
    let conn = open_db(store)?;
    let mut q = sql(conn.prepare(
        "SELECT idx, ts, sender, text FROM import_msgs WHERE import_id=? AND idx>=? ORDER BY idx LIMIT ?",
    ))?;
    let got = sql(q.query_map(params![id, from, limit as i64], |r| {
        Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?))
    }))?;
    sql(got.collect())
}

/// Move past the lines before `next`. True when the import is finished.
pub fn advance(store: &dyn Store, id: i64, next: i64, added: i64, now: f64) -> Result<bool, String> {
    let conn = open_db(store)?;
    sql(conn.execute(
        "INSERT OR IGNORE INTO import_seen(h) SELECT h FROM import_msgs WHERE import_id=? AND idx<? AND h IS NOT NULL",
        params![id, next],
    ))?;
    sql(conn.execute(
        "UPDATE imports SET cursor=?, facts=facts+?, updated=? WHERE id=?",
        params![next, added, now, id],
    ))?;
    let Some(imp) = row(&conn, &format!("WHERE id={id}"))? else {
        return Ok(true);
    };
    let finished = next >= imp.total;
    if finished {
        sql(conn.execute("UPDATE imports SET status='done', error=NULL WHERE id=?", [id]))?;
        sql(conn.execute("DELETE FROM import_msgs WHERE import_id=?", [id]))?;
    }
    Ok(finished)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn both_export_styles_parse_and_odd_lines_do_not_fail() {
        let text = "31/12/2025, 9:05 pm - Messages are end-to-end encrypted.\n\
                    31/12/2025, 9:05 pm - Asha: Happy new year\nand the same to all\n\
                    [01/01/2026, 00:10:05] Ravi: thanks\n\
                    01/01/2026, 00:11 - Ravi: <Media omitted>\n";
        let got = parse(text, "mdy", &Zone::utc());
        assert_eq!((got.order.as_str(), got.certain), ("dmy", true));
        assert_eq!((got.messages.len(), got.system, got.skipped), (2, 1, 1));
        assert_eq!(got.messages[0].text, "Happy new year\nand the same to all");
        assert_eq!(got.messages[0].ts, Some(1_767_215_100.0));
        assert_eq!(got.messages[1].ts, Some(1_767_226_205.0));
        assert!(!parse("1/2/26, 10:00 - A: hi", "dmy", &Zone::utc()).certain);
        assert!(parse("just some notes", "dmy", &Zone::utc()).messages.is_empty());
        assert_eq!(decode(&[0xff, 0xfe, b'h', 0, b'i', 0]), "hi");
    }
}
