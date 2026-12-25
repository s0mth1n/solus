//! One writer per data directory via POSIX `flock`, mirroring
//! `backend/stick/dirlock.py`.
//!
//! Reentrant within a process via a refcounted registry keyed by real path.
//! Supports inherited claims (`STICK_DIRLOCK_FD` / `STICK_DIRLOCK_DIR`) without
//! unlocking the parent's open file description. If `flock` is unsupported on
//! the filesystem, opens unlocked and writes `unlocked <reason> pid <pid>` so
//! `health` and `doctor` report the truth instead of blocking startup.

use std::collections::HashMap;
use std::env;
use std::fmt;
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

pub const BUSY: &str = "another solus process already holds {path}; refusing to start";
pub const ENV_FD: &str = "STICK_DIRLOCK_FD";
pub const ENV_DIR: &str = "STICK_DIRLOCK_DIR";

#[derive(Debug, Clone)]
pub struct StoreBusy {
    pub data_dir: PathBuf,
    pub path: PathBuf,
    pub holder_pid: Option<u32>,
}

impl StoreBusy {
    pub fn new(data_dir: &Path, holder_pid: Option<u32>) -> Self {
        Self {
            data_dir: data_dir.to_path_buf(),
            path: lock_path(data_dir),
            holder_pid,
        }
    }
}

impl fmt::Display for StoreBusy {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let base = BUSY.replace("{path}", &self.path.display().to_string());
        match self.holder_pid {
            Some(pid) => write!(f, "{base} (pid {pid} holds it; stop that process first)"),
            None => f.write_str(&base),
        }
    }
}

impl std::error::Error for StoreBusy {}

#[derive(Debug, Clone)]
struct Held {
    fd: Option<i32>,
    exclusive: bool,
    refs: usize,
    unlocked: String,
    inherited: bool,
}

fn registry() -> &'static Mutex<HashMap<String, Held>> {
    static REG: OnceLock<Mutex<HashMap<String, Held>>> = OnceLock::new();
    REG.get_or_init(|| Mutex::new(HashMap::new()))
}

#[derive(Debug)]
pub struct LockToken {
    pub data_dir: PathBuf,
    pub path: PathBuf,
    key: String,
    pub fd: Option<i32>,
    pub exclusive: bool,
    pub unlocked: String,
    pub degraded: String,
    pub refs: usize,
    pub inherited: bool,
    active: bool,
}

impl LockToken {
    pub fn release(mut self) {
        self.release_inner();
    }

    fn release_inner(&mut self) {
        if !self.active {
            return;
        }
        self.active = false;
        if self.key.is_empty() {
            return;
        }
        let close_spec = {
            let mut reg = registry().lock().unwrap_or_else(|e| e.into_inner());
            let Some(held) = reg.get_mut(&self.key) else {
                return;
            };
            held.refs = held.refs.saturating_sub(1);
            if held.refs > 0 {
                return;
            }
            reg.remove(&self.key)
                .and_then(|h| h.fd.map(|fd| (fd, h.inherited)))
        };
        if let Some((fd, inherited)) = close_spec {
            #[cfg(unix)]
            {
                if !inherited {
                    sys::flock_op(fd, sys::LOCK_UN);
                }
                sys::close_fd(fd);
            }
            #[cfg(not(unix))]
            let _ = (fd, inherited);
        }
    }
}

impl Drop for LockToken {
    fn drop(&mut self) {
        self.release_inner();
    }
}

fn lock_path(data_dir: &Path) -> PathBuf {
    data_dir.join("stick.lock")
}

fn real_key(data_dir: &Path) -> String {
    fs::canonicalize(data_dir)
        .unwrap_or_else(|_| data_dir.to_path_buf())
        .to_string_lossy()
        .into_owned()
}

fn read_pid(path: &Path) -> Option<u32> {
    let text = fs::read_to_string(path).ok()?;
    let head: String = text.chars().take(200).collect();
    head.split_whitespace().find_map(|tok| tok.parse::<u32>().ok())
}

