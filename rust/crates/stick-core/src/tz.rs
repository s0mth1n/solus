//! Pure safe Rust RFC 8536 TZif (v1/v2/v3) + POSIX TZ rule timezone engine.
//!
//! Reads `/usr/share/zoneinfo/<name>` (or `$STICK_TZDIR/<name>`) once and caches
//! the parsed zone in memory. Zero external crates and zero `unsafe`.
//!
//! Matches Stick's rule from `backend/stick/dates.py`: an empty zone uses the
//! system zone (or UTC), while a non-empty unknown zone returns an error instead
//! of silently shifting the owner's day.

use crate::dates::{civil_from_days, days_from_civil, days_in_month, weekday_sun0};
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::sync::{Mutex, OnceLock};
use thiserror::Error;

const DAY_SHORT: [&str; 7] = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const DAY_LONG: [&str; 7] = [
    "Sunday",
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
];
const MON_SHORT: [&str; 12] = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
];
const MON_LONG: [&str; 12] = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
];

#[derive(Debug, Error, Clone, PartialEq, Eq)]
pub enum TzError {
    #[error("invalid timezone name: {0}")]
    InvalidName(String),
    #[error("unknown timezone: {0}")]
    UnknownZone(String),
    #[error("corrupt tzif file for timezone: {0}")]
    CorruptTzif(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LocalDateTime {
    pub year: i64,
    pub month: u32,
    pub day: u32,
    pub hour: u32,
    pub minute: u32,
    pub second: u32,
    pub weekday_sun0: u32,
    pub offset_secs: i32,
    pub is_dst: bool,
    pub abbr: String,
}

#[derive(Debug, Clone)]
struct TtInfo {
    utoff: i32,
    is_dst: bool,
    abbr: String,
}

#[derive(Debug, Clone)]
enum PosixDateRule {
    /// `J<1..=365>`: day of year ignoring Feb 29.
    JulianNoLeap(u32),
    /// `<0..=365>`: zero-based day of year counting Feb 29.
    ZeroBased(u32),
    /// `M<month 1..=12>.<week 1..=5>.<dow 0..=6>` (`week == 5` means last).
    MonthWeekDay { month: u32, week: u32, dow: u32 },
}

#[derive(Debug, Clone)]
struct PosixTransition {
    rule: PosixDateRule,
    secs_of_day: i64,
}

#[derive(Debug, Clone)]
struct PosixRule {
    std_abbr: String,
    std_off: i32,
    dst: Option<(String, i32, PosixTransition, PosixTransition)>,
}

impl PosixRule {
    fn eval(&self, unix_secs: i64) -> (i32, bool, String) {
        let Some((ref dst_abbr, dst_off, ref start, ref end)) = self.dst else {
            return (self.std_off, false, self.std_abbr.clone());
        };
        let year = civil_from_days(unix_secs.div_euclid(86_400)).0;
        let s_ts = transition_unix(year, start, self.std_off);
        let e_ts = transition_unix(year, end, dst_off);
        let in_dst = if s_ts <= e_ts {
            unix_secs >= s_ts && unix_secs < e_ts
        } else {
            // Southern hemisphere DST wraps across New Year.
            unix_secs >= s_ts || unix_secs < e_ts
        };
        if in_dst {
            (dst_off, true, dst_abbr.clone())
        } else {
            (self.std_off, false, self.std_abbr.clone())
        }
    }
}

fn transition_unix(year: i64, tr: &PosixTransition, local_offset: i32) -> i64 {
    let day = match tr.rule {
        PosixDateRule::JulianNoLeap(j) => {
            let jan1 = days_from_civil(year, 1, 1);
            let leap = crate::dates::is_leap_year(year);
            let extra = if leap && j >= 60 { 1 } else { 0 };
            jan1 + (j as i64 - 1) + extra
        }
        PosixDateRule::ZeroBased(n) => days_from_civil(year, 1, 1) + n as i64,
        PosixDateRule::MonthWeekDay { month, week, dow } => {
            let first = days_from_civil(year, month, 1);
            let first_dow = weekday_sun0(year, month, 1);
            let delta = (dow as i64 - first_dow as i64).rem_euclid(7);
            let first_match = first + delta;
            if week == 5 {
                let dim = days_in_month(year, month) as i64;
                let last_day = first + dim - 1;
                let mut d = first_match;
                while d + 7 <= last_day {
                    d += 7;
                }
                d
            } else {
                first_match + (week.saturating_sub(1) as i64) * 7
            }
        }
    };
    day * 86_400 + tr.secs_of_day - (local_offset as i64)
}

#[derive(Debug, Clone)]
pub struct Zone {
    name: String,
    transitions: Vec<(i64, usize)>,
    ttinfos: Vec<TtInfo>,
    posix: Option<PosixRule>,
}

static ZONE_CACHE: OnceLock<Mutex<HashMap<String, Zone>>> = OnceLock::new();

impl Zone {
    pub fn utc() -> Self {
        Self::fixed(0, "UTC")
    }

    pub fn fixed(offset_secs: i32, abbr: &str) -> Self {
        Self {
            name: abbr.to_string(),
            transitions: Vec::new(),
            ttinfos: vec![TtInfo {
                utoff: offset_secs,
                is_dst: false,
                abbr: abbr.to_string(),
            }],
            posix: None,
        }
    }

    pub fn name(&self) -> &str {
        &self.name
    }

    /// Load an IANA timezone by name from `$STICK_TZDIR` or `/usr/share/zoneinfo`.
    pub fn load(name: &str) -> Result<Self, TzError> {
        let trimmed = name.trim();
        if trimmed.is_empty() {
            return Err(TzError::InvalidName(name.to_string()));
        }
        match trimmed {
            "UTC" | "Etc/UTC" | "Z" => return Ok(Self::fixed(0, "UTC")),
            "GMT" | "Etc/GMT" => return Ok(Self::fixed(0, "GMT")),
            _ => {}
        }
        // Accept a raw POSIX rule (e.g. "IST-5:30" or "EST5EDT,M3.2.0,M11.1.0")
        // before path validation since POSIX rules contain commas/dots, never slashes.
        if !trimmed.contains('/') && !trimmed.contains("..") && !trimmed.contains('\0') {
            if let Some(rule) = parse_posix_tz(trimmed) {
                let z = Self {
                    name: trimmed.to_string(),
                    transitions: Vec::new(),
                    ttinfos: vec![TtInfo {
                        utoff: rule.std_off,
                        is_dst: false,
                        abbr: rule.std_abbr.clone(),
                    }],
                    posix: Some(rule),
                };
                return Ok(z);
            }
        }
        validate_zone_name(trimmed)?;

        let cache = ZONE_CACHE.get_or_init(|| Mutex::new(HashMap::new()));
        if let Some(z) = cache.lock().unwrap_or_else(|e| e.into_inner()).get(trimmed) {
            return Ok(z.clone());
        }

        let tzdir = std::env::var("STICK_TZDIR")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .or_else(|| std::env::var("TZDIR").ok().filter(|s| !s.trim().is_empty()))
            .unwrap_or_else(|| {
                // NixOS keeps the database under /etc.
                if Path::new("/usr/share/zoneinfo").is_dir() {
                    "/usr/share/zoneinfo".to_string()
                } else {
                    "/etc/zoneinfo".to_string()
                }
            });
        let base = Path::new(&tzdir);
        let mut bytes = fs::read(base.join(trimmed)).ok();
        // Common India alias fallback when a minimal image only installs one name.
        if bytes.is_none() {
            if trimmed == "Asia/Calcutta" {
                bytes = fs::read(base.join("Asia/Kolkata")).ok();
            } else if trimmed == "Asia/Kolkata" {
                bytes = fs::read(base.join("Asia/Calcutta")).ok();
            }
        }
        let Some(data) = bytes else {
            return Err(TzError::UnknownZone(trimmed.to_string()));
        };

        let zone = parse_tzif(trimmed, &data)?;
        cache
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .insert(trimmed.to_string(), zone.clone());
        Ok(zone)
    }

    /// Resolve system local zone (`/etc/timezone`, `$TZ`, `/etc/localtime`),
    /// falling back to UTC if none is readable.
    pub fn system_or_utc() -> Self {
        if let Ok(tz_env) = std::env::var("TZ") {
            let trimmed = tz_env.trim().trim_start_matches(':');
            if !trimmed.is_empty() {
                if let Ok(z) = Self::load(trimmed) {
                    return z;
                }
            }
        }
        if let Ok(raw) = fs::read_to_string("/etc/timezone") {
            let name = raw.trim();
            if !name.is_empty() {
                if let Ok(z) = Self::load(name) {
                    return z;
                }
            }
        }
        if let Ok(bytes) = fs::read("/etc/localtime") {
            if let Ok(z) = parse_tzif("local", &bytes) {
                return z;
            }
        }
        Self::utc()
    }

    fn info_at(&self, unix_secs: i64) -> (i32, bool, String) {
        if let Some(last) = self.transitions.last() {
            if unix_secs >= last.0 {
                if let Some(ref rule) = self.posix {
                    return rule.eval(unix_secs);
                }
            }
        } else if let Some(ref rule) = self.posix {
            return rule.eval(unix_secs);
        }
        if self.transitions.is_empty() {
            if let Some(tt) = self.ttinfos.first() {
                return (tt.utoff, tt.is_dst, tt.abbr.clone());
            }
            return (0, false, "UTC".to_string());
        }
        let pos = self.transitions.partition_point(|(t, _)| *t <= unix_secs);
        let idx = if pos == 0 {
            // Before first transition: prefer first non-DST ttinfo per RFC 8536.
            self.ttinfos
                .iter()
                .position(|t| !t.is_dst)
                .unwrap_or(0)
        } else {
            self.transitions[pos - 1].1
        };
        if let Some(tt) = self.ttinfos.get(idx) {
            (tt.utoff, tt.is_dst, tt.abbr.clone())
        } else {
            (0, false, "UTC".to_string())
        }
    }

    pub fn offset_at(&self, unix_secs: i64) -> i32 {
        self.info_at(unix_secs).0
    }

    pub fn local_datetime(&self, unix: f64) -> LocalDateTime {
        let secs = if unix.is_finite() {
            unix.floor() as i64
        } else {
            0
        };
        let (offset_secs, is_dst, abbr) = self.info_at(secs);
        let local_secs = secs.saturating_add(offset_secs as i64);
        let days = local_secs.div_euclid(86_400);
        let sod = local_secs.rem_euclid(86_400);
        let (year, month, day) = civil_from_days(days);
        let weekday_sun0 = weekday_sun0(year, month, day);
        let hour = (sod / 3600) as u32;
        let minute = ((sod % 3600) / 60) as u32;
        let second = (sod % 60) as u32;
        LocalDateTime {
            year,
            month,
            day,
            hour,
            minute,
            second,
            weekday_sun0,
            offset_secs,
            is_dst,
            abbr,
        }
    }

    /// Convert a local wall time in this zone to Unix epoch seconds.
    pub fn to_unix(&self, year: i64, month: u32, day: u32, hour: u32, minute: u32, second: u32) -> f64 {
        let naive = days_from_civil(year, month, day) * 86_400
            + (hour as i64) * 3600
            + (minute as i64) * 60
            + (second as i64);
        let off1 = self.offset_at(naive) as i64;
        let guess = naive - off1;
        let off2 = self.offset_at(guess) as i64;
        (naive - off2) as f64
    }
}

fn validate_zone_name(name: &str) -> Result<(), TzError> {
    if name.starts_with('/') || name.contains('\0') {
        return Err(TzError::InvalidName(name.to_string()));
    }
    for part in name.split('/') {
        if part.is_empty() || part == "." || part == ".." {
            return Err(TzError::InvalidName(name.to_string()));
        }
        if !part
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'+'))
        {
            return Err(TzError::InvalidName(name.to_string()));
        }
    }
    Ok(())
}

