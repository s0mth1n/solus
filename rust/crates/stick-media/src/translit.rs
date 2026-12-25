//! Devanagari script detection mirroring `backend/stick/translit.py`.
//! shortcut: `indic-transliteration` is not in the offline Cargo workspace, so
//! `to_latin` returns the input unchanged while `has_devanagari` remains exact.

pub fn has_devanagari(text: &str) -> bool {
    text.chars().any(|c| ('\u{0900}'..='\u{097f}').contains(&c))
}

pub fn to_latin(text: &str) -> String {
    text.to_string()
}
