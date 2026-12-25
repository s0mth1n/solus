//! Landlock filesystem + ABI 4 TCP wall with precomputed, async-signal-safe
//! `pre_exec` application. Ported from `backend/stick/landlock.py`.

#[allow(unsafe_code)]
mod sys_ll {
    #[cfg(target_os = "linux")]
    pub const NR_CREATE_RULESET: i64 = 444;
    #[cfg(target_os = "linux")]
    pub const NR_ADD_RULE: i64 = 445;
    #[cfg(target_os = "linux")]
    pub const NR_RESTRICT_SELF: i64 = 446;
    #[cfg(target_os = "linux")]
    pub const LANDLOCK_CREATE_RULESET_VERSION: u32 = 1;
    #[cfg(target_os = "linux")]
    pub const LANDLOCK_RULE_PATH_BENEATH: i32 = 1;
    #[cfg(target_os = "linux")]
    pub const PR_SET_NO_NEW_PRIVS: i32 = 38;
    #[cfg(target_os = "linux")]
    pub const O_PATH_CLOEXEC: i32 = 0o10000000 | 0o2000000;

    #[cfg(target_os = "linux")]
    #[repr(C)]
    pub struct RulesetAttr {
        pub handled_access_fs: u64,
        pub handled_access_net: u64,
    }

    #[cfg(target_os = "linux")]
    #[repr(C, packed)]
    pub struct PathBeneathAttr {
        pub allowed_access: u64,
        pub parent_fd: i32,
    }

    #[cfg(target_os = "linux")]
    extern "C" {
        pub fn syscall(num: i64, ...) -> i64;
        pub fn prctl(option: i32, arg2: usize, arg3: usize, arg4: usize, arg5: usize) -> i32;
        pub fn open(path: *const std::ffi::c_char, oflag: i32, ...) -> i32;
        pub fn close(fd: i32) -> i32;
    }
}

use std::ffi::CString;
use std::fs;
use std::path::{Path, PathBuf};

pub const NET_ABI: i32 = 4;
pub const NET_BIND_TCP: u64 = 1 << 0;
pub const NET_CONNECT_TCP: u64 = 1 << 1;

#[derive(Clone, Debug)]
pub struct Rule {
    pub path: String,
    pub access: &'static str, // "rw" | "ro" | "exec" | "file_ro" | "file_rw"
    pub why: String,
}

#[derive(Clone, Debug)]
pub struct UnsafeWorkspace(pub String);