/// Resolve an optional timezone name: `""` means system zone (or UTC), while
/// a non-empty unknown name returns `Err`.
pub fn resolve_zone(name: &str) -> Result<Zone, TzError> {
    let trimmed = name.trim();
    if trimmed.is_empty() {
        Ok(Zone::system_or_utc())
    } else {
        Zone::load(trimmed)
    }
}

/// Why the configured zone cannot be used, in the owner's words. Everything
/// falls back to UTC then, which puts every time he says hours off.
pub fn problem(name: &str) -> Option<String> {
    if name.trim().is_empty() || is_valid_zone(name) {
        return None;
    }
    let dir = std::env::var("STICK_TZDIR").unwrap_or_else(|_| "/usr/share/zoneinfo".into());
    let why = if Path::new(&dir).join("Europe").is_dir() {
        "that is not a zone name I know".to_string()
    } else {
        format!("this server has no time zone database in {dir}; install tzdata")
    };
    Some(format!(
        "I cannot use your time zone {name:?}: {why}. Until that is fixed I work in UTC, so times may be hours off."
    ))
}

pub fn is_valid_zone(name: &str) -> bool {
    Zone::load(name).is_ok()
}

pub fn hour_in(tz_name: &str, unix: f64) -> Result<u8, TzError> {
    let z = resolve_zone(tz_name)?;
    Ok(z.local_datetime(unix).hour as u8)
}

