//! Build the sandbox's root file system from the spec's mounts.
//!
//! The sequence follows bubblewrap's, so the mount table inside the sandbox
//! is the same: a tmpfs becomes the root, the host root moves to `/oldroot`,
//! each mount is made under `/newroot` in order, then `/newroot` becomes the
//! root and the host root is detached.

use crate::spec::{LaunchSpec, Mount, MountKind};
use crate::sys::{self, Result};

const BASE: &str = "/tmp";
const NEWROOT: &str = "/newroot";
const OLDROOT: &str = "/oldroot";

/// /proc entries that would let the sandbox change the host kernel.
const PROC_COVERED: [&str; 4] = ["sys", "sysrq-trigger", "irq", "bus"];
const DEVICES: [&str; 6] = ["null", "zero", "full", "random", "urandom", "tty"];

/// Resolve every bind source on the host before the namespaces change.
///
/// Returns the spec's mounts with sources made canonical, so a source given
/// through a symbolic link binds what the link points at, as bwrap does.
pub fn resolve_sources(spec: &LaunchSpec) -> Result<Vec<Mount>> {
    spec.mounts
        .iter()
        .map(|m| {
            let mut m = m.clone();
            if let Some(source) = &m.source {
                let real = std::fs::canonicalize(source)
                    .map_err(|e| format!("cannot find mount source {source}: {e}"))?;
                m.source = Some(real.to_string_lossy().into_owned());
            }
            Ok(m)
        })
        .collect()
}

/// Make the new root. Runs as PID 1 of the sandbox's PID namespace, inside
/// its own mount namespace, with capabilities in its user namespace.
pub fn build(mounts: &[Mount], remount_root_ro: bool, console: Option<&str>) -> Result<()> {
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

    for mount in mounts {
        apply(mount, console)?;
    }
    if remount_root_ro {
        sys::mount_setattr(NEWROOT, sys::MOUNT_ATTR_RDONLY, false)?;
    }

    sys::umount_detach(OLDROOT)?;
    sys::chdir(NEWROOT)?;
    sys::pivot_root(".", ".")?;
    sys::umount_detach(".")?;
    sys::chdir("/")?;
    Ok(())
}

fn inside(dest: &str) -> String {
    format!("{NEWROOT}{dest}")
}

fn apply(mount: &Mount, console: Option<&str>) -> Result<()> {
    let dest = inside(&mount.dest);
    match mount.kind {
        MountKind::RoBind | MountKind::Bind | MountKind::DevBind => {
            let source = format!("{OLDROOT}{}", mount.source.as_deref().unwrap_or_default());
            bind(&source, &dest, mount.kind)
        }
        MountKind::Tmpfs => {
            sys::mkdir_p(&dest)?;
            sys::mount(
                Some("tmpfs"),
                &dest,
                Some("tmpfs"),
                libc::MS_NOSUID | libc::MS_NODEV,
                Some("mode=0755"),
            )
        }
        MountKind::Proc => proc_mount(&dest),
        MountKind::Dev => dev_mount(&dest, console),
    }
}

/// Bind *source* (a path under `/oldroot`) at *dest*, then restrict it and
/// every mount below it: never set-uid, no device nodes unless `dev_bind`,
/// read-only for `ro_bind`.
fn bind(source: &str, dest: &str, kind: MountKind) -> Result<()> {
    if sys::is_dir(source)? {
        sys::mkdir_p(dest)?;
    } else {
        sys::ensure_file(dest)?;
    }
    sys::mount(
        Some(source),
        dest,
        None,
        libc::MS_SILENT | libc::MS_BIND | libc::MS_REC,
        None,
    )?;
    let mut attrs = sys::MOUNT_ATTR_NOSUID;
    if kind != MountKind::DevBind {
        attrs |= sys::MOUNT_ATTR_NODEV;
    }
    if kind == MountKind::RoBind {
        attrs |= sys::MOUNT_ATTR_RDONLY;
    }
    sys::mount_setattr(dest, attrs, true)
}

fn proc_mount(dest: &str) -> Result<()> {
    sys::mkdir_p(dest)?;
    sys::mount(
        Some("proc"),
        dest,
        Some("proc"),
        libc::MS_NOSUID | libc::MS_NOEXEC | libc::MS_NODEV,
        None,
    )?;
    for name in PROC_COVERED {
        let sub = format!("{dest}/{name}");
        match sys::access_writable(&sub) {
            Ok(()) => bind(&sub, &sub, MountKind::RoBind)?,
            Err(libc::EACCES | libc::ENOENT | libc::EROFS) => {}
            Err(errno) => {
                return Err(format!(
                    "check {sub}: {}",
                    std::io::Error::from_raw_os_error(errno)
                ))
            }
        }
    }
    Ok(())
}

fn dev_mount(dest: &str, console: Option<&str>) -> Result<()> {
    sys::mkdir_p(dest)?;
    sys::mount(
        Some("tmpfs"),
        dest,
        Some("tmpfs"),
        libc::MS_NOSUID | libc::MS_NODEV,
        Some("mode=0755"),
    )?;
    for node in DEVICES {
        bind(
            &format!("{OLDROOT}/dev/{node}"),
            &format!("{dest}/{node}"),
            MountKind::DevBind,
        )?;
    }
    for (index, name) in ["stdin", "stdout", "stderr"].iter().enumerate() {
        sys::symlink(&format!("/proc/self/fd/{index}"), &format!("{dest}/{name}"))?;
    }
    sys::symlink("/proc/self/fd", &format!("{dest}/fd"))?;
    sys::symlink("/proc/kcore", &format!("{dest}/core"))?;
    sys::mkdir(&format!("{dest}/shm"), 0o755)?;
    sys::mkdir(&format!("{dest}/pts"), 0o755)?;
    sys::mount(
        Some("devpts"),
        &format!("{dest}/pts"),
        Some("devpts"),
        libc::MS_NOSUID | libc::MS_NOEXEC,
        Some("newinstance,ptmxmode=0666,mode=620"),
    )?;
    sys::symlink("pts/ptmx", &format!("{dest}/ptmx"))?;
    if let Some(tty) = console {
        bind(
            &format!("{OLDROOT}{tty}"),
            &format!("{dest}/console"),
            MountKind::DevBind,
        )?;
    }
    Ok(())
}
