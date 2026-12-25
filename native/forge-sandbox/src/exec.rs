//! `forge-sandbox exec`: run one command in the sandbox (RFC-016).
//!
//! Process tree, matching bubblewrap's:
//!
//! ```text
//! forge-sandbox (caller's PID namespace) ── waits, exits with the command's code
//! └── PID 1 of the sandbox: builds the root, reaps orphans
//!     └── PID 2: drops every privilege, loads seccomp, execs the command
//! ```

use crate::landlock::Writable;
use crate::root;
use crate::spec::{LaunchSpec, Namespace};
use crate::sys::{self, Result};
use std::ffi::CString;
use std::os::fd::RawFd;

/// Exit code for a launch that failed before the command ran.
pub const SETUP_FAILED: i32 = 125;

pub struct Launch {
    pub spec: LaunchSpec,
    pub seccomp: Vec<u8>,
    pub status_fd: Option<RawFd>,
}

fn report(status_fd: Option<RawFd>, line: &str) {
    if let Some(fd) = status_fd {
        let _ = sys::write_all(fd, format!("{line}\n").as_bytes());
    }
}

/// Fail the launch: tell the caller on stderr and on the status descriptor.
pub fn fail(status_fd: Option<RawFd>, message: &str) -> ! {
    eprintln!("forge-sandbox: {message}");
    report(
        status_fd,
        &serde_json::json!({ "error": message }).to_string(),
    );
    unsafe { libc::_exit(SETUP_FAILED) }
}

/// Run the launch; never returns.
pub fn run(launch: Launch) -> ! {
    let status_fd = launch.status_fd;
    match outer(launch) {
        Ok(code) => std::process::exit(code),
        Err(message) => fail(status_fd, &message),
    }
}

fn outer(launch: Launch) -> Result<i32> {
    let spec = &launch.spec;
    if spec.die_with_parent {
        die_with_parent()?;
    }
    // The terminal the command writes to, for /dev/console (as bwrap does).
    let console = sys::ttyname(1);
    if let Some(pid) = spec.namespace_holder_pid {
        sys::setns_pid(pid, libc::CLONE_NEWUSER | libc::CLONE_NEWNET)?;
    }
    let (uid, gid) = sys::uid_gid();
    sys::unshare(libc::CLONE_NEWUSER, "user namespace")?;
    sys::map_self(uid, gid)?;

    let mut flags = libc::CLONE_NEWNS;
    for (ns, flag) in [
        (Namespace::Net, libc::CLONE_NEWNET),
        (Namespace::Pid, libc::CLONE_NEWPID),
        (Namespace::Ipc, libc::CLONE_NEWIPC),
        (Namespace::Uts, libc::CLONE_NEWUTS),
    ] {
        if spec.unshare.contains(&ns) {
            flags |= flag;
        }
    }
    sys::unshare(flags, "mount, PID, IPC and UTS namespaces")?;
    if spec.unshare.contains(&Namespace::Cgroup) {
        // Best effort, like bwrap's --unshare-cgroup-try.
        unsafe { libc::unshare(libc::CLONE_NEWCGROUP) };
    }
    if spec.unshare.contains(&Namespace::Net) {
        crate::net::loopback_up()?;
    }

    let pid1 = sys::fork()?;
    if pid1 == 0 {
        sandbox_init(&launch, console.as_deref(), uid, gid);
    }
    if let Some(fd) = launch.status_fd {
        // PID 1 and the command report from here on; the caller sees EOF once they did.
        unsafe { libc::close(fd) };
    }
    let status = sys::wait_for(pid1)?;
    Ok(sys::exit_code(status))
}

fn die_with_parent() -> Result<()> {
    let parent = unsafe { libc::getppid() };
    sys::prctl(
        libc::PR_SET_PDEATHSIG,
        libc::SIGKILL as libc::c_ulong,
        "PDEATHSIG",
    )?;
    if unsafe { libc::getppid() } != parent {
        return Err("the caller exited before the sandbox started".into());
    }
    Ok(())
}