pub fn day_in(tz_name: &str, unix: f64) -> Result<String, TzError> {
    let z = resolve_zone(tz_name)?;
    let d = z.local_datetime(unix);
    Ok(format!("{:04}-{:02}-{:02}", d.year, d.month, d.day))
}

/// Calendar day `days_back` days before `unix` in the owner's timezone.
/// (`days_back = 1` is yesterday, `0` is today.)
pub fn day_offset(tz_name: &str, unix: f64, days_back: i64) -> Result<String, TzError> {
    let z = resolve_zone(tz_name)?;
    let d = z.local_datetime(unix);
    let target = days_from_civil(d.year, d.month, d.day) - days_back;
    let (y, m, day) = civil_from_days(target);
    Ok(format!("{y:04}-{m:02}-{day:02}"))
}

/// End of the owner's current local day (`23:59:59`).
pub fn end_of_day_unix(tz_name: &str, unix: f64) -> Result<f64, TzError> {
    let z = resolve_zone(tz_name)?;
    let d = z.local_datetime(unix);
    Ok(z.to_unix(d.year, d.month, d.day, 23, 59, 59))
}

/// Format `unix` in `tz_name` supporting `%Y %m %d %H %M %S %a %b %A %B %Z`.
pub fn fmt_in(tz_name: &str, unix: f64, fmt: &str) -> Result<String, TzError> {
    let z = resolve_zone(tz_name)?;
    let d = z.local_datetime(unix);
    Ok(format_ldt(&d, fmt))
}

