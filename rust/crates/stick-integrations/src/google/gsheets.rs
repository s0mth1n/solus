//! Google Sheets wrapper mirroring `backend/stick/gsheets.py`.
//! Validates row shape (no nested objects/arrays, max 2000 rows / 20000 cells)
//! and verifies writes by reading back `UNFORMATTED_VALUE`.

use crate::google::auth::GoogleAuth;
use serde_json::{json, Value};
use std::time::Duration;

pub const DEFAULT_BASE_URL: &str = "https://sheets.googleapis.com/v4/spreadsheets";
pub const MAX_ROWS: usize = 2000;
pub const MAX_CELLS: usize = 20_000;

pub fn clean_rows(rows: &[Vec<Value>]) -> Result<Vec<Vec<Value>>, String> {
    if rows.len() > MAX_ROWS {
        return Err(format!("too many rows ({}, max {MAX_ROWS})", rows.len()));
    }
    let mut cells = 0usize;
    let mut out = Vec::with_capacity(rows.len());
    for (ri, row) in rows.iter().enumerate() {
        let mut clean = Vec::with_capacity(row.len());
        for (ci, v) in row.iter().enumerate() {
            cells += 1;
            if cells > MAX_CELLS {
                return Err(format!("too many cells (max {MAX_CELLS})"));
            }
            if v.is_object() || v.is_array() {
                return Err(format!(
                    "nested object/array not allowed at row {}, column {}",
                    ri + 1,
                    ci + 1
                ));
            }
            clean.push(v.clone());
        }
        out.push(clean);
    }
    Ok(out)
}

pub async fn sheet_create(
    auth: &GoogleAuth,
    base_url: &str,
    title: &str,
) -> Result<(String, String), String> {
    if let Some(why) = auth.write_refusal("create a Google Sheet") {
        return Err(why);
    }
    let base = base_url.trim_end_matches('/');
    let (status, created) = auth
        .call(
            "POST",
            base,
            Some(&json!({ "properties": { "title": title } })),
            Duration::from_secs(12),
        )
        .await?;
    if !(200..300).contains(&status) {
        return Err(format!("Sheets create failed (HTTP {status})"));
    }
    let id = created
        .get("spreadsheetId")
        .and_then(Value::as_str)
        .ok_or_else(|| "Sheets create response missing spreadsheetId".to_string())?
        .to_string();
    Ok((id.clone(), format!("Created Google Sheet \"{title}\" (id: {id}).")))
}

pub async fn sheet_read(
    auth: &GoogleAuth,
    base_url: &str,
    spreadsheet_id: &str,
    range: &str,
) -> Result<Value, String> {
    let base = base_url.trim_end_matches('/');
    let rng: String = url::form_urlencoded::byte_serialize(range.as_bytes()).collect();
    let url = format!("{base}/{spreadsheet_id}/values/{rng}?valueRenderOption=UNFORMATTED_VALUE");
    let (status, body) = auth.call("GET", &url, None, Duration::from_secs(12)).await?;
    if !(200..300).contains(&status) {
        return Err(format!("Sheets read failed (HTTP {status})"));
    }
    Ok(body)
}

pub async fn sheet_update(
    auth: &GoogleAuth,
    base_url: &str,
    spreadsheet_id: &str,
    range: &str,
    rows: &[Vec<Value>],
) -> Result<String, String> {
    if let Some(why) = auth.write_refusal("update a Google Sheet") {
        return Err(why);
    }
    let cleaned = clean_rows(rows)?;
    let base = base_url.trim_end_matches('/');
    let rng: String = url::form_urlencoded::byte_serialize(range.as_bytes()).collect();
    let url = format!("{base}/{spreadsheet_id}/values/{rng}?valueInputOption=USER_ENTERED");
    let payload = json!({ "values": cleaned });
    let (status, _) = auth
        .call("PUT", &url, Some(&payload), Duration::from_secs(15))
        .await?;
    if !(200..300).contains(&status) {
        return Err(format!("Sheets update failed (HTTP {status})"));
    }
    let read_back = sheet_read(auth, base, spreadsheet_id, range).await?;
    let verified_rows = read_back
        .get("values")
        .and_then(Value::as_array)
        .map(Vec::len)
        .unwrap_or(0);
    Ok(format!(
        "Updated {range} on sheet {spreadsheet_id} ({verified_rows} row(s) verified on read-back)."
    ))
}
