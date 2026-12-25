//! Build the sandbox's root file system from the spec's mounts.
//!
//! The sequence follows bubblewrap's, so the mount table inside the sandbox
//! is the same: a tmpfs becomes the root, the host root moves to `/oldroot`,
//! each mount is made under `/newroot` in order, then `/newroot` becomes the
//! root and the host root is detached.
//!
//! Every mount is made from handles, never from a path looked up twice:
//!
//! - each bind source is opened once, before the root changes, and its type
//!   is read from that handle;
//! - a source inside a writable bind of the same spec is opened from that
//!   bind's handle and may not leave it, nor be a symbolic link;
//! - each destination is looked up with `/newroot` as its root, so no link
//!   in a mounted folder can point the mount elsewhere;
//! - the mount is restricted while still detached, then attached.

use crate::landlock::Writable;
use crate::spec::{Mount, MountKind};
use crate::sys::{self, Result};
use std::os::fd::{AsRawFd, OwnedFd};

const BASE: &str = "/tmp";
const NEWROOT: &str = "/newroot";
const OLDROOT: &str = "/oldroot";

/// /proc entries that would let the sandbox change the host kernel.
const PROC_COVERED: [&str; 4] = ["sys", "sysrq-trigger", "irq", "bus"];
const DEVICES: [&str; 6] = ["null", "zero", "full", "random", "urandom", "tty"];

/// An opened bind source.
struct Source {
    fd: OwnedFd,
    is_dir: bool,
}

/// Every host object the root is built from, opened before the root changes.
pub struct Sources {
    /// One entry per mount of the spec; `None` for a mount without a source.
    binds: Vec<Option<Source>>,
    /// The host's device nodes, in `DEVICES` order; empty without a `dev` mount.
    devices: Vec<OwnedFd>,
    console: Option<OwnedFd>,
}

fn is_bind(kind: MountKind) -> bool {
    matches!(
        kind,
        MountKind::RoBind | MountKind::Bind | MountKind::DevBind
    )
}

/// The part of *path* below *root*, when *path* is strictly inside it.
fn relative_to<'a>(path: &'a str, root: &str) -> Option<&'a str> {
    let rest = path.strip_prefix(root.trim_end_matches('/'))?;
    let rest = rest.strip_prefix('/')?;
    (!rest.is_empty()).then_some(rest)
}

/// The device and inode behind *fd*: the same for every name of one object.
fn identity(fd: &OwnedFd) -> Result<(u64, u64)> {
    let st = sys::fstat(fd)?;
    Ok((st.st_dev as u64, st.st_ino as u64))
}

/// Whether *mount* binds a path of an earlier writable bind onto itself.
/// Source and mount point are then two lookups of one name, and what runs in
/// that bind can exchange a folder on the way between the two.
fn binds_onto_itself(earlier: &[Mount], mount: &Mount) -> bool {
    let Some(source) = mount.source.as_deref() else {
        return false;
    };
    earlier
        .iter()
        .filter(|m| matches!(m.kind, MountKind::Bind | MountKind::DevBind))
        .any(|m| {
            let inside = m
                .source
                .as_deref()
                .and_then(|root| relative_to(source, root));
            inside.is_some() && inside == relative_to(&mount.dest, &m.dest)
        })
}

fn source_from(fd: OwnedFd, source: &str) -> Result<Source> {
    let kind = sys::file_type(&sys::fstat(&fd)?);
    if kind == libc::S_IFLNK {
        return Err(format!("mount source {source} is a symbolic link"));
    }
    Ok(Source {
        fd,
        is_dir: kind == libc::S_IFDIR,
    })
}

