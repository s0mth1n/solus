//! Pure safe Rust CRC-32, RFC 1951 DEFLATE inflate (stored/fixed/dynamic),
//! zlib wrapper decompression, minimal ZIP reader/writer (method 0 STORE on
//! write, STORE+DEFLATE on read), and atomic file write helper.

use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

pub const MAX_ZIP_ENTRIES: usize = 2000;
pub const MAX_ZIP_EXPANDED: usize = 64 * 1024 * 1024;

pub fn crc32(data: &[u8]) -> u32 {
    let mut crc: u32 = 0xffff_ffff;
    for &b in data {
        crc ^= b as u32;
        for _ in 0..8 {
            if (crc & 1) != 0 {
                crc = (crc >> 1) ^ 0xedb8_8320;
            } else {
                crc >>= 1;
            }
        }
    }
    !crc
}

pub fn adler32(data: &[u8]) -> u32 {
    let mut a: u32 = 1;
    let mut b: u32 = 0;
    for &byte in data {
        a = (a + byte as u32) % 65521;
        b = (b + a) % 65521;
    }
    (b << 16) | a
}

// ---------------------------------------------------------------- RFC 1951 inflate

const LEN_BASE: [usize; 29] = [
    3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131,
    163, 195, 227, 258,
];
const LEN_EXT: [u32; 29] = [
    0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0,
];
const DIST_BASE: [usize; 30] = [
    1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537,
    2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577,
];
const DIST_EXT: [u32; 30] = [
    0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13,
    13,
];
const CODE_LEN_ORDER: [usize; 19] = [
    16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15,
];

struct BitReader<'a> {
    data: &'a [u8],
    pos: usize,
    bits: u64,
    nbits: u32,
}

impl<'a> BitReader<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self {
            data,
            pos: 0,
            bits: 0,
            nbits: 0,
        }
    }

    fn read_bits(&mut self, n: u32) -> Result<u32, String> {
        if n == 0 {
            return Ok(0);
        }
        while self.nbits < n {
            if self.pos >= self.data.len() {
                return Err("truncated deflate stream".to_string());
            }
            self.bits |= (self.data[self.pos] as u64) << self.nbits;
            self.pos += 1;
            self.nbits += 8;
        }
        let mask = (1u64 << n) - 1;
        let val = (self.bits & mask) as u32;
        self.bits >>= n;
        self.nbits -= n;
        Ok(val)
    }

    fn align_byte(&mut self) {
        let drop_bits = self.nbits % 8;
        self.bits >>= drop_bits;
        self.nbits -= drop_bits;
    }

    fn read_bytes(&mut self, n: usize) -> Result<Vec<u8>, String> {
        let mut out = Vec::with_capacity(n);
        for _ in 0..n {
            out.push(self.read_bits(8)? as u8);
        }
        Ok(out)
    }
}

struct Huffman {
    counts: [usize; 16],
    symbols: Vec<u16>,
}

impl Huffman {
    fn build(lengths: &[u8]) -> Result<Self, String> {
        let mut counts = [0usize; 16];
        for &l in lengths {
            if l as usize > 15 {
                return Err("deflate code length > 15".to_string());
            }
            counts[l as usize] += 1;
        }
        let mut left: i32 = 1;
        for &c in &counts[1..] {
            left <<= 1;
            left -= c as i32;
            if left < 0 {
                return Err("oversubscribed deflate Huffman tree".to_string());
            }
        }
        let mut offs = [0usize; 16];
        for len in 1..15 {
            offs[len + 1] = offs[len] + counts[len];
        }
        let mut symbols = vec![0u16; lengths.len()];
        for (sym, &l) in lengths.iter().enumerate() {
            let lu = l as usize;
            if lu != 0 {
                let slot = offs[lu];
                if slot < symbols.len() {
                    symbols[slot] = sym as u16;
                    offs[lu] += 1;
                }
            }
        }
        Ok(Self { counts, symbols })
    }

