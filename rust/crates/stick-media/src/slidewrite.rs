//! Minimal pure safe Rust `.pptx` OOXML writer mirroring `backend/stick/slidewrite.py`.
//! Round-trips cleanly through `docread::read_document`.

use crate::zip_pure::{build_zip, write_bytes_atomic, xml_escape};
use std::path::Path;

pub const MAX_SLIDES: usize = 200;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Slide {
    pub title: String,
    pub bullets: Vec<String>,
}

pub fn slides_from_text(text: &str) -> Vec<Slide> {
    let mut slides: Vec<Slide> = Vec::new();
    for raw in text.lines() {
        let ln = raw.trim();
        if ln.is_empty() || ln == "---" {
            continue;
        }
        if let Some(h) = ln
            .strip_prefix("## ")
            .or_else(|| ln.strip_prefix("# "))
        {
            slides.push(Slide {
                title: h.trim().to_string(),
                bullets: Vec::new(),
            });
        } else {
            let item = ln
                .strip_prefix("- ")
                .or_else(|| ln.strip_prefix("* "))
                .unwrap_or(ln)
                .trim()
                .to_string();
            if slides.is_empty() {
                slides.push(Slide {
                    title: item,
                    bullets: Vec::new(),
                });
            } else {
                slides.last_mut().unwrap().bullets.push(item);
            }
        }
    }
    normalize_slides(slides)
}

pub fn normalize_slides(slides: Vec<Slide>) -> Vec<Slide> {
    let mut out = Vec::new();
    for s in slides.into_iter().take(MAX_SLIDES) {
        let title = s.title.trim().to_string();
        let bullets: Vec<String> = s
            .bullets
            .into_iter()
            .map(|b| b.trim().to_string())
            .filter(|b| !b.is_empty())
            .collect();
        if !title.is_empty() || !bullets.is_empty() {
            out.push(Slide { title, bullets });
        }
    }
    out
}

pub fn pptx_from_text(text: &str) -> Result<Vec<u8>, String> {
    let slides = slides_from_text(text);
    pptx_from_slides(&slides)
}

pub fn pptx_from_slides(slides: &[Slide]) -> Result<Vec<u8>, String> {
    let norm = normalize_slides(slides.to_vec());
    if norm.is_empty() {
        return Err("no slides to write".to_string());
    }
    if norm.len() > MAX_SLIDES {
        return Err(format!("too many slides (max {MAX_SLIDES})"));
    }

    let mut ct_overrides = vec![
        r#"<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>"#.to_string(),
    ];
    let mut sld_id_lst = String::new();
    let mut pres_rels = Vec::new();
    let mut owned_files: Vec<(String, Vec<u8>)> = Vec::new();

    for (i, slide) in norm.iter().enumerate() {
        let num = i + 1;
        let rid = format!("rId{num}");
        ct_overrides.push(format!(
            r#"<Override PartName="/ppt/slides/slide{num}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>"#
        ));
        sld_id_lst.push_str(&format!(
            r#"<p:sldId id="{}" r:id="{rid}"/>"#,
            255 + num
        ));
        pres_rels.push(format!(
            r#"<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide{num}.xml"/>"#
        ));
        let mut paras = String::new();
        if !slide.title.is_empty() {
            paras.push_str(&format!(
                r#"<a:p><a:r><a:rPr lang="en-US" sz="2800" b="1"/><a:t>{}</a:t></a:r></a:p>"#,
                xml_escape(&slide.title)
            ));
        }
        for b in &slide.bullets {
            paras.push_str(&format!(
                r#"<a:p><a:r><a:rPr lang="en-US" sz="1800"/><a:t>{}</a:t></a:r></a:p>"#,
                xml_escape(b)
            ));
        }
        let sxml = format!(
            r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld><p:spTree>
    <p:sp><p:txBody><a:bodyPr/><a:lstStyle/>{paras}</p:txBody></p:sp>
  </p:spTree></p:cSld>
</p:sld>"#
        );
        owned_files.push((format!("ppt/slides/slide{num}.xml"), sxml.into_bytes()));
    }

    let content_types = format!(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  {}
</Types>"#,
        ct_overrides.join("\n  ")
    );
    let root_rels = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>
</Relationships>"#;
    let pres_xml = format!(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <p:sldIdLst>{sld_id_lst}</p:sldIdLst>
  <p:sldSz cx="9144000" cy="6858000"/>
</p:presentation>"#
    );
    let pres_rels_xml = format!(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  {}
</Relationships>"#,
        pres_rels.join("\n  ")
    );

    owned_files.push(("[Content_Types].xml".to_string(), content_types.into_bytes()));
    owned_files.push(("_rels/.rels".to_string(), root_rels.as_bytes().to_vec()));
    owned_files.push(("ppt/presentation.xml".to_string(), pres_xml.into_bytes()));
    owned_files.push(("ppt/_rels/presentation.xml.rels".to_string(), pres_rels_xml.into_bytes()));

    let refs: Vec<(&str, &[u8])> = owned_files
        .iter()
        .map(|(k, v)| (k.as_str(), v.as_slice()))
        .collect();
    Ok(build_zip(&refs))
}

pub fn write_pptx(path: &Path, slides: &[Slide]) -> Result<usize, String> {
    let bytes = pptx_from_slides(slides)?;
    let n = bytes.len();
    write_bytes_atomic(path, &bytes)?;
    Ok(n)
}
