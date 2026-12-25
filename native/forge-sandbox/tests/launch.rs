//! End-to-end tests of `forge-sandbox exec` on this machine.
//!
//! They need unprivileged user namespaces; each test returns early, with a
//! note, where `forge-sandbox check` says the machine cannot run the sandbox.

use serde_json::{json, Value};
use std::io::Write;
use std::os::fd::{FromRawFd, RawFd};
use std::process::{Command, Output};

const BIN: &str = env!("CARGO_BIN_EXE_forge-sandbox");
/// One BPF instruction: SECCOMP_RET_ALLOW.
const ALLOW_ALL: [u8; 8] = [0x06, 0, 0, 0, 0x00, 0x00, 0xff, 0x7f];

fn supported() -> bool {
    let out = Command::new(BIN).arg("check").output().unwrap();
    if !out.status.success() {
        eprintln!("skipped: {}", String::from_utf8_lossy(&out.stdout));
    }
    out.status.success()
}

fn landlock_abi() -> Option<i64> {
    let out = Command::new(BIN).arg("check").output().unwrap();
    let report: Value = serde_json::from_slice(&out.stdout).unwrap();
    report["landlock_abi"].as_i64()
}

/// A pipe whose read end the child inherits, holding *data*.
fn pipe_with(data: &[u8]) -> RawFd {
    let mut fds = [0; 2];
    assert_eq!(unsafe { libc::pipe(fds.as_mut_ptr()) }, 0);
    let mut w = unsafe { std::fs::File::from_raw_fd(fds[1]) };
    w.write_all(data).unwrap();
    fds[0]
}

fn base_spec(command: &str) -> Value {
    let mut mounts = vec![
        json!({"kind": "proc", "dest": "/proc"}),
        json!({"kind": "dev", "dest": "/dev"}),
        json!({"kind": "tmpfs", "dest": "/tmp"}),
    ];
    for dir in ["/usr", "/bin", "/lib", "/lib64", "/etc", "/sbin"] {
        if std::path::Path::new(dir).exists() {
            mounts.push(json!({"kind": "ro_bind", "source": dir, "dest": dir}));
        }
    }
    json!({
        "version": 2,
        "namespace_holder_pid": null,
        "unshare": ["user", "pid", "ipc", "uts", "cgroup"],
        "disable_nested_userns": true,
        "mounts": mounts,
        "remount_root_ro": true,
        "chdir": "/tmp",
        "env": {"PATH": "/usr/bin:/bin", "ONLY": "this"},
        "argv": ["/bin/sh", "-c", command],
        "die_with_parent": true,
        "new_session": true,
        "drop_capabilities": true
    })
}

fn run(spec: &Value) -> Output {
    let spec_fd = pipe_with(spec.to_string().as_bytes());
    let seccomp_fd = pipe_with(&ALLOW_ALL);
    let out = Command::new(BIN)
        .args([
            "exec",
            "--spec-fd",
            &spec_fd.to_string(),
            "--seccomp-fd",
            &seccomp_fd.to_string(),
        ])
        .env("SECRET_KEY", "must-not-leak")
        .output()
        .unwrap();
    unsafe {
        libc::close(spec_fd);
        libc::close(seccomp_fd);
    }
    out
}

fn text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

#[test]
fn runs_the_command_with_only_the_spec_environment() {
    if !supported() {
        return;
    }
    let out = run(&base_spec("env | sort; echo pid=$$"));
    assert!(out.status.success(), "{}", text(&out.stderr));
    let stdout = text(&out.stdout);
    assert!(stdout.contains("ONLY=this"));
    assert!(!stdout.contains("SECRET_KEY"));
    assert!(stdout.contains("pid=2"), "{stdout}");
}

#[test]
fn passes_exit_codes_and_signals_through() {
    if !supported() {
        return;
    }
    assert_eq!(run(&base_spec("exit 7")).status.code(), Some(7));
    assert_eq!(run(&base_spec("kill -TERM $$")).status.code(), Some(143));
}

#[test]
fn read_only_binds_refuse_writes_and_tmpfs_accepts_them() {
    if !supported() {
        return;
    }
    let out = run(&base_spec(
        "touch /usr/x 2>&1; touch /tmp/ok && echo tmp-ok",
    ));
    let stdout = text(&out.stdout);
    assert!(stdout.contains("Read-only file system"), "{stdout}");
    assert!(stdout.contains("tmp-ok"));
}