/// Open every bind source, the device nodes and the console.
///
/// Call in the sandbox's mount namespace while the host root is still in
/// place. A source is opened exactly once; everything later uses the handle.
pub fn open_sources(mounts: &[Mount], console: Option<&str>) -> Result<Sources> {
    let mut binds: Vec<Option<Source>> = mounts.iter().map(|_| None).collect();
    // Shortest source first: a writable bind is open before anything inside it.
    let mut order: Vec<usize> = (0..mounts.len())
        .filter(|&i| is_bind(mounts[i].kind))
        .collect();
    order.sort_by_key(|&i| mounts[i].source.as_deref().map_or(0, str::len));

    for &i in &order {
        let source = mounts[i].source.as_deref().unwrap_or_default();
        // The deepest writable bind that holds this source: the command can
        // rename and replace what is in there while the root is being built.
        let holder = order
            .iter()
            .filter(|&&j| j != i && mounts[j].kind != MountKind::RoBind)
            .filter_map(|&j| {
                let root = mounts[j].source.as_deref()?;
                let rest = relative_to(source, root)?;
                Some((root.len(), j, rest))
            })
            .max_by_key(|&(len, _, _)| len);
        let fd = match holder {
            Some((_, j, rest)) => {
                let root = binds[j]
                    .as_ref()
                    .ok_or_else(|| format!("mount source {source}: its folder is not open"))?;
                sys::openat2(
                    root.fd.as_raw_fd(),
                    rest,
                    libc::O_PATH | libc::O_NOFOLLOW,
                    0,
                    // No link anywhere in the path: a parent folder replaced
                    // by a link would lead to another place in the bind.
                    sys::RESOLVE_BENEATH | sys::RESOLVE_NO_SYMLINKS,
                )
                .map_err(|errno| format!("open mount source {source}: {}", sys::os_error(errno)))?
            }
            None => sys::open_path(source, 0)
                .map_err(|e| format!("cannot find mount source {source}: {e}"))?,
        };
        let opened = source_from(fd, source)?;
        if let Some(expected) = mounts[i].source_id {
            if identity(&opened.fd)? != expected {
                return Err(format!(
                    "mount source {source} is not the object the caller named"
                ));
            }
        }
        binds[i] = Some(opened);
    }

    let mut devices = Vec::new();
    if mounts.iter().any(|m| m.kind == MountKind::Dev) {
        for node in DEVICES {
            devices.push(open_device(&format!("/dev/{node}"))?);
        }
    }
    Ok(Sources {
        binds,
        devices,
        console: console.and_then(open_console),
    })
}

fn open_device(path: &str) -> Result<OwnedFd> {
    let fd = sys::open_path(path, libc::O_NOFOLLOW)?;
    if sys::file_type(&sys::fstat(&fd)?) != libc::S_IFCHR {
        return Err(format!("{path} is not a character device"));
    }
    Ok(fd)
}

/// The terminal at *path*, only when it is the one the command writes to.
fn open_console(path: &str) -> Option<OwnedFd> {
    let fd = sys::open_path(path, libc::O_NOFOLLOW).ok()?;
    let named = sys::fstat(&fd).ok()?;
    let mut actual = std::mem::MaybeUninit::<libc::stat>::zeroed();
    if unsafe { libc::fstat(1, actual.as_mut_ptr()) } != 0 {
        return None;
    }
    let actual = unsafe { actual.assume_init() };
    (sys::file_type(&named) == libc::S_IFCHR && named.st_rdev == actual.st_rdev).then_some(fd)
}

/// Make the new root. Runs as PID 1 of the sandbox's PID namespace, inside
/// its own mount namespace, with capabilities in its user namespace.
///
/// Returns a handle on each mount the command may write to, for Landlock.
pub fn build(mounts: &[Mount], sources: &Sources, remount_root_ro: bool) -> Result<Vec<Writable>> {
    sys::mount(
        None,
        "/",
        None,
        libc::MS_SILENT | libc::MS_SLAVE | libc::MS_REC,
        None,
    )?;
    sys::mount(
        Some("tmpfs"),
        BASE,
        Some("tmpfs"),
        libc::MS_NODEV | libc::MS_NOSUID,
        None,
    )?;
    sys::chdir(BASE)?;
    sys::mkdir("newroot", 0o755)?;
    sys::mount(
        Some("newroot"),
        "newroot",
        None,
        libc::MS_SILENT | libc::MS_BIND | libc::MS_REC,
        None,
    )?;
    sys::mkdir("oldroot", 0o755)?;
    sys::pivot_root(BASE, &format!("{BASE}{OLDROOT}"))?;
    sys::chdir("/")?;

    let root = sys::open_path(NEWROOT, libc::O_DIRECTORY | libc::O_NOFOLLOW)?;
    let mut writable = Vec::new();
    for (index, (mount, source)) in mounts.iter().zip(&sources.binds).enumerate() {
        let strict = strict_base(&mounts[..index], &mount.dest);
        let onto_itself = binds_onto_itself(&mounts[..index], mount);
        let (fd, is_dir) = apply(&root, mount, source.as_ref(), sources, strict, onto_itself)?;
        if !matches!(mount.kind, MountKind::RoBind | MountKind::RoTmpfs) {
            writable.push(Writable { fd, is_dir });
        }
    }
    if remount_root_ro {
        sys::mount_setattr(&root, sys::MOUNT_ATTR_RDONLY, false, "the sandbox root")?;
    }

    sys::umount_detach(OLDROOT)?;
    sys::fchdir(&root)?;
    sys::pivot_root(".", ".")?;
    sys::umount_detach(".")?;
    sys::chdir("/")?;
    Ok(writable)
}