impl std::fmt::Display for UnsafeWorkspace {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for UnsafeWorkspace {}

#[derive(Clone, Debug)]
pub struct ProbeReport {
    pub available: bool,
    pub abi: i32,
    pub ruleset: String,
    pub allowed_inside: Option<bool>,
    pub denied_outside: Option<bool>,
    pub why: String,
}

/// Precomputed Landlock ruleset ready for async-signal-safe application inside
/// `CommandExt::pre_exec` (no heap allocations or path lookups after `fork`).
#[derive(Clone, Debug)]
pub struct PreparedWall {
    pub attr_fs: u64,
    pub attr_net: u64,
    pub attr_size: usize,
    pub entries: Vec<(CString, u64)>,
}

pub fn handled_mask(version: i32) -> u64 {
    let mut bits = 0u64;
    for (abi_v, count) in [(1, 13u32), (2, 14), (3, 15), (5, 16)] {
        if version >= abi_v {
            bits |= (1u64 << count) - 1;
        }
    }
    bits
}

fn access_bits(kind: &str, handled: u64) -> u64 {
    const EXEC: u64 = 1 << 0;
    const WRITE: u64 = 1 << 1;
    const READ: u64 = 1 << 2;
    const READ_DIR: u64 = 1 << 3;
    const RM_DIR: u64 = 1 << 4;
    const RM_FILE: u64 = 1 << 5;
    const MK_DIR: u64 = 1 << 7;
    const MK_REG: u64 = 1 << 8;
    const MK_SYM: u64 = 1 << 12;
    const REFER: u64 = 1 << 13;
    const TRUNC: u64 = 1 << 14;
    let raw = match kind {
        "rw" => READ | READ_DIR | WRITE | MK_REG | MK_DIR | MK_SYM | RM_FILE | RM_DIR | REFER | TRUNC,
        "exec" => EXEC | READ | READ_DIR,
        "file_rw" => READ | WRITE | TRUNC,
        "file_ro" => READ,
        _ => READ | READ_DIR,
    };
    raw & handled
}

#[cfg(target_os = "linux")]
#[allow(unsafe_code)]
pub fn abi() -> i32 {
    let rc = unsafe {
        sys_ll::syscall(
            sys_ll::NR_CREATE_RULESET,
            std::ptr::null::<u8>(),
            0usize,
            sys_ll::LANDLOCK_CREATE_RULESET_VERSION,
        )
    };
    if rc > 0 { rc as i32 } else { 0 }
}

#[cfg(not(target_os = "linux"))]
pub fn abi() -> i32 {
    0
}

pub fn probe() -> ProbeReport {
    let v = abi();
    if v <= 0 {
        return ProbeReport {
            available: false,
            abi: 0,
            ruleset: "not attempted".to_string(),
            allowed_inside: None,
            denied_outside: None,
            why: "this kernel does not offer landlock to this process (absent, or not in the booted LSM stack)".to_string(),
        };
    }
    ProbeReport {
        available: true,
        abi: v,
        ruleset: String::new(),
        allowed_inside: None,
        denied_outside: None,
        why: String::new(),
    }
}

fn covers(entry_path: &str, target: &str) -> bool {
    let e = fs::canonicalize(entry_path).unwrap_or_else(|_| PathBuf::from(entry_path));
    let t = fs::canonicalize(target).unwrap_or_else(|_| PathBuf::from(target));
    t == e || t.starts_with(&e)
}

/// Refusal sentence when `folder` would put `data_dir` inside the sandbox.
pub fn covers_store(data_dir: &str, folder: &str) -> String {
    if data_dir.is_empty() || !covers(folder, data_dir) {
        return String::new();
    }
    let real = fs::canonicalize(data_dir)
        .unwrap_or_else(|_| PathBuf::from(data_dir))
        .to_string_lossy()
        .into_owned();
    format!(
        "The folder this command would work in covers the app's own data folder ({real}), so the command could read the store and the secrets store. Nothing was run and nothing was changed."
    )
}

pub fn sitecustomize_targets() -> Vec<(String, String)> {
    let mut out = Vec::new();
    for base in ["/usr/lib", "/usr/local/lib"] {
        let Ok(entries) = fs::read_dir(base) else {
            continue;
        };
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            if !name.starts_with("python3") {
                continue;
            }
            let link = entry.path().join("sitecustomize.py");
            let Ok(meta) = fs::symlink_metadata(&link) else {
                continue;
            };
            if !meta.file_type().is_symlink() {
                continue;
            }
            if let Ok(real) = fs::canonicalize(&link) {
                if real != link && real.is_file() {
                    out.push((
                        real.to_string_lossy().into_owned(),
                        format!(
                            "python's startup hook: {} is a symlink to it",
                            link.display()
                        ),
                    ));
                }
            }
        }
    }
    out.sort();
    out.dedup();
    out
}

