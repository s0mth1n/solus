//! Outbound file delivery rules implementing VISION V59, V60, V61, and V62.
//! - V59: Keep disk name; only junk scratch names take the job title.
//! - V60: Every file message carries its own text; docs one per message;
//!   photos as one album; zip only when asked.
//! - V61: Nothing outside `work_dir` is sent; no path (including relative
//!   `out/w34/r.md`) reaches a spoken line.
//! - V62: Failed sends report why in plain words and never record `sent_files`.

use regex::Regex;
use std::path::{Component, Path, PathBuf};
use std::sync::OnceLock;
use stick_core::Store;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DeliveryBatch {
    Document {
        path: PathBuf,
        display_name: String,
        caption: String,
    },
    PhotoAlbum {
        items: Vec<(PathBuf, String)>,
        caption: String,
    },
    Zip {
        paths: Vec<PathBuf>,
        display_name: String,
        caption: String,
    },
}

fn is_photo_path(p: &Path) -> bool {
    matches!(
        p.extension()
            .and_then(|e| e.to_str())
            .unwrap_or("")
            .to_ascii_lowercase()
            .as_str(),
        "jpg" | "jpeg" | "png" | "gif" | "webp" | "bmp"
    )
}

/// The path to send: a copy under the job's title when the file has a
/// throwaway name, the file itself otherwise (VISION V59).
pub(crate) fn renamed_for_sending(path: &Path, root: &Path, title: &str) -> PathBuf {
    let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
        return path.to_path_buf();
    };
    if !is_scratch_name(name) {
        return path.to_path_buf();
    }
    let ext = path.extension().and_then(|e| e.to_str()).unwrap_or("");
    let mut better = slug_title(title);
    if !ext.is_empty() {
        better = format!("{better}.{ext}");
    }
    let dir = root.join(".send");
    let target = dir.join(&better);
    let copied = std::fs::create_dir_all(&dir).and_then(|_| std::fs::copy(path, &target));
    match copied {
        Ok(_) => target,
        Err(_) => path.to_path_buf(),
    }
}

/// Detect junk scratch filenames (`tmp123.pdf`, `out.txt`, `output.md`, hex ids).
pub fn is_scratch_name(name: &str) -> bool {
    let stem = Path::new(name)
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if stem.is_empty() {
        return true;
    }
    if matches!(
        stem.as_str(),
        "tmp" | "temp" | "out" | "output" | "result" | "file" | "doc" | "draft" | "untitled" | "r"
    ) {
        return true;
    }
    if stem.starts_with("tmp_") || stem.starts_with("tmp-") || stem.starts_with("scratch_") {
        return true;
    }
    // Pure hex string of 8+ chars looks like a generated scratch id.
    stem.len() >= 8 && stem.chars().all(|c| c.is_ascii_hexdigit() || c == '-' || c == '_')
}

fn slug_title(title: &str) -> String {
    let mut out = String::new();
    let mut dash = false;
    for ch in title.trim().to_ascii_lowercase().chars() {
        if ch.is_ascii_alphanumeric() {
            out.push(ch);
            dash = false;
        } else if !dash && !out.is_empty() {
            out.push('-');
            dash = true;
        }
    }
    let trimmed = out.trim_matches('-').chars().take(48).collect::<String>();
    if trimmed.is_empty() {
        "result".to_string()
    } else {
        trimmed
    }
}

/// VISION V59: keep the file's real disk name; only junk scratch names adopt `job_title`.
pub fn display_filename(path: &Path, job_title: &str) -> String {
    let base = path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("file");
    if !is_scratch_name(base) {
        return base.to_string();
    }
    match path.extension().and_then(|e| e.to_str()) {
        Some(ext) if !ext.is_empty() => format!("{}.{ext}", slug_title(job_title)),
        _ => slug_title(job_title),
    }
}

/// Check that `path` sits strictly inside `work_dir` (refuses traversal & symlinks outside).
pub fn ensure_inside_workdir(path: &Path, work_dir: &Path) -> Result<PathBuf, String> {
    if path.components().any(|c| matches!(c, Component::ParentDir)) {
        return Err(format!(
            "refused to send {}: path escapes the working folder",
            path.display()
        ));
    }
    let joined = if path.is_absolute() {
        path.to_path_buf()
    } else {
        work_dir.join(path)
    };
    let canon_dir = std::fs::canonicalize(work_dir)
        .map_err(|_| "working folder does not exist".to_string())?;
    let canon_file = std::fs::canonicalize(&joined)
        .map_err(|_| format!("file is missing or unreadable: {}", joined.display()))?;
    if !canon_file.starts_with(&canon_dir) {
        return Err(format!(
            "refused to send {}: outside the job's working folder",
            path.file_name().and_then(|s| s.to_str()).unwrap_or("file")
        ));
    }
    Ok(canon_file)
}