/// The mount point of the outermost writable bind, among the mounts already
/// made, that holds *dest*. What runs in such a bind can rename and replace
/// its content while the root is being built.
fn strict_base<'a>(earlier: &'a [Mount], dest: &str) -> Option<&'a str> {
    earlier
        .iter()
        .filter(|m| matches!(m.kind, MountKind::Bind | MountKind::DevBind))
        .map(|m| m.dest.as_str())
        .filter(|base| relative_to(dest, base).is_some())
        .min_by_key(|base| base.len())
}

/// Open the mount point *dest*, creating it and its parents when missing.
///
/// Every lookup takes *root* as the root directory: a symbolic link in a
/// folder mounted earlier resolves inside the new root or not at all. Below
/// *strict*, each part is looked up from the handle of the part before it and
/// no symbolic link is followed, so the mount lands on the path that was
/// named or the launch fails.
fn open_dest(root: &OwnedFd, dest: &str, want_dir: bool, strict: Option<&str>) -> Result<OwnedFd> {
    let lookup = |current: &OwnedFd, prefix: &str, part: &str| {
        if strict.is_some_and(|base| relative_to(prefix, base).is_some()) {
            sys::openat2(
                current.as_raw_fd(),
                part,
                libc::O_PATH,
                0,
                sys::RESOLVE_BENEATH | sys::RESOLVE_NO_SYMLINKS,
            )
        } else {
            sys::openat2(
                root.as_raw_fd(),
                prefix,
                libc::O_PATH,
                0,
                sys::RESOLVE_IN_ROOT | sys::RESOLVE_NO_MAGICLINKS,
            )
        }
    };
    let parts: Vec<&str> = dest.split('/').filter(|p| !p.is_empty()).collect();
    let mut current =
        lookup(root, "/", "/").map_err(|e| format!("open {NEWROOT}: {}", sys::os_error(e)))?;
    let mut prefix = String::new();
    for (index, part) in parts.iter().enumerate() {
        prefix.push('/');
        prefix.push_str(part);
        current = match lookup(&current, &prefix, part) {
            Ok(fd) => fd,
            Err(libc::ENOENT) => {
                if index + 1 == parts.len() && !want_dir {
                    sys::create_file_at(&current, part)?;
                } else {
                    sys::mkdirat(&current, part)?;
                }
                lookup(&current, &prefix, part)
                    .map_err(|e| format!("open mount point {prefix}: {}", sys::os_error(e)))?
            }
            Err(errno) => {
                return Err(format!(
                    "open mount point {prefix}: {}",
                    sys::os_error(errno)
                ))
            }
        };
    }
    Ok(current)
}

/// Make one mount; returns a handle on its root and whether that is a folder.
fn apply(
    root: &OwnedFd,
    mount: &Mount,
    source: Option<&Source>,
    sources: &Sources,
    strict: Option<&str>,
    onto_itself: bool,
) -> Result<(OwnedFd, bool)> {
    let dest = mount.dest.as_str();
    match mount.kind {
        MountKind::RoBind | MountKind::Bind | MountKind::DevBind => {
            let source = source.ok_or_else(|| format!("mount at {dest} has no open source"))?;
            let target = open_dest(root, dest, source.is_dir, strict)?;
            if onto_itself && identity(&source.fd)? != identity(&target)? {
                return Err(format!(
                    "mount point {dest} is no longer the object that was opened as its source"
                ));
            }
            let tree = bind(&source.fd, &target, mount.kind, dest)?;
            Ok((tree, source.is_dir))
        }
        MountKind::Tmpfs | MountKind::RoTmpfs => {
            let target = open_dest(root, dest, true, strict)?;
            let mut attrs = sys::MOUNT_ATTR_NOSUID | sys::MOUNT_ATTR_NODEV;
            if mount.kind == MountKind::RoTmpfs {
                attrs |= sys::MOUNT_ATTR_RDONLY;
            }
            let fs = sys::new_fs("tmpfs", &[("mode", Some("0755"))], attrs)?;
            sys::move_mount(&fs, &target, dest)?;
            Ok((fs, true))
        }
        MountKind::Proc => Ok((
            proc_mount(&open_dest(root, dest, true, strict)?, dest)?,
            true,
        )),
        MountKind::Dev => Ok((
            dev_mount(&open_dest(root, dest, true, strict)?, dest, sources)?,
            true,
        )),
    }
}

