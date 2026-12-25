//! `forge-sandbox check`: can this machine run the sandbox?
//!
//! Prints one JSON line and exits 0 when every required feature works. The
//! Python core runs it before choosing this launcher, and falls back to
//! bubblewrap when it fails (RFC-016).

use crate::sys;

pub struct Report {
    pub user_namespaces: Result<(), String>,
    pub mount_setattr: Result<(), String>,
    pub landlock_abi: Option<i32>,
}

impl Report {
    pub fn ok(&self) -> bool {
        self.user_namespaces.is_ok() && self.mount_setattr.is_ok()
    }

    pub fn to_json(&self) -> String {
        let err = |r: &Result<(), String>| r.as_ref().err().cloned();
        serde_json::json!({
            "ok": self.ok(),
            "version": env!("CARGO_PKG_VERSION"),
            "spec_version": crate::spec::SPEC_VERSION,
            "user_namespaces": self.user_namespaces.is_ok(),
            "user_namespaces_error": err(&self.user_namespaces),
            "mount_setattr": self.mount_setattr.is_ok(),
            "mount_setattr_error": err(&self.mount_setattr),
            "landlock_abi": self.landlock_abi,
        })
        .to_string()
    }
}

/// Try, in a child process, what the launcher needs: a user and mount
/// namespace, and recursive read-only binds.
pub fn run() -> Report {
    let (userns, setattr) = probe_in_child();
    Report {
        user_namespaces: userns,
        mount_setattr: setattr,
        landlock_abi: crate::landlock::abi(),
    }
}

/// The handle-based mount calls the root is built with: a new file system,
/// a detached copy of a mount, its flags, and attaching it.
fn handle_mounts() -> Result<(), String> {
    let fs = sys::new_fs("tmpfs", &[("mode", Some("0755"))], sys::MOUNT_ATTR_NOSUID)?;
    sys::move_mount(&fs, &sys::open_path("/tmp", libc::O_DIRECTORY)?, "/tmp")?;
    let copy = sys::open_tree(&fs, "/tmp")?;
    sys::mount_setattr(&copy, sys::MOUNT_ATTR_RDONLY, true, "/tmp")?;
    sys::move_mount(&copy, &fs, "/tmp")
}

fn probe_in_child() -> (Result<(), String>, Result<(), String>) {
    let mut fds = [0; 2];
    if unsafe { libc::pipe2(fds.as_mut_ptr(), libc::O_CLOEXEC) } < 0 {
        let e = "pipe failed".to_string();
        return (Err(e.clone()), Err(e));
    }
    let pid = unsafe { libc::fork() };
    if pid == 0 {
        unsafe { libc::close(fds[0]) };
        let (uid, gid) = sys::uid_gid();
        let userns = sys::unshare(libc::CLONE_NEWUSER, "user namespace")
            .and_then(|()| sys::map_self(uid, gid))
            .and_then(|()| sys::unshare(libc::CLONE_NEWNS, "mount namespace"));
        let setattr = match &userns {
            Ok(()) => sys::mount(None, "/", None, libc::MS_REC | libc::MS_PRIVATE, None)
                .and_then(|()| handle_mounts()),
            Err(_) => Err("needs a user namespace".into()),
        };
        let line = serde_json::json!([userns.err(), setattr.err()]).to_string();
        let _ = sys::write_all(fds[1], line.as_bytes());
        unsafe { libc::_exit(0) };
    }
    unsafe { libc::close(fds[1]) };
    let out = sys::read_fd_to_end(fds[0]).unwrap_or_default();
    if pid > 0 {
        let _ = sys::wait_for(pid);
    }
    let parsed: Option<(Option<String>, Option<String>)> = serde_json::from_slice(&out).ok();
    match parsed {
        Some((a, b)) => (a.map_or(Ok(()), Err), b.map_or(Ok(()), Err)),
        None => {
            let e = "the check process did not answer".to_string();
            (Err(e.clone()), Err(e))
        }
    }
}
