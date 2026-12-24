//! Thin, checked wrappers over the Linux calls the sandbox needs.
//!
//! Every wrapper returns an error that names the call and its argument, so a
//! setup failure tells the user what the kernel refused.

use std::ffi::{CStr, CString};
use std::io;
use std::os::fd::RawFd;

pub type Result<T> = std::result::Result<T, String>;

pub fn cstr(s: &str) -> Result<CString> {
    CString::new(s).map_err(|_| format!("path contains a NUL byte: {s:?}"))
}

fn err(what: &str) -> String {
    format!("{what}: {}", io::Error::last_os_error())
}

pub fn check(rc: libc::c_int, what: impl FnOnce() -> String) -> Result<libc::c_int> {
    if rc < 0 {
        Err(err(&what()))
    } else {
        Ok(rc)
    }
}

pub fn last_errno() -> i32 {
    io::Error::last_os_error().raw_os_error().unwrap_or(0)
}

pub fn read_fd_to_end(fd: RawFd) -> Result<Vec<u8>> {
    let mut out = Vec::new();
    let mut buf = [0u8; 8192];
    loop {
        let n = unsafe { libc::read(fd, buf.as_mut_ptr().cast(), buf.len()) };
        if n < 0 {
            if last_errno() == libc::EINTR {
                continue;
            }
            return Err(err(&format!("read fd {fd}")));
        }
        if n == 0 {
            break;
        }
        out.extend_from_slice(&buf[..n as usize]);
    }
    unsafe { libc::close(fd) };
    Ok(out)
}

pub fn write_all(fd: RawFd, data: &[u8]) -> Result<()> {
    let mut rest = data;
    while !rest.is_empty() {
        let n = unsafe { libc::write(fd, rest.as_ptr().cast(), rest.len()) };
        if n < 0 {
            if last_errno() == libc::EINTR {
                continue;
            }
            return Err(err(&format!("write fd {fd}")));
        }
        rest = &rest[n as usize..];
    }
    Ok(())
}

pub fn write_file(path: &str, data: &str) -> Result<()> {
    let c = cstr(path)?;
    let fd = check(
        unsafe { libc::open(c.as_ptr(), libc::O_WRONLY | libc::O_CLOEXEC) },
        || format!("open {path}"),
    )?;
    let res = write_all(fd, data.as_bytes()).map_err(|e| format!("{path}: {e}"));
    unsafe { libc::close(fd) };
    res
}

pub fn mount(
    source: Option<&str>,
    target: &str,
    fstype: Option<&str>,
    flags: libc::c_ulong,
    data: Option<&str>,
) -> Result<()> {
    let src = source.map(cstr).transpose()?;
    let tgt = cstr(target)?;
    let fs = fstype.map(cstr).transpose()?;
    let dat = data.map(cstr).transpose()?;
    let rc = unsafe {
        libc::mount(
            src.as_ref().map_or(std::ptr::null(), |c| c.as_ptr()),
            tgt.as_ptr(),
            fs.as_ref().map_or(std::ptr::null(), |c| c.as_ptr()),
            flags,
            dat.as_ref().map_or(std::ptr::null(), |c| c.as_ptr().cast()),
        )
    };
    check(rc, || {
        format!("mount {} on {target}", source.or(fstype).unwrap_or("none"))
    })?;
    Ok(())
}

// mount_setattr(2), Linux 5.12+. libc does not wrap it yet.
pub const MOUNT_ATTR_RDONLY: u64 = 0x0000_0001;
pub const MOUNT_ATTR_NOSUID: u64 = 0x0000_0002;
pub const MOUNT_ATTR_NODEV: u64 = 0x0000_0004;
const AT_RECURSIVE: libc::c_uint = 0x8000;

#[repr(C)]
struct MountAttr {
    attr_set: u64,
    attr_clr: u64,
    propagation: u64,
    userns_fd: u64,
}

/// Set mount flags on *target*, and on every mount below it when *recursive*.
pub fn mount_setattr(target: &str, set: u64, recursive: bool) -> Result<()> {
    let c = cstr(target)?;
    let attr = MountAttr {
        attr_set: set,
        attr_clr: 0,
        propagation: 0,
        userns_fd: 0,
    };
    let flags =
        libc::AT_SYMLINK_NOFOLLOW as libc::c_uint | if recursive { AT_RECURSIVE } else { 0 };
    let rc = unsafe {
        libc::syscall(
            libc::SYS_mount_setattr,
            libc::AT_FDCWD,
            c.as_ptr(),
            flags,
            &attr as *const MountAttr,
            std::mem::size_of::<MountAttr>(),
        )
    };
    check(rc as libc::c_int, || format!("mount_setattr {target}"))?;
    Ok(())
}

pub fn pivot_root(new_root: &str, put_old: &str) -> Result<()> {
    let a = cstr(new_root)?;
    let b = cstr(put_old)?;
    let rc = unsafe { libc::syscall(libc::SYS_pivot_root, a.as_ptr(), b.as_ptr()) };
    check(rc as libc::c_int, || {
        format!("pivot_root {new_root} {put_old}")
    })?;
    Ok(())
}

pub fn umount_detach(target: &str) -> Result<()> {
    let c = cstr(target)?;
    check(
        unsafe { libc::umount2(c.as_ptr(), libc::MNT_DETACH) },
        || format!("umount {target}"),
    )?;
    Ok(())
}

pub fn chdir(path: &str) -> Result<()> {
    let c = cstr(path)?;
    check(unsafe { libc::chdir(c.as_ptr()) }, || {
        format!("chdir {path}")
    })?;
    Ok(())
}

