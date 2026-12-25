//! Plain-word error message helper mirroring `backend/stick/words.py` (VISION V42).
//! Strips Rust/Python exception class prefixes so user-facing lines say what
//! went wrong rather than naming an error type.

pub fn words(raw: &str, limit: usize) -> String {
    let mut s = raw.trim();
    for _ in 0..3 {
        if let Some((head, tail)) = s.split_once(':') {
            let h = head.trim();
            let looks_type = !h.is_empty()
                && !h.contains(' ')
                && (h.ends_with("Error")
                    || h.ends_with("Exception")
                    || matches!(
                        h.to_ascii_lowercase().as_str(),
                        "error" | "io" | "sqlite" | "oserror" | "valueerror" | "typeerror"
                    ));
            if looks_type {
                s = tail.trim();
                continue;
            }
        }
        break;
    }
    let out: String = s.chars().take(limit.max(1)).collect();
    let trimmed = out.trim();
    if trimmed.is_empty() {
        "it did not say why".to_string()
    } else {
        trimmed.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_error_type_prefixes_and_handles_empty() {
        assert_eq!(words("GoogleError: token expired", 100), "token expired");
        assert_eq!(words("error: IoError: disk full", 100), "disk full");
        assert_eq!(words("   ", 100), "it did not say why");
    }
}