pub fn format_ldt(d: &LocalDateTime, fmt: &str) -> String {
    let mut out = String::with_capacity(fmt.len() + 16);
    let mut chars = fmt.chars();
    while let Some(ch) = chars.next() {
        if ch != '%' {
            out.push(ch);
            continue;
        }
        match chars.next() {
            Some('Y') => out.push_str(&format!("{:04}", d.year)),
            Some('m') => out.push_str(&format!("{:02}", d.month)),
            Some('d') => out.push_str(&format!("{:02}", d.day)),
            Some('H') => out.push_str(&format!("{:02}", d.hour)),
            Some('M') => out.push_str(&format!("{:02}", d.minute)),
            Some('S') => out.push_str(&format!("{:02}", d.second)),
            Some('a') => out.push_str(DAY_SHORT[d.weekday_sun0 as usize % 7]),
            Some('A') => out.push_str(DAY_LONG[d.weekday_sun0 as usize % 7]),
            Some('b') => out.push_str(MON_SHORT[(d.month.clamp(1, 12) - 1) as usize]),
            Some('B') => out.push_str(MON_LONG[(d.month.clamp(1, 12) - 1) as usize]),
            Some('Z') => out.push_str(&d.abbr),
            Some('%') => out.push('%'),
            Some(other) => {
                out.push('%');
                out.push(other);
            }
            None => out.push('%'),
        }
    }
    out
}