fn write_text(path: &Path, text: &str) {
    let _ = fs::write(path, text);
}

fn err_name(err: &std::io::Error) -> String {
    match err.raw_os_error() {
        Some(1) => "EPERM",
        Some(2) => "ENOENT",
        Some(9) => "EBADF",
        #[cfg(target_os = "linux")]
        Some(11) => "EAGAIN",
        Some(13) => "EACCES",
        Some(22) => "EINVAL",
        Some(28) => "ENOSPC",
        Some(30) => "EROFS",
        Some(38) => "ENOSYS",
        #[cfg(target_os = "linux")]
        Some(95) => "EOPNOTSUPP",
        #[cfg(target_os = "macos")]
        Some(35) => "EAGAIN",
        #[cfg(target_os = "macos")]
        Some(45) => "ENOTSUP",
        #[cfg(target_os = "macos")]
        Some(102) => "EOPNOTSUPP",
        Some(code) => return format!("errno_{code}"),
        None => return format!("{:?}", err.kind()),
    }
    .to_string()
}

/// The descriptor this process holds for `data_dir`, for a child to inherit.
pub fn fd_for(data_dir: &Path) -> Option<i32> {
    let key = real_key(data_dir);
    registry()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .get(&key)
        .and_then(|h| h.fd)
}

/// Adopt an inherited descriptor; never calls `LOCK_UN` on release.
pub fn adopt(data_dir: &Path, fd: i32) -> LockToken {
    let key = real_key(data_dir);
    let path = lock_path(data_dir);
    let mut reg = registry().lock().unwrap_or_else(|e| e.into_inner());
    if let Some(held) = reg.get_mut(&key) {
        held.refs += 1;
        return LockToken {
            data_dir: data_dir.to_path_buf(),
            path,
            key,
            fd: held.fd,
            exclusive: held.exclusive,
            unlocked: held.unlocked.clone(),
            degraded: String::new(),
            refs: held.refs,
            inherited: held.inherited,
            active: true,
        };
    }
    reg.insert(
        key.clone(),
        Held {
            fd: Some(fd),
            exclusive: true,
            refs: 1,
            unlocked: String::new(),
            inherited: true,
        },
    );
    LockToken {
        data_dir: data_dir.to_path_buf(),
        path,
        key,
        fd: Some(fd),
        exclusive: true,
        unlocked: String::new(),
        degraded: String::new(),
        refs: 1,
        inherited: true,
        active: true,
    }
}

