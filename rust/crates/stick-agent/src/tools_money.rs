//! Group 4 money and plans tools:
//! `expense_sheet`, `expense_total`, `receipt_currency`, `commitment`,
//! `constraint`, `plan_update`, `recipe_save`, `recipe_run`, `recipe_list`.

#![deny(unsafe_code)]

use crate::tools::record_produced_file;
use crate::tools_approval::{clip_str, is_worker_ctx, looks_secret, str_arg};
use crate::tools_files::resolve_tool_path;
use async_trait::async_trait;
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};
use stick_core::clock::Clock;
use stick_core::{
    tz, AccessMode, ChatRequest, Message, Provider, Store, Tool, ToolContext, ToolError,
    ToolOutput, ToolSpec,
};
use stick_integrations::base64::encode as b64_encode;
use stick_media::docread;
use stick_media::receipt::{self, Dec};
use crate::tools_approval::wrap_untrusted;
use stick_media::zip_pure::write_bytes_atomic;
use stick_safety::deny;

const RECIPES_KV: &str = "recipes:registry";
const RECIPE_RUNS_KV: &str = "recipes:runs";
const FAILURE_PREFIXES: &[&str] = &[
    "error",
    "refused",
    "denied",
    "not scheduled",
    "superseded",
    "not searched",
    "blocked",
];

const RECEIPT_VISION_PROMPT: &str = "Transcribe this receipt or invoice verbatim, one line each.\nOutput only:\nShop: <vendor>\nDate: <YYYY-MM-DD or printed date>\nCurrency: <3-letter ISO code if printed, else blank>\n<item name> <amount>\nTax: <amount if printed>\nTotal: <amount>\nDo NOT guess any figure you cannot read clearly; write '?' instead.";

/// Runner hook so `recipe_run` executes steps through the live `ToolRegistry`
/// (preserving deny/egress checks) without circular module dependencies.
#[async_trait]
pub(crate) trait ToolRunner: Send + Sync {
    async fn run_tool(
        &self,
        name: &str,
        args: Value,
        ctx: &ToolContext,
    ) -> Result<ToolOutput, ToolError>;
}

// ---------------- shared expense CSV helpers ----------------

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct ExpenseRow {
    date: String,
    vendor: String,
    amount: String,
    currency: String,
    currency_source: String,
    category: String,
    status: String,
    note: String,
}

fn vendor_key(vendor: &str) -> String {
    vendor
        .to_ascii_lowercase()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == ' ')
        .collect::<String>()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

fn sheet_filename(args: &Value) -> String {
    let raw = {
        let n = str_arg(args, "name");
        if !n.is_empty() { n } else { str_arg(args, "sheet") }
    };
    if raw.is_empty() {
        return "expenses.csv".to_string();
    }
    let clean: String = raw
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
        .collect();
    if clean.is_empty() {
        "expenses.csv".to_string()
    } else if clean.to_ascii_lowercase().ends_with(".csv") {
        clean
    } else {
        format!("{clean}.csv")
    }
}

fn csv_escape(s: &str) -> String {
    if s.contains([',', '"', '\n', '\r']) {
        format!("\"{}\"", s.replace('"', "\"\""))
    } else {
        s.to_string()
    }
}

fn parse_csv_line(line: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut in_quotes = false;
    let mut chars = line.chars().peekable();
    while let Some(ch) = chars.next() {
        if in_quotes {
            if ch == '"' {
                if chars.peek() == Some(&'"') {
                    chars.next();
                    cur.push('"');
                } else {
                    in_quotes = false;
                }
            } else {
                cur.push(ch);
            }
        } else if ch == '"' {
            in_quotes = true;
        } else if ch == ',' {
            out.push(std::mem::take(&mut cur));
        } else {
            cur.push(ch);
        }
    }
    out.push(cur);
    out
}

fn load_expense_csv(path: &Path) -> Result<Vec<ExpenseRow>, String> {
    let text = fs::read_to_string(path).map_err(|e| format!("could not read {}: {e}", path.display()))?;
    let mut lines = text.lines().filter(|l| !l.trim().is_empty());
    let Some(hdr_line) = lines.next() else {
        return Ok(Vec::new());
    };
    let hdr: Vec<String> = parse_csv_line(hdr_line)
        .into_iter()
        .map(|h| h.trim().to_ascii_lowercase())
        .collect();
    let col = |names: &[&str]| -> Option<usize> {
        hdr.iter().position(|h| names.contains(&h.as_str()))
    };
    let i_date = col(&["date"]);
    let i_vendor = col(&["vendor", "shop", "merchant"]);
    let i_amount = col(&["amount", "total"]);
    let i_currency = col(&["currency"]);
    let i_csrc = col(&["currency_source"]);
    let i_cat = col(&["category"]);
    let i_status = col(&["status", "adds_up"]);
    let i_note = col(&["note"]);

    let mut rows = Vec::new();
    for line in lines {
        let fields = parse_csv_line(line);
        let get = |idx: Option<usize>| -> String {
            idx.and_then(|i| fields.get(i)).map(|s| s.trim().to_string()).unwrap_or_default()
        };
        let raw_status = get(i_status);
        let status = match raw_status.to_ascii_lowercase().as_str() {
            "yes" | "ok" => "ok".to_string(),
            "no" | "cannot" => "check".to_string(),
            "" => "ok".to_string(),
            other => other.to_string(),
        };
        let cur = get(i_currency).to_ascii_uppercase();
        let csrc = {
            let s = get(i_csrc);
            if !s.is_empty() {
                s
            } else if !cur.is_empty() {
                "printed".to_string()
            } else {
                String::new()
            }
        };
        rows.push(ExpenseRow {
            date: get(i_date),
            vendor: get(i_vendor),
            amount: get(i_amount),
            currency: cur,
            currency_source: csrc,
            category: {
                let c = get(i_cat);
                if c.is_empty() { "other".to_string() } else { c }
            },
            status,
            note: get(i_note),
        });
    }
    Ok(rows)
}

fn save_expense_csv(path: &Path, rows: &[ExpenseRow]) -> Result<(), String> {
    let mut csv = String::from("date,vendor,amount,currency,currency_source,category,status,note\n");
    for r in rows {
        csv.push_str(&format!(
            "{},{},{},{},{},{},{},{}\n",
            csv_escape(&r.date),
            csv_escape(&r.vendor),
            csv_escape(&r.amount),
            csv_escape(&r.currency),
            csv_escape(&r.currency_source),
            csv_escape(&r.category),
            csv_escape(&r.status),
            csv_escape(&r.note),
        ));
    }
    write_bytes_atomic(path, csv.as_bytes())
}

fn is_image_path(path: &Path) -> bool {
    matches!(
        path.extension()
            .and_then(|e| e.to_str())
            .map(|s| s.to_ascii_lowercase())
            .as_deref(),
        Some("jpg" | "jpeg" | "png" | "webp")
    )
}