#[test]
fn a_read_only_tmpfs_hides_the_folder_and_refuses_writes() {
    if !supported() {
        return;
    }
    let mut spec = base_spec("ls -A /usr/share | wc -l; touch /usr/share/x 2>&1");
    add_mount(&mut spec, json!({"kind": "ro_tmpfs", "dest": "/usr/share"}));
    let out = run(&spec);
    let stdout = text(&out.stdout);
    assert!(stdout.starts_with("0\n"), "{stdout}");
    assert!(stdout.contains("Read-only file system"), "{stdout}");
}

#[test]
fn drops_every_capability_and_sets_no_new_privs() {
    if !supported() {
        return;
    }
    let out = run(&base_spec(
        "grep -E '^(CapEff|CapBnd|CapAmb|NoNewPrivs)' /proc/self/status",
    ));
    let stdout = text(&out.stdout);
    assert!(stdout.contains("CapEff:\t0000000000000000"), "{stdout}");
    assert!(stdout.contains("CapBnd:\t0000000000000000"));
    assert!(stdout.contains("NoNewPrivs:\t1"));
}

#[test]
fn refuses_nested_user_namespaces_even_without_seccomp() {
    if !supported() {
        return;
    }
    // The filter here allows everything, so only --disable-userns stops it.
    let out = run(&base_spec("unshare -U true 2>&1; echo rc=$?"));
    let stdout = text(&out.stdout);
    assert!(stdout.contains("rc=1"), "{stdout}");
}

#[test]
fn landlock_stops_writes_that_a_wrong_mount_would_allow() {
    if !supported() || landlock_abi().is_none() {
        return;
    }
    // A planted mistake: the root stays writable. The mounts alone would let
    // this write through; Landlock must refuse it.
    let mut spec = base_spec("mkdir /planted 2>&1; echo rc=$?");
    spec["remount_root_ro"] = false.into();
    let stdout = text(&run(&spec).stdout);
    assert!(stdout.contains("Permission denied"), "{stdout}");
    assert!(stdout.contains("rc=1"));
}

#[test]
fn a_bad_spec_fails_before_the_command_runs() {
    let mut spec = base_spec("echo ran");
    spec["version"] = 9.into();
    let out = run(&spec);
    assert_eq!(out.status.code(), Some(125));
    assert!(text(&out.stderr).contains("version 9 is not supported"));
    assert!(!text(&out.stdout).contains("ran"));
}

#[test]
fn an_empty_seccomp_program_is_refused() {
    let spec_fd = pipe_with(base_spec("echo ran").to_string().as_bytes());
    let seccomp_fd = pipe_with(&[]);
    let out = Command::new(BIN)
        .args([
            "exec",
            "--spec-fd",
            &spec_fd.to_string(),
            "--seccomp-fd",
            &seccomp_fd.to_string(),
        ])
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(125));
    assert!(text(&out.stderr).contains("seccomp program is empty"));
}

/// A fresh folder for one test, removed when the value drops.
struct Scratch(std::path::PathBuf);