pub fn mkdir(path: &str, mode: libc::mode_t) -> Result<()> {
    let c = cstr(path)?;
    let rc = unsafe { libc::mkdir(c.as_ptr(), mode) };
    if rc < 0 && last_errno() != libc::EEXIST {
        return Err(err(&format!("mkdir {path}")));
    }
    Ok(())
}

/// `mkdir -p`, with 0755 for each folder it creates.
pub fn mkdir_p(path: &str) -> Result<()> {
    let mut current = String::new();
    for part in path.split('/').filter(|p| !p.is_empty()) {
        current.push('/');
        current.push_str(part);
        mkdir(&current, 0o755)?;
    }
    Ok(())
}

/// Create an empty file to mount a file over, with its parent folders.
pub fn ensure_file(path: &str) -> Result<()> {
    if let Some((parent, _)) = path.rsplit_once('/') {
        if !parent.is_empty() {
            mkdir_p(parent)?;
        }
    }
    if std::fs::symlink_metadata(path).is_ok() {
        return Ok(());
    }
    let c = cstr(path)?;
    let flags = libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL | libc::O_CLOEXEC | libc::O_NOCTTY;
    let fd = check(unsafe { libc::open(c.as_ptr(), flags, 0o444) }, || {
        format!("create mount point {path}")
    })?;
    unsafe { libc::close(fd) };
    Ok(())
}

pub fn is_dir(path: &str) -> Result<bool> {
    std::fs::metadata(path)
        .map(|m| m.is_dir())
        .map_err(|e| format!("stat {path}: {e}"))
}

pub fn symlink(target: &str, link: &str) -> Result<()> {
    let a = cstr(target)?;
    let b = cstr(link)?;
    let rc = unsafe { libc::symlink(a.as_ptr(), b.as_ptr()) };
    if rc < 0 && last_errno() != libc::EEXIST {
        return Err(err(&format!("symlink {link} -> {target}")));
    }
    Ok(())
}

pub fn access_writable(path: &str) -> std::result::Result<(), i32> {
    let c = match cstr(path) {
        Ok(c) => c,
        Err(_) => return Err(libc::EINVAL),
    };
    if unsafe { libc::access(c.as_ptr(), libc::W_OK) } < 0 {
        Err(last_errno())
    } else {
        Ok(())
    }
}

pub fn prctl(option: libc::c_int, arg2: libc::c_ulong, what: &str) -> Result<()> {
    check(unsafe { libc::prctl(option, arg2, 0, 0, 0) }, || {
        format!("prctl {what}")
    })?;
    Ok(())
}

pub fn ttyname(fd: RawFd) -> Option<String> {
    let mut buf = [0 as libc::c_char; 256];
    if unsafe { libc::ttyname_r(fd, buf.as_mut_ptr(), buf.len()) } != 0 {
        return None;
    }
    let s = unsafe { CStr::from_ptr(buf.as_ptr()) };
    s.to_str().ok().map(str::to_owned)
}

pub fn fork() -> Result<libc::pid_t> {
    check(unsafe { libc::fork() }, || "fork".into())
}

/// Wait for *pid*, retrying on EINTR, and return the raw status.
pub fn wait_for(pid: libc::pid_t) -> Result<libc::c_int> {
    let mut status = 0;
    loop {
        let rc = unsafe { libc::waitpid(pid, &mut status, 0) };
        if rc == pid {
            return Ok(status);
        }
        if rc < 0 && last_errno() != libc::EINTR {
            return Err(err(&format!("waitpid {pid}")));
        }
    }
}

/// The exit code a shell reports for *status*: the code, or 128 + signal.
pub fn exit_code(status: libc::c_int) -> i32 {
    if libc::WIFEXITED(status) {
        libc::WEXITSTATUS(status)
    } else if libc::WIFSIGNALED(status) {
        128 + libc::WTERMSIG(status)
    } else {
        1
    }
}

pub fn uid_gid() -> (libc::uid_t, libc::gid_t) {
    unsafe { (libc::geteuid(), libc::getegid()) }
}

/// Map the caller's ids to themselves in a user namespace it just created.
pub fn map_self(uid: libc::uid_t, gid: libc::gid_t) -> Result<()> {
    write_file("/proc/self/uid_map", &format!("{uid} {uid} 1\n"))?;
    write_file("/proc/self/setgroups", "deny\n")?;
    write_file("/proc/self/gid_map", &format!("{gid} {gid} 1\n"))?;
    Ok(())
}

pub fn unshare(flags: libc::c_int, what: &str) -> Result<()> {
    check(unsafe { libc::unshare(flags) }, || {
        format!("unshare {what}")
    })?;
    Ok(())
}

/// Join the namespace *kind* (`user`, `net`, ...) of process *pid*.
pub fn setns_pid(pid: i32, kind: &str, nstype: libc::c_int) -> Result<()> {
    let path = format!("/proc/{pid}/ns/{kind}");
    let c = cstr(&path)?;
    let fd = check(
        unsafe { libc::open(c.as_ptr(), libc::O_RDONLY | libc::O_CLOEXEC) },
        || format!("open {path}"),
    )?;
    let rc = unsafe { libc::setns(fd, nstype) };
    unsafe { libc::close(fd) };
    check(rc, || format!("join the {kind} namespace of process {pid}"))?;
    Ok(())
}

/// Mark every inherited descriptor above stderr close-on-exec.
pub fn cloexec_from(first: u32) {
    // close_range(2) with CLOSE_RANGE_CLOEXEC, Linux 5.11+; older kernels keep
    // descriptors, which the caller already limits with pass_fds.
    const CLOSE_RANGE_CLOEXEC: libc::c_uint = 1 << 2;
    unsafe { libc::syscall(libc::SYS_close_range, first, u32::MAX, CLOSE_RANGE_CLOEXEC) };
}