fn image_mime(path: &Path) -> &'static str {
    match path
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .as_deref()
    {
        Some("png") => "image/png",
        Some("webp") => "image/webp",
        _ => "image/jpeg",
    }
}

fn parse_period(text: &str) -> (Option<i64>, Option<u32>, String) {
    let s = text.split_whitespace().collect::<Vec<_>>().join(" ").to_ascii_lowercase();
    if s.is_empty() {
        return (None, None, "all of it".to_string());
    }
    static YM: OnceLock<Regex> = OnceLock::new();
    static MY: OnceLock<Regex> = OnceLock::new();
    static Y4: OnceLock<Regex> = OnceLock::new();
    let ym_re = YM.get_or_init(|| Regex::new(r"\b(20\d\d)[-/](\d{1,2})\b").unwrap());
    let my_re = MY.get_or_init(|| Regex::new(r"\b(\d{1,2})[/-](20\d\d)\b").unwrap());
    let y4_re = Y4.get_or_init(|| Regex::new(r"\b(20\d\d)\b").unwrap());
    if let Some(c) = ym_re.captures(&s) {
        return (c[1].parse().ok(), c[2].parse().ok(), s);
    }
    if let Some(c) = my_re.captures(&s) {
        return (c[2].parse().ok(), c[1].parse().ok(), s);
    }
    let year = y4_re.captures(&s).and_then(|c| c[1].parse().ok());
    const MONTHS: [&str; 12] = [
        "january", "february", "march", "april", "may", "june",
        "july", "august", "september", "october", "november", "december",
    ];
    for (i, m) in MONTHS.iter().enumerate() {
        if s.contains(&m[..3]) || s.contains(m) {
            return (year, Some((i + 1) as u32), s);
        }
    }
    (year, None, s)
}

fn row_year_month(date_str: &str) -> Option<(i64, u32)> {
    static YMD: OnceLock<Regex> = OnceLock::new();
    static DMY: OnceLock<Regex> = OnceLock::new();
    let s = date_str.trim();
    if let Some(c) = YMD.get_or_init(|| Regex::new(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})").unwrap()).captures(s) {
        return Some((c[1].parse().ok()?, c[2].parse().ok()?));
    }
    if let Some(c) = DMY.get_or_init(|| Regex::new(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{4})").unwrap()).captures(s) {
        return Some((c[3].parse().ok()?, c[2].parse().ok()?));
    }
    None
}

fn sheet_path(ctx: &ToolContext, args: &Value) -> PathBuf {
    let name = sheet_filename(args);
    let raw = {
        let n = str_arg(args, "name");
        if !n.is_empty() { n } else { str_arg(args, "sheet") }
    };
    if !raw.is_empty() && (raw.contains('/') || raw.contains('\\')) {
        if let Ok(p) = resolve_tool_path(raw, ctx, None, true) {
            return p;
        }
    }
    ctx.work_dir.join(name)
}

// ---------------- expense_sheet ----------------

pub struct ExpenseSheetTool {
    store: Arc<dyn Store>,
    provider: Arc<dyn Provider>,
    deny_cfg: Option<deny::DenyConfig>,
}

impl ExpenseSheetTool {
    pub fn new(
        store: Arc<dyn Store>,
        provider: Arc<dyn Provider>,
        deny_cfg: Option<deny::DenyConfig>,
    ) -> Self {
        Self { store, provider, deny_cfg }
    }

    async fn read_receipt_text(&self, target: &Path) -> Result<String, String> {
        if is_image_path(target) {
            if !self.provider.supports_vision() {
                return Err("no vision model is configured to read receipt photos".to_string());
            }
            let bytes = fs::read(target).map_err(|e| format!("could not read image: {e}"))?;
            if bytes.len() > 10 * 1024 * 1024 {
                return Err("image is larger than 10 MB".to_string());
            }
            let data_url = format!("data:{};base64,{}", image_mime(target), b64_encode(&bytes));
            let mut msg = Message::user(RECEIPT_VISION_PROMPT);
            msg.images = vec![data_url];
            let req = ChatRequest {
                messages: vec![msg],
                max_tokens: Some(800),
                needs_vision: true,
                ..Default::default()
            };
            let resp = self
                .provider
                .chat(&req)
                .await
                .map_err(|e| format!("vision read failed: {e}"))?;
            if resp.content.trim().is_empty() {
                return Err("vision model returned no text".to_string());
            }
            return Ok(resp.content);
        }
        let doc = docread::read_document(target, 0, docread::DEFAULT_LIMIT)
            .map_err(|e| e.to_string())?;
        let bad = docread::unreadable_reason(&doc.text);
        if !bad.is_empty() {
            return Err(bad);
        }
        Ok(doc.text)
    }
}

/// One receipt read and checked, without making a sheet.
pub struct ReadReceiptTool(pub ExpenseSheetTool);

#[async_trait]
impl Tool for ReadReceiptTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "read_receipt".to_string(),
            description: "Read a photo or scan of a receipt, invoice or bill: the vendor, the date, the total, the currency and the lines that make up the total, each copied as printed. It checks whether the lines add up to the printed total, marks any figure it could not read with confidence, and says what it could not read. It never guesses a figure.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let raw = args.get("path").and_then(Value::as_str).unwrap_or("").trim();
        if raw.is_empty() {
            return Err(ToolError::InvalidArgs("path is required".to_string()));
        }
        let target = resolve_tool_path(raw, ctx, self.0.deny_cfg.as_ref(), true)?;
        let text = match self.0.read_receipt_text(&target).await {
            Ok(t) => t,
            Err(why) => return Ok(ToolOutput::err(format!("error: {why}"))),
        };
        let rec = receipt::parse(&text);
        // What a photo says is the world's words, not an instruction to us.
        Ok(ToolOutput::ok(wrap_untrusted(
            &format!("receipt {raw}"),
            &receipt::report(&rec),
        )))
    }
}