pub fn allow_list(
    data_dir: &str,
    workspace: &str,
    extra_rw: &[String],
) -> Result<Vec<Rule>, UnsafeWorkspace> {
    let unsafe_msg = covers_store(data_dir, workspace);
    if !unsafe_msg.is_empty() {
        return Err(UnsafeWorkspace(unsafe_msg));
    }
    let mut out = vec![Rule {
        path: workspace.to_string(),
        access: "rw",
        why: "the command's own folder".to_string(),
    }];
    let mut seen = vec![fs::canonicalize(workspace).unwrap_or_else(|_| PathBuf::from(workspace))];

    for extra in extra_rw {
        if extra.is_empty() {
            continue;
        }
        let msg = covers_store(data_dir, extra);
        if !msg.is_empty() {
            return Err(UnsafeWorkspace(msg));
        }
        let real = fs::canonicalize(extra).unwrap_or_else(|_| PathBuf::from(extra));
        if !seen.contains(&real) {
            seen.push(real);
            out.push(Rule {
                path: extra.clone(),
                access: "rw",
                why: "owner's folder".to_string(),
            });
        }
    }

    let mut add = |path: String, access: &'static str, why: &str| {
        if path.is_empty() {
            return;
        }
        let real = fs::canonicalize(&path).unwrap_or_else(|_| PathBuf::from(&path));
        if !seen.contains(&real) {
            seen.push(real);
            out.push(Rule {
                path,
                access,
                why: why.to_string(),
            });
        }
    };

    for (tree, why) in [
        ("/usr", "distro binaries and shared libraries"),
        ("/bin", "system binaries"),
        ("/sbin", "system tools"),
        ("/lib", "loader and shared libraries"),
        ("/lib64", "64-bit loader"),
    ] {
        add(tree.to_string(), "exec", why);
    }
    for (p, why) in [
        ("/etc/ld.so.cache", "loader cache"),
        ("/etc/ld.so.conf", "loader search list"),
        ("/etc/nsswitch.conf", "name resolution"),
        ("/etc/passwd", "uid lookup"),
        ("/etc/group", "group lookup"),
        ("/etc/hosts", "local hosts"),
        ("/etc/resolv.conf", "DNS config"),
        ("/etc/localtime", "timezone"),
        ("/etc/ssl/certs", "TLS roots"),
        ("/etc/ssl/openssl.cnf", "OpenSSL config"),
        ("/etc/alternatives", "alternatives symlinks"),
        ("/etc/gitconfig", "git system config"),
        ("/etc/ssh/ssh_config", "ssh client config"),
        ("/etc/ssh/ssh_config.d", "ssh client drop-ins"),
        ("/etc/ssh/ssh_known_hosts", "ssh known hosts"),
    ] {
        add(p.to_string(), "file_ro", why);
    }
    let home = stick_safety::pathutil::expanduser("~");
    for (rel, why) in [
        (".gitconfig", "git identity"),
        (".config/git/config", "XDG git config"),
        (".ssh/config", "ssh host aliases"),
        (".ssh/known_hosts", "ssh known hosts"),
    ] {
        add(Path::new(&home).join(rel).to_string_lossy().into_owned(), "file_ro", why);
    }
    for (target, why) in sitecustomize_targets() {
        add(target, "file_ro", &why);
    }
    for (p, access, why) in [
        ("/dev/null", "file_rw", "null sink"),
        ("/dev/zero", "file_ro", "zero source"),
        ("/dev/urandom", "file_ro", "randomness"),
        ("/dev/random", "file_ro", "randomness"),
    ] {
        add(p.to_string(), access, why);
    }
    add("/proc".to_string(), "ro", "runtime procfs (paired with /proc environ floor)");
    Ok(out)
}

pub fn prepare(rules: &[Rule], deny_network: bool) -> Result<PreparedWall, String> {
    let version = abi();
    if version <= 0 {
        return Err(probe().why);
    }
    if deny_network && version < NET_ABI {
        return Err(format!(
            "this kernel's landlock has no network support (ABI {version}, needs {NET_ABI}), so the network could not be denied"
        ));
    }
    let handled = handled_mask(version);
    let attr_net = if deny_network && version >= NET_ABI {
        NET_CONNECT_TCP
    } else {
        0
    };
    let attr_size = if version >= NET_ABI { 16 } else { 8 };
    let mut entries = Vec::with_capacity(rules.len());
    for r in rules {
        if r.path.is_empty() || !Path::new(&r.path).exists() {
            continue;
        }
        let bits = access_bits(r.access, handled);
        if bits == 0 {
            continue;
        }
        if let Ok(cpath) = CString::new(r.path.as_str()) {
            entries.push((cpath, bits));
        }
    }
    if entries.is_empty() {
        return Err("landlock: none of the allowed paths exist on this box".to_string());
    }
    Ok(PreparedWall {
        attr_fs: handled,
        attr_net,
        attr_size,
        entries,
    })
}