    fn decode(&self, br: &mut BitReader<'_>) -> Result<u16, String> {
        let mut code: u32 = 0;
        let mut first: u32 = 0;
        let mut index: usize = 0;
        for len in 1..=15 {
            code |= br.read_bits(1)?;
            let count = self.counts[len] as u32;
            if code >= first && code - first < count {
                let idx = index + (code - first) as usize;
                return self
                    .symbols
                    .get(idx)
                    .copied()
                    .ok_or_else(|| "deflate symbol index out of range".to_string());
            }
            index += count as usize;
            first = (first + count) << 1;
            code <<= 1;
        }
        Err("invalid deflate Huffman code".to_string())
    }
}

fn fixed_trees() -> Result<(Huffman, Huffman), String> {
    let mut litlen = [0u8; 288];
    for i in 0..=143 {
        litlen[i] = 8;
    }
    for i in 144..=255 {
        litlen[i] = 9;
    }
    for i in 256..=279 {
        litlen[i] = 7;
    }
    for i in 280..=287 {
        litlen[i] = 8;
    }
    let dist = [5u8; 32];
    Ok((Huffman::build(&litlen)?, Huffman::build(&dist)?))
}

fn dynamic_trees(br: &mut BitReader<'_>) -> Result<(Huffman, Huffman), String> {
    let hlit = br.read_bits(5)? as usize + 257;
    let hdist = br.read_bits(5)? as usize + 1;
    let hclen = br.read_bits(4)? as usize + 4;
    if hlit > 286 || hdist > 30 {
        return Err("invalid deflate dynamic table size".to_string());
    }
    let mut cl_lens = [0u8; 19];
    for &idx in CODE_LEN_ORDER.iter().take(hclen) {
        cl_lens[idx] = br.read_bits(3)? as u8;
    }
    let cl_tree = Huffman::build(&cl_lens)?;
    let total = hlit + hdist;
    let mut lens = vec![0u8; total];
    let mut i = 0usize;
    while i < total {
        let sym = cl_tree.decode(br)? as usize;
        match sym {
            0..=15 => {
                lens[i] = sym as u8;
                i += 1;
            }
            16 => {
                if i == 0 {
                    return Err("deflate repeat with no previous length".to_string());
                }
                let rep = br.read_bits(2)? as usize + 3;
                let prev = lens[i - 1];
                if i + rep > total {
                    return Err("deflate repeat overflows lengths".to_string());
                }
                for _ in 0..rep {
                    lens[i] = prev;
                    i += 1;
                }
            }
            17 => {
                let rep = br.read_bits(3)? as usize + 3;
                if i + rep > total {
                    return Err("deflate zero repeat overflows lengths".to_string());
                }
                i += rep;
            }
            18 => {
                let rep = br.read_bits(7)? as usize + 11;
                if i + rep > total {
                    return Err("deflate long zero repeat overflows lengths".to_string());
                }
                i += rep;
            }
            _ => return Err("invalid deflate code-length symbol".to_string()),
        }
    }
    let litlen = Huffman::build(&lens[..hlit])?;
    let dist = Huffman::build(&lens[hlit..])?;
    Ok((litlen, dist))
}

