//! Fit the front system message to the model window, ported from
//! `backend/stick/sysprompt.py`.

pub const CHARS_PER_TOKEN: usize = 4;
pub const DROP_ORDER: [&str; 9] = [
    "weekdays", "notes", "memory", "ruled_out", "profile", "summary", "tasks", "pinned", "rules",
];
pub const NEVER_DROPPED: [&str; 1] = ["rules"];
pub const RESERVE_FRAC: f64 = 0.30;
pub const RESERVE_MIN_TOKENS: usize = 1000;

pub const MARKERS: [(&str, &str); 11] = [
    ("\nWeekdays ahead: ", "weekdays"),
    ("\nRuled out by him", "ruled_out"),
    ("\nNotes from today", "notes"),
    ("\nOwner profile", "profile"),
    ("\nKept for good", "pinned"),
    ("\nRunning tasks right now", "tasks"),
    ("\nEarlier in this chat", "summary"),
    ("\nA claim marked UNVERIFIED", "summary"),
    ("\nThe messages it replaced", "summary"),
    ("\nStanding rules from the owner", "rules"),
    ("\nMemory you hold right now", "memory"),
];

pub fn budget_chars(window_tokens: Option<usize>, tool_chars: usize) -> Option<usize> {
    let w = window_tokens.unwrap_or(0);
    if w == 0 {
        return None;
    }
    let convo = ((w as f64 * RESERVE_FRAC) as usize).max(RESERVE_MIN_TOKENS);
    let usable = w.saturating_sub(convo).max(w / 2);
    Some((usable * CHARS_PER_TOKEN).saturating_sub(tool_chars))
}

pub fn min_window(floor_chars: usize, tool_chars: usize) -> Option<usize> {
    if floor_chars == 0 {
        return None;
    }
    let mut w = 1000usize;
    while w <= 2_000_000 {
        if let Some(room) = budget_chars(Some(w), tool_chars) {
            if room >= floor_chars {
                return Some(w);
            }
        }
        w += if w < 32_000 { 250 } else { 2000 };
    }
    None
}

pub fn fit(
    base_chars: usize,
    blocks: &[(String, String)],
    window_tokens: Option<usize>,
) -> (Vec<(String, String)>, Vec<String>) {
    let room = budget_chars(window_tokens, 0);
    let mut total: usize = base_chars + blocks.iter().map(|(_, t)| t.chars().count()).sum::<usize>();
    if room.is_none() || total <= room.unwrap() {
        return (blocks.to_vec(), Vec::new());
    }
    let room = room.unwrap();
    let mut keep = vec![true; blocks.len()];
    let mut dropped = Vec::new();
    for name in DROP_ORDER {
        if total <= room {
            break;
        }
        if NEVER_DROPPED.contains(&name) {
            continue;
        }
        for (i, (n, t)) in blocks.iter().enumerate() {
            if n == name && keep[i] {
                keep[i] = false;
                total = total.saturating_sub(t.chars().count());
                dropped.push(n.clone());
                break;
            }
        }
    }
    let out = blocks
        .iter()
        .enumerate()
        .filter(|(i, _)| keep[*i])
        .map(|(_, b)| b.clone())
        .collect();
    (out, dropped)
}

pub fn render(blocks: &[(String, String)]) -> String {
    blocks.iter().map(|(_, t)| t.as_str()).collect()
}

pub fn classify(segment: &str) -> &'static str {
    for (head, name) in MARKERS {
        if segment.starts_with(head) {
            return name;
        }
    }
    "fixed"
}

#[derive(Default)]
pub struct Recorder {
    pub parts: Vec<String>,
}

impl Recorder {
    pub fn push(&mut self, s: impl Into<String>) {
        self.parts.push(s.into());
    }
    pub fn as_string(&self) -> String {
        self.parts.concat()
    }
}

pub fn assemble(
    segments: &[String],
    window_tokens: Option<usize>,
    tool_chars: usize,
) -> (String, Vec<String>, bool) {
    let names: Vec<&str> = segments.iter().map(|s| classify(s)).collect();
    let room = budget_chars(window_tokens, tool_chars);
    let mut total: usize = segments.iter().map(|s| s.chars().count()).sum();
    if room.is_none() || total <= room.unwrap() {
        return (segments.concat(), Vec::new(), false);
    }
    let room = room.unwrap();
    let mut dropped = Vec::new();
    let mut keep = vec![true; segments.len()];
    for name in DROP_ORDER {
        if total <= room {
            break;
        }
        if NEVER_DROPPED.contains(&name) {
            continue;
        }
        for (i, n) in names.iter().enumerate() {
            if *n == name && keep[i] {
                keep[i] = false;
                total = total.saturating_sub(segments[i].chars().count());
            }
        }
        if names.contains(&name) {
            dropped.push(name.to_string());
        }
    }
    let kept: String = segments
        .iter()
        .enumerate()
        .filter(|(i, _)| keep[*i])
        .map(|(_, s)| s.as_str())
        .collect();
    let any = !dropped.is_empty();
    (kept, dropped, any)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn budget_min_window_and_drop_order_match_python() {
        assert_eq!(budget_chars(None, 0), None);
        assert_eq!(budget_chars(Some(8000), 0), Some(5600 * 4));
        let w = min_window(19000, 0).unwrap();
        assert!(budget_chars(Some(w), 0).unwrap() >= 19000);
        let blocks = vec![
            ("rules".to_string(), "\nStanding rules from the owner\nkeep".to_string()),
            ("memory".to_string(), "\nMemory you hold right now\n".to_string() + &"m".repeat(1200)),
            ("profile".to_string(), "\nOwner profile\n".to_string() + &"p".repeat(1700)),
        ];
        let (_kept, dropped) = fit(300, &blocks, Some(1000));
        assert_eq!(dropped, vec!["memory".to_string(), "profile".to_string()]);
        let segs = vec![
            "base".to_string(),
            blocks[0].1.clone(),
            blocks[1].1.clone(),
            blocks[2].1.clone(),
        ];
        let (out, dropped, any) = assemble(&segs, Some(1000), 0);
        assert!(any);
        assert!(!out.contains("Memory you hold"));
        assert!(out.contains("Standing rules"));
        assert!(dropped.contains(&"memory".to_string()));
    }
}