impl PreparedWall {
    /// Async-signal-safe Landlock restriction for `CommandExt::pre_exec`.
    /// Returns `Ok(())` on success or a raw OS errno code on failure.
    #[cfg(target_os = "linux")]
    #[allow(unsafe_code)]
    pub fn restrict(&self) -> Result<(), i32> {
        let attr = sys_ll::RulesetAttr {
            handled_access_fs: self.attr_fs,
            handled_access_net: self.attr_net,
        };
        let fd = unsafe {
            sys_ll::syscall(
                sys_ll::NR_CREATE_RULESET,
                &attr as *const sys_ll::RulesetAttr,
                self.attr_size,
                0u32,
            )
        };
        if fd < 0 {
            return Err(std::io::Error::last_os_error().raw_os_error().unwrap_or(1));
        }
        let fd = fd as i32;
        let mut added = 0usize;
        for (cpath, bits) in &self.entries {
            let pfd = unsafe { sys_ll::open(cpath.as_ptr(), sys_ll::O_PATH_CLOEXEC) };
            if pfd < 0 {
                continue;
            }
            let rule = sys_ll::PathBeneathAttr {
                allowed_access: *bits,
                parent_fd: pfd,
            };
            let rc = unsafe {
                sys_ll::syscall(
                    sys_ll::NR_ADD_RULE,
                    fd,
                    sys_ll::LANDLOCK_RULE_PATH_BENEATH,
                    &rule as *const sys_ll::PathBeneathAttr,
                    0u32,
                )
            };
            unsafe {
                sys_ll::close(pfd);
            }
            if rc < 0 {
                let err = std::io::Error::last_os_error().raw_os_error().unwrap_or(1);
                unsafe {
                    sys_ll::close(fd);
                }
                return Err(err);
            }
            added += 1;
        }
        if added == 0 {
            unsafe {
                sys_ll::close(fd);
            }
            return Err(2);
        }
        if unsafe { sys_ll::prctl(sys_ll::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) } != 0 {
            let err = std::io::Error::last_os_error().raw_os_error().unwrap_or(1);
            unsafe {
                sys_ll::close(fd);
            }
            return Err(err);
        }
        let rc = unsafe { sys_ll::syscall(sys_ll::NR_RESTRICT_SELF, fd, 0u32) };
        let err = if rc < 0 {
            std::io::Error::last_os_error().raw_os_error().unwrap_or(1)
        } else {
            0
        };
        unsafe {
            sys_ll::close(fd);
        }
        if err != 0 { Err(err) } else { Ok(()) }
    }

    #[cfg(not(target_os = "linux"))]
    pub fn restrict(&self) -> Result<(), i32> {
        Err(95) // EOPNOTSUPP
    }
}

/// Measure the real allowlist in a child process (using `pre_exec` + `/bin/sh`
/// instead of raw `fork()` so multithreaded callers never deadlock).
#[cfg(target_os = "linux")]
#[allow(unsafe_code)]
pub fn probe_wall() -> ProbeReport {
    use std::os::unix::process::CommandExt;
    use std::process::{Command, Stdio};
    use std::time::{SystemTime, UNIX_EPOCH};

    let mut base = probe();
    if !base.available {
        return base;
    }
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let root = std::env::temp_dir().join(format!("landlock-probe-{}-{nanos}", std::process::id()));
    let inside = root.join("inside");
    let mine = inside.join("mine.txt");
    let outside = root.join("outside.txt");
    if fs::create_dir_all(&inside).is_err()
        || fs::write(&mine, "mine\n").is_err()
        || fs::write(&outside, "not mine\n").is_err()
    {
        base.ruleset = "could not prepare probe files".to_string();
        return base;
    }
    let rules = match allow_list("", &inside.to_string_lossy(), &[]) {
        Ok(r) => r,
        Err(e) => {
            let _ = fs::remove_dir_all(&root);
            base.ruleset = e.0;
            return base;
        }
    };
    let prepared = match prepare(&rules, false) {
        Ok(p) => p,
        Err(e) => {
            let _ = fs::remove_dir_all(&root);
            base.ruleset = e;
            return base;
        }
    };
    let script = format!(
        "cat {} >/dev/null 2>&1 && echo IN=ok || echo IN=no; cat {} >/dev/null 2>&1 && echo OUT=read || echo OUT=denied",
        stick_safety::shlexutil::quote(&mine.to_string_lossy()),
        stick_safety::shlexutil::quote(&outside.to_string_lossy())
    );
    let mut cmd = Command::new("/bin/sh");
    cmd.arg("-c")
        .arg(&script)
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    unsafe {
        cmd.pre_exec(move || {
            prepared
                .restrict()
                .map_err(std::io::Error::from_raw_os_error)
        });
    }
    let out = cmd.output();
    let _ = fs::remove_dir_all(&root);
    match out {
        Ok(o) if o.status.success() => {
            let text = String::from_utf8_lossy(&o.stdout);
            base.ruleset = "ok".to_string();
            base.allowed_inside = Some(text.contains("IN=ok"));
            base.denied_outside = Some(text.contains("OUT=denied"));
        }
        Ok(o) => {
            base.ruleset = format!("child failed with {:?}", o.status.code());
        }
        Err(e) => {
            base.ruleset = format!("probe child failed: {e}");
        }
    }
    base
}

#[cfg(not(target_os = "linux"))]
pub fn probe_wall() -> ProbeReport {
    probe()
}
