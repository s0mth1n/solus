//! Receipt parsing, exact decimal arithmetic (zero `f64` drift), total
//! checking, EU/US decimal detection, deduplication, and CSV sheet export.
//! Mirrors `backend/stick/receipt.py`.

use crate::zip_pure::write_bytes_atomic;
use std::collections::HashMap;
use std::fmt;
use std::path::Path;

/// Exact fixed-point decimal (`num / 10^scale`), avoiding floating-point rounding drift.
#[derive(Debug, Clone, Copy)]
pub struct Dec {
    pub num: i128,
    pub scale: u32,
}

impl Dec {
    pub fn zero() -> Self {
        Self { num: 0, scale: 0 }
    }

    pub fn normalized(mut self) -> Self {
        if self.num == 0 {
            return Self::zero();
        }
        while self.scale > 0 && self.num % 10 == 0 {
            self.num /= 10;
            self.scale -= 1;
        }
        self
    }

    pub fn add(self, other: Self) -> Self {
        let target = self.scale.max(other.scale);
        let a = self.num.saturating_mul(10i128.saturating_pow(target - self.scale));
        let b = other.num.saturating_mul(10i128.saturating_pow(target - other.scale));
        Self {
            num: a.saturating_add(b),
            scale: target,
        }
        .normalized()
    }

    pub fn abs_diff(self, other: Self) -> Self {
        let target = self.scale.max(other.scale);
        let a = self.num.saturating_mul(10i128.saturating_pow(target - self.scale));
        let b = other.num.saturating_mul(10i128.saturating_pow(target - other.scale));
        Self {
            num: a.saturating_sub(b).abs(),
            scale: target,
        }
        .normalized()
    }

    pub fn parse(raw: &str) -> Option<Self> {
        let stripped = raw
            .trim()
            .replace('\u{00a0}', "")
            .replace('\u{202f}', "")
            .replace(' ', "");
        if stripped.is_empty() {
            return None;
        }
        let (neg, body) = if let Some(r) = stripped.strip_prefix('-') {
            (true, r)
        } else if let Some(r) = stripped.strip_prefix('+') {
            (false, r)
        } else {
            (false, stripped.as_str())
        };
        let norm = if body.contains(',') && body.contains('.') {
            let lc = body.rfind(',').unwrap();
            let ld = body.rfind('.').unwrap();
            if lc > ld {
                // European: 1.234,56
                body.replace('.', "").replace(',', ".")
            } else {
                // US/IN: 1,234.56
                body.replace(',', "")
            }
        } else if body.contains(',') {
            let parts: Vec<&str> = body.split(',').collect();
            if parts.len() == 2 && parts[1].len() <= 2 {
                format!("{}.{}", parts[0], parts[1])
            } else {
                parts.join("")
            }
        } else {
            body.to_string()
        };
        let (ip, fp) = match norm.split_once('.') {
            Some((a, b)) => (a, b),
            None => (norm.as_str(), ""),
        };
        if (ip.is_empty() && fp.is_empty())
            || !ip.chars().all(|c| c.is_ascii_digit())
            || !fp.chars().all(|c| c.is_ascii_digit())
        {
            return None;
        }
        let mut num = format!("{ip}{fp}").parse::<i128>().ok()?;
        if neg {
            num = -num;
        }
        Some(Self {
            num,
            scale: fp.len() as u32,
        }
        .normalized())
    }

    pub fn to_fixed_2(self) -> String {
        let neg = self.num < 0;
        let abs = self.num.unsigned_abs();
        let scaled = if self.scale < 2 {
            abs.saturating_mul(10u128.saturating_pow(2 - self.scale))
        } else if self.scale > 2 {
            let div = 10u128.saturating_pow(self.scale - 2);
            (abs + div / 2) / div
        } else {
            abs
        };
        let whole = scaled / 100;
        let frac = scaled % 100;
        if neg {
            format!("-{whole}.{frac:02}")
        } else {
            format!("{whole}.{frac:02}")
        }
    }
}

impl PartialEq for Dec {
    fn eq(&self, other: &Self) -> bool {
        let a = self.normalized();
        let b = other.normalized();
        a.num == b.num && a.scale == b.scale
    }
}

impl Eq for Dec {}

impl fmt::Display for Dec {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let n = self.normalized();
        if n.scale == 0 {
            write!(f, "{}", n.num)
        } else {
            let neg = n.num < 0;
            let div = 10i128.pow(n.scale);
            let abs = n.num.abs();
            if neg {
                write!(f, "-{}.{:0width$}", abs / div, abs % div, width = n.scale as usize)
            } else {
                write!(f, "{}.{:0width$}", abs / div, abs % div, width = n.scale as usize)
            }
        }
    }
}