/// Decompress raw RFC 1951 DEFLATE bytes, enforcing `max_out`.
pub fn inflate(data: &[u8], max_out: usize) -> Result<Vec<u8>, String> {
    let mut br = BitReader::new(data);
    let mut out = Vec::new();
    loop {
        let bfinal = br.read_bits(1)?;
        let btype = br.read_bits(2)?;
        match btype {
            0 => {
                br.align_byte();
                let hdr = br.read_bytes(4)?;
                let len = u16::from_le_bytes([hdr[0], hdr[1]]);
                let nlen = u16::from_le_bytes([hdr[2], hdr[3]]);
                if len != !nlen {
                    return Err("invalid stored deflate block length".to_string());
                }
                let n = len as usize;
                if out.len().saturating_add(n) > max_out {
                    return Err("deflate output exceeds size limit".to_string());
                }
                let raw = br.read_bytes(n)?;
                out.extend_from_slice(&raw);
            }
            1 | 2 => {
                let (litlen, dist) = if btype == 1 {
                    fixed_trees()?
                } else {
                    dynamic_trees(&mut br)?
                };
                loop {
                    let sym = litlen.decode(&mut br)? as usize;
                    if sym < 256 {
                        if out.len() >= max_out {
                            return Err("deflate output exceeds size limit".to_string());
                        }
                        out.push(sym as u8);
                    } else if sym == 256 {
                        break;
                    } else {
                        let li = sym - 257;
                        if li >= LEN_BASE.len() {
                            return Err("invalid deflate length symbol".to_string());
                        }
                        let length = LEN_BASE[li] + br.read_bits(LEN_EXT[li])? as usize;
                        let di = dist.decode(&mut br)? as usize;
                        if di >= DIST_BASE.len() {
                            return Err("invalid deflate distance symbol".to_string());
                        }
                        let distance = DIST_BASE[di] + br.read_bits(DIST_EXT[di])? as usize;
                        if distance == 0 || distance > out.len() {
                            return Err("invalid deflate back-reference distance".to_string());
                        }
                        if out.len().saturating_add(length) > max_out {
                            return Err("deflate output exceeds size limit".to_string());
                        }
                        for _ in 0..length {
                            let b = out[out.len() - distance];
                            out.push(b);
                        }
                    }
                }
            }
            _ => return Err("reserved deflate block type".to_string()),
        }
        if bfinal != 0 {
            break;
        }
    }
    Ok(out)
}

/// Decompress a zlib-wrapped DEFLATE stream (PDF `/FlateDecode`).
pub fn zlib_decompress(data: &[u8], max_out: usize) -> Result<Vec<u8>, String> {
    if data.len() < 6 {
        return Err("zlib stream too short".to_string());
    }
    let cmf = data[0];
    let flg = data[1];
    if (cmf & 0x0f) != 8 || (((cmf as u16) << 8) | flg as u16) % 31 != 0 {
        return Err("invalid zlib header".to_string());
    }
    let mut start = 2usize;
    if (flg & 0x20) != 0 {
        start += 4;
    }
    if start + 4 > data.len() {
        return Err("truncated zlib header".to_string());
    }
    let payload = &data[start..data.len() - 4];
    let out = inflate(payload, max_out)?;
    let expected = u32::from_be_bytes([
        data[data.len() - 4],
        data[data.len() - 3],
        data[data.len() - 2],
        data[data.len() - 1],
    ]);
    if adler32(&out) != expected {
        return Err("zlib checksum mismatch".to_string());
    }
    Ok(out)
}

// ---------------------------------------------------------------- ZIP reader/writer

fn u16_le(b: &[u8], off: usize) -> u16 {
    u16::from_le_bytes([b[off], b[off + 1]])
}

fn u32_le(b: &[u8], off: usize) -> u32 {
    u32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}

fn safe_member_name(name: &str) -> bool {
    !name.is_empty()
        && !name.starts_with('/')
        && !name.starts_with('\\')
        && !name.contains('\0')
        && !name.split(['/', '\\']).any(|seg| seg == "..")
}