/// Next UTC midnight strictly after `unix`.
pub fn utc_midnight_after(unix: f64) -> f64 {
    let days = (unix.floor() as i64).div_euclid(86_400) + 1;
    (days * 86_400) as f64
}

fn read_u32_be(data: &[u8], off: usize) -> Option<u32> {
    let slice: [u8; 4] = data.get(off..off + 4)?.try_into().ok()?;
    Some(u32::from_be_bytes(slice))
}

fn read_i32_be(data: &[u8], off: usize) -> Option<i32> {
    let slice: [u8; 4] = data.get(off..off + 4)?.try_into().ok()?;
    Some(i32::from_be_bytes(slice))
}

fn read_i64_be(data: &[u8], off: usize) -> Option<i64> {
    let slice: [u8; 8] = data.get(off..off + 8)?.try_into().ok()?;
    Some(i64::from_be_bytes(slice))
}

struct Header {
    version: u8,
    ttisutcnt: usize,
    ttisstdcnt: usize,
    leapcnt: usize,
    timecnt: usize,
    typecnt: usize,
    charcnt: usize,
}

fn parse_header(data: &[u8], off: usize) -> Option<Header> {
    if data.get(off..off + 4)? != b"TZif" {
        return None;
    }
    let version = *data.get(off + 4)?;
    Some(Header {
        version,
        ttisutcnt: read_u32_be(data, off + 20)? as usize,
        ttisstdcnt: read_u32_be(data, off + 24)? as usize,
        leapcnt: read_u32_be(data, off + 28)? as usize,
        timecnt: read_u32_be(data, off + 32)? as usize,
        typecnt: read_u32_be(data, off + 36)? as usize,
        charcnt: read_u32_be(data, off + 40)? as usize,
    })
}

fn parse_tzif(name: &str, data: &[u8]) -> Result<Zone, TzError> {
    let err = || TzError::CorruptTzif(name.to_string());
    let h1 = parse_header(data, 0).ok_or_else(err)?;
    let v1_body = h1
        .timecnt
        .checked_mul(5)
        .and_then(|v| v.checked_add(h1.typecnt.checked_mul(6)?))
        .and_then(|v| v.checked_add(h1.charcnt))
        .and_then(|v| v.checked_add(h1.leapcnt.checked_mul(8)?))
        .and_then(|v| v.checked_add(h1.ttisstdcnt))
        .and_then(|v| v.checked_add(h1.ttisutcnt))
        .ok_or_else(err)?;

    let (h, body_start, time_size, leap_size) = if h1.version >= b'2' {
        let off2 = 44usize.checked_add(v1_body).ok_or_else(err)?;
        let h2 = parse_header(data, off2).ok_or_else(err)?;
        (h2, off2 + 44, 8usize, 12usize)
    } else {
        (h1, 44usize, 4usize, 8usize)
    };

    let mut cur = body_start;
    let mut times = Vec::with_capacity(h.timecnt);
    for _ in 0..h.timecnt {
        let t = if time_size == 8 {
            read_i64_be(data, cur).ok_or_else(err)?
        } else {
            read_i32_be(data, cur).ok_or_else(err)? as i64
        };
        times.push(t);
        cur += time_size;
    }

    let type_indices = data.get(cur..cur + h.timecnt).ok_or_else(err)?;
    cur += h.timecnt;

    let raw_tt_start = cur;
    cur = cur.checked_add(h.typecnt.checked_mul(6).ok_or_else(err)?).ok_or_else(err)?;
    let abbrs = data.get(cur..cur + h.charcnt).ok_or_else(err)?;
    cur += h.charcnt;

    let mut ttinfos = Vec::with_capacity(h.typecnt);
    for i in 0..h.typecnt {
        let off = raw_tt_start + i * 6;
        let utoff = read_i32_be(data, off).ok_or_else(err)?;
        let is_dst = *data.get(off + 4).ok_or_else(err)? != 0;
        let abbr_idx = *data.get(off + 5).ok_or_else(err)? as usize;
        let abbr = abbrs
            .get(abbr_idx..)
            .map(|slice| {
                let end = slice.iter().position(|&b| b == 0).unwrap_or(slice.len());
                String::from_utf8_lossy(&slice[..end]).to_string()
            })
            .unwrap_or_default();
        ttinfos.push(TtInfo {
            utoff,
            is_dst,
            abbr,
        });
    }

    cur = cur
        .checked_add(h.leapcnt.checked_mul(leap_size).ok_or_else(err)?)
        .and_then(|v| v.checked_add(h.ttisstdcnt))
        .and_then(|v| v.checked_add(h.ttisutcnt))
        .ok_or_else(err)?;

    let posix = if time_size == 8 && cur < data.len() {
        let tail = String::from_utf8_lossy(&data[cur..]);
        let line = tail.trim();
        if line.is_empty() {
            None
        } else {
            parse_posix_tz(line)
        }
    } else {
        None
    };

    let transitions: Vec<(i64, usize)> = times
        .into_iter()
        .zip(type_indices.iter().map(|&b| b as usize))
        .collect();

    Ok(Zone {
        name: name.to_string(),
        transitions,
        ttinfos,
        posix,
    })
}

