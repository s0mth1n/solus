//! Boot-time check that configured context windows fit rules + tool schemas,
//! mirroring `backend/stick/windowcheck.py`.

#![deny(unsafe_code)]

pub fn line(needs: usize, entry: &str, have: usize, tools_floor: usize) -> String {
    if needs == 0 {
        return String::new();
    }
    if have > 0 && have >= needs {
        return String::new();
    }
    let entry = entry.trim();
    if tools_floor > 0 && tools_floor >= needs {
        let have_s = if have > 0 {
            have.to_string()
        } else {
            "none".to_string()
        };
        let entry_s = if entry.is_empty() {
            String::new()
        } else {
            format!(" ({entry})")
        };
        return format!(
            "This box cannot answer any turn: the tool schemas alone need a window of about {tools_floor} tokens, and the largest one configured is {have_s}{entry_s}. No context setting below that can send a message: use a model with a window that size, or offer fewer tools."
        );
    }
    if !entry.is_empty() && have > 0 {
        return format!(
            "This box cannot answer any turn: the rules and the tool schemas need about {needs} tokens and {entry} has {have}, so every message is refused. Raise {entry} to a window of at least {needs} tokens, or use a model with a window that size."
        );
    }
    let have_s = if have > 0 {
        format!(" and the largest configured is {have}")
    } else {
        String::new()
    };
    format!(
        "This box cannot answer any turn: the rules and the tool schemas need a window of about {needs} tokens{have_s}. Use a model with a window at least that size."
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reports_rules_and_tools_floor_cases() {
        assert_eq!(line(4000, "nim", 8000, 1000), "");
        assert_eq!(line(0, "nim", 1000, 0), "");
        assert!(line(5000, "nim", 4096, 1000).contains("Raise nim to a window of at least 5000"));
        assert!(line(5000, "nim", 4096, 5500).contains("tool schemas alone need"));
    }
}