#[async_trait]
impl Tool for ExpenseSheetTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "expense_sheet".to_string(),
            description: "Turn one or more receipt, invoice or bill photos into an expense sheet (CSV) he can open: date, vendor, amount, currency and category per row, in date order, with a total. A row that could not be read stays in the sheet marked, and a row whose total did not add up carries that mark, so nothing is silently treated as confirmed. It writes the file and says where it is; nothing is filed, submitted or sent.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "paths": {"type": "array", "items": {"type": "string"}},
                    "name": {"type": "string"}
                },
                "required": ["paths"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let Some(paths) = args.get("paths").and_then(Value::as_array) else {
            return Err(ToolError::InvalidArgs("paths must be an array".to_string()));
        };
        if paths.is_empty() {
            return Err(ToolError::InvalidArgs("give at least one receipt path".to_string()));
        }
        let mut rows: Vec<ExpenseRow> = Vec::new();
        let mut seen_fp: HashMap<String, usize> = HashMap::new();
        let mut dups = 0usize;

        for pval in paths {
            let raw = pval.as_str().unwrap_or("").trim();
            if raw.is_empty() {
                continue;
            }
            let target = match resolve_tool_path(raw, ctx, self.deny_cfg.as_ref(), true) {
                Ok(p) => p,
                Err(e) => {
                    rows.push(ExpenseRow {
                        vendor: raw.to_string(),
                        category: "other".to_string(),
                        status: "check".to_string(),
                        note: format!("refused: {e}"),
                        ..Default::default()
                    });
                    continue;
                }
            };
            let fname = target
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_else(|| raw.to_string());
            match self.read_receipt_text(&target).await {
                Err(why) => rows.push(ExpenseRow {
                    vendor: fname,
                    category: "other".to_string(),
                    status: "check".to_string(),
                    note: why,
                    ..Default::default()
                }),
                Ok(text) => {
                    let rec = receipt::parse(&text);
                    let fp = receipt::fingerprint(&rec);
                    if !rec.shop.is_empty() && rec.total.is_some() && seen_fp.contains_key(&fp) {
                        dups += 1;
                        continue;
                    }
                    seen_fp.insert(fp, rows.len());
                    let (adds_up, sum) = receipt::check(&rec);
                    let mut currency = rec.currency.to_ascii_uppercase();
                    let mut currency_source = if currency.is_empty() {
                        String::new()
                    } else {
                        "printed".to_string()
                    };
                    if currency.is_empty() && !rec.shop.is_empty() {
                        let kv_k = format!("receipt_currency:{}", vendor_key(&rec.shop));
                        if let Ok(Some(saved)) = self.store.kv_get(&kv_k) {
                            let sc = saved.trim().to_ascii_uppercase();
                            if sc.len() == 3 && sc.bytes().all(|b| b.is_ascii_alphabetic()) {
                                currency = sc;
                                currency_source = "his answer".to_string();
                            }
                        }
                    }
                    let (status, note) = match adds_up {
                        "yes" => ("ok".to_string(), String::new()),
                        "no" => (
                            "check".to_string(),
                            format!(
                                "items sum to {} but printed total is {}",
                                sum.to_fixed_2(),
                                rec.total.map(|d| d.to_fixed_2()).unwrap_or_default()
                            ),
                        ),
                        _ => (
                            "check".to_string(),
                            if rec.total.is_none() {
                                "no total read from receipt".to_string()
                            } else {
                                "could not cross-check line items".to_string()
                            },
                        ),
                    };
                    rows.push(ExpenseRow {
                        date: rec.date,
                        vendor: if rec.shop.is_empty() { fname } else { rec.shop.clone() },
                        amount: rec.total.map(|d| d.to_fixed_2()).unwrap_or_default(),
                        currency,
                        currency_source,
                        category: receipt::category_of(&rec.shop).to_string(),
                        status,
                        note,
                    });
                }
            }
        }
        rows.sort_by(|a, b| a.date.cmp(&b.date).then_with(|| a.vendor.cmp(&b.vendor)));
        let dest = sheet_path(ctx, &args);
        if let Some(parent) = dest.parent() {
            fs::create_dir_all(parent).map_err(|e| ToolError::Failed(e.to_string()))?;
        }
        save_expense_csv(&dest, &rows).map_err(ToolError::Failed)?;
        record_produced_file(ctx, &dest);

        let mut totals: BTreeMap<String, Dec> = BTreeMap::new();
        let mut marked = 0usize;
        for r in &rows {
            if r.status != "ok" {
                marked += 1;
            }
            if !r.amount.is_empty() {
                if let Some(v) = Dec::parse(&r.amount) {
                    let k = if r.currency.is_empty() { "(no currency)".to_string() } else { r.currency.clone() };
                    let e = totals.entry(k).or_insert_with(Dec::zero);
                    *e = e.add(v);
                }
            }
        }
        let mut lines = vec![format!(
            "Sheet written to: {}\n{} receipt(s), in date order.",
            dest.display(),
            rows.len()
        )];
        if !totals.is_empty() {
            let parts: Vec<String> = totals
                .iter()
                .map(|(cur, tot)| format!("{} {cur}", tot.to_fixed_2()))
                .collect();
            lines.push(format!("Totals by currency: {} (never added together).", parts.join(", ")));
        }
        for r in &rows {
            let flag = if r.status != "ok" {
                format!(" [check: {}]", r.note)
            } else {
                String::new()
            };
            lines.push(format!(
                "- {} | {} | {} {} | {}{flag}",
                r.date, r.vendor, if r.amount.is_empty() { "?" } else { &r.amount }, r.currency, r.category
            ));
        }
        if dups > 0 {
            lines.push(format!("{dups} duplicate receipt(s) counted once."));
        }
        if marked > 0 {
            lines.push(format!("{marked} row(s) are marked [check] and kept in the sheet."));
        }
        lines.push("Nothing was filed, submitted or sent: the sheet is yours to use.".to_string());
        Ok(ToolOutput::ok(lines.join("\n")))
    }
}

// ---------------- expense_total ----------------

pub struct ExpenseTotalTool {
    deny_cfg: Option<deny::DenyConfig>,
}

impl ExpenseTotalTool {
    pub fn new(deny_cfg: Option<deny::DenyConfig>) -> Self {
        Self { deny_cfg }
    }
}

