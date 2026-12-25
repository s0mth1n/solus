//! POSIX path helpers mirroring the small subset of Python's `posixpath`
//! and `os.path` used by the safety modules.

use std::path::Path;

/// `posixpath.normpath`.
pub fn normpath(path: &str) -> String {
    if path.is_empty() {
        return ".".to_string();
    }
    let mut initial_slashes = 0usize;
    for c in path.chars() {
        if c == '/' {
            initial_slashes += 1;
        } else {
            break;
        }
    }
    let rooted = initial_slashes > 0;
    // POSIX allows exactly two leading slashes to retain their meaning; 3+ collapse to `/`.
    let prefix = if initial_slashes == 2 {
        "//"
    } else if initial_slashes >= 1 {
        "/"
    } else {
        ""
    };
    let mut comps: Vec<&str> = Vec::new();
    for part in path.split('/') {
        if part.is_empty() || part == "." {
            continue;
        }
        if part == ".." {
            if let Some(last) = comps.last() {
                if *last != ".." {
                    comps.pop();
                    continue;
                }
            }
            if !rooted {
                comps.push("..");
            }
            // At root, `..` stays at root.
            continue;
        }
        comps.push(part);
    }
    if comps.is_empty() {
        return if rooted {
            if initial_slashes == 2 {
                "//".to_string()
            } else {
                "/".to_string()
            }
        } else {
            ".".to_string()
        };
    }
    let joined = comps.join("/");
    if rooted {
        if initial_slashes == 2 {
            format!("//{joined}")
        } else {
            format!("/{joined}")
        }
    } else {
        format!("{prefix}{joined}")
    }
}

pub fn basename(path: &str) -> String {
    match path.rfind('/') {
        Some(i) => path[i + 1..].to_string(),
        None => path.to_string(),
    }
}

pub fn dirname(path: &str) -> String {
    match path.rfind('/') {
        None => String::new(),
        Some(0) => {
            if path.len() > 1 && path[1..].chars().all(|c| c == '/') {
                "/".to_string()
            } else if path.len() >= 2 && path.starts_with("//") {
                "//".to_string()
            } else {
                "/".to_string()
            }
        }
        Some(i) => {
            let mut head = &path[..i];
            while head.len() > 1 && head.ends_with('/') {
                head = &head[..head.len() - 1];
            }
            if head.is_empty() {
                "/".to_string()
            } else {
                head.to_string()
            }
        }
    }
}

pub fn join(base: &str, child: &str) -> String {
    if child.starts_with('/') {
        return child.to_string();
    }
    if base.is_empty() {
        return child.to_string();
    }
    if base.ends_with('/') {
        format!("{base}{child}")
    } else {
        format!("{base}/{child}")
    }
}

pub fn is_abs(path: &str) -> bool {
    path.starts_with('/')
}

pub fn current_dir() -> String {
    std::env::current_dir()
        .ok()
        .and_then(|p| p.to_str().map(|s| s.to_string()))
        .unwrap_or_else(|| ".".to_string())
}

pub fn abspath(path: &str) -> String {
    if is_abs(path) {
        normpath(path)
    } else {
        let cwd = current_dir();
        normpath(&join(&cwd, path))
    }
}

pub fn home_dir() -> String {
    std::env::var("HOME").ok().filter(|s| !s.is_empty()).unwrap_or_else(|| "/root".to_string())
}

pub fn expanduser(path: &str) -> String {
    if path == "~" {
        return home_dir();
    }
    if let Some(rest) = path.strip_prefix("~/") {
        return join(&home_dir(), rest);
    }
    path.to_string()
}

/// Like Python's `os.path.abspath(os.path.expanduser(p))`.
pub fn abspath_expand(path: &str) -> String {
    abspath(&expanduser(path))
}

/// `os.path.realpath` is not used by the port; Path is accepted to avoid an
/// unused import when this module is embedded in a crate with path helpers.
#[allow(dead_code)]
pub fn display_path(p: &Path) -> String {
    p.to_string_lossy().to_string()
}