pub fn currency_code(text: &str) -> Option<&'static str> {
    let low = text.to_ascii_lowercase();
    if text.contains('₹') || low.contains("rs.") || low.contains("inr") || low.contains("rupee") {
        Some("INR")
    } else if text.contains('$') || low.contains("usd") || low.contains("dollar") {
        Some("USD")
    } else if text.contains('€') || low.contains("eur") || low.contains("euro") {
        Some("EUR")
    } else if text.contains('£') || low.contains("gbp") || low.contains("pound") {
        Some("GBP")
    } else {
        None
    }
}

/// Detect EU (`','`) vs US (`'.'`) decimal style from sample money strings.
pub fn decimal_style(samples: &[&str]) -> char {
    let mut eu = 0usize;
    let mut us = 0usize;
    for s in samples {
        if let (Some(c), Some(d)) = (s.rfind(','), s.rfind('.')) {
            if c > d {
                eu += 1;
            } else {
                us += 1;
            }
        } else if let Some(c) = s.rfind(',') {
            let frac = &s[c + 1..];
            if frac.len() == 2 && frac.chars().all(|ch| ch.is_ascii_digit()) {
                eu += 1;
            }
        } else if let Some(d) = s.rfind('.') {
            let frac = &s[d + 1..];
            if frac.len() == 2 && frac.chars().all(|ch| ch.is_ascii_digit()) {
                us += 1;
            }
        }
    }
    if eu > us { ',' } else { '.' }
}