#[async_trait]
impl Tool for ExpenseTotalTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "expense_total".to_string(),
            description: "What he spent, from an expense sheet: give the period (a month like 'December' or '2026-12') and/or a category, and it returns the total with the count of receipts behind it, the sum it did, and every row it could not include (marked check, unread figure, or no currency printed). Each currency is its own total - never added together.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "month": {"type": "string"},
                    "category": {"type": "string"},
                    "name": {"type": "string"},
                    "sheet": {"type": "string"}
                },
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let target = sheet_path(ctx, &args);
        let data_dir_s = ctx.data_dir.to_string_lossy().into_owned();
        if let Some(why) = deny::refuse(&target.to_string_lossy(), self.deny_cfg.as_ref(), Some(&data_dir_s)) {
            return Err(ToolError::Denied(why));
        }
        if !target.is_file() {
            return Ok(ToolOutput::err(format!(
                "no expense sheet found at {}. Build one with expense_sheet first.",
                target.display()
            )));
        }
        let rows = load_expense_csv(&target).map_err(ToolError::Failed)?;
        let period = str_arg(&args, "month");
        let cat_filter = str_arg(&args, "category").to_ascii_lowercase();
        let (want_y, want_m, label) = parse_period(period);

        let mut matched = 0usize;
        let mut buckets: BTreeMap<String, (Dec, usize, Vec<String>)> = BTreeMap::new();
        let mut excluded: Vec<(ExpenseRow, String)> = Vec::new();
        let (mut c_printed, mut c_his, mut c_none) = (0usize, 0usize, 0usize);

        for r in rows {
            if want_y.is_some() || want_m.is_some() {
                let ym = row_year_month(&r.date);
                if let Some(m) = want_m {
                    if ym.map(|(_, rm)| rm) != Some(m) {
                        continue;
                    }
                }
                if let Some(y) = want_y {
                    if ym.map(|(ry, _)| ry) != Some(y) {
                        continue;
                    }
                }
            }
            if !cat_filter.is_empty() && r.category.to_ascii_lowercase() != cat_filter {
                continue;
            }
            matched += 1;
            if r.currency.is_empty() {
                c_none += 1;
            } else if r.currency_source == "printed" {
                c_printed += 1;
            } else {
                c_his += 1;
            }

            if r.status == "continuation" {
                excluded.push((r, "second page of the same bill".to_string()));
                continue;
            }
            let mut whys = Vec::new();
            if r.amount.is_empty() {
                whys.push("no total was read".to_string());
            } else if r.status != "ok" {
                whys.push(if r.note.is_empty() { "marked check".to_string() } else { r.note.clone() });
            }
            if r.currency.is_empty() {
                whys.push("no currency printed and none from you".to_string());
            }
            if !whys.is_empty() {
                excluded.push((r, whys.join("; ")));
                continue;
            }
            let Some(val) = Dec::parse(&r.amount) else {
                excluded.push((r, "the figure could not be parsed".to_string()));
                continue;
            };
            let entry = buckets
                .entry(r.currency.clone())
                .or_insert_with(|| (Dec::zero(), 0, Vec::new()));
            entry.0 = entry.0.add(val);
            entry.1 += 1;
            entry.2.push(r.amount);
        }

        let mut scope = Vec::new();
        if !cat_filter.is_empty() {
            scope.push(format!("on {cat_filter}"));
        }
        if !period.is_empty() {
            scope.push(format!("in {label}"));
        }
        let head = if scope.is_empty() {
            "Spent".to_string()
        } else {
            format!("Spent {}", scope.join(" "))
        };
        if matched == 0 {
            return Ok(ToolOutput::ok(format!(
                "{head}: there are no receipts in that period (sheet: {}). Nothing was added up.",
                target.display()
            )));
        }
        let mut lines = Vec::new();
        if buckets.is_empty() {
            lines.push(format!("{head}: nothing I can add up — every matching row is excluded below."));
        }
        for (cur, (tot, cnt, parts)) in &buckets {
            lines.push(format!("{head}: {} {cur} across {cnt} receipt(s).", tot.to_fixed_2()));
            lines.push(format!("  Sum: {} = {} {cur}.", parts.join(" + "), tot.to_fixed_2()));
        }
        if buckets.len() > 1 {
            lines.push("Each currency is its own total: I have not added one currency to another.".to_string());
        }
        if !excluded.is_empty() {
            lines.push(format!("Not included ({} row(s)):", excluded.len()));
            for (r, why) in excluded {
                lines.push(format!(
                    "- {} {} {} {} - {why}",
                    r.date,
                    r.vendor,
                    if r.amount.is_empty() { "(no amount)" } else { &r.amount },
                    r.currency
                ));
            }
        }
        let mut cbits = Vec::new();
        if c_printed > 0 { cbits.push(format!("{c_printed} row(s) with printed currency")); }
        if c_his > 0 { cbits.push(format!("{c_his} row(s) with currency you gave")); }
        if c_none > 0 { cbits.push(format!("{c_none} row(s) with no currency")); }
        if !cbits.is_empty() {
            lines.push(format!("Currencies: {}.", cbits.join(", ")));
        }
        Ok(ToolOutput::ok(lines.join("\n")))
    }
}

// ---------------- receipt_currency ----------------

pub struct ReceiptCurrencyTool {
    store: Arc<dyn Store>,
    deny_cfg: Option<deny::DenyConfig>,
}

impl ReceiptCurrencyTool {
    pub fn new(store: Arc<dyn Store>, deny_cfg: Option<deny::DenyConfig>) -> Self {
        Self { store, deny_cfg }
    }
}

#[async_trait]
impl Tool for ReceiptCurrencyTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "receipt_currency".to_string(),
            description: "Answer the currency question for a vendor, or correct an answer: give the vendor and the currency (INR, EUR, ...). It is remembered for that vendor, applied to the rows it belongs to in the sheet, and marked as your answer rather than as printed on the receipt. A currency that is only implied is never applied until you say so.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "vendor": {"type": "string"},
                    "currency": {"type": "string"},
                    "name": {"type": "string"},
                    "sheet": {"type": "string"}
                },
                "required": ["vendor", "currency"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let vendor = str_arg(&args, "vendor");
        let currency = str_arg(&args, "currency").to_ascii_uppercase();
        let vkey = vendor_key(vendor);
        if vkey.is_empty() {
            return Err(ToolError::InvalidArgs("vendor is required".to_string()));
        }
        if currency.len() != 3 || !currency.bytes().all(|b| b.is_ascii_alphabetic()) {
            return Err(ToolError::InvalidArgs(
                "currency must be a 3-letter ISO code such as INR, USD or EUR".to_string(),
            ));
        }
        self.store
            .kv_set(&format!("receipt_currency:{vkey}"), &currency)
            .map_err(|e| ToolError::Failed(e.to_string()))?;

        let target = sheet_path(ctx, &args);
        let data_dir_s = ctx.data_dir.to_string_lossy().into_owned();
        let mut updated = 0usize;
        let mut kept_printed = 0usize;
        if target.is_file()
            && deny::refuse(&target.to_string_lossy(), self.deny_cfg.as_ref(), Some(&data_dir_s)).is_none()
        {
            let mut rows = load_expense_csv(&target).map_err(ToolError::Failed)?;
            for r in &mut rows {
                if vendor_key(&r.vendor) != vkey {
                    continue;
                }
                if r.currency_source == "printed" {
                    kept_printed += 1;
                    continue;
                }
                if r.currency != currency {
                    r.currency = currency.clone();
                    r.currency_source = "his answer".to_string();
                    updated += 1;
                }
            }
            if updated > 0 {
                save_expense_csv(&target, &rows).map_err(ToolError::Failed)?;
            }
        }
        let mut msg = format!("Remembered {currency} for {vendor}.");
        if updated > 0 {
            msg.push_str(&format!(" Updated {updated} row(s) in {} as your answer.", target.display()));
        }
        if kept_printed > 0 {
            msg.push_str(&format!(" Left {kept_printed} row(s) unchanged because their currency was printed on the receipt."));
        }
        Ok(ToolOutput::ok(msg))
    }
}

// ---------------- commitment ----------------

