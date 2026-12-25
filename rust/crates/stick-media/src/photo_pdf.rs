//! Turn one or more photos into a multi-page PDF mirroring `backend/stick/photo_pdf.py`.
//! shortcut: automatic perspective/deskew preprocessing requires Pillow/OpenCV
//! and is omitted; raw JPEGs are stripped of metadata and embedded directly.

use crate::docgen::build_pdf_with_images;
use crate::vision::{sniff, strip_metadata};
use crate::zip_pure::write_bytes_atomic;
use std::path::Path;

pub fn wants(text: &str) -> bool {
    let low = text.to_ascii_lowercase();
    let mentions_pdf = low.contains("pdf");
    let mentions_photo = [
        "photo", "image", "pic", "scan", "page", "receipt", "convert", "turn into", "make a",
    ]
    .iter()
    .any(|w| low.contains(w));
    mentions_pdf && mentions_photo
}

pub fn slug(raw: &str) -> String {
    let mut out = String::new();
    let mut last_dash = false;
    for ch in raw.trim().to_ascii_lowercase().chars() {
        if ch.is_ascii_alphanumeric() {
            out.push(ch);
            last_dash = false;
        } else if !last_dash && !out.is_empty() {
            out.push('-');
            last_dash = true;
        }
    }
    let s = out.trim_matches('-').chars().take(48).collect::<String>();
    if s.is_empty() {
        "scan".to_string()
    } else {
        s
    }
}

pub fn doc_name(title: &str) -> String {
    format!("{}.pdf", slug(title))
}

pub fn human_size(bytes: usize) -> String {
    if bytes < 1024 {
        format!("{bytes} B")
    } else if bytes < 1024 * 1024 {
        format!("{:.1} KB", bytes as f64 / 1024.0)
    } else {
        format!("{:.1} MB", bytes as f64 / (1024.0 * 1024.0))
    }
}

/// Build a multi-page PDF from `(jpeg_bytes, optional_ocr_text)` pairs.
pub fn build(pages: &[(Vec<u8>, String)], out_path: &Path) -> Result<usize, String> {
    if pages.is_empty() {
        return Err("no photos supplied".to_string());
    }
    let mut prepared = Vec::with_capacity(pages.len());
    for (idx, (bytes, text_layer)) in pages.iter().enumerate() {
        let info = sniff(bytes).ok_or_else(|| format!("photo {} is not a recognized image", idx + 1))?;
        if info.ext != "jpg" {
            return Err(format!(
                "photo {} is {} (pure-Rust photo_pdf embeds JPEG directly without a raster encoder)",
                idx + 1,
                info.ext
            ));
        }
        let clean = strip_metadata(bytes)?;
        let dims = sniff(&clean).unwrap_or(info);
        if dims.width == 0 || dims.height == 0 {
            return Err(format!("photo {} has unreadable dimensions", idx + 1));
        }
        prepared.push((clean, dims.width, dims.height, text_layer.clone()));
    }
    let pdf = build_pdf_with_images(&prepared)?;
    let n = pdf.len();
    write_bytes_atomic(out_path, &pdf)?;
    Ok(n)
}