fn parse_posix_tz(s: &str) -> Option<PosixRule> {
    let mut rest = s.trim();
    let (std_abbr, r1) = parse_posix_abbr(rest)?;
    let (std_west, r2) = parse_posix_offset(r1)?;
    // POSIX offsets are west-of-UTC; invert to ISO east-positive UTC offset.
    let std_off = -std_west;
    rest = r2;
    if rest.is_empty() {
        return Some(PosixRule {
            std_abbr,
            std_off,
            dst: None,
        });
    }
    let (dst_abbr, r3) = parse_posix_abbr(rest)?;
    let (dst_off, r4) = if r3.starts_with(',') || r3.is_empty() {
        (std_off + 3600, r3)
    } else {
        let (dw, rem) = parse_posix_offset(r3)?;
        (-dw, rem)
    };
    let dst_rules = r4.strip_prefix(',')?;
    let (start_s, end_s) = dst_rules.split_once(',')?;
    let start = parse_posix_transition(start_s)?;
    let end = parse_posix_transition(end_s)?;
    Some(PosixRule {
        std_abbr,
        std_off,
        dst: Some((dst_abbr, dst_off, start, end)),
    })
}

fn parse_posix_abbr(s: &str) -> Option<(String, &str)> {
    if let Some(after) = s.strip_prefix('<') {
        let end = after.find('>')?;
        return Some((after[..end].to_string(), &after[end + 1..]));
    }
    let len = s.bytes().take_while(|b| b.is_ascii_alphabetic()).count();
    if len == 0 {
        return None;
    }
    Some((s[..len].to_string(), &s[len..]))
}

fn parse_posix_offset(s: &str) -> Option<(i32, &str)> {
    let (sign, rest) = if let Some(r) = s.strip_prefix('-') {
        (-1i32, r)
    } else if let Some(r) = s.strip_prefix('+') {
        (1i32, r)
    } else {
        (1i32, s)
    };
    let (hh, r1) = take_uint(rest)?;
    let (mm, r2) = if let Some(r) = r1.strip_prefix(':') {
        take_uint(r)?
    } else {
        (0, r1)
    };
    let (ss, r3) = if let Some(r) = r2.strip_prefix(':') {
        take_uint(r)?
    } else {
        (0, r2)
    };
    if hh > 167 || mm > 59 || ss > 59 {
        return None;
    }
    let total = (hh as i32) * 3600 + (mm as i32) * 60 + (ss as i32);
    Some((sign * total, r3))
}