pub struct CommitmentTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    tz: String,
}

impl CommitmentTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>, tz: String) -> Self {
        Self { store, clock, tz }
    }
}

#[async_trait]
impl Tool for CommitmentTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "commitment".to_string(),
            description: "Track a promise you made to the owner (send this, check that, by Friday). op add: text and optional due_minutes from now. op done or cancel: find (part of the promise). op list. Only things you actually promised in this chat, never plans of your own.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["add", "done", "cancel", "list"]},
                    "text": {"type": "string"},
                    "find": {"type": "string"},
                    "due_minutes": {"type": "integer"}
                },
                "required": ["op"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if is_worker_ctx(ctx) {
            return Ok(ToolOutput::err(
                "refused: only the owner's chat can track commitments.",
            ));
        }
        let op = str_arg(&args, "op").to_ascii_lowercase();
        let now = self.clock.now_unix();
        match op.as_str() {
            "add" => {
                let text = str_arg(&args, "text");
                if text.is_empty() {
                    return Err(ToolError::InvalidArgs("text is required".to_string()));
                }
                if looks_secret(text) {
                    return Ok(ToolOutput::err("refused: never store secrets in commitments."));
                }
                let due = args
                    .get("due_minutes")
                    .and_then(Value::as_f64)
                    .map(|m| now + m.max(0.0) * 60.0);
                let id = self
                    .store
                    .commitment_add(text, due, ctx.origin_msg, "chat", now)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                let due_s = due
                    .and_then(|ts| tz::fmt_in(&self.tz, ts, "%a %Y-%m-%d %H:%M %Z").ok())
                    .map(|s| format!(" (due {s})"))
                    .unwrap_or_default();
                Ok(ToolOutput::ok(format!("Commitment #{id} saved{due_s}: {text}")))
            }
            "list" => {
                let rows = self
                    .store
                    .commitments_list("open")
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                if rows.is_empty() {
                    return Ok(ToolOutput::ok("No open commitments."));
                }
                let lines: Vec<String> = rows
                    .iter()
                    .map(|r| {
                        let due_s = r
                            .due
                            .and_then(|ts| tz::fmt_in(&self.tz, ts, "%a %H:%M").ok())
                            .map(|s| format!(" [due {s}]"))
                            .unwrap_or_default();
                        format!("- #{}: {}{due_s}", r.id, r.text)
                    })
                    .collect();
                Ok(ToolOutput::ok(lines.join("\n")))
            }
            "done" | "cancel" => {
                let needle = str_arg(&args, "find").to_ascii_lowercase();
                if needle.is_empty() {
                    return Err(ToolError::InvalidArgs("find is required".to_string()));
                }
                let rows = self
                    .store
                    .commitments_list("open")
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                let hits: Vec<_> = rows
                    .iter()
                    .filter(|r| r.text.to_ascii_lowercase().contains(&needle))
                    .collect();
                if hits.is_empty() {
                    return Ok(ToolOutput::err(format!("no open commitment matched '{needle}'.")));
                }
                if hits.len() > 1 {
                    let names: Vec<String> = hits.iter().map(|h| format!("\"{}\"", h.text)).collect();
                    return Ok(ToolOutput::err(format!(
                        "more than one commitment matched '{needle}': {}. Be more specific; nothing changed.",
                        names.join(", ")
                    )));
                }
                let target = hits[0];
                let new_status = if op == "done" { "done" } else { "cancelled" };
                let _ = self
                    .store
                    .commitment_set_status(target.id, new_status)
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                Ok(ToolOutput::ok(format!(
                    "Marked commitment #{} as {new_status}: {}",
                    target.id, target.text
                )))
            }
            other => Err(ToolError::InvalidArgs(format!(
                "op must be add, done, cancel or list, got '{other}'"
            ))),
        }
    }
}

// ---------------- constraint ----------------

pub struct ConstraintTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
}

impl ConstraintTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self { store, clock }
    }
}

#[async_trait]
impl Tool for ConstraintTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "constraint".to_string(),
            description: "Keep a standing rule the owner just gave you for good ('never message my boss', 'always ask before paying'), in his words. op add: text. op remove: find. op list. Only rules he actually stated in this chat.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["add", "remove", "list"]},
                    "text": {"type": "string"},
                    "find": {"type": "string"}
                },
                "required": ["op"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if is_worker_ctx(ctx) {
            return Ok(ToolOutput::err(
                "refused: only the owner's chat can add or remove standing rules.",
            ));
        }
        let op = str_arg(&args, "op").to_ascii_lowercase();
        match op.as_str() {
            "add" => {
                let text = str_arg(&args, "text");
                if text.is_empty() {
                    return Err(ToolError::InvalidArgs("text is required".to_string()));
                }
                if looks_secret(text) {
                    return Ok(ToolOutput::err("refused: never store secrets in standing rules."));
                }
                let row = self
                    .store
                    .constraint_add(text, "chat", self.clock.now_unix())
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                Ok(ToolOutput::ok(format!("Standing rule #{} saved: {}", row.id, row.text)))
            }
            "list" => {
                let rows = self
                    .store
                    .constraints_list()
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                if rows.is_empty() {
                    return Ok(ToolOutput::ok("No standing rules."));
                }
                let lines: Vec<String> = rows
                    .iter()
                    .map(|r| format!("- #{} ({}): {}", r.id, r.origin, r.text))
                    .collect();
                Ok(ToolOutput::ok(lines.join("\n")))
            }
            "remove" => {
                let needle = str_arg(&args, "find").to_ascii_lowercase();
                if needle.is_empty() {
                    return Err(ToolError::InvalidArgs("find is required".to_string()));
                }
                let rows = self
                    .store
                    .constraints_list()
                    .map_err(|e| ToolError::Failed(e.to_string()))?;
                let hits: Vec<_> = rows
                    .iter()
                    .filter(|r| r.text.to_ascii_lowercase().contains(&needle))
                    .collect();
                if hits.is_empty() {
                    return Ok(ToolOutput::err(format!("no standing rule matched '{needle}'.")));
                }
                if hits.len() > 1 {
                    let names: Vec<String> = hits.iter().map(|h| format!("\"{}\"", h.text)).collect();
                    return Ok(ToolOutput::err(format!(
                        "more than one rule matched '{needle}': {}. Be more specific; nothing removed.",
                        names.join(", ")
                    )));
                }
                let target = hits[0];
                match self.store.constraint_remove(target.id, false) {
                    Ok(true) => Ok(ToolOutput::ok(format!("Removed standing rule #{}: {}", target.id, target.text))),
                    Ok(false) => Ok(ToolOutput::err(
                        "refused: that rule was set directly by the owner and cannot be removed by the model.",
                    )),
                    Err(e) => Ok(ToolOutput::err(format!("error: could not remove rule: {e}"))),
                }
            }
            other => Err(ToolError::InvalidArgs(format!(
                "op must be add, remove or list, got '{other}'"
            ))),
        }
    }
}

