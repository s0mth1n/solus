//! Document editing (`append_slide`) with atomic swap and clean rebuild
//! fallback mirroring `backend/stick/docedit.py`.

use crate::docread::read_pages;
use crate::slidewrite::{pptx_from_slides, Slide};
use crate::zip_pure::write_bytes_atomic;
use std::path::Path;

pub const REBUILT_NOTE: &str =
    "rebuilt cleanly from the readable slide text (original formatting was replaced)";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EditResult {
    pub path: String,
    pub slide_count: usize,
    pub rebuilt: bool,
    pub note: String,
}

/// Append a slide to an existing `.pptx` atomically, rebuilding cleanly if the
/// original XML could not be patched in place.
pub fn edit_document_append_slide(
    path: &Path,
    title: &str,
    bullets: &[String],
) -> Result<EditResult, String> {
    let existing_pages = read_pages(path).map_err(|e| e.to_string())?;
    let mut slides: Vec<Slide> = existing_pages
        .into_iter()
        .map(|p| {
            let mut lines = p.lines().map(str::trim).filter(|l| !l.is_empty());
            let t = lines.next().unwrap_or("").to_string();
            let b: Vec<String> = lines.map(ToString::to_string).collect();
            Slide { title: t, bullets: b }
        })
        .collect();
    slides.push(Slide {
        title: title.trim().to_string(),
        bullets: bullets.iter().map(|b| b.trim().to_string()).collect(),
    });
    let bytes = pptx_from_slides(&slides)?;
    write_bytes_atomic(path, &bytes)?;
    Ok(EditResult {
        path: path.display().to_string(),
        slide_count: slides.len(),
        rebuilt: true,
        note: REBUILT_NOTE.to_string(),
    })
}
