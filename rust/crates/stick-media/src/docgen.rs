//! Pure safe Rust PDF 1.4 generator mirroring `backend/stick/docgen.py`.
//! Produces valid `%PDF-1.4` bytes with Helvetica/Helvetica-Bold core fonts,
//! headings, pick boxes, bullet lists, tables, source footers, and JPEG XObject
//! embedding with optional invisible selectable text layers.

use crate::zip_pure::write_bytes_atomic;
use regex::Regex;
use std::path::Path;
use std::sync::OnceLock;

pub const A4_W: f32 = 595.28;
pub const A4_H: f32 = 841.89;
pub const MARGIN: f32 = 48.0;

pub fn has_devanagari(text: &str) -> bool {
    text.chars().any(|c| ('\u{0900}'..='\u{097f}').contains(&c))
}

/// Convert common Unicode punctuation to WinAnsi/ASCII equivalents for core PDF fonts.
pub fn pdf_safe(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        match ch {
            '\u{2018}' | '\u{2019}' => out.push('\''),
            '\u{201c}' | '\u{201d}' => out.push('"'),
            '\u{2013}' | '\u{2014}' => out.push('-'),
            '\u{2026}' => out.push_str("..."),
            '\u{2022}' => out.push('*'),
            '\u{20b9}' => out.push_str("Rs."),
            '\u{00a0}' => out.push(' '),
            '\u{20ac}' => out.push_str("EUR"),
            '\u{00a3}' => out.push_str("GBP"),
            c if c.is_ascii() && (c >= ' ' || c == '\n' || c == '\t') => out.push(c),
            c if ('\u{00a1}'..='\u{00ff}').contains(&c) => out.push(c),
            '\n' | '\t' => out.push(ch),
            _ => out.push('?'),
        }
    }
    out
}

/// Strip internal worker markers (`STATUS: DONE`, `[plan checkpoint]`, etc.).
pub fn strip_worker_marks(text: &str) -> String {
    static STATUS_RE: OnceLock<Regex> = OnceLock::new();
    let re = STATUS_RE
        .get_or_init(|| Regex::new(r"(?im)^\s*STATUS\s*:\s*(?:DONE|PARTIAL|BLOCKED)\s*$").unwrap());
    let cleaned = re.replace_all(text, "");
    cleaned
        .lines()
        .filter(|ln| !ln.trim_start().starts_with("[plan checkpoint]"))
        .collect::<Vec<_>>()
        .join("\n")
        .trim()
        .to_string()
}

fn pdf_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '(' => out.push_str("\\("),
            ')' => out.push_str("\\)"),
            c if (c as u32) <= 0xff => out.push(c),
            _ => out.push('?'),
        }
    }
    out
}