/// Read all entries from a ZIP archive (supports STORE method 0 and DEFLATE method 8).
pub fn read_zip_entries(
    bytes: &[u8],
    max_entries: usize,
    max_total_bytes: usize,
) -> Result<BTreeMap<String, Vec<u8>>, String> {
    if bytes.len() < 22 {
        return Err("archive is too small to be a zip".to_string());
    }
    let search_start = bytes.len().saturating_sub(65536 + 22);
    let eocd_pos = (search_start..=bytes.len() - 22)
        .rev()
        .find(|&i| bytes[i..i + 4] == [0x50, 0x4b, 0x05, 0x06])
        .ok_or_else(|| "missing zip end-of-central-directory record".to_string())?;
    let cd_size = u32_le(bytes, eocd_pos + 12) as usize;
    let cd_off = u32_le(bytes, eocd_pos + 16) as usize;
    if cd_off.saturating_add(cd_size) > bytes.len() {
        return Err("zip central directory is out of bounds".to_string());
    }
    let cd = &bytes[cd_off..cd_off + cd_size];
    let mut pos = 0usize;
    let mut total_out = 0usize;
    let mut out = BTreeMap::new();
    while pos + 46 <= cd.len() {
        if cd[pos..pos + 4] != [0x50, 0x4b, 0x01, 0x02] {
            return Err("corrupt zip central directory header".to_string());
        }
        if out.len() >= max_entries {
            return Err("zip archive exceeds entry limit".to_string());
        }
        let method = u16_le(cd, pos + 10);
        let comp_size = u32_le(cd, pos + 20) as usize;
        let uncomp_size = u32_le(cd, pos + 24) as usize;
        let name_len = u16_le(cd, pos + 28) as usize;
        let extra_len = u16_le(cd, pos + 30) as usize;
        let comment_len = u16_le(cd, pos + 32) as usize;
        let local_off = u32_le(cd, pos + 42) as usize;
        let header_end = pos + 46 + name_len + extra_len + comment_len;
        if header_end > cd.len() {
            return Err("truncated zip central directory entry".to_string());
        }
        let name = String::from_utf8_lossy(&cd[pos + 46..pos + 46 + name_len]).into_owned();
        pos = header_end;
        if !safe_member_name(&name) {
            return Err(format!("unsafe zip entry name: {name}"));
        }
        if name.ends_with('/') {
            continue;
        }
        if local_off.saturating_add(30) > bytes.len()
            || bytes[local_off..local_off + 4] != [0x50, 0x4b, 0x03, 0x04]
        {
            return Err(format!("corrupt local header for {name}"));
        }
        let l_name_len = u16_le(bytes, local_off + 26) as usize;
        let l_extra_len = u16_le(bytes, local_off + 28) as usize;
        let data_start = local_off.saturating_add(30 + l_name_len + l_extra_len);
        let data_end = data_start.saturating_add(comp_size);
        if data_end > bytes.len() {
            return Err(format!("truncated zip entry data for {name}"));
        }
        let remaining = max_total_bytes.saturating_sub(total_out);
        if uncomp_size > remaining {
            return Err("zip expanded size exceeds limit".to_string());
        }
        let raw = &bytes[data_start..data_end];
        let content = match method {
            0 => {
                if raw.len() > remaining {
                    return Err("zip expanded size exceeds limit".to_string());
                }
                raw.to_vec()
            }
            8 => inflate(raw, remaining)?,
            other => return Err(format!("unsupported zip compression method {other} for {name}")),
        };
        total_out = total_out.saturating_add(content.len());
        out.insert(name, content);
    }
    Ok(out)
}

