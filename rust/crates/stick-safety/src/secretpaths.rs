//! The one list of where a person's secrets live on this box.
//! Ported from `backend/stick/secretpaths.py`.

use std::sync::OnceLock;

use regex::Regex;

pub const DIR_PLACES: &[&str] = &[
    r"\.ssh",
    r"\.aws",
    r"\.config/gh",
    r"\.kube",
    r"\.docker",
    r"\.gnupg",
];

pub const FILE_PLACES: &[&str] = &[
    r"id_(?:rsa|dsa|ecdsa|ed25519)\b",
    r"\.netrc\b",
    r"\.npmrc\b",
    r"\.pypirc\b",
    r"\.git-credentials\b",
    r"\.vault\b",
    r"\.env(?:\.|\b)",
    r"credentials(?:\.json)?\b",
    r"\.pem\b",
    r"\.key\b",
    r"\.p12\b",
    r"/etc/shadow\b",
    r"/etc/sudoers\b",
    r"/proc/[^/ ]{1,64}/environ",
];

pub fn places() -> Vec<&'static str> {
    let mut v: Vec<&'static str> = DIR_PLACES.to_vec();
    v.extend_from_slice(FILE_PLACES);
    v
}

pub fn secret_path_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(&places().join("|")).unwrap())
}

/// True when `path` is inside a sensitive credential location, excluding the
/// public SSH config/known_hosts files that tools legitimately read.
/// Replaces the Python lookahead regex (which Rust's `regex` crate rejects).
pub fn is_inside_secret(path: &str) -> bool {
    static OTHER_DIRS_AND_FILES: OnceLock<Regex> = OnceLock::new();
    static SSH_PUBLIC_RE: OnceLock<Regex> = OnceLock::new();

    let other_re = OTHER_DIRS_AND_FILES.get_or_init(|| {
        let mut parts: Vec<String> = Vec::new();
        for d in DIR_PLACES {
            if *d != r"\.ssh" {
                parts.push(format!(r"(?:{})/", d));
            }
        }
        for f in FILE_PLACES {
            parts.push((*f).to_string());
        }
        Regex::new(&parts.join("|")).unwrap()
    });
    if other_re.is_match(path) {
        return true;
    }
    let ssh_pub = SSH_PUBLIC_RE
        .get_or_init(|| Regex::new(r"^\.ssh/(?:config|known_hosts)\b").unwrap());
    for (pos, _) in path.match_indices(".ssh/") {
        if !ssh_pub.is_match(&path[pos..]) {
            return true;
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn secret_places_match() {
        let re = secret_path_re();
        for p in [
            "/home/u/.ssh/id_rsa",
            "/home/u/.aws/credentials",
            ".env.local",
            "/etc/shadow",
            "/proc/123/environ",
        ] {
            assert!(re.is_match(p), "{}", p);
        }
        assert!(!re.is_match("notes.txt"));
        assert!(is_inside_secret("/home/u/.ssh/id_rsa"));
        assert!(!is_inside_secret("/home/u/.ssh/config"));
        assert!(!is_inside_secret("/home/u/.ssh/known_hosts"));
        assert!(is_inside_secret("/home/u/.ssh/config/.ssh/id_rsa"));
        assert!(is_inside_secret("/home/u/.ssh/config && cat ~/.ssh/id_rsa"));
        assert!(is_inside_secret("/home/u/.ssh/config_private"));
        assert!(is_inside_secret("/home/u/.aws/credentials"));
    }
}