fn wrap_line(text: &str, max_chars: usize) -> Vec<String> {
    let words: Vec<&str> = text.split_whitespace().collect();
    if words.is_empty() {
        return vec![String::new()];
    }
    let mut out = Vec::new();
    let mut cur = String::new();
    for w in words {
        if cur.is_empty() {
            if w.chars().count() > max_chars {
                let mut rest = w;
                while rest.chars().count() > max_chars {
                    let take: String = rest.chars().take(max_chars).collect();
                    let bytes = take.len();
                    out.push(take);
                    rest = &rest[bytes..];
                }
                cur = rest.to_string();
            } else {
                cur = w.to_string();
            }
        } else if cur.chars().count() + 1 + w.chars().count() <= max_chars {
            cur.push(' ');
            cur.push_str(w);
        } else {
            out.push(std::mem::take(&mut cur));
            cur = w.to_string();
        }
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

fn assemble_pdf(objects: Vec<Vec<u8>>) -> Vec<u8> {
    let mut out = Vec::new();
    out.extend_from_slice(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n");
    let mut offsets = vec![0usize; objects.len() + 1];
    for (idx, obj) in objects.iter().enumerate() {
        let obj_num = idx + 1;
        offsets[obj_num] = out.len();
        out.extend_from_slice(format!("{obj_num} 0 obj\n").as_bytes());
        out.extend_from_slice(obj);
        out.extend_from_slice(b"\nendobj\n");
    }
    let xref_pos = out.len();
    out.extend_from_slice(format!("xref\n0 {}\n", objects.len() + 1).as_bytes());
    out.extend_from_slice(b"0000000000 65535 f \n");
    for off in &offsets[1..] {
        out.extend_from_slice(format!("{off:010} 00000 n \n").as_bytes());
    }
    out.extend_from_slice(
        format!(
            "trailer\n<< /Size {} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n",
            objects.len() + 1
        )
        .as_bytes(),
    );
    out
}

/// Build a clean, valid PDF 1.4 document from markdown-like prose/tables.
/// When `kind == "prose"`, pipe-delimited lines stay plain text instead of tables.
pub fn build_pdf(title: &str, body: &str, kind: &str, sources: &[String]) -> Vec<u8> {
    let cleaned = strip_worker_marks(body);
    let safe_title = pdf_safe(title.trim());
    let mut page_streams: Vec<String> = Vec::new();
    let mut cur = String::new();
    let mut y = A4_H - MARGIN;

    let push_page = |cur: &mut String, y: &mut f32, pages: &mut Vec<String>| {
        if !cur.is_empty() {
            pages.push(std::mem::take(cur));
        }
        *y = A4_H - MARGIN;
    };

    let ensure_room = |need: f32, cur: &mut String, y: &mut f32, pages: &mut Vec<String>| {
        if *y - need < MARGIN + 20.0 {
            push_page(cur, y, pages);
        }
    };

    let write_text = |cur: &mut String, x: f32, y_pos: f32, font: &str, size: f32, line: &str| {
        cur.push_str(&format!(
            "BT /{font} {size:.1} Tf {x:.1} {y_pos:.1} Td ({}) Tj ET\n",
            pdf_escape(&pdf_safe(line))
        ));
    };

    if !safe_title.is_empty() {
        for ln in wrap_line(&safe_title, 54) {
            ensure_room(24.0, &mut cur, &mut y, &mut page_streams);
            write_text(&mut cur, MARGIN, y, "F2", 18.0, &ln);
            y -= 24.0;
        }
        y -= 6.0;
        cur.push_str(&format!(
            "0.75 0.75 0.75 RG 0.8 w {MARGIN:.1} {y:.1} m {:.1} {y:.1} l S 0 0 0 RG\n",
            A4_W - MARGIN
        ));
        y -= 16.0;
    }

    let allow_tables = kind != "prose";
    // A body that opens by naming itself would print the title twice.
    let mut first = true;
    for raw in cleaned.lines() {
        let line = raw.trim();
        if line.is_empty() {
            y -= 8.0;
            continue;
        }
        if std::mem::take(&mut first)
            && line.trim_start_matches(['#', ' ']).trim_matches('*').trim().eq_ignore_ascii_case(title.trim())
        {
            continue;
        }
        if let Some(h) = line.strip_prefix("### ") {
            ensure_room(18.0, &mut cur, &mut y, &mut page_streams);
            y -= 4.0;
            write_text(&mut cur, MARGIN, y, "F2", 12.0, h.trim());
            y -= 16.0;
        } else if let Some(h) = line.strip_prefix("## ") {
            ensure_room(22.0, &mut cur, &mut y, &mut page_streams);
            y -= 6.0;
            write_text(&mut cur, MARGIN, y, "F2", 14.0, h.trim());
            y -= 18.0;
        } else if let Some(h) = line.strip_prefix("# ") {
            ensure_room(24.0, &mut cur, &mut y, &mut page_streams);
            y -= 8.0;
            write_text(&mut cur, MARGIN, y, "F2", 16.0, h.trim());
            y -= 20.0;
        } else if let Some(b) = line.strip_prefix("- ").or_else(|| line.strip_prefix("* ")) {
            for (i, seg) in wrap_line(b, 80).into_iter().enumerate() {
                ensure_room(14.0, &mut cur, &mut y, &mut page_streams);
                let prefix = if i == 0 { "* " } else { "  " };
                write_text(&mut cur, MARGIN + 10.0, y, "F1", 10.5, &format!("{prefix}{seg}"));
                y -= 14.0;
            }
        } else if allow_tables && line.contains('|') && line.split('|').count() >= 3 {
            let cells: Vec<&str> = line
                .trim_matches('|')
                .split('|')
                .map(str::trim)
                .collect();
            if cells.iter().all(|c| !c.is_empty() && c.chars().all(|ch| ch == '-' || ch == ':')) {
                continue;
            }
            let row = cells.join("  |  ");
            for seg in wrap_line(&row, 86) {
                ensure_room(13.0, &mut cur, &mut y, &mut page_streams);
                write_text(&mut cur, MARGIN + 4.0, y, "F1", 9.5, &seg);
                y -= 13.0;
            }
        } else if line.to_ascii_lowercase().starts_with("pick:") {
            let lines = wrap_line(line, 78);
            let h = (lines.len() as f32) * 14.0 + 12.0;
            ensure_room(h, &mut cur, &mut y, &mut page_streams);
            cur.push_str(&format!(
                "0.93 0.96 0.99 rg {MARGIN:.1} {:.1} {:.1} {h:.1} re f 0 0 0 rg\n",
                y - h + 10.0,
                A4_W - 2.0 * MARGIN
            ));
            for seg in lines {
                write_text(&mut cur, MARGIN + 8.0, y - 2.0, "F2", 10.5, &seg);
                y -= 14.0;
            }
            y -= 10.0;
        } else {
            for seg in wrap_line(line, 84) {
                ensure_room(14.0, &mut cur, &mut y, &mut page_streams);
                write_text(&mut cur, MARGIN, y, "F1", 10.5, &seg);
                y -= 14.0;
            }
        }
    }

    if !sources.is_empty() {
        ensure_room(24.0, &mut cur, &mut y, &mut page_streams);
        y -= 8.0;
        write_text(&mut cur, MARGIN, y, "F2", 10.0, "Sources:");
        y -= 13.0;
        for src in sources {
            for seg in wrap_line(&format!("- {src}"), 90) {
                ensure_room(12.0, &mut cur, &mut y, &mut page_streams);
                write_text(&mut cur, MARGIN + 6.0, y, "F1", 8.5, &seg);
                y -= 12.0;
            }
        }
    }

    if !cur.is_empty() || page_streams.is_empty() {
        page_streams.push(cur);
    }

    // Object numbering:
    // 1: Catalog, 2: Pages, 3: F1 Helvetica, 4: F2 Helvetica-Bold
    // Then pairs of (Page, ContentStream)
    let mut objects: Vec<Vec<u8>> = vec![Vec::new(), Vec::new(), Vec::new(), Vec::new()];
    let mut kids = Vec::new();
    let total_pages = page_streams.len();
    for (idx, mut stream) in page_streams.into_iter().enumerate() {
        stream.push_str(&format!(
            "BT /F1 8.5 Tf {:.1} 26.0 Td (Page {} of {}) Tj ET\n",
            A4_W / 2.0 - 24.0,
            idx + 1,
            total_pages
        ));
        let page_id = objects.len() + 1;
        let content_id = page_id + 1;
        kids.push(format!("{page_id} 0 R"));
        objects.push(
            format!(
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {A4_W:.2} {A4_H:.2}] \
                 /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_id} 0 R >>"
            )
            .into_bytes(),
        );
        let sb = stream.into_bytes();
        let mut cobj = format!("<< /Length {} >>\nstream\n", sb.len()).into_bytes();
        cobj.extend_from_slice(&sb);
        cobj.extend_from_slice(b"\nendstream");
        objects.push(cobj);
    }

    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>".to_vec();
    objects[1] = format!(
        "<< /Type /Pages /Kids [{}] /Count {} >>",
        kids.join(" "),
        kids.len()
    )
    .into_bytes();
    objects[2] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>".to_vec();
    objects[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>".to_vec();

    assemble_pdf(objects)
}

/// Write `build_pdf` atomically to `out_path`.
pub fn write_pdf(
    out_path: &Path,
    title: &str,
    body: &str,
    kind: &str,
    sources: &[String],
) -> Result<usize, String> {
    let bytes = build_pdf(title, body, kind, sources);
    let len = bytes.len();
    write_bytes_atomic(out_path, &bytes)?;
    Ok(len)
}

/// Build a PDF embedding one JPEG per page (`(jpeg_bytes, width, height, text_layer)`).
/// When `text_layer` is non-empty, it is drawn invisibly (`3 Tr`) so the PDF stays searchable.
pub fn build_pdf_with_images(pages: &[(Vec<u8>, u32, u32, String)]) -> Result<Vec<u8>, String> {
    if pages.is_empty() {
        return Err("no images provided".to_string());
    }
    let mut objects: Vec<Vec<u8>> = vec![Vec::new(), Vec::new(), Vec::new()];
    let mut kids = Vec::new();
    for (idx, (jpeg, w, h, layer)) in pages.iter().enumerate() {
        if *w == 0 || *h == 0 || jpeg.is_empty() {
            return Err(format!("page {} has invalid image dimensions", idx + 1));
        }
        let img_id = objects.len() + 1;
        let page_id = img_id + 1;
        let content_id = img_id + 2;
        let im_name = format!("Im{}", idx + 1);

        let mut iobj = format!(
            "<< /Type /XObject /Subtype /Image /Width {w} /Height {h} \
             /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {} >>\nstream\n",
            jpeg.len()
        )
        .into_bytes();
        iobj.extend_from_slice(jpeg);
        iobj.extend_from_slice(b"\nendstream");
        objects.push(iobj);

        let scale = ((A4_W - 36.0) / (*w as f32)).min((A4_H - 36.0) / (*h as f32));
        let dw = (*w as f32) * scale;
        let dh = (*h as f32) * scale;
        let ox = (A4_W - dw) / 2.0;
        let oy = (A4_H - dh) / 2.0;

        let mut stream = format!("q {dw:.2} 0 0 {dh:.2} {ox:.2} {oy:.2} cm /{im_name} Do Q\n");
        if !layer.trim().is_empty() {
            stream.push_str("BT 3 Tr /F1 8 Tf 20 800 Td ");
            for ln in layer.lines().take(80) {
                stream.push_str(&format!("({}) Tj 0 -10 Td ", pdf_escape(&pdf_safe(ln))));
            }
            stream.push_str("ET\n");
        }
        kids.push(format!("{page_id} 0 R"));
        objects.push(
            format!(
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {A4_W:.2} {A4_H:.2}] \
                 /Resources << /Font << /F1 3 0 R >> /XObject << /{im_name} {img_id} 0 R >> >> \
                 /Contents {content_id} 0 R >>"
            )
            .into_bytes(),
        );
        let sb = stream.into_bytes();
        let mut cobj = format!("<< /Length {} >>\nstream\n", sb.len()).into_bytes();
        cobj.extend_from_slice(&sb);
        cobj.extend_from_slice(b"\nendstream");
        objects.push(cobj);
    }
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>".to_vec();
    objects[1] = format!(
        "<< /Type /Pages /Kids [{}] /Count {} >>",
        kids.join(" "),
        kids.len()
    )
    .into_bytes();
    objects[2] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>".to_vec();
    Ok(assemble_pdf(objects))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_body_that_repeats_the_title_prints_it_once() {
        let pdf = build_pdf("Goa Packing List", "# Goa packing list\n\nSocks", "doc", &[]);
        let text = String::from_utf8_lossy(&pdf).to_ascii_lowercase();
        assert_eq!(text.matches("(goa packing list) tj").count(), 1);
        assert!(text.contains("(socks) tj"));
    }
}