/// PID 1 of the sandbox. Builds the root, starts the command, reaps orphans.
fn sandbox_init(launch: &Launch, console: Option<&str>, uid: libc::uid_t, gid: libc::gid_t) -> ! {
    let status_fd = launch.status_fd;
    let spec = &launch.spec;
    let setup = || -> Result<libc::pid_t> {
        if spec.die_with_parent {
            sys::prctl(
                libc::PR_SET_PDEATHSIG,
                libc::SIGKILL as libc::c_ulong,
                "PDEATHSIG",
            )?;
        }
        // Every host object is opened here, once, before the root changes.
        let sources = root::open_sources(&spec.mounts, console)?;
        if spec.disable_nested_userns {
            // Allow exactly one more user namespace below this one, then use
            // it: the command can create none (bwrap's --disable-userns).
            sys::write_file("/proc/sys/user/max_user_namespaces", "1")?;
        }
        let writable = root::build(&spec.mounts, &sources, spec.remount_root_ro)?;
        drop(sources);
        if spec.disable_nested_userns {
            sys::unshare(libc::CLONE_NEWUSER, "nested user namespace")?;
            sys::map_self(uid, gid)?;
        }
        let pid2 = sys::fork()?;
        if pid2 == 0 {
            match exec_command(launch, &writable) {
                Ok(never) => match never {},
                Err(message) => fail(status_fd, &message),
            }
        }
        if let Some(fd) = status_fd {
            unsafe { libc::close(fd) };
        }
        drop(writable);
        crate::caps::drop_all()?;
        sys::prctl(libc::PR_SET_DUMPABLE, 0, "DUMPABLE")?;
        Ok(pid2)
    };
    let pid2 = match setup() {
        Ok(pid) => pid,
        // After the fork the status descriptor is closed; stderr still reports.
        Err(message) => fail(status_fd, &message),
    };
    reap_until(pid2)
}

/// Reap every child; exit with PID 2's code once it ends.
fn reap_until(pid2: libc::pid_t) -> ! {
    loop {
        let mut status = 0;
        let pid = unsafe { libc::waitpid(-1, &mut status, 0) };
        if pid == pid2 {
            unsafe { libc::_exit(sys::exit_code(status)) };
        }
        if pid < 0 && sys::last_errno() == libc::ECHILD {
            unsafe { libc::_exit(1) };
        }
    }
}

enum Never {}

/// PID 2: lose every privilege, then become the command.
fn exec_command(launch: &Launch, writable: &[Writable]) -> Result<Never> {
    let spec = &launch.spec;
    if spec.new_session {
        sys::check(unsafe { libc::setsid() }, || "setsid".into())?;
    }
    sys::chdir(&spec.chdir)?;
    crate::caps::drop_all()?;
    sys::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, "NO_NEW_PRIVS")?;

    let argv: Vec<CString> = spec
        .argv
        .iter()
        .map(|a| sys::cstr(a))
        .collect::<Result<_>>()?;
    let env: Vec<CString> = spec
        .env
        .iter()
        .map(|(k, v)| sys::cstr(&format!("{k}={v}")))
        .collect::<Result<_>>()?;
    let program = find_program(&spec.argv[0], spec.env.get("PATH").map(String::as_str))?;

    crate::landlock::restrict_writes(writable)?;
    crate::seccomp::load(&launch.seccomp)?;
    report(launch.status_fd, "{\"ready\":true}");
    if let Some(fd) = launch.status_fd {
        unsafe { libc::close(fd) };
    }

    let mut argv_ptrs: Vec<*const libc::c_char> = argv.iter().map(|a| a.as_ptr()).collect();
    argv_ptrs.push(std::ptr::null());
    let mut env_ptrs: Vec<*const libc::c_char> = env.iter().map(|e| e.as_ptr()).collect();
    env_ptrs.push(std::ptr::null());
    unsafe { libc::execve(program.as_ptr(), argv_ptrs.as_ptr(), env_ptrs.as_ptr()) };
    // The status descriptor is closed by now; stderr still tells the caller.
    Err(format!(
        "execute {}: {}",
        spec.argv[0],
        std::io::Error::last_os_error()
    ))
}

/// The program to execute: *name* itself when it holds a slash, else the
/// first executable match in the sandbox's PATH, as execvp does.
fn find_program(name: &str, path: Option<&str>) -> Result<CString> {
    if name.contains('/') {
        return sys::cstr(name);
    }
    for dir in path
        .unwrap_or("/usr/bin:/bin")
        .split(':')
        .filter(|d| !d.is_empty())
    {
        let candidate = format!("{dir}/{name}");
        let c = sys::cstr(&candidate)?;
        if unsafe { libc::access(c.as_ptr(), libc::X_OK) } == 0 {
            return Ok(c);
        }
    }
    Err(format!("{name}: command not found"))
}