/// Build outbound delivery batches strictly honoring VISION V59, V60, and V61.
pub fn plan_file_delivery(
    files: &[PathBuf],
    work_dir: &Path,
    job_title: &str,
    caption: &str,
    asked_for_zip: bool,
) -> Result<Vec<DeliveryBatch>, String> {
    if files.is_empty() {
        return Ok(Vec::new());
    }
    let clean_caption = if caption.trim().is_empty() {
        format!("Here is the output for {}.", job_title.trim())
    } else {
        caption.trim().to_string()
    };

    let mut safe_files = Vec::with_capacity(files.len());
    for f in files {
        let verified = ensure_inside_workdir(f, work_dir)?;
        let disp = display_filename(&verified, job_title);
        safe_files.push((verified, disp));
    }

    if asked_for_zip && safe_files.len() > 1 {
        let paths = safe_files.into_iter().map(|(p, _)| p).collect();
        return Ok(vec![DeliveryBatch::Zip {
            paths,
            display_name: format!("{}.zip", slug_title(job_title)),
            caption: clean_caption,
        }]);
    }

    let mut batches = Vec::new();
    let mut photos = Vec::new();
    for (p, disp) in safe_files {
        if is_photo_path(&p) {
            photos.push((p, disp));
        } else {
            batches.push(DeliveryBatch::Document {
                path: p,
                display_name: disp,
                caption: clean_caption.clone(),
            });
        }
    }
    if !photos.is_empty() {
        batches.push(DeliveryBatch::PhotoAlbum {
            items: photos,
            caption: clean_caption,
        });
    }
    Ok(batches)
}

/// VISION V61: strip filesystem paths (both absolute `/a/b/c` and relative
/// `out/w34/r.md` or `./foo.txt`) from text before sending it to speech/TTS.
pub fn spoken_safe(text: &str) -> String {
    static REL_OR_ABS: OnceLock<Regex> = OnceLock::new();
    let re = REL_OR_ABS.get_or_init(|| {
        Regex::new(r"(?i)(?:(?:/|\./|\.\./)[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+|\b(?:out|data|tmp|home|var|etc|work)/[A-Za-z0-9._/-]+)").unwrap()
    });
    let stripped = re.replace_all(text, "the file");
    stripped
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

/// A job's own folder is never read out to him: the file keeps its name and
/// loses the path. Links are left alone (VISION V61).
pub fn hide_job_folders(text: &str) -> String {
    static FOLDER: OnceLock<Regex> = OnceLock::new();
    let re = FOLDER.get_or_init(|| {
        Regex::new(r#"(^|[\s"'`(\[])(?:(?:/[^\s"'`()]*?/)|(?:\./))?out/w\d+/"#)
            .expect("fixed pattern")
    });
    re.replace_all(text, "$1").into_owned()
}

/// VISION V62: record `sent_files` ONLY when the transport confirmed delivery;
/// on failure return a plain-word explanation and write nothing to `sent_files`.
pub fn finalize_file_delivery(
    store: &dyn Store,
    kind: &str,
    display_name: &str,
    path: &Path,
    send_result: Result<Option<String>, String>,
    task_id: Option<i64>,
    now: f64,
) -> Result<i64, String> {
    match send_result {
        Ok(mid) => store
            .sent_file_add(
                kind,
                display_name,
                &path.to_string_lossy(),
                mid.as_deref(),
                task_id,
                now,
            )
            .map_err(|e| format!("sent {display_name}, but failed to log it: {e}")),
        Err(why) => Err(format!(
            "Could not send {display_name}: {}",
            why.trim().trim_end_matches('.')
        )),
    }
}

#[cfg(test)]
mod rename_tests {
    use super::*;

    #[test]
    fn job_folders_go_and_links_stay() {
        assert_eq!(hide_job_folders("Saved at out/w3/a.md."), "Saved at a.md.");
        assert_eq!(hide_job_folders("See /srv/x/out/w12/r.pdf\nnow"), "See r.pdf\nnow");
        assert_eq!(
            hide_job_folders("https://example.com/out/w3/a.md"),
            "https://example.com/out/w3/a.md"
        );
    }

    #[test]
    fn a_throwaway_name_takes_the_job_title_and_a_real_one_stays() {
        let root = std::env::temp_dir().join(format!("stick-rename-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        std::fs::write(root.join("output.md"), "x").unwrap();
        std::fs::write(root.join("budget.md"), "x").unwrap();
        let sent = renamed_for_sending(&root.join("output.md"), &root, "Phone comparison");
        assert_eq!(sent.file_name().unwrap(), "phone-comparison.md");
        assert!(sent.is_file());
        let kept = renamed_for_sending(&root.join("budget.md"), &root, "Phone comparison");
        assert_eq!(kept.file_name().unwrap(), "budget.md");
        let _ = std::fs::remove_dir_all(&root);
    }
}