/// Build a compliant method-0 (STORE) ZIP archive.
/// shortcut: method 0 STORE avoids writing a DEFLATE compressor; every Office
/// suite, `zipfile`, and `read_zip_entries` reads it natively.
pub fn build_zip(entries: &[(&str, &[u8])]) -> Vec<u8> {
    let mut buf = Vec::new();
    let mut central = Vec::new();
    for &(name, data) in entries {
        let nb = name.as_bytes();
        let offset = buf.len() as u32;
        let crc = crc32(data);
        let len = data.len() as u32;

        // Local file header
        buf.extend_from_slice(&[0x50, 0x4b, 0x03, 0x04]);
        buf.extend_from_slice(&20u16.to_le_bytes()); // version needed
        buf.extend_from_slice(&0u16.to_le_bytes()); // flags
        buf.extend_from_slice(&0u16.to_le_bytes()); // STORE
        buf.extend_from_slice(&0u16.to_le_bytes()); // mod time
        buf.extend_from_slice(&0u16.to_le_bytes()); // mod date
        buf.extend_from_slice(&crc.to_le_bytes());
        buf.extend_from_slice(&len.to_le_bytes());
        buf.extend_from_slice(&len.to_le_bytes());
        buf.extend_from_slice(&(nb.len() as u16).to_le_bytes());
        buf.extend_from_slice(&0u16.to_le_bytes()); // extra len
        buf.extend_from_slice(nb);
        buf.extend_from_slice(data);

        // Central directory header
        central.extend_from_slice(&[0x50, 0x4b, 0x01, 0x02]);
        central.extend_from_slice(&20u16.to_le_bytes()); // version made by
        central.extend_from_slice(&20u16.to_le_bytes()); // version needed
        central.extend_from_slice(&0u16.to_le_bytes()); // flags
        central.extend_from_slice(&0u16.to_le_bytes()); // STORE
        central.extend_from_slice(&0u16.to_le_bytes()); // mod time
        central.extend_from_slice(&0u16.to_le_bytes()); // mod date
        central.extend_from_slice(&crc.to_le_bytes());
        central.extend_from_slice(&len.to_le_bytes());
        central.extend_from_slice(&len.to_le_bytes());
        central.extend_from_slice(&(nb.len() as u16).to_le_bytes());
        central.extend_from_slice(&0u16.to_le_bytes()); // extra len
        central.extend_from_slice(&0u16.to_le_bytes()); // comment len
        central.extend_from_slice(&0u16.to_le_bytes()); // disk number
        central.extend_from_slice(&0u16.to_le_bytes()); // int attr
        central.extend_from_slice(&0u32.to_le_bytes()); // ext attr
        central.extend_from_slice(&offset.to_le_bytes());
        central.extend_from_slice(nb);
    }

    let cd_offset = buf.len() as u32;
    let cd_size = central.len() as u32;
    buf.extend_from_slice(&central);

    let count = entries.len() as u16;
    buf.extend_from_slice(&[0x50, 0x4b, 0x05, 0x06]);
    buf.extend_from_slice(&0u16.to_le_bytes()); // disk
    buf.extend_from_slice(&0u16.to_le_bytes()); // cd disk
    buf.extend_from_slice(&count.to_le_bytes());
    buf.extend_from_slice(&count.to_le_bytes());
    buf.extend_from_slice(&cd_size.to_le_bytes());
    buf.extend_from_slice(&cd_offset.to_le_bytes());
    buf.extend_from_slice(&0u16.to_le_bytes()); // comment len
    buf
}

pub fn write_bytes_atomic(path: &Path, data: &[u8]) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("could not create folder: {e}"))?;
    }
    let tmp_name = format!(
        ".{}.tmp.{}",
        path.file_name().and_then(|s| s.to_str()).unwrap_or("out"),
        std::process::id()
    );
    let tmp = path.with_file_name(tmp_name);
    fs::write(&tmp, data).map_err(|e| format!("could not write temp file: {e}"))?;
    if let Err(e) = fs::rename(&tmp, path) {
        let _ = fs::remove_file(&tmp);
        return Err(format!("could not move file into place: {e}"));
    }
    Ok(())
}

pub fn xml_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&apos;"),
            c if c == '\n' || c == '\r' || c == '\t' || c >= ' ' => out.push(c),
            _ => {}
        }
    }
    out
}

pub fn xml_unescape(s: &str) -> String {
    if !s.contains('&') {
        return s.to_string();
    }
    let mut out = String::with_capacity(s.len());
    let mut i = 0usize;
    let bytes = s.as_bytes();
    while i < bytes.len() {
        if bytes[i] == b'&' {
            if let Some(rel) = bytes[i..].iter().take(12).position(|&b| b == b';') {
                let ent = &s[i + 1..i + rel];
                let decoded = match ent {
                    "amp" => Some("&".to_string()),
                    "lt" => Some("<".to_string()),
                    "gt" => Some(">".to_string()),
                    "quot" => Some("\"".to_string()),
                    "apos" => Some("'".to_string()),
                    _ if ent.starts_with("#x") || ent.starts_with("#X") => {
                        u32::from_str_radix(&ent[2..], 16)
                            .ok()
                            .and_then(char::from_u32)
                            .map(|c| c.to_string())
                    }
                    _ if ent.starts_with('#') => ent[1..]
                        .parse::<u32>()
                        .ok()
                        .and_then(char::from_u32)
                        .map(|c| c.to_string()),
                    _ => None,
                };
                if let Some(d) = decoded {
                    out.push_str(&d);
                    i += rel + 1;
                    continue;
                }
            }
        }
        let ch = s[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}
