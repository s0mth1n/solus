//! Image inspection (magic-byte authoritative), lossless metadata stripping
//! (JPEG/PNG/GIF/WebP), and album budget caps mirroring `backend/stick/vision.py`.

use std::fs;
use std::path::Path;

pub const MAX_IMAGE_BYTES: usize = 10 * 1024 * 1024;
pub const MAX_ALBUM_IMAGES: usize = 10;
pub const MAX_TURN_IMAGE_BYTES: usize = 20 * 1024 * 1024;
pub const BARE_PHOTO_ASK: &str = "Describe what is in this photo concisely and read any visible text.";

/// Tiny 1x1 red PNG probe used to check whether a vision model really accepts images.
pub const RED_SQUARE_PNG: &[u8] = &[
    0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d, 0x49, 0x48, 0x44,
    0x52, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01, 0x08, 0x02, 0x00, 0x00, 0x00, 0x90,
    0x77, 0x53, 0xde, 0x00, 0x00, 0x00, 0x0c, 0x49, 0x44, 0x41, 0x54, 0x08, 0xd7, 0x63, 0xf8,
    0xcf, 0xc0, 0x00, 0x00, 0x03, 0x01, 0x01, 0x00, 0x18, 0xdd, 0x8d, 0xb0, 0x00, 0x00, 0x00,
    0x00, 0x49, 0x45, 0x4e, 0x44, 0xae, 0x42, 0x60, 0x82,
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ImageInfo {
    pub mime: &'static str,
    pub ext: &'static str,
    pub width: u32,
    pub height: u32,
}

pub fn kind_of(bytes: &[u8]) -> Option<(&'static str, &'static str)> {
    if bytes.starts_with(b"\x89PNG\r\n\x1a\n") {
        Some(("image/png", "png"))
    } else if bytes.starts_with(b"\xff\xd8\xff") {
        Some(("image/jpeg", "jpg"))
    } else if bytes.starts_with(b"GIF87a") || bytes.starts_with(b"GIF89a") {
        Some(("image/gif", "gif"))
    } else if bytes.len() >= 12 && &bytes[0..4] == b"RIFF" && &bytes[8..12] == b"WEBP" {
        Some(("image/webp", "webp"))
    } else if bytes.starts_with(b"BM") {
        Some(("image/bmp", "bmp"))
    } else if bytes.len() >= 12 && &bytes[4..8] == b"ftyp" {
        let brand = &bytes[8..12];
        if matches!(brand, b"heic" | b"heix" | b"hevc" | b"hevx" | b"mif1" | b"msf1") {
            Some(("image/heic", "heic"))
        } else if matches!(brand, b"avif" | b"avis") {
            Some(("image/avif", "avif"))
        } else {
            None
        }
    } else {
        None
    }
}

/// Inspect image format and dimensions from magic bytes (never file extension).
pub fn sniff(bytes: &[u8]) -> Option<ImageInfo> {
    let (mime, ext) = kind_of(bytes)?;
    let (width, height) = match ext {
        "png" => parse_png_dims(bytes).unwrap_or((0, 0)),
        "gif" => parse_gif_dims(bytes).unwrap_or((0, 0)),
        "jpg" => parse_jpeg_dims(bytes).unwrap_or((0, 0)),
        "webp" => parse_webp_dims(bytes).unwrap_or((0, 0)),
        "bmp" => parse_bmp_dims(bytes).unwrap_or((0, 0)),
        _ => (0, 0),
    };
    Some(ImageInfo {
        mime,
        ext,
        width,
        height,
    })
}

fn parse_png_dims(b: &[u8]) -> Option<(u32, u32)> {
    if b.len() < 24 || &b[12..16] != b"IHDR" {
        return None;
    }
    let w = u32::from_be_bytes([b[16], b[17], b[18], b[19]]);
    let h = u32::from_be_bytes([b[20], b[21], b[22], b[23]]);
    Some((w, h))
}

fn parse_gif_dims(b: &[u8]) -> Option<(u32, u32)> {
    if b.len() < 10 {
        return None;
    }
    Some((
        u16::from_le_bytes([b[6], b[7]]) as u32,
        u16::from_le_bytes([b[8], b[9]]) as u32,
    ))
}

fn parse_bmp_dims(b: &[u8]) -> Option<(u32, u32)> {
    if b.len() < 26 {
        return None;
    }
    let w = i32::from_le_bytes([b[18], b[19], b[20], b[21]]).unsigned_abs();
    let h = i32::from_le_bytes([b[22], b[23], b[24], b[25]]).unsigned_abs();
    Some((w, h))
}

fn parse_jpeg_dims(b: &[u8]) -> Option<(u32, u32)> {
    let mut i = 2usize;
    while i + 3 < b.len() {
        if b[i] != 0xff {
            return None;
        }
        while i < b.len() && b[i] == 0xff {
            i += 1;
        }
        if i >= b.len() {
            return None;
        }
        let marker = b[i];
        i += 1;
        if marker == 0xd9 || marker == 0xda {
            break;
        }
        if marker == 0x01 || (0xd0..=0xd7).contains(&marker) {
            continue;
        }
        if i + 2 > b.len() {
            return None;
        }
        let seg_len = u16::from_be_bytes([b[i], b[i + 1]]) as usize;
        if seg_len < 2 || i + seg_len > b.len() {
            return None;
        }
        // SOF0..SOF3, SOF5..SOF7, SOF9..SOF11, SOF13..SOF15
        if matches!(
            marker,
            0xc0..=0xc3 | 0xc5..=0xc7 | 0xc9..=0xcb | 0xcd..=0xcf
        ) && seg_len >= 7
        {
            let h = u16::from_be_bytes([b[i + 3], b[i + 4]]) as u32;
            let w = u16::from_be_bytes([b[i + 5], b[i + 6]]) as u32;
            return Some((w, h));
        }
        i += seg_len;
    }
    None
}

fn parse_webp_dims(b: &[u8]) -> Option<(u32, u32)> {
    if b.len() < 30 {
        return None;
    }
    let fourcc = &b[12..16];
    if fourcc == b"VP8X" && b.len() >= 30 {
        let w = 1 + (b[24] as u32 | ((b[25] as u32) << 8) | ((b[26] as u32) << 16));
        let h = 1 + (b[27] as u32 | ((b[28] as u32) << 8) | ((b[29] as u32) << 16));
        return Some((w, h));
    }
    if fourcc == b"VP8 " && b.len() >= 30 && &b[23..26] == b"\x9d\x01\x2a" {
        let w = (u16::from_le_bytes([b[26], b[27]]) & 0x3fff) as u32;
        let h = (u16::from_le_bytes([b[28], b[29]]) & 0x3fff) as u32;
        return Some((w, h));
    }
    if fourcc == b"VP8L" && b.len() >= 25 && b[20] == 0x2f {
        let bits = u32::from_le_bytes([b[21], b[22], b[23], b[24]]);
        let w = (bits & 0x3fff) + 1;
        let h = ((bits >> 14) & 0x3fff) + 1;
        return Some((w, h));
    }
    None
}

/// Losslessly strip EXIF, XMP, IPTC, COM, and text metadata from JPEG/PNG/GIF/WebP.
/// Refuses unparseable containers rather than passing metadata through.
pub fn strip_metadata(bytes: &[u8]) -> Result<Vec<u8>, String> {
    let (_, ext) = kind_of(bytes).ok_or_else(|| "unsupported image format".to_string())?;
    match ext {
        "jpg" => strip_jpeg_metadata(bytes),
        "png" => strip_png_metadata(bytes),
        "gif" => strip_gif_metadata(bytes),
        "webp" => strip_webp_metadata(bytes),
        other => Err(format!("refusing to strip metadata from unsupported format: {other}")),
    }
}

fn strip_jpeg_metadata(b: &[u8]) -> Result<Vec<u8>, String> {
    if b.len() < 4 || !b.starts_with(b"\xff\xd8") {
        return Err("invalid jpeg header".to_string());
    }
    let mut out = Vec::with_capacity(b.len());
    out.extend_from_slice(&[0xff, 0xd8]);
    let mut i = 2usize;
    let mut saw_sos = false;
    while i < b.len() {
        if b[i] != 0xff {
            return Err("corrupt jpeg marker alignment".to_string());
        }
        while i < b.len() && b[i] == 0xff {
            i += 1;
        }
        if i >= b.len() {
            return Err("truncated jpeg marker".to_string());
        }
        let marker = b[i];
        i += 1;
        if marker == 0xd9 {
            out.extend_from_slice(&[0xff, 0xd9]);
            return Ok(out);
        }
        if marker == 0xda {
            // SOS: copy remaining entropy-coded scan verbatim.
            out.extend_from_slice(&[0xff, 0xda]);
            out.extend_from_slice(&b[i..]);
            saw_sos = true;
            break;
        }
        if marker == 0x01 || (0xd0..=0xd7).contains(&marker) {
            out.extend_from_slice(&[0xff, marker]);
            continue;
        }
        if i + 2 > b.len() {
            return Err("truncated jpeg segment length".to_string());
        }
        let seg_len = u16::from_be_bytes([b[i], b[i + 1]]) as usize;
        if seg_len < 2 || i + seg_len > b.len() {
            return Err("invalid jpeg segment length".to_string());
        }
        // Drop APP1 (EXIF/XMP), APP12, APP13 (IPTC/Photoshop), APP15, COM.
        let drop = matches!(marker, 0xe1 | 0xec | 0xed | 0xef | 0xfe);
        if !drop {
            out.extend_from_slice(&[0xff, marker]);
            out.extend_from_slice(&b[i..i + seg_len]);
        }
        i += seg_len;
    }
    if saw_sos {
        Ok(out)
    } else {
        Err("jpeg ended before image scan".to_string())
    }
}

fn strip_png_metadata(b: &[u8]) -> Result<Vec<u8>, String> {
    if b.len() < 8 || !b.starts_with(b"\x89PNG\r\n\x1a\n") {
        return Err("invalid png signature".to_string());
    }
    let mut out = Vec::with_capacity(b.len());
    out.extend_from_slice(&b[..8]);
    let mut i = 8usize;
    let mut saw_iend = false;
    while i + 12 <= b.len() {
        let len = u32::from_be_bytes([b[i], b[i + 1], b[i + 2], b[i + 3]]) as usize;
        let ctype = &b[i + 4..i + 8];
        let total = 12usize.saturating_add(len);
        if i + total > b.len() {
            return Err("truncated png chunk".to_string());
        }
        let drop = matches!(
            ctype,
            b"tEXt" | b"zTXt" | b"iTXt" | b"eXIf" | b"tIME" | b"pHYs"
        );
        if !drop {
            out.extend_from_slice(&b[i..i + total]);
        }
        i += total;
        if ctype == b"IEND" {
            saw_iend = true;
            break;
        }
    }
    if saw_iend {
        Ok(out)
    } else {
        Err("png missing IEND chunk".to_string())
    }
}

fn strip_gif_metadata(b: &[u8]) -> Result<Vec<u8>, String> {
    if b.len() < 14 || (!b.starts_with(b"GIF87a") && !b.starts_with(b"GIF89a")) {
        return Err("invalid gif header".to_string());
    }
    let mut pos = 13usize;
    let packed = b[10];
    if (packed & 0x80) != 0 {
        let gct_size = 3usize * (1usize << ((packed & 0x07) + 1));
        pos = pos.saturating_add(gct_size);
    }
    if pos > b.len() {
        return Err("truncated gif color table".to_string());
    }
    let mut out = Vec::with_capacity(b.len());
    out.extend_from_slice(&b[..pos]);
    while pos < b.len() {
        let intro = b[pos];
        match intro {
            0x3b => {
                out.push(0x3b);
                return Ok(out);
            }
            0x21 => {
                if pos + 2 > b.len() {
                    return Err("truncated gif extension".to_string());
                }
                let label = b[pos + 1];
                let start = pos;
                pos += 2;
                let keep = if label == 0xfe {
                    false // Comment extension
                } else if label == 0xff && pos + 12 <= b.len() {
                    &b[pos + 1..pos + 12] == b"NETSCAPE2.0"
                } else {
                    label != 0xff
                };
                while pos < b.len() {
                    let sub_len = b[pos] as usize;
                    pos += 1;
                    if sub_len == 0 {
                        break;
                    }
                    if pos + sub_len > b.len() {
                        return Err("truncated gif sub-block".to_string());
                    }
                    pos += sub_len;
                }
                if keep {
                    out.extend_from_slice(&b[start..pos]);
                }
            }
            0x2c => {
                if pos + 10 > b.len() {
                    return Err("truncated gif image descriptor".to_string());
                }
                let start = pos;
                let ipacked = b[pos + 9];
                pos += 10;
                if (ipacked & 0x80) != 0 {
                    pos = pos.saturating_add(3 * (1usize << ((ipacked & 0x07) + 1)));
                }
                if pos >= b.len() {
                    return Err("truncated gif lzw min code".to_string());
                }
                pos += 1;
                while pos < b.len() {
                    let sub_len = b[pos] as usize;
                    pos += 1;
                    if sub_len == 0 {
                        break;
                    }
                    if pos + sub_len > b.len() {
                        return Err("truncated gif image sub-block".to_string());
                    }
                    pos += sub_len;
                }
                out.extend_from_slice(&b[start..pos]);
            }
            _ => return Err("unknown gif block".to_string()),
        }
    }
    Err("gif missing trailer".to_string())
}

fn strip_webp_metadata(b: &[u8]) -> Result<Vec<u8>, String> {
    if b.len() < 12 || &b[0..4] != b"RIFF" || &b[8..12] != b"WEBP" {
        return Err("invalid webp header".to_string());
    }
    let mut chunks = Vec::new();
    let mut i = 12usize;
    while i + 8 <= b.len() {
        let fourcc = &b[i..i + 4];
        let size = u32::from_le_bytes([b[i + 4], b[i + 5], b[i + 6], b[i + 7]]) as usize;
        let padded = size + (size & 1);
        if i + 8 + padded > b.len() {
            return Err("truncated webp chunk".to_string());
        }
        let drop = matches!(fourcc, b"EXIF" | b"XMP ");
        if !drop {
            let mut chunk = b[i..i + 8 + padded].to_vec();
            if fourcc == b"VP8X" && chunk.len() >= 12 {
                // Clear EXIF (bit 3) and XMP (bit 2) flags.
                chunk[8] &= !0x0c;
            }
            chunks.push(chunk);
        }
        i += 8 + padded;
    }
    let payload_len: usize = 4 + chunks.iter().map(Vec::len).sum::<usize>();
    let mut out = Vec::with_capacity(8 + payload_len);
    out.extend_from_slice(b"RIFF");
    out.extend_from_slice(&(payload_len as u32).to_le_bytes());
    out.extend_from_slice(b"WEBP");
    for c in chunks {
        out.extend_from_slice(&c);
    }
    Ok(out)
}

/// Read an image from disk, validate magic bytes and size cap, and strip metadata.
pub fn read_clean(path: &Path) -> Result<(Vec<u8>, ImageInfo), String> {
    let raw = fs::read(path).map_err(|e| format!("could not read image: {e}"))?;
    if raw.len() > MAX_IMAGE_BYTES {
        return Err(format!(
            "image is too large ({} MB; limit {} MB)",
            raw.len() / (1024 * 1024),
            MAX_IMAGE_BYTES / (1024 * 1024)
        ));
    }
    let info = sniff(&raw).ok_or_else(|| "file bytes are not a supported image".to_string())?;
    let clean = strip_metadata(&raw)?;
    Ok((clean, info))
}

/// Fit an album of images within `MAX_ALBUM_IMAGES` and `MAX_TURN_IMAGE_BYTES`,
/// keeping the newest images first when trimming is needed.
pub fn fit_album<T>(items: Vec<(T, usize)>) -> (Vec<T>, usize) {
    let mut total_bytes = 0usize;
    let mut kept = Vec::new();
    let mut dropped = 0usize;
    for (item, bytes) in items.into_iter().rev() {
        if kept.len() >= MAX_ALBUM_IMAGES || total_bytes.saturating_add(bytes) > MAX_TURN_IMAGE_BYTES {
            dropped += 1;
            continue;
        }
        total_bytes += bytes;
        kept.push(item);
    }
    kept.reverse();
    (kept, dropped)
}
