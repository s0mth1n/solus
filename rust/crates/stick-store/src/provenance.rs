//! Plain-word provenance labels mirroring `backend/stick/provenance.py`.
//!
//! Never exposes internal store labels (`chat`, `dream`, `tool`) or row ids.

const KNOWN_PHRASES: &[&str] = &[
    "you told me",
    "I took it from the chat",
    "a tool I ran",
    "a page I read",
    "I worked it out from earlier chats",
    "your imported history",
    "a file you gave me",
    "a document you shared",
    "another Instinct",
    "I am not sure where I got it",
];

pub fn words(source: Option<&str>, trust: Option<&str>) -> &'static str {
    let src = source.unwrap_or("").trim().to_ascii_lowercase();
    let tr = trust.unwrap_or("").trim().to_ascii_lowercase();
    if tr == "owner" && matches!(src.as_str(), "" | "chat" | "app" | "owner") {
        return "you told me";
    }
    match src.as_str() {
        "chat" | "app" => "I took it from the chat",
        "owner" => "you told me",
        "tool" => "a tool I ran",
        "web" => "a page I read",
        "dream" => "I worked it out from earlier chats",
        "import" | "whatsapp_import" => "your imported history",
        "file" => "a file you gave me",
        "gdoc" | "drive" => "a document you shared",
        "peer" => "another Instinct",
        _ => match tr.as_str() {
            "owner" => "you told me",
            "web" => "a page I read",
            "peer" => "another Instinct",
            _ => "I am not sure where I got it",
        },
    }
}

pub fn short(source: Option<&str>, trust: Option<&str>) -> &'static str {
    match words(source, trust) {
        "you told me" => "his word",
        "I took it from the chat" => "from the chat",
        "a tool I ran" => "a tool",
        "a page I read" => "a page",
        "I worked it out from earlier chats" => "worked out",
        "your imported history" => "an import",
        "a file you gave me" => "a file",
        "a document you shared" => "a document",
        "another Instinct" => "a peer",
        _ => "unclear",
    }
}

/// Remove parenthetical provenance notes previously appended to a recalled line.
pub fn strip(line: &str) -> String {
    let mut out = String::with_capacity(line.len());
    let bytes = line.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if i + 1 < bytes.len() && bytes[i] == b' ' && bytes[i + 1] == b'(' {
            if let Some(rel_end) = line[i + 2..].find(')') {
                let inner = &line[i + 2..i + 2 + rel_end];
                if !inner.contains('(') && KNOWN_PHRASES.iter().any(|p| inner.contains(p)) {
                    i = i + 2 + rel_end + 1;
                    continue;
                }
            }
        }
        let ch = line[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}