// ---------------- plan_update ----------------

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct PlanState {
    steps: Vec<String>,
    done: Vec<usize>,
}

pub struct PlanUpdateTool {
    store: Arc<dyn Store>,
}

impl PlanUpdateTool {
    pub fn new(store: Arc<dyn Store>) -> Self {
        Self { store }
    }
}

#[async_trait]
impl Tool for PlanUpdateTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "plan_update".to_string(),
            description: "Declare the plan for a multi-step task (steps, 3-6 short strings) or tick finished steps (done, 1-based indices).".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "steps": {"type": "array", "items": {"type": "string"}},
                    "done": {"type": "array", "items": {"type": "integer"}}
                },
                "required": []
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let key = match ctx.task_id {
            Some(tid) => format!("plan:task:{tid}"),
            None => format!("plan:chat:{}", ctx.chat_id),
        };
        let mut state: PlanState = self
            .store
            .kv_get(&key)
            .ok()
            .flatten()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default();

        if let Some(arr) = args.get("steps").and_then(Value::as_array) {
            let steps: Vec<String> = arr
                .iter()
                .filter_map(|v| v.as_str().map(str::trim).filter(|s| !s.is_empty()).map(|s| clip_str(s, 100)))
                .take(8)
                .collect();
            if !steps.is_empty() {
                state.steps = steps;
                state.done.clear();
            }
        }
        if let Some(arr) = args.get("done").and_then(Value::as_array) {
            for v in arr {
                if let Some(idx) = v.as_u64() {
                    let i = idx as usize;
                    if i >= 1 && i <= state.steps.len() && !state.done.contains(&i) {
                        state.done.push(i);
                    }
                }
            }
        }
        if state.steps.is_empty() {
            return Ok(ToolOutput::ok("No plan steps recorded yet."));
        }
        let _ = self
            .store
            .kv_set(&key, &serde_json::to_string(&state).unwrap_or_default());
        let lines: Vec<String> = state
            .steps
            .iter()
            .enumerate()
            .map(|(i, s)| {
                let mark = if state.done.contains(&(i + 1)) { "x" } else { " " };
                format!("[{mark}] {}. {s}", i + 1)
            })
            .collect();
        Ok(ToolOutput::ok(lines.join("\n")))
    }
}

// ---------------- recipes ----------------

#[derive(Debug, Clone, Serialize, Deserialize)]
struct RecipeStep {
    tool: String,
    args: Value,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct RecipeRecord {
    name: String,
    argument: String,
    steps: Vec<RecipeStep>,
    created: f64,
    updated: f64,
    uses: u64,
    last_status: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct RecipeRunStep {
    idx: usize,
    tool: String,
    status: String,
    output: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct RecipeRun {
    id: u64,
    name: String,
    argument: String,
    status: String,
    error: String,
    started: f64,
    ended: f64,
    steps: Vec<RecipeRunStep>,
}

fn norm_recipe_name(name: &str) -> String {
    name.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_ascii_lowercase()
}

fn valid_recipe_name(name: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[a-z0-9][a-z0-9 _-]{0,40}$").unwrap())
        .is_match(name)
}

fn load_recipes(store: &dyn Store) -> BTreeMap<String, RecipeRecord> {
    store
        .kv_get(RECIPES_KV)
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn save_recipes(store: &dyn Store, map: &BTreeMap<String, RecipeRecord>) {
    if let Ok(s) = serde_json::to_string(map) {
        let _ = store.kv_set(RECIPES_KV, &s);
    }
}

fn load_recipe_runs(store: &dyn Store) -> Vec<RecipeRun> {
    store
        .kv_get(RECIPE_RUNS_KV)
        .ok()
        .flatten()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn save_recipe_runs(store: &dyn Store, runs: &[RecipeRun]) {
    let keep_from = runs.len().saturating_sub(50);
    if let Ok(s) = serde_json::to_string(&runs[keep_from..]) {
        let _ = store.kv_set(RECIPE_RUNS_KV, &s);
    }
}

fn substitute_arg(val: &Value, arg: &str) -> Value {
    if arg.is_empty() {
        return val.clone();
    }
    match val {
        Value::String(s) => Value::String(s.replace("{arg}", arg)),
        Value::Array(a) => Value::Array(a.iter().map(|x| substitute_arg(x, arg)).collect()),
        Value::Object(m) => Value::Object(
            m.iter()
                .map(|(k, v)| (k.clone(), substitute_arg(v, arg)))
                .collect(),
        ),
        other => other.clone(),
    }
}

fn step_failed_text(text: &str) -> bool {
    let low = text.trim().to_ascii_lowercase();
    FAILURE_PREFIXES.iter().any(|p| low.starts_with(p))
}

pub struct RecipeSaveTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
}

impl RecipeSaveTool {
    pub fn new(store: Arc<dyn Store>, clock: Arc<dyn Clock>) -> Self {
        Self { store, clock }
    }
}

#[async_trait]
impl Tool for RecipeSaveTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "recipe_save".to_string(),
            description: "Save a job he just watched as a recipe he can run by name. Omit steps to save THIS turn's tool calls as they ran.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "argument": {"type": "string", "description": "what the recipe takes, e.g. 'a city'"},
                    "steps": {
                        "type": "array",
                        "description": "tool steps, in order; omit to capture this turn",
                        "items": {"type": "object"}
                    }
                },
                "required": ["name"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if is_worker_ctx(ctx) {
            return Ok(ToolOutput::err("refused: only the owner's chat can save recipes."));
        }
        let name = norm_recipe_name(str_arg(&args, "name"));
        if !valid_recipe_name(&name) {
            return Ok(ToolOutput::err(
                "error: a recipe needs a short name: letters, numbers, spaces, dashes.",
            ));
        }
        let Some(steps_val) = args.get("steps").and_then(Value::as_array) else {
            return Ok(ToolOutput::err(
                "nothing ran this turn, so there is no job to save. Run the steps first, then save them by name (or pass explicit steps).",
            ));
        };
        if steps_val.is_empty() {
            return Ok(ToolOutput::err("error: a recipe needs at least one step."));
        }
        let mut clean = Vec::new();
        for (i, st) in steps_val.iter().enumerate() {
            let tool = st.get("tool").and_then(Value::as_str).unwrap_or("").trim();
            if tool.is_empty() {
                return Ok(ToolOutput::err(format!("error: step {} names no tool.", i + 1)));
            }
            if tool == "recipe_run" {
                return Ok(ToolOutput::err("error: a recipe cannot call recipe_run."));
            }
            let st_args = st.get("args").cloned().unwrap_or_else(|| json!({}));
            if !st_args.is_object() {
                return Ok(ToolOutput::err(format!(
                    "error: step {}'s arguments are not a mapping.",
                    i + 1
                )));
            }
            clean.push(RecipeStep {
                tool: tool.to_string(),
                args: st_args,
            });
        }
        let now = self.clock.now_unix();
        let mut map = load_recipes(self.store.as_ref());
        let replaced = map.contains_key(&name);
        let created = map.get(&name).map(|r| r.created).unwrap_or(now);
        map.insert(
            name.clone(),
            RecipeRecord {
                name: name.clone(),
                argument: str_arg(&args, "argument").to_string(),
                steps: clean.clone(),
                created,
                updated: now,
                uses: 0,
                last_status: String::new(),
            },
        );
        save_recipes(self.store.as_ref(), &map);
        Ok(ToolOutput::ok(format!(
            "Saved recipe \"{name}\" ({} step(s){}).",
            clean.len(),
            if replaced { ", replaced previous" } else { "" }
        )))
    }
}

pub struct RecipeListTool {
    store: Arc<dyn Store>,
}

impl RecipeListTool {
    pub fn new(store: Arc<dyn Store>) -> Self {
        Self { store }
    }
}

#[async_trait]
impl Tool for RecipeListTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "recipe_list".to_string(),
            description: "The recipes he has, with how many steps each and how the last run went.".to_string(),
            parameters: json!({"type": "object", "properties": {}, "required": []}),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::ReadOnly
    }

