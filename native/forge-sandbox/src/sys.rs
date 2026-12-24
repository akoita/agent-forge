//! Thin, checked wrappers over the Linux calls the sandbox needs.
//!
//! Every wrapper returns an error that names the call and its argument, so a
//! setup failure tells the user what the kernel refused.

use std::ffi::{CStr, CString};
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};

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

// The handle-based mount calls (Linux 5.2 to 5.12). libc does not wrap them.
pub const MOUNT_ATTR_RDONLY: u64 = 0x0000_0001;
pub const MOUNT_ATTR_NOSUID: u64 = 0x0000_0002;
pub const MOUNT_ATTR_NODEV: u64 = 0x0000_0004;
pub const MOUNT_ATTR_NOEXEC: u64 = 0x0000_0008;
const AT_RECURSIVE: libc::c_uint = 0x8000;
const OPEN_TREE_CLONE: libc::c_uint = 1;
const MOVE_MOUNT_F_EMPTY_PATH: libc::c_uint = 0x04;
const MOVE_MOUNT_T_EMPTY_PATH: libc::c_uint = 0x40;
const FSCONFIG_SET_FLAG: libc::c_uint = 0;
const FSCONFIG_SET_STRING: libc::c_uint = 1;
const FSCONFIG_CMD_CREATE: libc::c_uint = 6;

pub const RESOLVE_NO_MAGICLINKS: u64 = 0x02;
pub const RESOLVE_NO_SYMLINKS: u64 = 0x04;
pub const RESOLVE_BENEATH: u64 = 0x08;
pub const RESOLVE_IN_ROOT: u64 = 0x10;

#[repr(C)]
struct MountAttr {
    attr_set: u64,
    attr_clr: u64,
    propagation: u64,
    userns_fd: u64,
}

#[repr(C)]
struct OpenHow {
    flags: u64,
    mode: u64,
    resolve: u64,
}

fn owned(rc: libc::c_long, what: impl FnOnce() -> String) -> Result<OwnedFd> {
    let fd = check(rc as libc::c_int, what)?;
    Ok(unsafe { OwnedFd::from_raw_fd(fd) })
}

pub fn os_error(errno: i32) -> io::Error {
    io::Error::from_raw_os_error(errno)
}

/// openat2(2): open *path* from *dir* under the *resolve* rules. Always
/// close-on-exec. Returns the errno so a caller can tell a missing path apart.
pub fn openat2(
    dir: RawFd,
    path: &str,
    flags: libc::c_int,
    mode: libc::mode_t,
    resolve: u64,
) -> std::result::Result<OwnedFd, i32> {
    let c = cstr(path).map_err(|_| libc::EINVAL)?;
    let how = OpenHow {
        flags: (flags | libc::O_CLOEXEC) as u64,
        mode: u64::from(mode),
        resolve,
    };
    loop {
        let rc = unsafe {
            libc::syscall(
                libc::SYS_openat2,
                dir,
                c.as_ptr(),
                &how as *const OpenHow,
                std::mem::size_of::<OpenHow>(),
            )
        };
        if rc >= 0 {
            return Ok(unsafe { OwnedFd::from_raw_fd(rc as RawFd) });
        }
        match last_errno() {
            // The kernel asks for a retry when a rename raced the lookup.
            libc::EAGAIN | libc::EINTR => continue,
            errno => return Err(errno),
        }
    }
}

/// Open *path* as a handle (`O_PATH`), following symbolic links.
pub fn open_path(path: &str, extra: libc::c_int) -> Result<OwnedFd> {
    let c = cstr(path)?;
    let rc = unsafe { libc::open(c.as_ptr(), libc::O_PATH | libc::O_CLOEXEC | extra) };
    owned(libc::c_long::from(rc), || format!("open {path}"))
}

pub fn fstat(fd: &OwnedFd) -> Result<libc::stat> {
    let mut st = std::mem::MaybeUninit::<libc::stat>::zeroed();
    check(
        unsafe { libc::fstat(fd.as_raw_fd(), st.as_mut_ptr()) },
        || "fstat".into(),
    )?;
    Ok(unsafe { st.assume_init() })
}

pub fn file_type(st: &libc::stat) -> libc::mode_t {
    st.st_mode & libc::S_IFMT
}

/// A detached copy of the mount tree at *source*, as a recursive bind makes.
pub fn open_tree(source: &OwnedFd, what: &str) -> Result<OwnedFd> {
    let flags = libc::AT_EMPTY_PATH as libc::c_uint
        | AT_RECURSIVE
        | OPEN_TREE_CLONE
        | libc::O_CLOEXEC as libc::c_uint;
    let rc = unsafe { libc::syscall(libc::SYS_open_tree, source.as_raw_fd(), c"".as_ptr(), flags) };
    owned(rc, || format!("copy the mount of {what}"))
}

/// Attach the detached mount *tree* on the file or folder *target* refers to.
pub fn move_mount(tree: &OwnedFd, target: &OwnedFd, what: &str) -> Result<()> {
    let rc = unsafe {
        libc::syscall(
            libc::SYS_move_mount,
            tree.as_raw_fd(),
            c"".as_ptr(),
            target.as_raw_fd(),
            c"".as_ptr(),
            MOVE_MOUNT_F_EMPTY_PATH | MOVE_MOUNT_T_EMPTY_PATH,
        )
    };
    check(rc as libc::c_int, || format!("mount on {what}"))?;
    Ok(())
}