/// Claim (or reentrantly reuse) the directory lock.
pub fn claim(data_dir: &Path, exclusive: bool) -> Result<LockToken, StoreBusy> {
    let _ = fs::create_dir_all(data_dir);
    let key = real_key(data_dir);
    let path = lock_path(data_dir);

    #[cfg(not(unix))]
    {
        return Ok(LockToken {
            data_dir: data_dir.to_path_buf(),
            path,
            key,
            fd: None,
            exclusive,
            unlocked: "no flock on this host".to_string(),
            degraded: String::new(),
            refs: 0,
            inherited: false,
            active: false,
        });
    }

    #[cfg(unix)]
    {
        // Inherited claim from parent process.
        if let (Ok(inh_fd), Ok(inh_dir)) = (env::var(ENV_FD), env::var(ENV_DIR)) {
            if !inh_fd.is_empty() && !inh_dir.is_empty() && real_key(Path::new(&inh_dir)) == key {
                if let Ok(fd_in) = inh_fd.trim().parse::<i32>() {
                    if sys::is_valid_fd(fd_in) {
                        return Ok(adopt(data_dir, fd_in));
                    }
                }
            }
        }

        let mut reg = registry().lock().unwrap_or_else(|e| e.into_inner());
        if let Some(held) = reg.get_mut(&key) {
            if exclusive && !held.exclusive {
                if let Some(fd) = held.fd {
                    if let Err(_) = sys::try_flock(fd, sys::LOCK_EX | sys::LOCK_NB) {
                        return Err(StoreBusy::new(data_dir, read_pid(&path)));
                    }
                }
                held.exclusive = true;
                write_text(&path, &format!("pid {}\n", std::process::id()));
            }
            held.refs += 1;
            return Ok(LockToken {
                data_dir: data_dir.to_path_buf(),
                path,
                key,
                fd: held.fd,
                exclusive: held.exclusive,
                unlocked: held.unlocked.clone(),
                degraded: String::new(),
                refs: held.refs,
                inherited: held.inherited,
                active: true,
            });
        }

        use std::os::unix::fs::OpenOptionsExt;
        use std::os::unix::io::IntoRawFd;
        let file = match fs::OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .mode(0o600)
            .open(&path)
        {
            Ok(f) => f,
            Err(e) => {
                let name = err_name(&e);
                write_text(&path, &format!("unlocked {name} pid {}\n", std::process::id()));
                reg.insert(
                    key.clone(),
                    Held {
                        fd: None,
                        exclusive,
                        refs: 1,
                        unlocked: name.clone(),
                        inherited: false,
                    },
                );
                return Ok(LockToken {
                    data_dir: data_dir.to_path_buf(),
                    path,
                    key,
                    fd: None,
                    exclusive,
                    unlocked: name,
                    degraded: String::new(),
                    refs: 1,
                    inherited: false,
                    active: true,
                });
            }
        };

        let fd = file.into_raw_fd();
        let op = if exclusive {
            sys::LOCK_EX | sys::LOCK_NB
        } else {
            sys::LOCK_SH | sys::LOCK_NB
        };
        if let Err(e) = sys::try_flock(fd, op) {
            let name = err_name(&e);
            let is_busy = e.kind() == ErrorKind::WouldBlock
                || name == "EAGAIN"
                || name == "EWOULDBLOCK";
            sys::close_fd(fd);
            if is_busy {
                if !exclusive {
                    return Ok(LockToken {
                        data_dir: data_dir.to_path_buf(),
                        path,
                        key,
                        fd: None,
                        exclusive: false,
                        unlocked: String::new(),
                        degraded: "a writer holds it; reading without a claim".to_string(),
                        refs: 0,
                        inherited: false,
                        active: false,
                    });
                }
                return Err(StoreBusy::new(data_dir, read_pid(&path)));
            }
            write_text(&path, &format!("unlocked {name} pid {}\n", std::process::id()));
            reg.insert(
                key.clone(),
                Held {
                    fd: None,
                    exclusive,
                    refs: 1,
                    unlocked: name.clone(),
                    inherited: false,
                },
            );
            return Ok(LockToken {
                data_dir: data_dir.to_path_buf(),
                path,
                key,
                fd: None,
                exclusive,
                unlocked: name,
                degraded: String::new(),
                refs: 1,
                inherited: false,
                active: true,
            });
        }

        if exclusive {
            write_text(&path, &format!("pid {}\n", std::process::id()));
        }
        reg.insert(
            key.clone(),
            Held {
                fd: Some(fd),
                exclusive,
                refs: 1,
                unlocked: String::new(),
                inherited: false,
            },
        );
        Ok(LockToken {
            data_dir: data_dir.to_path_buf(),
            path,
            key,
            fd: Some(fd),
            exclusive,
            unlocked: String::new(),
            degraded: String::new(),
            refs: 1,
            inherited: false,
            active: true,
        })
    }
}

pub fn release(token: LockToken) {
    token.release();
}