/// Bind what *source* refers to on *target*. The copy is restricted before it
/// is attached, with every mount below it: never set-uid, no device nodes
/// unless `dev_bind`, read-only for `ro_bind`.
fn bind(source: &OwnedFd, target: &OwnedFd, kind: MountKind, what: &str) -> Result<OwnedFd> {
    let tree = sys::open_tree(source, what)?;
    let mut attrs = sys::MOUNT_ATTR_NOSUID;
    if kind != MountKind::DevBind {
        attrs |= sys::MOUNT_ATTR_NODEV;
    }
    if kind == MountKind::RoBind {
        attrs |= sys::MOUNT_ATTR_RDONLY;
    }
    sys::mount_setattr(&tree, attrs, true, what)?;
    sys::move_mount(&tree, target, what)?;
    Ok(tree)
}

/// Open *name* directly in *dir*, a mount this process just made.
fn open_in(dir: &OwnedFd, name: &str) -> std::result::Result<OwnedFd, i32> {
    sys::openat2(
        dir.as_raw_fd(),
        name,
        libc::O_PATH | libc::O_NOFOLLOW,
        0,
        sys::RESOLVE_BENEATH | sys::RESOLVE_NO_SYMLINKS,
    )
}

fn proc_mount(target: &OwnedFd, dest: &str) -> Result<OwnedFd> {
    let fs = sys::new_fs(
        "proc",
        &[],
        sys::MOUNT_ATTR_NOSUID | sys::MOUNT_ATTR_NOEXEC | sys::MOUNT_ATTR_NODEV,
    )?;
    sys::move_mount(&fs, target, dest)?;
    for name in PROC_COVERED {
        let what = format!("{dest}/{name}");
        match sys::writable_at(&fs, name) {
            Ok(()) => {
                let entry =
                    open_in(&fs, name).map_err(|e| format!("open {what}: {}", sys::os_error(e)))?;
                bind(&entry, &entry, MountKind::RoBind, &what)?;
            }
            Err(libc::EACCES | libc::ENOENT | libc::EROFS) => {}
            Err(errno) => return Err(format!("check {what}: {}", sys::os_error(errno))),
        }
    }
    Ok(fs)
}

fn dev_mount(target: &OwnedFd, dest: &str, sources: &Sources) -> Result<OwnedFd> {
    let fs = sys::new_fs(
        "tmpfs",
        &[("mode", Some("0755"))],
        sys::MOUNT_ATTR_NOSUID | sys::MOUNT_ATTR_NODEV,
    )?;
    sys::move_mount(&fs, target, dest)?;
    let node = |name: &str, device: &OwnedFd| -> Result<()> {
        let what = format!("{dest}/{name}");
        sys::create_file_at(&fs, name)?;
        let entry = open_in(&fs, name).map_err(|e| format!("open {what}: {}", sys::os_error(e)))?;
        bind(device, &entry, MountKind::DevBind, &what).map(drop)
    };
    for (name, device) in DEVICES.iter().zip(&sources.devices) {
        node(name, device)?;
    }
    for (index, name) in ["stdin", "stdout", "stderr"].iter().enumerate() {
        sys::symlinkat(&format!("/proc/self/fd/{index}"), &fs, name)?;
    }
    sys::symlinkat("/proc/self/fd", &fs, "fd")?;
    sys::symlinkat("/proc/kcore", &fs, "core")?;
    sys::mkdirat(&fs, "shm")?;
    sys::mkdirat(&fs, "pts")?;
    let pts = sys::new_fs(
        "devpts",
        &[
            ("newinstance", None),
            ("ptmxmode", Some("0666")),
            ("mode", Some("620")),
        ],
        sys::MOUNT_ATTR_NOSUID | sys::MOUNT_ATTR_NOEXEC,
    )?;
    let entry =
        open_in(&fs, "pts").map_err(|e| format!("open {dest}/pts: {}", sys::os_error(e)))?;
    sys::move_mount(&pts, &entry, &format!("{dest}/pts"))?;
    sys::symlinkat("pts/ptmx", &fs, "ptmx")?;
    if let Some(console) = &sources.console {
        node("console", console)?;
    }
    Ok(fs)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_paths_strictly_inside_are_relative() {
        assert_eq!(relative_to("/w/a/b", "/w"), Some("a/b"));
        assert_eq!(relative_to("/w/a", "/w/"), Some("a"));
        assert_eq!(relative_to("/w", "/w"), None);
        assert_eq!(relative_to("/work/a", "/w"), None);
        assert_eq!(relative_to("/a", "/w"), None);
    }
}
