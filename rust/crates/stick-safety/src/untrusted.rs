//! Pre-parse safety screening for hostile incoming files (magic bytes, zip
//! bombs, macros, embedded executables, active PDF actions).
//! Ported from `backend/stick/untrusted.py`.
//!
//! Full sandboxed subprocess extraction belongs to `stick-media` (Phase 3);
//! this module provides the pure-Rust `sniff` and `refuse_reason` gate without
//! requiring external zip crates (reads the ZIP central directory directly).

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;
use std::sync::OnceLock;

use regex::Regex;

pub const MAX_BYTES: u64 = 40 * 1024 * 1024;
pub const MAX_ENTRIES: usize = 2000;
pub const MAX_RATIO: f64 = 120.0;
pub const MAX_PAGES: usize = 300;
pub const MAX_DEPTH: usize = 12;
pub const MAX_CHARS: usize = 20_000;
pub const TIMEOUT_S: u64 = 30;
pub const MEM_MB: u64 = 512;
pub const CPU_S: u64 = 20;
pub const FSIZE_MB: u64 = 64;
pub const NOFILE: u64 = 64;

const MAGIC: &[(&[u8], &str)] = &[
    (b"%PDF-", "pdf"),
    (b"PK\x03\x04", "zip"),
    (b"\x7fELF", "elf"),
    (b"MZ", "pe"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"GIF8", "gif"),
    (b"\xd0\xcf\x11\xe0", "ole"),
];

fn expected_kind(ext: &str) -> &'static str {
    match ext {
        ".pdf" => "pdf",
        ".docx" | ".xlsx" | ".pptx" | ".docm" | ".xlsm" | ".pptm" | ".odt" | ".ods" | ".epub" => {
            "zip"
        }
        ".doc" | ".xls" | ".ppt" => "ole",
        ".png" => "png",
        ".jpg" | ".jpeg" => "jpeg",
        ".gif" => "gif",
        _ => "",
    }
}

fn macro_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(r"(?i)(vbaProject\.bin|word/vbaData\.xml|xl/vbaProject\.bin|ppt/vbaProject\.bin)")
            .unwrap()
    })
}

fn exec_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?i)\.(exe|dll|scr|com|bat|cmd|ps1|vbs|js|jar|so)$").unwrap())
}

fn pdf_active_bytes(blob: &[u8]) -> bool {
    const NEEDLES: &[&[u8]] = &[
        b"/Launch",
        b"/JavaScript",
        b"/JS",
        b"/EmbeddedFile",
        b"/RichMedia",
    ];
    NEEDLES.iter().any(|needle| {
        blob.windows(needle.len()).any(|w| w == *needle)
    })
}

#[derive(Clone, Debug, Default)]
pub struct FileInfo {
    pub kind: String,
    pub ext: String,
    pub size: u64,
    pub mismatch: bool,
    pub has_macro: bool,
    pub has_exec: bool,
    pub active_pdf: bool,
    pub entries: usize,
    pub ratio: f64,
    pub malformed: bool,
}

fn u16_le(b: &[u8], off: usize) -> u16 {
    u16::from_le_bytes([b[off], b[off + 1]])
}

fn u32_le(b: &[u8], off: usize) -> u32 {
    u32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}