/// `'held'`, `'free'`, `'missing'`, `'unknown'`, or `'unlocked <reason>'`.
pub fn state(data_dir: &Path) -> String {
    let path = lock_path(data_dir);
    if !path.exists() {
        return "missing".to_string();
    }
    let Ok(text) = fs::read_to_string(&path) else {
        return "unknown".to_string();
    };
    let head: String = text.chars().take(200).collect();
    if head.starts_with("unlocked") {
        let pid = read_pid(&path);
        if pid.is_none() || pid.map(pid_alive).unwrap_or(false) {
            return match head.split_whitespace().nth(1) {
                Some(reason) => format!("unlocked {reason}"),
                None => "unlocked".to_string(),
            };
        }
    }
    #[cfg(not(unix))]
    {
        return "unknown".to_string();
    }
    #[cfg(unix)]
    {
        use std::os::unix::io::IntoRawFd;
        let Ok(file) = fs::OpenOptions::new().read(true).write(true).open(&path) else {
            return "unknown".to_string();
        };
        let fd = file.into_raw_fd();
        let res = sys::try_flock(fd, sys::LOCK_EX | sys::LOCK_NB);
        let out = match res {
            Ok(()) => {
                sys::flock_op(fd, sys::LOCK_UN);
                "free".to_string()
            }
            Err(e) => {
                let raw = e.raw_os_error();
                let is_held = e.kind() == ErrorKind::WouldBlock
                    || e.kind() == ErrorKind::PermissionDenied
                    || raw == Some(13)
                    || err_name(&e) == "EAGAIN"
                    || err_name(&e) == "EWOULDBLOCK";
                if is_held {
                    "held".to_string()
                } else {
                    "unknown".to_string()
                }
            }
        };
        sys::close_fd(fd);
        out
    }
}

fn pid_alive(pid: u32) -> bool {
    #[cfg(unix)]
    {
        sys::pid_alive(pid)
    }
    #[cfg(not(unix))]
    {
        let _ = pid;
        false
    }
}

#[cfg(unix)]
mod sys {
    use std::fs::File;
    use std::io;
    use std::os::unix::io::FromRawFd;

    pub const LOCK_SH: i32 = 1;
    pub const LOCK_EX: i32 = 2;
    pub const LOCK_NB: i32 = 4;
    pub const LOCK_UN: i32 = 8;
    const F_GETFD: i32 = 1;

    extern "C" {
        fn flock(fd: i32, operation: i32) -> i32;
        fn fcntl(fd: i32, cmd: i32, ...) -> i32;
        fn kill(pid: i32, sig: i32) -> i32;
    }

    pub fn try_flock(fd: i32, op: i32) -> io::Result<()> {
        let rc = unsafe { flock(fd, op) };
        if rc == 0 {
            Ok(())
        } else {
            Err(io::Error::last_os_error())
        }
    }

    pub fn flock_op(fd: i32, op: i32) {
        let _ = unsafe { flock(fd, op) };
    }

    pub fn close_fd(fd: i32) {
        let _ = unsafe { File::from_raw_fd(fd) };
    }

    pub fn is_valid_fd(fd: i32) -> bool {
        fd >= 0 && unsafe { fcntl(fd, F_GETFD) } != -1
    }

    pub fn pid_alive(pid: u32) -> bool {
        pid > 0 && pid <= i32::MAX as u32 && unsafe { kill(pid as i32, 0) } == 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(1);

    fn temp_dir(label: &str) -> PathBuf {
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let p = env::temp_dir().join(format!(
            "stick-dirlock-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[cfg(unix)]
    #[test]
    fn reentrant_claim_state_and_release() {
        let dir = temp_dir("basic");
        assert_eq!(state(&dir), "missing");

        let t1 = claim(&dir, true).unwrap();
        assert!(t1.fd.is_some());
        assert_eq!(t1.refs, 1);
        assert_eq!(fd_for(&dir), t1.fd);
        assert_eq!(state(&dir), "held");

        // Reentrant shared claim reuses the exclusive fd.
        let t2 = claim(&dir, false).unwrap();
        assert_eq!(t2.fd, t1.fd);
        assert!(t2.exclusive);
        assert_eq!(t2.refs, 2);

        release(t2);
        assert_eq!(state(&dir), "held");
        release(t1);
        assert_eq!(fd_for(&dir), None);
        assert_eq!(state(&dir), "free");

        // Stale unlocked line for a dead pid falls through to kernel flock check.
        fs::write(dir.join("stick.lock"), "unlocked EOPNOTSUPP pid 999999\n").unwrap();
        if !pid_alive(999_999) {
            assert_eq!(state(&dir), "free");
        }
        let _ = fs::remove_dir_all(&dir);
    }
}
