//! Turn photo transcription text into a clean `.docx` or `.pdf` mirroring
//! `backend/stick/photo_doc.py`.

use crate::docgen::write_pdf;
use crate::photo_pdf::slug;
use crate::zip_pure::{build_zip, write_bytes_atomic, xml_escape};
use std::path::Path;

pub fn wants_document(text: &str) -> bool {
    let low = text.to_ascii_lowercase();
    let wants_doc = ["word doc", "docx", "document", "make a doc", "as a doc", "into a doc"]
        .iter()
        .any(|p| low.contains(p));
    wants_doc
}

pub fn first_heading(text: &str) -> String {
    for raw in text.lines() {
        let ln = raw.trim().trim_start_matches('#').trim();
        if !ln.is_empty() {
            return ln.chars().take(80).collect();
        }
    }
    "Document".to_string()
}

pub fn words(text: &str) -> usize {
    text.split_whitespace().count()
}

pub fn marks(text: &str) -> usize {
    text.matches("[illegible]").count() + text.matches("[unclear]").count()
}

pub fn provenance(source_label: &str, pages: usize, unclear_marks: usize) -> String {
    let mut s = format!("Transcribed from {source_label} ({pages} page");
    if pages != 1 {
        s.push('s');
    }
    s.push(')');
    if unclear_marks > 0 {
        s.push_str(&format!("; {unclear_marks} unclear mark(s)"));
    }
    s.push('.');
    s
}

pub fn doc_filename(title: &str, ext: &str) -> String {
    let e = ext.trim().trim_start_matches('.').to_ascii_lowercase();
    format!("{}.{}", slug(title), if e == "pdf" { "pdf" } else { "docx" })
}

pub fn build_docx(title: &str, body: &str, out_path: &Path) -> Result<usize, String> {
    let mut paras = String::new();
    if !title.trim().is_empty() {
        paras.push_str(&format!(
            r#"<w:p><w:r><w:rPr><w:b/><w:sz w:val="32"/></w:rPr><w:t xml:space="preserve">{}</w:t></w:r></w:p>"#,
            xml_escape(title.trim())
        ));
    }
    for raw in body.lines() {
        let line = raw.trim();
        if line.is_empty() {
            paras.push_str("<w:p/>");
            continue;
        }
        let (is_bold, content) = if let Some(h) = line.strip_prefix("## ").or_else(|| line.strip_prefix("# ")) {
            (true, h.trim())
        } else {
            (false, line)
        };
        if is_bold {
            paras.push_str(&format!(
                r#"<w:p><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">{}</w:t></w:r></w:p>"#,
                xml_escape(content)
            ));
        } else {
            paras.push_str(&format!(
                r#"<w:p><w:r><w:t xml:space="preserve">{}</w:t></w:r></w:p>"#,
                xml_escape(content)
            ));
        }
    }

    let content_types = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"#;
    let root_rels = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"#;
    let doc_xml = format!(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>{paras}</w:body>
</w:document>"#
    );
    let bytes = build_zip(&[
        ("[Content_Types].xml", content_types.as_bytes()),
        ("_rels/.rels", root_rels.as_bytes()),
        ("word/document.xml", doc_xml.as_bytes()),
    ]);
    let n = bytes.len();
    write_bytes_atomic(out_path, &bytes)?;
    Ok(n)
}

pub fn build_pdf(title: &str, body: &str, out_path: &Path) -> Result<usize, String> {
    write_pdf(out_path, title, body, "prose", &[])
}
