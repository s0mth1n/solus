//! Document reader for plain text, `.docx`, `.pptx`, `.xlsx`, and `.pdf`.
//! Mirrors `backend/stick/docread.py` and screens hostile files via
//! `stick_safety::untrusted::refuse_reason` before opening them.

use crate::unreadable::Unreadable;
use crate::zip_pure::{read_zip_entries, xml_unescape, zlib_decompress, MAX_ZIP_ENTRIES, MAX_ZIP_EXPANDED};
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::path::Path;
use std::sync::OnceLock;

pub const DEFAULT_LIMIT: usize = 6000;
pub const MAX_PAGES: usize = 300;
pub const MAX_TEXT_BYTES: u64 = 10 * 1024 * 1024;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DocMeta {
    pub kind: String,
    pub from: usize,
    pub to: usize,
    pub total: usize,
    pub more: bool,
    pub pages: usize,
    pub scanned: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DocReadResult {
    pub text: String,
    pub meta: DocMeta,
}

/// Reason a returned string is NOT real document content (checks `(refused:` first).
pub fn unreadable_reason(text: &str) -> String {
    let t = text.trim();
    if t.is_empty() {
        return "it gave no text".to_string();
    }
    if t.starts_with("(refused:") {
        return t.to_string();
    }
    let low = t.to_ascii_lowercase();
    for pat in [
        "(could not read",
        "(unreadable",
        "(no selectable text",
        "(scanned pdf",
        "error: could not",
    ] {
        if low.starts_with(pat) {
            return t.to_string();
        }
    }
    String::new()
}

pub fn read_document(path: &Path, start: usize, limit: usize) -> Result<DocReadResult, Unreadable> {
    let pages = read_pages(path)?;
    let full = pages
        .iter()
        .enumerate()
        .map(|(i, p)| {
            if pages.len() > 1 {
                format!("[page {}]\n{}", i + 1, p.trim())
            } else {
                p.trim().to_string()
            }
        })
        .collect::<Vec<_>>()
        .join("\n\n");
    let chars: Vec<char> = full.chars().collect();
    let total = chars.len();
    let from = start.min(total);
    let cap = if limit == 0 { DEFAULT_LIMIT } else { limit };
    let to = from.saturating_add(cap).min(total);
    let slice: String = chars[from..to].iter().collect();
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let scanned = ext == "pdf"
        && !pages.is_empty()
        && pages.iter().map(|p| p.trim().chars().count()).sum::<usize>() < pages.len() * 10;
    Ok(DocReadResult {
        text: if scanned && slice.trim().is_empty() {
            "(scanned PDF: no selectable text; OCR is required to read it)".to_string()
        } else {
            slice
        },
        meta: DocMeta {
            kind: ext,
            from,
            to,
            total,
            more: to < total,
            pages: pages.len(),
            scanned,
        },
    })
}

/// Read raw per-page / per-slide / per-sheet text chunks after safety screening.
pub fn read_pages(path: &Path) -> Result<Vec<String>, Unreadable> {
    if !path.exists() {
        return Err(Unreadable::new(format!(
            "file not found: {}",
            path.display()
        )));
    }
    if let Some(reason) = stick_safety::untrusted::refuse_reason(path) {
        return Err(Unreadable::new(format!("({reason})")));
    }
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    match ext.as_str() {
        "docx" => read_docx_pages(path),
        "pptx" => read_pptx_pages(path),
        "xlsx" => read_xlsx_pages(path),
        "pdf" => read_pdf_pages(path),
        _ => read_text_pages(path),
    }
}

fn read_text_pages(path: &Path) -> Result<Vec<String>, Unreadable> {
    let meta = fs::metadata(path).map_err(|e| Unreadable::new(e.to_string()))?;
    if meta.len() > MAX_TEXT_BYTES {
        return Err(Unreadable::new(format!(
            "(refused: text file exceeds {} MB)",
            MAX_TEXT_BYTES / (1024 * 1024)
        )));
    }
    let bytes = fs::read(path).map_err(|e| Unreadable::new(e.to_string()))?;
    if bytes.starts_with(b"\x7fELF") || bytes.starts_with(b"MZ") {
        return Err(Unreadable::new("(refused: binary executable file)"));
    }
    let text = String::from_utf8_lossy(&bytes).into_owned();
    Ok(vec![text])
}

fn load_zip(path: &Path) -> Result<BTreeMap<String, Vec<u8>>, Unreadable> {
    let bytes = fs::read(path).map_err(|e| Unreadable::new(e.to_string()))?;
    read_zip_entries(&bytes, MAX_ZIP_ENTRIES, MAX_ZIP_EXPANDED)
        .map_err(|e| Unreadable::new(format!("(could not read archive: {e})")))
}

fn strip_xml_tags(xml: &str) -> String {
    static TAG: OnceLock<Regex> = OnceLock::new();
    let re = TAG.get_or_init(|| Regex::new(r"<[^>]+>").unwrap());
    xml_unescape(&re.replace_all(xml, ""))
}

fn read_docx_pages(path: &Path) -> Result<Vec<String>, Unreadable> {
    let entries = load_zip(path)?;
    let doc_bytes = entries
        .get("word/document.xml")
        .ok_or_else(|| Unreadable::new("(could not read docx: missing word/document.xml)"))?;
    let xml = String::from_utf8_lossy(doc_bytes);
    static P_RE: OnceLock<Regex> = OnceLock::new();
    let p_re = P_RE.get_or_init(|| Regex::new(r"(?s)<w:p\b[^>]*>(.*?)</w:p>").unwrap());
    let mut lines = Vec::new();
    for cap in p_re.captures_iter(&xml) {
        let mut inner = cap[1].replace("<w:br/>", "\n").replace("<w:tab/>", "\t");
        inner = strip_xml_tags(&inner);
        let cleaned = inner.trim();
        if !cleaned.is_empty() {
            lines.push(cleaned.to_string());
        }
    }
    if lines.is_empty() {
        let fallback = strip_xml_tags(&xml).split_whitespace().collect::<Vec<_>>().join(" ");
        if !fallback.is_empty() {
            lines.push(fallback);
        }
    }
    Ok(vec![lines.join("\n")])
}

fn slide_number(name: &str) -> Option<usize> {
    let rest = name.strip_prefix("ppt/slides/slide")?;
    let num = rest.strip_suffix(".xml")?;
    num.parse::<usize>().ok()
}

fn read_pptx_pages(path: &Path) -> Result<Vec<String>, Unreadable> {
    let entries = load_zip(path)?;
    let mut slides: Vec<(usize, &Vec<u8>)> = entries
        .iter()
        .filter_map(|(k, v)| slide_number(k).map(|n| (n, v)))
        .collect();
    slides.sort_by_key(|(n, _)| *n);
    if slides.is_empty() {
        return Err(Unreadable::new("(could not read pptx: no slides found)"));
    }
    static T_RE: OnceLock<Regex> = OnceLock::new();
    let t_re = T_RE.get_or_init(|| Regex::new(r"(?s)<a:t\b[^>]*>(.*?)</a:t>").unwrap());
    let mut pages = Vec::new();
    for (_, data) in slides.into_iter().take(MAX_PAGES) {
        let xml = String::from_utf8_lossy(data);
        let mut parts = Vec::new();
        for cap in t_re.captures_iter(&xml) {
            let txt = xml_unescape(&cap[1]).trim().to_string();
            if !txt.is_empty() {
                parts.push(txt);
            }
        }
        pages.push(parts.join("\n"));
    }
    Ok(pages)
}

fn parse_shared_strings(xml: &str) -> Vec<String> {
    static SI_RE: OnceLock<Regex> = OnceLock::new();
    static T_RE: OnceLock<Regex> = OnceLock::new();
    let si_re = SI_RE.get_or_init(|| Regex::new(r"(?s)<si\b[^>]*>(.*?)</si>").unwrap());
    let t_re = T_RE.get_or_init(|| Regex::new(r"(?s)<t\b[^>]*>(.*?)</t>").unwrap());
    let mut out = Vec::new();
    for cap in si_re.captures_iter(xml) {
        let mut s = String::new();
        for tc in t_re.captures_iter(&cap[1]) {
            s.push_str(&xml_unescape(&tc[1]));
        }
        out.push(s);
    }
    out
}

fn col_index_from_ref(cell_ref: &str) -> Option<usize> {
    let letters: String = cell_ref.chars().take_while(|c| c.is_ascii_alphabetic()).collect();
    if letters.is_empty() {
        return None;
    }
    let mut idx = 0usize;
    for b in letters.bytes() {
        idx = idx * 26 + ((b.to_ascii_uppercase() - b'A') as usize + 1);
    }
    Some(idx - 1)
}

fn read_xlsx_pages(path: &Path) -> Result<Vec<String>, Unreadable> {
    let entries = load_zip(path)?;
    let shared: Vec<String> = entries
        .get("xl/sharedStrings.xml")
        .map(|b| parse_shared_strings(&String::from_utf8_lossy(b)))
        .unwrap_or_default();

    // Map rId -> target from xl/_rels/workbook.xml.rels
    let mut rels: HashMap<String, String> = HashMap::new();
    if let Some(b) = entries.get("xl/_rels/workbook.xml.rels") {
        let rxml = String::from_utf8_lossy(b);
        static REL_RE: OnceLock<Regex> = OnceLock::new();
        static ID_RE: OnceLock<Regex> = OnceLock::new();
        static TGT_RE: OnceLock<Regex> = OnceLock::new();
        let rel_re = REL_RE.get_or_init(|| Regex::new(r"<Relationship\b[^>]+>").unwrap());
        let id_re = ID_RE.get_or_init(|| Regex::new(r#"Id="([^"]+)""#).unwrap());
        let tgt_re = TGT_RE.get_or_init(|| Regex::new(r#"Target="([^"]+)""#).unwrap());
        for m in rel_re.find_iter(&rxml) {
            let tag = m.as_str();
            if let (Some(id), Some(tgt)) = (id_re.captures(tag), tgt_re.captures(tag)) {
                let norm = tgt[1].trim_start_matches('/').to_string();
                let full = if norm.starts_with("xl/") {
                    norm
                } else {
                    format!("xl/{norm}")
                };
                rels.insert(id[1].to_string(), full);
            }
        }
    }

    let mut sheets: Vec<(String, String)> = Vec::new();
    if let Some(wb) = entries.get("xl/workbook.xml") {
        let wbxml = String::from_utf8_lossy(wb);
        static SH_RE: OnceLock<Regex> = OnceLock::new();
        static NAME_RE: OnceLock<Regex> = OnceLock::new();
        static RID_RE: OnceLock<Regex> = OnceLock::new();
        let sh_re = SH_RE.get_or_init(|| Regex::new(r"<sheet\b[^>]+>").unwrap());
        let name_re = NAME_RE.get_or_init(|| Regex::new(r#"name="([^"]+)""#).unwrap());
        let rid_re = RID_RE.get_or_init(|| Regex::new(r#"r:id="([^"]+)""#).unwrap());
        for m in sh_re.find_iter(&wbxml) {
            let tag = m.as_str();
            let sname = name_re
                .captures(tag)
                .map(|c| xml_unescape(&c[1]))
                .unwrap_or_else(|| "Sheet".to_string());
            if let Some(rid) = rid_re.captures(tag) {
                if let Some(target) = rels.get(&rid[1]) {
                    sheets.push((sname, target.clone()));
                }
            }
        }
    }
    if sheets.is_empty() {
        let mut keys: Vec<String> = entries
            .keys()
            .filter(|k| k.starts_with("xl/worksheets/sheet") && k.ends_with(".xml"))
            .cloned()
            .collect();
        keys.sort();
        for (i, k) in keys.into_iter().enumerate() {
            sheets.push((format!("Sheet{}", i + 1), k));
        }
    }
    if sheets.is_empty() {
        return Err(Unreadable::new("(could not read xlsx: no sheets found)"));
    }

    static ROW_RE: OnceLock<Regex> = OnceLock::new();
    static CELL_RE: OnceLock<Regex> = OnceLock::new();
    static REF_RE: OnceLock<Regex> = OnceLock::new();
    static TYPE_RE: OnceLock<Regex> = OnceLock::new();
    static VAL_RE: OnceLock<Regex> = OnceLock::new();
    static IT_RE: OnceLock<Regex> = OnceLock::new();
    let row_re = ROW_RE.get_or_init(|| Regex::new(r"(?s)<row\b[^>]*>(.*?)</row>").unwrap());
    let cell_re = CELL_RE.get_or_init(|| Regex::new(r"(?s)<c\b([^>]*)>(.*?)</c>").unwrap());
    let ref_re = REF_RE.get_or_init(|| Regex::new(r#"r="([A-Za-z]+\d+)""#).unwrap());
    let type_re = TYPE_RE.get_or_init(|| Regex::new(r#"t="([^"]+)""#).unwrap());
    let val_re = VAL_RE.get_or_init(|| Regex::new(r"(?s)<v\b[^>]*>(.*?)</v>").unwrap());
    let it_re = IT_RE.get_or_init(|| Regex::new(r"(?s)<t\b[^>]*>(.*?)</t>").unwrap());

    let mut pages = Vec::new();
    for (sname, target) in sheets {
        let Some(data) = entries.get(&target) else {
            continue;
        };
        let xml = String::from_utf8_lossy(data);
        let mut out_lines = vec![format!("# {sname}")];
        for rcap in row_re.captures_iter(&xml) {
            let mut row_vals: Vec<String> = Vec::new();
            for ccap in cell_re.captures_iter(&rcap[1]) {
                let attrs = &ccap[1];
                let body = &ccap[2];
                let col_idx = ref_re
                    .captures(attrs)
                    .and_then(|c| col_index_from_ref(&c[1]))
                    .unwrap_or(row_vals.len());
                while row_vals.len() <= col_idx {
                    row_vals.push(String::new());
                }
                let ctype = type_re.captures(attrs).map(|c| c[1].to_string()).unwrap_or_default();
                let val = if ctype == "inlineStr" {
                    let mut buf = String::new();
                    for t in it_re.captures_iter(body) {
                        buf.push_str(&xml_unescape(&t[1]));
                    }
                    buf
                } else if ctype == "s" {
                    val_re
                        .captures(body)
                        .and_then(|v| v[1].trim().parse::<usize>().ok())
                        .and_then(|i| shared.get(i))
                        .cloned()
                        .unwrap_or_default()
                } else if ctype == "b" {
                    val_re
                        .captures(body)
                        .map(|v| if v[1].trim() == "1" { "TRUE" } else { "FALSE" }.to_string())
                        .unwrap_or_default()
                } else {
                    val_re
                        .captures(body)
                        .map(|v| xml_unescape(&v[1]))
                        .unwrap_or_default()
                };
                row_vals[col_idx] = val;
            }
            if row_vals.iter().any(|s| !s.is_empty()) {
                out_lines.push(row_vals.join("\t"));
            }
        }
        pages.push(out_lines.join("\n"));
    }
    Ok(pages)
}

// ---------------------------------------------------------------- PDF text reader

fn find_subslice(hay: &[u8], needle: &[u8], from: usize) -> Option<usize> {
    hay.get(from..)?
        .windows(needle.len())
        .position(|w| w == needle)
        .map(|i| from + i)
}

fn decode_pdf_literal(bytes: &[u8], mut i: usize) -> (String, usize) {
    let mut out = Vec::new();
    let mut depth = 1usize;
    while i < bytes.len() && depth > 0 {
        let b = bytes[i];
        i += 1;
        match b {
            b'\\' if i < bytes.len() => {
                let esc = bytes[i];
                i += 1;
                match esc {
                    b'n' => out.push(b'\n'),
                    b'r' => out.push(b'\r'),
                    b't' => out.push(b'\t'),
                    b'b' => out.push(0x08),
                    b'f' => out.push(0x0c),
                    b'(' | b')' | b'\\' => out.push(esc),
                    b'0'..=b'7' => {
                        let mut val = (esc - b'0') as u32;
                        for _ in 0..2 {
                            if i < bytes.len() && (b'0'..=b'7').contains(&bytes[i]) {
                                val = val * 8 + (bytes[i] - b'0') as u32;
                                i += 1;
                            } else {
                                break;
                            }
                        }
                        out.push(val as u8);
                    }
                    b'\r' => {
                        if i < bytes.len() && bytes[i] == b'\n' {
                            i += 1;
                        }
                    }
                    b'\n' => {}
                    other => out.push(other),
                }
            }
            b'(' => {
                depth += 1;
                out.push(b'(');
            }
            b')' => {
                depth -= 1;
                if depth > 0 {
                    out.push(b')');
                }
            }
            other => out.push(other),
        }
    }
    (String::from_utf8_lossy(&out).into_owned(), i)
}

fn extract_pdf_stream_text(stream: &[u8]) -> String {
    let mut out = String::new();
    let mut i = 0usize;
    while i < stream.len() {
        match stream[i] {
            b'(' => {
                let (s, nxt) = decode_pdf_literal(stream, i + 1);
                if !s.is_empty() {
                    out.push_str(&s);
                }
                i = nxt;
            }
            b'T' if i + 2 <= stream.len() && matches!(stream[i + 1], b'd' | b'D' | b'*') => {
                out.push('\n');
                i += 2;
            }
            b'T' if i + 2 <= stream.len() && stream[i + 1] == b'j' => {
                out.push(' ');
                i += 2;
            }
            b'E' if i + 2 <= stream.len() && stream[i + 1] == b'T' => {
                out.push('\n');
                i += 2;
            }
            _ => i += 1,
        }
    }
    out.lines()
        .map(|l| l.split_whitespace().collect::<Vec<_>>().join(" "))
        .filter(|l| !l.is_empty())
        .collect::<Vec<_>>()
        .join("\n")
}

/// Extract text streams from PDF 1.x files (uncompressed or `/FlateDecode`).
/// shortcut: does not interpret CMap/ToUnicode or cross-reference object streams;
/// scanned image-only PDFs are detected cleanly (< 10 chars/page) and reported.
fn read_pdf_pages(path: &Path) -> Result<Vec<String>, Unreadable> {
    let data = fs::read(path).map_err(|e| Unreadable::new(e.to_string()))?;
    if !data.starts_with(b"%PDF-") {
        return Err(Unreadable::new("(could not read pdf: missing %PDF- header)"));
    }
    let mut page_texts = Vec::new();
    let mut pos = 0usize;
    while let Some(s_idx) = find_subslice(&data, b"stream", pos) {
        let dict_start = s_idx.saturating_sub(256);
        let dict_slice = String::from_utf8_lossy(&data[dict_start..s_idx]);
        let mut body_start = s_idx + 6;
        if body_start < data.len() && data[body_start] == b'\r' {
            body_start += 1;
        }
        if body_start < data.len() && data[body_start] == b'\n' {
            body_start += 1;
        }
        let Some(end_idx) = find_subslice(&data, b"endstream", body_start) else {
            break;
        };
        let mut raw = &data[body_start..end_idx];
        while raw.ends_with(b"\n") || raw.ends_with(b"\r") {
            raw = &raw[..raw.len() - 1];
        }
        pos = end_idx + 9;
        // Skip binary image streams explicitly.
        if dict_slice.contains("/Subtype /Image") || dict_slice.contains("/Subtype/Image") {
            continue;
        }
        let decoded = if dict_slice.contains("/FlateDecode") {
            match zlib_decompress(raw, 8 * 1024 * 1024) {
                Ok(v) => v,
                Err(_) => continue,
            }
        } else {
            raw.to_vec()
        };
        let txt = extract_pdf_stream_text(&decoded);
        if !txt.trim().is_empty() {
            page_texts.push(txt);
            if page_texts.len() >= MAX_PAGES {
                break;
            }
        }
    }
    if page_texts.is_empty() {
        Ok(vec![String::new()])
    } else {
        Ok(page_texts)
    }
}
