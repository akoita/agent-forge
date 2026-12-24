//! Landlock: a second layer behind the mounts (RFC-016).
//!
//! Writes are allowed only beneath the spec's writable mounts. A read-only
//! bind is already refused by the mount; this layer refuses it again if a
//! mount were ever wrong. Reads and execution are not restricted. On a kernel
//! without Landlock the sandbox runs with the mounts alone, as bubblewrap does.

use crate::spec::{Mount, MountKind};
use crate::sys::{self, Result};

const CREATE_RULESET_VERSION: u32 = 1 << 0;
const RULE_PATH_BENEATH: libc::c_int = 1;

// LANDLOCK_ACCESS_FS_* (linux/landlock.h).
const WRITE_FILE: u64 = 1 << 1;
const REMOVE_DIR: u64 = 1 << 4;
const REMOVE_FILE: u64 = 1 << 5;
const MAKE_CHAR: u64 = 1 << 6;
const MAKE_DIR: u64 = 1 << 7;
const MAKE_REG: u64 = 1 << 8;
const MAKE_SOCK: u64 = 1 << 9;
const MAKE_FIFO: u64 = 1 << 10;
const MAKE_BLOCK: u64 = 1 << 11;
const MAKE_SYM: u64 = 1 << 12;
const REFER: u64 = 1 << 13; // ABI 2
const TRUNCATE: u64 = 1 << 14; // ABI 3

const FILE_RIGHTS: u64 = WRITE_FILE | TRUNCATE;

#[repr(C)]
struct RulesetAttr {
    handled_access_fs: u64,
}

#[repr(C, packed)]
struct PathBeneathAttr {
    allowed_access: u64,
    parent_fd: i32,
}

/// What Landlock did, for `forge-sandbox check` and the status line.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Applied {
    Abi(i32),
    Unsupported,
}

/// The kernel's Landlock ABI version, or `None` without Landlock.
pub fn abi() -> Option<i32> {
    let v = unsafe {
        libc::syscall(
            libc::SYS_landlock_create_ruleset,
            std::ptr::null::<RulesetAttr>(),
            0usize,
            CREATE_RULESET_VERSION,
        )
    };
    (v > 0).then_some(v as i32)
}

fn handled(abi: i32) -> u64 {
    let mut rights = WRITE_FILE
        | REMOVE_DIR
        | REMOVE_FILE
        | MAKE_CHAR
        | MAKE_DIR
        | MAKE_REG
        | MAKE_SOCK
        | MAKE_FIFO
        | MAKE_BLOCK
        | MAKE_SYM;
    if abi >= 2 {
        rights |= REFER;
    }
    if abi >= 3 {
        rights |= TRUNCATE;
    }
    rights
}

/// The sandbox paths beneath which writes stay allowed.
pub fn writable_paths(mounts: &[Mount]) -> Vec<&str> {
    mounts
        .iter()
        .filter(|m| m.kind != MountKind::RoBind)
        .map(|m| m.dest.as_str())
        .collect()
}

/// Restrict writes to *writable*. Needs NO_NEW_PRIVS; call after the root is built.
pub fn restrict_writes(writable: &[&str]) -> Result<Applied> {
    let Some(abi) = abi() else {
        return Ok(Applied::Unsupported);
    };
    let rights = handled(abi);
    let attr = RulesetAttr {
        handled_access_fs: rights,
    };
    let ruleset = unsafe {
        libc::syscall(
            libc::SYS_landlock_create_ruleset,
            &attr as *const RulesetAttr,
            std::mem::size_of::<RulesetAttr>(),
            0u32,
        )
    } as libc::c_int;
    sys::check(ruleset, || "landlock_create_ruleset".into())?;
    let result = (|| {
        for path in writable {
            add_rule(ruleset, path, rights)?;
        }
        let rc = unsafe { libc::syscall(libc::SYS_landlock_restrict_self, ruleset, 0u32) };
        sys::check(rc as libc::c_int, || "landlock_restrict_self".into())?;
        Ok(Applied::Abi(abi))
    })();
    unsafe { libc::close(ruleset) };
    result
}

fn add_rule(ruleset: libc::c_int, path: &str, rights: u64) -> Result<()> {
    let c = sys::cstr(path)?;
    let fd = unsafe { libc::open(c.as_ptr(), libc::O_PATH | libc::O_CLOEXEC) };
    if fd < 0 {
        // A writable mount the command cannot reach needs no rule.
        return Ok(());
    }
    let is_dir = std::fs::metadata(path).map(|m| m.is_dir()).unwrap_or(false);
    let allowed = if is_dir { rights } else { rights & FILE_RIGHTS };
    let attr = PathBeneathAttr {
        allowed_access: allowed,
        parent_fd: fd,
    };
    let rc = unsafe {
        libc::syscall(
            libc::SYS_landlock_add_rule,
            ruleset,
            RULE_PATH_BENEATH,
            &attr as *const PathBeneathAttr,
            0u32,
        )
    };
    unsafe { libc::close(fd) };
    sys::check(rc as libc::c_int, || format!("landlock rule for {path}"))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn read_only_binds_get_no_write_rule() {
        let mounts = vec![
            Mount {
                kind: MountKind::Tmpfs,
                dest: "/tmp".into(),
                source: None,
            },
            Mount {
                kind: MountKind::RoBind,
                dest: "/usr".into(),
                source: Some("/usr".into()),
            },
            Mount {
                kind: MountKind::Bind,
                dest: "/workspace".into(),
                source: Some("/r".into()),
            },
            Mount {
                kind: MountKind::Dev,
                dest: "/dev".into(),
                source: None,
            },
        ];
        assert_eq!(writable_paths(&mounts), vec!["/tmp", "/workspace", "/dev"]);
    }

    #[test]
    fn newer_abis_handle_more_rights() {
        assert_eq!(handled(1) & (REFER | TRUNCATE), 0);
        assert_ne!(handled(2) & REFER, 0);
        assert_ne!(handled(3) & TRUNCATE, 0);
    }
}