fn parse_posix_transition(s: &str) -> Option<PosixTransition> {
    let (date_s, time_s) = match s.split_once('/') {
        Some((d, t)) => (d, Some(t)),
        None => (s, None),
    };
    let rule = if let Some(r) = date_s.strip_prefix('M') {
        let mut it = r.split('.');
        let month: u32 = it.next()?.parse().ok()?;
        let week: u32 = it.next()?.parse().ok()?;
        let dow: u32 = it.next()?.parse().ok()?;
        if !(1..=12).contains(&month) || !(1..=5).contains(&week) || dow > 6 {
            return None;
        }
        PosixDateRule::MonthWeekDay { month, week, dow }
    } else if let Some(r) = date_s.strip_prefix('J') {
        let j: u32 = r.parse().ok()?;
        if !(1..=365).contains(&j) {
            return None;
        }
        PosixDateRule::JulianNoLeap(j)
    } else {
        let n: u32 = date_s.parse().ok()?;
        if n > 365 {
            return None;
        }
        PosixDateRule::ZeroBased(n)
    };
    let secs_of_day = match time_s {
        None => 2 * 3600,
        Some(t) => {
            let (off, rem) = parse_posix_offset(t)?;
            if !rem.is_empty() {
                return None;
            }
            off as i64
        }
    };
    Some(PosixTransition { rule, secs_of_day })
}

fn take_uint(s: &str) -> Option<(u32, &str)> {
    let len = s.bytes().take_while(|b| b.is_ascii_digit()).count();
    if len == 0 {
        return None;
    }
    let val: u32 = s[..len].parse().ok()?;
    Some((val, &s[len..]))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_zone_that_cannot_be_used_is_named_to_him() {
        assert_eq!(problem("UTC"), None);
        assert_eq!(problem(""), None);
        let line = problem("Asia/Atlantis").expect("unknown zone");
        assert!(line.contains("Asia/Atlantis") && line.contains("UTC"), "{line}");
    }

    #[test]
    fn posix_rule_inverts_sign_and_handles_dst() {
        // IST-5:30 => +05:30 east of UTC (+19800s).
        let ist = parse_posix_tz("IST-5:30").unwrap();
        assert_eq!(ist.eval(1_766_000_000).0, 19_800);

        // US Eastern DST in 2026: starts Sun 2026-03-08 02:00 EST (07:00 UTC),
        // ends Sun 2026-11-01 02:00 EDT (06:00 UTC).
        let est = parse_posix_tz("EST5EDT,M3.2.0,M11.1.0").unwrap();
        let z = Zone {
            name: "EST5EDT".to_string(),
            transitions: Vec::new(),
            ttinfos: vec![],
            posix: Some(est),
        };
        let winter = z.to_unix(2026, 1, 15, 12, 0, 0) as i64;
        assert_eq!(z.offset_at(winter), -18_000);
        let summer = z.to_unix(2026, 7, 15, 12, 0, 0) as i64;
        assert_eq!(z.offset_at(summer), -14_400);
        let before_spring = days_from_civil(2026, 3, 8) * 86_400 + 6 * 3600 + 59 * 60;
        let at_spring = days_from_civil(2026, 3, 8) * 86_400 + 7 * 3600;
        assert_eq!(z.offset_at(before_spring), -18_000);
        assert_eq!(z.offset_at(at_spring), -14_400);
    }

    #[test]
    fn rejects_invalid_and_unknown_zones_and_formats_ist() {
        assert!(Zone::load("../etc/passwd").is_err());
        assert!(Zone::load("Mars/Olympus_Mons").is_err());
        assert_eq!(day_offset("UTC", 1_766_620_800.0, 1).unwrap(), "2025-12-24");
        assert_eq!(hour_in("IST-5:30", 0.0).unwrap(), 5);
        assert_eq!(fmt_in("UTC", 0.0, "%Y-%m-%d %H:%M %Z").unwrap(), "1970-01-01 00:00 UTC");
        // Verify /usr/share/zoneinfo works if installed on this host.
        if Path::new("/usr/share/zoneinfo/Asia/Kolkata").exists() {
            let kol = Zone::load("Asia/Kolkata").unwrap();
            assert_eq!(kol.offset_at(1_766_000_000), 19_800);
            assert!(is_valid_zone("Asia/Calcutta"));
        }
    }
}