/// Set mount flags on the mount *fd* refers to, and on every mount below it
/// when *recursive*.
pub fn mount_setattr(fd: &OwnedFd, set: u64, recursive: bool, what: &str) -> Result<()> {
    let attr = MountAttr {
        attr_set: set,
        attr_clr: 0,
        propagation: 0,
        userns_fd: 0,
    };
    let flags = libc::AT_EMPTY_PATH as libc::c_uint | if recursive { AT_RECURSIVE } else { 0 };
    let rc = unsafe {
        libc::syscall(
            libc::SYS_mount_setattr,
            fd.as_raw_fd(),
            c"".as_ptr(),
            flags,
            &attr as *const MountAttr,
            std::mem::size_of::<MountAttr>(),
        )
    };
    check(rc as libc::c_int, || format!("mount_setattr {what}"))?;
    Ok(())
}

/// A new, detached file system of type *fstype*. An option with no value is a flag.
pub fn new_fs(fstype: &str, options: &[(&str, Option<&str>)], attrs: u64) -> Result<OwnedFd> {
    const CLOEXEC: libc::c_uint = 1; // FSOPEN_CLOEXEC and FSMOUNT_CLOEXEC
    let name = cstr(fstype)?;
    let rc = unsafe { libc::syscall(libc::SYS_fsopen, name.as_ptr(), CLOEXEC) };
    let ctx = owned(rc, || format!("fsopen {fstype}"))?;
    let config = |cmd: libc::c_uint, key: Option<&str>, value: Option<&str>| -> Result<()> {
        let k = key.map(cstr).transpose()?;
        let v = value.map(cstr).transpose()?;
        let rc = unsafe {
            libc::syscall(
                libc::SYS_fsconfig,
                ctx.as_raw_fd(),
                cmd,
                k.as_ref().map_or(std::ptr::null(), |c| c.as_ptr()),
                v.as_ref().map_or(std::ptr::null(), |c| c.as_ptr()),
                0,
            )
        };
        check(rc as libc::c_int, || {
            format!("configure {fstype} ({})", key.unwrap_or("create"))
        })?;
        Ok(())
    };
    for (key, value) in options {
        match value {
            Some(value) => config(FSCONFIG_SET_STRING, Some(key), Some(value))?,
            None => config(FSCONFIG_SET_FLAG, Some(key), None)?,
        }
    }
    config(FSCONFIG_CMD_CREATE, None, None)?;
    let rc = unsafe { libc::syscall(libc::SYS_fsmount, ctx.as_raw_fd(), CLOEXEC, attrs) };
    owned(rc, || format!("fsmount {fstype}"))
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

pub fn fchdir(fd: &OwnedFd) -> Result<()> {
    check(unsafe { libc::fchdir(fd.as_raw_fd()) }, || "fchdir".into())?;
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

/// Create the folder *name* in *dir*; an existing entry is left alone.
pub fn mkdirat(dir: &OwnedFd, name: &str) -> Result<()> {
    let c = cstr(name)?;
    let rc = unsafe { libc::mkdirat(dir.as_raw_fd(), c.as_ptr(), 0o755) };
    if rc < 0 && last_errno() != libc::EEXIST {
        return Err(err(&format!("mkdir {name}")));
    }
    Ok(())
}

/// Create the empty file *name* in *dir* to mount a file over; an existing
/// entry is left alone and a symbolic link is never followed.
pub fn create_file_at(dir: &OwnedFd, name: &str) -> Result<()> {
    let c = cstr(name)?;
    let flags = libc::O_WRONLY
        | libc::O_CREAT
        | libc::O_EXCL
        | libc::O_NOFOLLOW
        | libc::O_CLOEXEC
        | libc::O_NOCTTY;
    let fd = unsafe { libc::openat(dir.as_raw_fd(), c.as_ptr(), flags, 0o444) };
    if fd < 0 {
        if last_errno() == libc::EEXIST {
            return Ok(());
        }
        return Err(err(&format!("create mount point {name}")));
    }
    unsafe { libc::close(fd) };
    Ok(())
}

pub fn symlinkat(target: &str, dir: &OwnedFd, name: &str) -> Result<()> {
    let a = cstr(target)?;
    let b = cstr(name)?;
    let rc = unsafe { libc::symlinkat(a.as_ptr(), dir.as_raw_fd(), b.as_ptr()) };
    if rc < 0 && last_errno() != libc::EEXIST {
        return Err(err(&format!("symlink {name} -> {target}")));
    }
    Ok(())
}

/// Whether the caller may write *name* in *dir*; the errno when it may not.
pub fn writable_at(dir: &OwnedFd, name: &str) -> std::result::Result<(), i32> {
    let c = cstr(name).map_err(|_| libc::EINVAL)?;
    if unsafe { libc::faccessat(dir.as_raw_fd(), c.as_ptr(), libc::W_OK, 0) } < 0 {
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

/// Join the namespaces *flags* of process *pid*, through one handle on that
/// process, so every namespace comes from the same process.
pub fn setns_pid(pid: i32, flags: libc::c_int) -> Result<()> {
    let rc = unsafe { libc::syscall(libc::SYS_pidfd_open, pid, 0) };
    let pidfd = owned(rc, || format!("open process {pid}"))?;
    check(unsafe { libc::setns(pidfd.as_raw_fd(), flags) }, || {
        format!("join the namespaces of process {pid}")
    })?;
    Ok(())
}

/// Mark every inherited descriptor above stderr close-on-exec.
pub fn cloexec_from(first: u32) {
    // close_range(2) with CLOSE_RANGE_CLOEXEC, Linux 5.11+; older kernels keep
    // descriptors, which the caller already limits with pass_fds.
    const CLOSE_RANGE_CLOEXEC: libc::c_uint = 1 << 2;
    unsafe { libc::syscall(libc::SYS_close_range, first, u32::MAX, CLOSE_RANGE_CLOEXEC) };
}