impl Scratch {
    fn new(name: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("forge-sandbox-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        Scratch(dir.canonicalize().unwrap())
    }

    fn path(&self, rel: &str) -> String {
        self.0.join(rel).to_str().unwrap().to_owned()
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn add_mount(spec: &mut Value, mount: Value) {
    spec["mounts"].as_array_mut().unwrap().push(mount);
}

#[test]
fn binds_the_source_it_opened() {
    if !supported() {
        return;
    }
    let scratch = Scratch::new("source");
    std::fs::create_dir_all(scratch.path("work/kept")).unwrap();
    std::fs::write(scratch.path("work/kept/name"), "inside\n").unwrap();
    std::fs::create_dir_all(scratch.path("other")).unwrap();
    std::fs::write(scratch.path("other/name"), "elsewhere\n").unwrap();
    std::os::unix::fs::symlink(scratch.path("other"), scratch.path("work/link")).unwrap();

    // While launches run, the folder and the link keep trading names.
    let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let trader = {
        let stop = stop.clone();
        let a = std::ffi::CString::new(scratch.path("work/kept")).unwrap();
        let b = std::ffi::CString::new(scratch.path("work/link")).unwrap();
        std::thread::spawn(move || {
            while !stop.load(std::sync::atomic::Ordering::Relaxed) {
                unsafe {
                    libc::syscall(
                        libc::SYS_renameat2,
                        libc::AT_FDCWD,
                        a.as_ptr(),
                        libc::AT_FDCWD,
                        b.as_ptr(),
                        libc::RENAME_EXCHANGE,
                    );
                }
            }
        })
    };

    let mut spec = base_spec("cat /w/kept/name 2>/dev/null; true");
    add_mount(
        &mut spec,
        json!({"kind": "bind", "source": scratch.path("work"), "dest": "/w"}),
    );
    add_mount(
        &mut spec,
        json!({"kind": "ro_bind", "source": scratch.path("work/kept"), "dest": "/w/kept"}),
    );
    let mut seen = std::collections::BTreeSet::new();
    for _ in 0..400 {
        seen.insert(text(&run(&spec).stdout));
    }
    stop.store(true, std::sync::atomic::Ordering::Relaxed);
    trader.join().unwrap();
    assert!(
        seen.iter().all(|out| !out.contains("elsewhere")),
        "{seen:?}"
    );
    assert!(seen.iter().any(|out| out.contains("inside")), "{seen:?}");
}

#[test]
fn mount_points_resolve_inside_the_new_root() {
    if !supported() {
        return;
    }
    let scratch = Scratch::new("dest");
    std::fs::create_dir_all(scratch.path("work")).unwrap();
    std::fs::create_dir_all(scratch.path("other")).unwrap();
    // From /newroot/w, this climbs to the host root kept at /oldroot.
    let climb = format!("../../oldroot{}", scratch.path("other"));
    std::os::unix::fs::symlink(climb, scratch.path("work/link")).unwrap();

    let mut spec = base_spec("echo ran");
    add_mount(
        &mut spec,
        json!({"kind": "bind", "source": scratch.path("work"), "dest": "/w"}),
    );
    add_mount(&mut spec, json!({"kind": "tmpfs", "dest": "/w/link/made"}));
    let out = run(&spec);
    assert_eq!(out.status.code(), Some(125), "{}", text(&out.stdout));
    assert!(!std::path::Path::new(&scratch.path("other/made")).exists());
}

#[test]
fn a_link_in_the_middle_of_a_nested_path_is_refused() {
    if !supported() {
        return;
    }
    let scratch = Scratch::new("nested");
    std::fs::create_dir_all(scratch.path("work/decoy/plugins")).unwrap();
    std::os::unix::fs::symlink("decoy", scratch.path("work/cfg")).unwrap();

    // The source goes through the link.
    let mut spec = base_spec("echo ran");
    add_mount(
        &mut spec,
        json!({"kind": "bind", "source": scratch.path("work"), "dest": "/w"}),
    );
    add_mount(
        &mut spec,
        json!({"kind": "ro_bind", "source": scratch.path("work/cfg/plugins"), "dest": "/w/decoy/plugins"}),
    );
    let out = run(&spec);
    assert_eq!(out.status.code(), Some(125), "{}", text(&out.stdout));

    // The mount point goes through the link.
    let mut spec = base_spec("echo ran");
    add_mount(
        &mut spec,
        json!({"kind": "bind", "source": scratch.path("work"), "dest": "/w"}),
    );
    add_mount(
        &mut spec,
        json!({"kind": "ro_bind", "source": scratch.path("work/decoy/plugins"), "dest": "/w/cfg/plugins"}),
    );
    let out = run(&spec);
    assert_eq!(out.status.code(), Some(125), "{}", text(&out.stdout));
    // The same for a mount point that has to be created.
    let mounts = spec["mounts"].as_array_mut().unwrap();
    mounts.pop();
    mounts.push(json!({"kind": "tmpfs", "dest": "/w/cfg/made"}));
    let out = run(&spec);
    assert_eq!(out.status.code(), Some(125), "{}", text(&out.stdout));
    assert!(!std::path::Path::new(&scratch.path("work/decoy/made")).exists());
}

#[test]
fn a_nested_mount_never_lands_beside_the_path_it_names() {
    if !supported() {
        return;
    }
    let scratch = Scratch::new("nested-swap");
    std::fs::create_dir_all(scratch.path("work/cfg/plugins")).unwrap();
    std::fs::create_dir_all(scratch.path("work/decoy/plugins")).unwrap();
    std::os::unix::fs::symlink("decoy", scratch.path("work/link")).unwrap();

    // While launches run, the parent folder and a link keep trading names.
    let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let trader = {
        let stop = stop.clone();
        let a = std::ffi::CString::new(scratch.path("work/cfg")).unwrap();
        let b = std::ffi::CString::new(scratch.path("work/link")).unwrap();
        std::thread::spawn(move || {
            while !stop.load(std::sync::atomic::Ordering::Relaxed) {
                unsafe {
                    libc::syscall(
                        libc::SYS_renameat2,
                        libc::AT_FDCWD,
                        a.as_ptr(),
                        libc::AT_FDCWD,
                        b.as_ptr(),
                        libc::RENAME_EXCHANGE,
                    );
                }
            }
        })
    };

    // The mount table names each mount point by the folder it is really on.
    let mut spec = base_spec("grep -o '/w/[a-z]*/plugins' /proc/self/mountinfo; true");
    add_mount(
        &mut spec,
        json!({"kind": "bind", "source": scratch.path("work"), "dest": "/w"}),
    );
    add_mount(
        &mut spec,
        json!({"kind": "ro_bind", "source": scratch.path("work/cfg/plugins"), "dest": "/w/cfg/plugins"}),
    );
    let mut seen = std::collections::BTreeSet::new();
    for _ in 0..400 {
        seen.insert(text(&run(&spec).stdout));
    }
    stop.store(true, std::sync::atomic::Ordering::Relaxed);
    trader.join().unwrap();
    assert!(seen.iter().all(|out| !out.contains("decoy")), "{seen:?}");
    assert!(seen.iter().any(|out| out.contains("/plugins")), "{seen:?}");
}

#[test]
fn a_nested_mount_never_shows_another_folder_than_the_one_it_is_on() {
    if !supported() {
        return;
    }
    let scratch = Scratch::new("folder-swap");
    for (name, mark) in [("cfg", "A"), ("other", "B")] {
        std::fs::create_dir_all(scratch.path(&format!("work/{name}/plugins"))).unwrap();
        std::fs::write(scratch.path(&format!("work/{name}/who")), mark).unwrap();
        std::fs::write(scratch.path(&format!("work/{name}/plugins/marker")), mark).unwrap();
    }

    // While launches run, two real folders keep trading names.
    let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let trader = {
        let stop = stop.clone();
        let a = std::ffi::CString::new(scratch.path("work/cfg")).unwrap();
        let b = std::ffi::CString::new(scratch.path("work/other")).unwrap();
        std::thread::spawn(move || {
            while !stop.load(std::sync::atomic::Ordering::Relaxed) {
                unsafe {
                    libc::syscall(
                        libc::SYS_renameat2,
                        libc::AT_FDCWD,
                        a.as_ptr(),
                        libc::AT_FDCWD,
                        b.as_ptr(),
                        libc::RENAME_EXCHANGE,
                    );
                }
            }
        })
    };

    // Each folder names itself and what its `plugins` shows: AA or BB when right.
    let mut spec = base_spec(
        "for d in /w/cfg /w/other; do (cd $d && echo $(cat who)$(cat plugins/marker)); done",
    );
    add_mount(
        &mut spec,
        json!({"kind": "bind", "source": scratch.path("work"), "dest": "/w"}),
    );
    add_mount(
        &mut spec,
        json!({"kind": "ro_bind", "source": scratch.path("work/cfg/plugins"), "dest": "/w/cfg/plugins"}),
    );
    let mut seen = std::collections::BTreeSet::new();
    for _ in 0..600 {
        seen.extend(text(&run(&spec).stdout).lines().map(str::to_owned));
    }
    stop.store(true, std::sync::atomic::Ordering::Relaxed);
    trader.join().unwrap();
    assert!(seen.contains("AA") || seen.contains("BB"), "{seen:?}");
    assert!(!seen.contains("AB") && !seen.contains("BA"), "{seen:?}");
}

#[test]
fn a_source_that_is_not_the_named_object_is_refused() {
    if !supported() {
        return;
    }
    use std::os::unix::fs::MetadataExt;
    let scratch = Scratch::new("source-id");
    std::fs::create_dir_all(scratch.path("work")).unwrap();
    std::fs::create_dir_all(scratch.path("elsewhere")).unwrap();
    let id = |name: &str| {
        let meta = std::fs::metadata(scratch.path(name)).unwrap();
        json!([meta.dev(), meta.ino()])
    };

    let mut spec = base_spec("echo started");
    add_mount(
        &mut spec,
        json!({"kind": "bind", "source": scratch.path("work"), "dest": "/w", "source_id": id("work")}),
    );
    assert_eq!(text(&run(&spec).stdout).trim(), "started");

    // The folder at that name is now another one, as after a rename by someone above it.
    let mut spec = base_spec("echo started");
    add_mount(
        &mut spec,
        json!({"kind": "bind", "source": scratch.path("work"), "dest": "/w", "source_id": id("elsewhere")}),
    );
    let out = run(&spec);
    assert_eq!(out.status.code(), Some(125), "{}", text(&out.stderr));
    assert!(text(&out.stdout).is_empty());
    assert!(text(&out.stderr).contains("not the object the caller named"));
}