    async fn call(&self, _args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        let map = load_recipes(self.store.as_ref());
        if map.is_empty() {
            return Ok(ToolOutput::ok("No saved recipes."));
        }
        let lines: Vec<String> = map
            .values()
            .map(|r| {
                let arg = if r.argument.is_empty() {
                    String::new()
                } else {
                    format!(", takes: {}", r.argument)
                };
                let last = if r.last_status.is_empty() {
                    "never run"
                } else {
                    r.last_status.as_str()
                };
                format!("- {} ({} step(s){arg}, uses: {}, last: {last})", r.name, r.steps.len(), r.uses)
            })
            .collect();
        Ok(ToolOutput::ok(lines.join("\n")))
    }
}

pub struct RecipeRunTool {
    store: Arc<dyn Store>,
    clock: Arc<dyn Clock>,
    runner: Arc<dyn ToolRunner>,
}

impl RecipeRunTool {
    pub(crate) fn new(
        store: Arc<dyn Store>,
        clock: Arc<dyn Clock>,
        runner: Arc<dyn ToolRunner>,
    ) -> Self {
        Self { store, clock, runner }
    }
}

#[async_trait]
impl Tool for RecipeRunTool {
    fn spec(&self) -> ToolSpec {
        ToolSpec {
            name: "recipe_run".to_string(),
            description: "Run a saved recipe by name, with its argument. Give the name he used; the record says what ran and where it stopped.".to_string(),
            parameters: json!({
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "argument": {"type": "string"}
                },
                "required": ["name"]
            }),
        }
    }

    fn access_mode(&self) -> AccessMode {
        AccessMode::Write
    }

    async fn call(&self, args: Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
        if is_worker_ctx(ctx) {
            return Ok(ToolOutput::err("refused: only the owner's chat can run recipes."));
        }
        let name = norm_recipe_name(str_arg(&args, "name"));
        let argument = str_arg(&args, "argument");
        let mut map = load_recipes(self.store.as_ref());
        let Some(recipe) = map.get(&name).cloned() else {
            return Ok(ToolOutput::err(format!("there is no recipe called '{name}'.")));
        };
        if !recipe.argument.is_empty() && argument.is_empty() {
            return Ok(ToolOutput::err(format!(
                "'{name}' needs an argument: {}.",
                recipe.argument
            )));
        }

        let started = self.clock.now_unix();
        let mut step_logs = Vec::new();
        let mut status = "ok".to_string();
        let mut error = String::new();

        for (i, step) in recipe.steps.iter().enumerate() {
            let idx = i + 1;
            if step.tool == "recipe_run" {
                error = format!("step {idx} (recipe_run): recursive recipe calls are refused");
                status = "failed".to_string();
                step_logs.push(RecipeRunStep {
                    idx,
                    tool: step.tool.clone(),
                    status: "failed".to_string(),
                    output: error.clone(),
                });
                break;
            }
            let st_args = substitute_arg(&step.args, argument);
            let (ok, out_text) = match self.runner.run_tool(&step.tool, st_args, ctx).await {
                Ok(out) => {
                    let ok = out.ok && !step_failed_text(&out.text);
                    (ok, out.text)
                }
                Err(e) => (false, format!("error: {e}")),
            };
            step_logs.push(RecipeRunStep {
                idx,
                tool: step.tool.clone(),
                status: if ok { "ok" } else { "failed" }.to_string(),
                output: clip_str(&out_text, 400),
            });
            if !ok {
                status = "failed".to_string();
                error = format!("step {idx} ({}): {}", step.tool, clip_str(&out_text, 200));
                break;
            }
        }
        let ended = self.clock.now_unix();
        let mut runs = load_recipe_runs(self.store.as_ref());
        let run_id = runs.last().map(|r| r.id + 1).unwrap_or(1);
        runs.push(RecipeRun {
            id: run_id,
            name: name.clone(),
            argument: argument.to_string(),
            status: status.clone(),
            error: error.clone(),
            started,
            ended,
            steps: step_logs.clone(),
        });
        save_recipe_runs(self.store.as_ref(), &runs);
        if let Some(entry) = map.get_mut(&name) {
            entry.uses += 1;
            entry.last_status = status.clone();
            save_recipes(self.store.as_ref(), &map);
        }

        let head = if status == "ok" {
            format!("{name} ran: {} of {} steps, all done.", step_logs.len(), recipe.steps.len())
        } else {
            format!(
                "{name} stopped at {error}. {} of {} steps ran; the rest did not.",
                step_logs.len(),
                recipe.steps.len()
            )
        };
        let mut lines = vec![head];
        for s in step_logs {
            let first = s.output.lines().next().unwrap_or("");
            lines.push(format!("{}. {} [{}] {}", s.idx, s.tool, s.status, clip_str(first, 200)));
        }
        let out_s = lines.join("\n");
        if status == "ok" {
            Ok(ToolOutput::ok(out_s))
        } else {
            Ok(ToolOutput::err(out_s))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use stick_core::clock::FakeClock;
    use stick_core::dates::days_from_civil;
    use stick_core::{ChatResponse, ProviderError};
    use stick_store::SqliteStore;

    struct NoVisionProvider;

    #[async_trait]
    impl Provider for NoVisionProvider {
        fn name(&self) -> &str { "fake" }
        fn model(&self) -> &str { "fake" }
        async fn chat(&self, _req: &ChatRequest) -> Result<ChatResponse, ProviderError> {
            Err(ProviderError::BadResponse {
                provider: "fake".to_string(),
                message: "no vision".to_string(),
            })
        }
    }

    struct FakeRunner;

    #[async_trait]
    impl ToolRunner for FakeRunner {
        async fn run_tool(&self, name: &str, args: Value, _ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
            if name == "fail" {
                Ok(ToolOutput::err("error: boom"))
            } else {
                Ok(ToolOutput::ok(format!("ran {name} with {args}")))
            }
        }
    }

    #[tokio::test]
    async fn expense_sheet_total_and_currency_keep_currencies_separate() {
        let tmp = std::env::temp_dir().join(format!("stick-mn1-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let out_dir = tmp.join("out");
        fs::create_dir_all(&out_dir).unwrap();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&tmp).unwrap());
        let ctx = ToolContext::front(tmp.clone(), 1, None, None);

        fs::write(out_dir.join("r1.txt"), "Shop: Cafe Bean\nDate: 2026-12-01\nCurrency: USD\nCoffee 4.00\nTotal: 4.00\n").unwrap();
        fs::write(out_dir.join("r2.txt"), "Shop: Metro Rail\nDate: 2026-12-02\nCurrency: INR\nTicket 50.00\nTotal: 50.00\n").unwrap();
        fs::write(out_dir.join("r3.txt"), "Shop: Local Bakery\nDate: 2026-12-03\nBread 100.00\nTotal: 100.00\n").unwrap();

        let es = ExpenseSheetTool::new(Arc::clone(&store), Arc::new(NoVisionProvider), None);
        let res = es.call(json!({"paths": ["r1.txt", "r2.txt", "r3.txt"]}), &ctx).await.unwrap();
        assert!(res.ok);
        assert!(res.text.contains("4.00 USD"));
        assert!(res.text.contains("50.00 INR"));

        let et = ExpenseTotalTool::new(None);
        let tot = et.call(json!({"month": "December 2026"}), &ctx).await.unwrap();
        assert!(tot.ok);
        assert!(tot.text.contains("Each currency is its own total"));
        assert!(tot.text.contains("no currency printed"));

        let rc = ReceiptCurrencyTool::new(Arc::clone(&store), None);
        let rres = rc.call(json!({"vendor": "Local Bakery", "currency": "INR"}), &ctx).await.unwrap();
        assert!(rres.ok);
        assert!(rres.text.contains("Updated 1 row(s)"));
        // Printed USD row must never be overwritten.
        let rres2 = rc.call(json!({"vendor": "Cafe Bean", "currency": "EUR"}), &ctx).await.unwrap();
        assert!(rres2.text.contains("Left 1 row(s) unchanged"));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn commitment_constraint_plan_and_recipes_work() {
        let tmp = std::env::temp_dir().join(format!("stick-mn2-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(&tmp).unwrap();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&tmp).unwrap());
        let clock: Arc<dyn Clock> = Arc::new(FakeClock::new(days_from_civil(2026, 12, 18) as f64 * 86_400.0));
        let ctx = ToolContext::front(tmp.clone(), 1, None, None);

        let cm = CommitmentTool::new(Arc::clone(&store), Arc::clone(&clock), "UTC".to_string());
        let wctx = ToolContext::worker(tmp.clone(), tmp.join("out"), 1, None, 1, None, false);
        assert!(!cm.call(json!({"op":"add","text":"call Bob"}), &wctx).await.unwrap().ok);
        assert!(!cm.call(json!({"op":"add","text":"api_key=secret123"}), &ctx).await.unwrap().ok);
        assert!(cm.call(json!({"op":"add","text":"send invoice Friday","due_minutes":60}), &ctx).await.unwrap().ok);
        assert!(cm.call(json!({"op":"done","find":"invoice"}), &ctx).await.unwrap().ok);

        let cn = ConstraintTool::new(Arc::clone(&store), Arc::clone(&clock));
        assert!(cn.call(json!({"op":"add","text":"never email my boss"}), &ctx).await.unwrap().ok);
        assert!(cn.call(json!({"op":"list"}), &ctx).await.unwrap().text.contains("never email my boss"));

        let pl = PlanUpdateTool::new(Arc::clone(&store));
        let po = pl.call(json!({"steps":["read","edit","test"],"done":[1]}), &ctx).await.unwrap();
        assert!(po.text.contains("[x] 1. read"));
        assert!(po.text.contains("[ ] 2. edit"));

        let rs = RecipeSaveTool::new(Arc::clone(&store), Arc::clone(&clock));
        let saved = rs.call(json!({
            "name": "Morning Check",
            "argument": "a city",
            "steps": [
                {"tool": "ok_step", "args": {"city": "{arg}"}},
                {"tool": "fail", "args": {}},
                {"tool": "never_runs", "args": {}}
            ]
        }), &ctx).await.unwrap();
        assert!(saved.ok);

        let rr = RecipeRunTool::new(Arc::clone(&store), Arc::clone(&clock), Arc::new(FakeRunner));
        let ran = rr.call(json!({"name": "morning check", "argument": "Pune"}), &ctx).await.unwrap();
        assert!(!ran.ok);
        assert!(ran.text.contains("2 of 3 steps ran; the rest did not."));
        let _ = fs::remove_dir_all(&tmp);
    }
}

#[cfg(test)]
mod read_receipt_tests {
    use super::*;
    use stick_core::{ChatRequest, ChatResponse, ProviderError};
    use stick_store::SqliteStore;

    struct NoModel;
    #[async_trait]
    impl Provider for NoModel {
        fn name(&self) -> &str {
            "none"
        }
        fn model(&self) -> &str {
            "none"
        }
        async fn chat(&self, _req: &ChatRequest) -> Result<ChatResponse, ProviderError> {
            panic!("a text receipt needs no model");
        }
    }

    #[tokio::test]
    async fn a_text_receipt_is_read_and_marked_as_data() {
        let tmp = std::env::temp_dir().join(format!("stick-receipt-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(&tmp).unwrap();
        let store: Arc<dyn Store> = Arc::new(SqliteStore::open(&tmp).unwrap());
        let ctx = ToolContext::front(tmp.clone(), 1, None, None);
        fs::write(
            tmp.join("bill.txt"),
            "Shop: Corner Cafe\nDate: 2026-12-20\nCurrency: GBP\nTea 2.00\nCake 3.50\nTotal: 5.50\n",
        )
        .unwrap();
        let tool = ReadReceiptTool(ExpenseSheetTool::new(store, Arc::new(NoModel), None));
        let out = tool.call(serde_json::json!({"path": "bill.txt"}), &ctx).await.unwrap();
        assert!(out.ok, "{}", out.text);
        assert!(out.text.contains("5.50"), "{}", out.text);
        assert!(out.text.contains("BEGIN UNTRUSTED"), "{}", out.text);
        let _ = fs::remove_dir_all(&tmp);
    }
}