/// Inspect the ZIP central directory directly without decompressing any member.
fn inspect_zip(file: &mut File, size: u64, info: &mut FileInfo) {
    let tail_len = size.min(65536 + 22) as usize;
    if file.seek(SeekFrom::End(-(tail_len as i64))).is_err() {
        info.malformed = true;
        return;
    }
    let mut tail = vec![0u8; tail_len];
    if file.read_exact(&mut tail).is_err() {
        info.malformed = true;
        return;
    }
    let Some(eocd_pos) = (0..=tail.len().saturating_sub(22))
        .rev()
        .find(|&i| tail[i..i + 4] == [0x50, 0x4b, 0x05, 0x06])
    else {
        info.malformed = true;
        return;
    };
    let cd_size = u32_le(&tail, eocd_pos + 12) as u64;
    let cd_off = u32_le(&tail, eocd_pos + 16) as u64;
    if cd_off.saturating_add(cd_size) > size || cd_size > 16 * 1024 * 1024 {
        info.malformed = true;
        return;
    }
    if file.seek(SeekFrom::Start(cd_off)).is_err() {
        info.malformed = true;
        return;
    }
    let mut cd = vec![0u8; cd_size as usize];
    if file.read_exact(&mut cd).is_err() {
        info.malformed = true;
        return;
    }
    let mut pos = 0usize;
    let mut count = 0usize;
    let mut expanded: u64 = 0;
    let mut packed: u64 = 0;
    while pos + 46 <= cd.len() && count <= MAX_ENTRIES {
        if cd[pos..pos + 4] != [0x50, 0x4b, 0x01, 0x02] {
            info.malformed = true;
            return;
        }
        let comp = u32_le(&cd, pos + 20) as u64;
        let uncomp = u32_le(&cd, pos + 24) as u64;
        let name_len = u16_le(&cd, pos + 28) as usize;
        let extra_len = u16_le(&cd, pos + 30) as usize;
        let comment_len = u16_le(&cd, pos + 32) as usize;
        let header_end = pos + 46 + name_len + extra_len + comment_len;
        if header_end > cd.len() {
            info.malformed = true;
            return;
        }
        let name = String::from_utf8_lossy(&cd[pos + 46..pos + 46 + name_len]);
        count += 1;
        if count <= MAX_ENTRIES {
            expanded = expanded.saturating_add(uncomp);
            packed = packed.saturating_add(comp.max(1));
        }
        if macro_re().is_match(&name) {
            info.has_macro = true;
        }
        if exec_re().is_match(&name) {
            info.has_exec = true;
        }
        pos = header_end;
    }
    info.entries = count;
    if packed > 0 {
        info.ratio = ((expanded as f64 / packed as f64) * 10.0).round() / 10.0;
    }
}

pub fn sniff(path: &Path) -> FileInfo {
    let ext = path
        .extension()
        .map(|s| format!(".{}", s.to_string_lossy().to_lowercase()))
        .unwrap_or_default();
    let mut info = FileInfo {
        ext: ext.clone(),
        ..FileInfo::default()
    };
    let Ok(mut f) = File::open(path) else {
        return info;
    };
    let Ok(meta) = f.metadata() else {
        return info;
    };
    info.size = meta.len();
    let mut head = [0u8; 8];
    let n = f.read(&mut head).unwrap_or(0);
    for (magic, kind) in MAGIC {
        if head[..n].starts_with(magic) {
            info.kind = (*kind).to_string();
            break;
        }
    }
    let want = expected_kind(&ext);
    info.mismatch = !want.is_empty() && !info.kind.is_empty() && want != info.kind;
    if info.kind == "zip" {
        inspect_zip(&mut f, info.size, &mut info);
    } else if info.kind == "pdf" && f.seek(SeekFrom::Start(0)).is_ok() {
        let mut blob = vec![0u8; (info.size.min(400_000)) as usize];
        if let Ok(got) = f.read(&mut blob) {
            info.active_pdf = pdf_active_bytes(&blob[..got]);
        }
    }
    info
}

pub fn refuse_reason(path: &Path) -> Option<String> {
    let info = sniff(path);
    let name = path
        .file_name()
        .map(|s| s.to_string_lossy().into_owned())
        .unwrap_or_default();
    if info.size > MAX_BYTES {
        return Some(format!(
            "refused: {name} is {} MB and the limit for a file I read is {} MB. Nothing was opened.",
            info.size / (1024 * 1024),
            MAX_BYTES / (1024 * 1024)
        ));
    }
    if info.mismatch {
        return Some(format!(
            "refused: {name} is named {} but the bytes are {}, so I have not opened it. A file whose type does not match its name is not read.",
            info.ext, info.kind
        ));
    }
    if info.has_macro {
        return Some(format!(
            "refused: {name} carries a macro (a vbaProject part), so I will not open it. Send the document as PDF or without macros."
        ));
    }
    if info.has_exec {
        return Some(format!(
            "refused: {name} has an executable inside it, so I will not open it. Nothing was run and nothing was extracted."
        ));
    }
    if info.active_pdf {
        return Some(format!(
            "refused: {name} is a PDF with a launch or JavaScript action in it, so I will not open it. A document is read as text, never as something that runs."
        ));
    }
    if info.entries > MAX_ENTRIES {
        return Some(format!(
            "refused: {name} is an archive with more than {MAX_ENTRIES} parts, which is not a document. Nothing was opened."
        ));
    }
    if info.ratio > MAX_RATIO {
        return Some(format!(
            "refused: {name} expands {:.0} times over (limit {MAX_RATIO:.0}), which is a zip bomb shape, not a document. Nothing was extracted.",
            info.ratio
        ));
    }
    if info.malformed {
        return Some(format!(
            "refused: {name} is a malformed archive and I could not read its index. Nothing was opened."
        ));
    }
    None
}
