//! Tighten data directory permissions to `0700` (dirs) and `0600` (files),
//! leaving symlinks untouched and group-shared subdirectories (like shell
//! `out/`) at `0640` for files. Mirrors `backend/stick/modes.py`.

#![deny(unsafe_code)]

use std::path::{Path, PathBuf};

pub const DIR_MODE: u32 = 0o700;
pub const FILE_MODE: u32 = 0o600;
pub const SHARED_FILE_MODE: u32 = 0o640;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ModeChange {
    pub path: PathBuf,
    pub was: u32,
    pub now: u32,
}

#[cfg(unix)]
pub fn harden(data_dir: &Path, dry_run: bool) -> Vec<ModeChange> {
    use std::fs;
    use std::os::unix::fs::{MetadataExt, PermissionsExt};

    fn tighten(path: &Path, want: u32, dry_run: bool, changed: &mut Vec<ModeChange>) {
        let Ok(meta) = fs::symlink_metadata(path) else {
            return;
        };
        if meta.file_type().is_symlink() {
            return;
        }
        let was = meta.permissions().mode() & 0o777;
        if was == want {
            return;
        }
        if !dry_run && fs::set_permissions(path, fs::Permissions::from_mode(want)).is_err() {
            return;
        }
        changed.push(ModeChange {
            path: path.to_path_buf(),
            was,
            now: want,
        });
    }

    fn walk(dir: &Path, base_gid: u32, dry_run: bool, changed: &mut Vec<ModeChange>) {
        let dir_gid = fs::symlink_metadata(dir).map(|m| m.gid()).unwrap_or(base_gid);
        let shared = dir_gid != base_gid;
        let Ok(rd) = fs::read_dir(dir) else {
            return;
        };
        for entry in rd.flatten() {
            let p = entry.path();
            let Ok(meta) = fs::symlink_metadata(&p) else {
                continue;
            };
            if meta.file_type().is_symlink() {
                continue;
            }
            if meta.is_dir() {
                if meta.gid() == base_gid {
                    tighten(&p, DIR_MODE, dry_run, changed);
                }
                walk(&p, base_gid, dry_run, changed);
            } else if meta.is_file() {
                let want = if shared { SHARED_FILE_MODE } else { FILE_MODE };
                tighten(&p, want, dry_run, changed);
            }
        }
    }

    let mut changed = Vec::new();
    if !data_dir.is_dir() {
        return changed;
    }
    let Ok(base_meta) = fs::symlink_metadata(data_dir) else {
        return changed;
    };
    let base_gid = base_meta.gid();
    tighten(data_dir, DIR_MODE, dry_run, &mut changed);
    walk(data_dir, base_gid, dry_run, &mut changed);
    changed
}

#[cfg(not(unix))]
pub fn harden(_data_dir: &Path, _dry_run: bool) -> Vec<ModeChange> {
    Vec::new()
}

pub fn summary(changed: &[ModeChange]) -> String {
    if changed.is_empty() {
        return String::new();
    }
    let head: Vec<String> = changed
        .iter()
        .take(6)
        .map(|c| {
            let name = c
                .path
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_else(|| c.path.display().to_string());
            format!("{name} {:03o}->{:03o}", c.was, c.now)
        })
        .collect();
    let tail = if changed.len() > 6 {
        format!(" and {} more", changed.len() - 6)
    } else {
        String::new()
    };
    format!("made the data folder private: {}{tail}", head.join(", "))
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::fs;
    use std::os::unix::fs::PermissionsExt;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(1);

    #[test]
    fn hardens_dirs_and_files_respects_dry_run() {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "stick-modes-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let file = dir.join("stick.db");
        fs::write(&file, b"x").unwrap();
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o755)).unwrap();
        fs::set_permissions(&file, fs::Permissions::from_mode(0o644)).unwrap();

        let dry = harden(&dir, true);
        assert_eq!(dry.len(), 2);
        assert_eq!(fs::metadata(&file).unwrap().permissions().mode() & 0o777, 0o644);

        let real = harden(&dir, false);
        assert_eq!(real.len(), 2);
        assert_eq!(fs::metadata(&dir).unwrap().permissions().mode() & 0o777, 0o700);
        assert_eq!(fs::metadata(&file).unwrap().permissions().mode() & 0o777, 0o600);
        assert!(summary(&real).contains("stick.db 644->600"));
        assert!(harden(&dir, false).is_empty());
        let _ = fs::remove_dir_all(&dir);
    }
}
