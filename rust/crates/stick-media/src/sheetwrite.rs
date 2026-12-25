//! Minimal pure safe Rust `.xlsx` OOXML writer mirroring `backend/stick/sheetwrite.py`.
//! Writes inline strings and numeric cells, atomic `.tmp` + rename, and round-trips
//! cleanly through `docread::read_document`.

use crate::zip_pure::{build_zip, write_bytes_atomic, xml_escape};
use std::path::Path;

pub const MAX_ROWS: usize = 20_000;
pub const MAX_COLS: usize = 200;

/// 0-indexed column name (`0 -> "A"`, `25 -> "Z"`, `26 -> "AA"`).
pub fn column_name(mut index: usize) -> String {
    let mut chars = Vec::new();
    loop {
        chars.push((b'A' + (index % 26) as u8) as char);
        if index < 26 {
            break;
        }
        index = index / 26 - 1;
    }
    chars.into_iter().rev().collect()
}

pub fn build_xlsx(sheet_name: &str, rows: &[Vec<String>]) -> Result<Vec<u8>, String> {
    if rows.len() > MAX_ROWS {
        return Err(format!("too many rows (max {MAX_ROWS})"));
    }
    for r in rows {
        if r.len() > MAX_COLS {
            return Err(format!("too many columns (max {MAX_COLS})"));
        }
    }
    let clean_name: String = sheet_name
        .chars()
        .filter(|c| !matches!(c, '\\' | '/' | '?' | '*' | '[' | ']' | ':'))
        .take(31)
        .collect();
    let sname = if clean_name.trim().is_empty() {
        "Sheet1"
    } else {
        clean_name.trim()
    };

    let mut sheet_rows = String::new();
    for (r_idx, row) in rows.iter().enumerate() {
        let rnum = r_idx + 1;
        sheet_rows.push_str(&format!("<row r=\"{rnum}\">"));
        for (c_idx, val) in row.iter().enumerate() {
            let cell_ref = format!("{}{}", column_name(c_idx), rnum);
            if let Ok(num) = val.trim().parse::<f64>() {
                if !val.trim().is_empty() && num.is_finite() && !val.trim().starts_with('0') || val.trim() == "0" {
                    sheet_rows.push_str(&format!(
                        "<c r=\"{cell_ref}\"><v>{}</v></c>",
                        val.trim()
                    ));
                    continue;
                }
            }
            sheet_rows.push_str(&format!(
                "<c r=\"{cell_ref}\" t=\"inlineStr\"><is><t xml:space=\"preserve\">{}</t></is></c>",
                xml_escape(val)
            ));
        }
        sheet_rows.push_str("</row>");
    }

    let content_types = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>"#;

    let root_rels = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"#;

    let workbook = format!(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets><sheet name="{}" sheetId="1" r:id="rId1"/></sheets>
</workbook>"#,
        xml_escape(sname)
    );

    let wb_rels = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>"#;

    let sheet_xml = format!(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData>{sheet_rows}</sheetData>
</worksheet>"#
    );

    Ok(build_zip(&[
        ("[Content_Types].xml", content_types.as_bytes()),
        ("_rels/.rels", root_rels.as_bytes()),
        ("xl/workbook.xml", workbook.as_bytes()),
        ("xl/_rels/workbook.xml.rels", wb_rels.as_bytes()),
        ("xl/worksheets/sheet1.xml", sheet_xml.as_bytes()),
    ]))
}

pub fn write_xlsx(path: &Path, sheet_name: &str, rows: &[Vec<String>]) -> Result<usize, String> {
    let bytes = build_xlsx(sheet_name, rows)?;
    let n = bytes.len();
    write_bytes_atomic(path, &bytes)?;
    Ok(n)
}
