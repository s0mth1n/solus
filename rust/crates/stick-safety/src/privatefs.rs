//! Every file the agent writes for the owner is created private (0600/0700).
//! Ported from `backend/stick/privatefs.py`.

use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::path::Path;

pub const PRIVATE_UMASK: u32 = 0o077;

/// Process-entry-point only: make new files and dirs default to owner-only.
#[cfg(unix)]
pub fn harden() {
    extern "C" {
        fn umask(mask: u32) -> u32;
    }
    unsafe {
        umask(PRIVATE_UMASK);
    }
}

#[cfg(not(unix))]
pub fn harden() {}

/// Create or truncate `path` with mode 0600 regardless of process umask.
pub fn private_write(path: &Path, data: &[u8]) -> io::Result<()> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            private_dir(parent, 0o700)?;
        }
    }
    let mut opts = OpenOptions::new();
    opts.write(true).create(true).truncate(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600);
    }
    let mut f = opts.open(path)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = f.set_permissions(fs::Permissions::from_mode(0o600));
    }
    f.write_all(data)?;
    f.sync_all()
}

/// Create a directory (and parents) with owner-only mode (0700 by default).
pub fn private_dir(path: &Path, mode: u32) -> io::Result<()> {
    fs::create_dir_all(path)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(path, fs::Permissions::from_mode(mode));
    }
    let _ = mode;
    Ok(())
}