/// Strip currency symbols/prefixes (`Rs.`, `₹`, `$`, `€`, `£`, `INR`, `USD`, `EUR`, `GBP`) and parse exact decimal.
pub fn money_of(raw: &str) -> Option<Dec> {
    let mut s = raw.trim().to_string();
    for tok in ["₹", "$", "€", "£", "Rs.", "rs.", "RS.", "INR", "inr", "USD", "usd", "EUR", "eur", "GBP", "gbp", "Rs", "rs"] {
        s = s.replace(tok, "");
    }
    Dec::parse(s.trim())
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReceiptItem {
    pub name: String,
    pub amount: Dec,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Receipt {
    pub shop: String,
    pub date: String,
    pub currency: String,
    pub items: Vec<ReceiptItem>,
    pub tax: Option<Dec>,
    pub total: Option<Dec>,
}

pub fn parse(text: &str) -> Receipt {
    let mut shop = String::new();
    let mut date = String::new();
    let mut currency = String::new();
    let mut items = Vec::new();
    let mut tax = None;
    let mut total = None;

    for raw in text.lines() {
        let ln = raw.trim();
        if ln.is_empty() {
            continue;
        }
        if currency.is_empty() {
            if let Some(c) = currency_code(ln) {
                currency = c.to_string();
            }
        }
        let low = ln.to_ascii_lowercase();
        if let Some((k, v)) = ln.split_once(':') {
            let kl = k.trim().to_ascii_lowercase();
            let vt = v.trim();
            if kl == "shop" || kl == "merchant" || kl == "store" || kl == "vendor" {
                shop = vt.to_string();
                continue;
            }
            if kl == "date" {
                date = vt.to_string();
                continue;
            }
            if kl == "tax" || kl == "gst" || kl == "vat" {
                tax = money_of(vt);
                continue;
            }
            if kl == "total" || kl == "grand total" || kl == "amount due" {
                total = money_of(vt);
                continue;
            }
        }
        if shop.is_empty() && !low.starts_with("date") && money_of(ln).is_none() {
            shop = ln.to_string();
            continue;
        }
        if date.is_empty() && low.contains("202") {
            if let Some(tok) = ln.split_whitespace().find(|t| t.len() >= 8 && t.chars().any(|c| c == '-' || c == '/')) {
                date = tok.to_string();
            }
        }
        // Parse item line: "<name> <amount>"
        if let Some(last_sp) = ln.rfind(|c: char| c.is_whitespace() || c == '\t') {
            let amt_str = ln[last_sp..].trim();
            let name = ln[..last_sp].trim().trim_end_matches(':').trim();
            if !name.is_empty() {
                if let Some(val) = money_of(amt_str) {
                    let nl = name.to_ascii_lowercase();
                    if nl == "total" || nl == "grand total" || nl == "net total" {
                        total = Some(val);
                    } else if nl == "tax" || nl == "gst" || nl == "vat" {
                        tax = Some(val);
                    } else if nl != "subtotal" && nl != "sub-total" {
                        items.push(ReceiptItem {
                            name: name.to_string(),
                            amount: val,
                        });
                    }
                }
            }
        }
    }

    Receipt {
        shop,
        date,
        currency,
        items,
        tax,
        total,
    }
}

/// Check whether line items (+ optional tax) sum to `total` (`"yes"`, `"no"`, `"cannot"`).
pub fn check(r: &Receipt) -> (&'static str, Dec) {
    let mut sum = Dec::zero();
    for it in &r.items {
        sum = sum.add(it.amount);
    }
    if let Some(t) = r.tax {
        sum = sum.add(t);
    }
    let Some(tot) = r.total else {
        return ("cannot", sum);
    };
    if r.items.is_empty() {
        return ("cannot", sum);
    }
    let diff = sum.abs_diff(tot);
    // Allow 0.01 rounding tolerance.
    let one_cent = Dec { num: 1, scale: 2 };
    let d_target = diff.scale.max(one_cent.scale);
    let diff_scaled = diff.num.saturating_mul(10i128.saturating_pow(d_target - diff.scale));
    let tol_scaled = one_cent.num.saturating_mul(10i128.saturating_pow(d_target - one_cent.scale));
    if diff_scaled <= tol_scaled {
        ("yes", sum)
    } else {
        ("no", sum)
    }
}

pub fn category_of(shop: &str) -> &'static str {
    let low = shop.to_ascii_lowercase();
    if ["cafe", "coffee", "restaurant", "pizza", "bakery", "swiggy", "zomato", "diner"]
        .iter()
        .any(|w| low.contains(w))
    {
        "food"
    } else if ["uber", "ola", "lyft", "metro", "rail", "air", "fuel", "petrol", "shell"]
        .iter()
        .any(|w| low.contains(w))
    {
        "travel"
    } else if ["pharmacy", "clinic", "hospital", "med"]
        .iter()
        .any(|w| low.contains(w))
    {
        "health"
    } else if ["mart", "grocery", "supermarket", "bigbasket", "blinkit", "fresh"]
        .iter()
        .any(|w| low.contains(w))
    {
        "groceries"
    } else {
        "other"
    }
}

pub fn fingerprint(r: &Receipt) -> String {
    let tot = r.total.map(|d| d.to_fixed_2()).unwrap_or_default();
    format!(
        "{}|{}|{}",
        r.shop.trim().to_ascii_lowercase(),
        r.date.trim(),
        tot
    )
}

/// Merge receipts, dropping exact duplicates and flagging same-shop-same-day overlaps.
pub fn merge_rows(rows: Vec<Receipt>) -> (Vec<Receipt>, Vec<String>) {
    let mut seen_fp = HashMap::new();
    let mut by_shop_day: HashMap<(String, String), usize> = HashMap::new();
    let mut kept = Vec::new();
    let mut warnings = Vec::new();
    for r in rows {
        let fp = fingerprint(&r);
        if seen_fp.contains_key(&fp) {
            warnings.push(format!("dropped duplicate receipt for {} ({})", r.shop, r.date));
            continue;
        }
        seen_fp.insert(fp, true);
        let key = (r.shop.trim().to_ascii_lowercase(), r.date.trim().to_string());
        if !key.0.is_empty() && !key.1.is_empty() {
            if let Some(prev) = by_shop_day.get(&key) {
                warnings.push(format!(
                    "note: {} appears more than once on {} (row {})",
                    r.shop,
                    r.date,
                    prev + 1
                ));
            } else {
                by_shop_day.insert(key, kept.len());
            }
        }
        kept.push(r);
    }
    (kept, warnings)
}

pub fn report(r: &Receipt) -> String {
    let (status, sum) = check(r);
    let cur = if r.currency.is_empty() { "" } else { r.currency.as_str() };
    let tot_s = r
        .total
        .map(|d| format!("{cur} {}", d.to_fixed_2()).trim().to_string())
        .unwrap_or_else(|| "missing".to_string());
    format!(
        "{} ({}): {} item(s), sum={}, total={}, adds_up={status}",
        if r.shop.is_empty() { "Receipt" } else { &r.shop },
        if r.date.is_empty() { "no date" } else { &r.date },
        r.items.len(),
        sum.to_fixed_2(),
        tot_s
    )
}

fn csv_escape(s: &str) -> String {
    if s.contains([',', '"', '\n', '\r']) {
        format!("\"{}\"", s.replace('"', "\"\""))
    } else {
        s.to_string()
    }
}

pub fn write_sheet(rows: &[Receipt], path: &Path) -> Result<String, String> {
    let mut csv = String::from("date,shop,category,currency,total,adds_up\n");
    let mut grand = Dec::zero();
    for r in rows {
        let (ok, _) = check(r);
        let tot = r.total.unwrap_or_else(Dec::zero);
        grand = grand.add(tot);
        csv.push_str(&format!(
            "{},{},{},{},{},{ok}\n",
            csv_escape(&r.date),
            csv_escape(&r.shop),
            category_of(&r.shop),
            csv_escape(&r.currency),
            tot.to_fixed_2()
        ));
    }
    write_bytes_atomic(path, csv.as_bytes())?;
    Ok(format!("{} receipt(s), total {}", rows.len(), grand.to_fixed_2()))
}
