//! forge-sandbox: Agent Forge's Linux OS sandbox launcher (RFC-016).
//!
//! ```text
//! forge-sandbox exec --spec-fd N --seccomp-fd M [--status-fd S]
//! forge-sandbox holder --control-fd N
//! forge-sandbox check
//! forge-sandbox version
//! ```

mod caps;
mod check;
mod exec;
mod holder;
mod landlock;
mod net;
mod root;
mod seccomp;
mod spec;
mod sys;

use std::os::fd::RawFd;

const USAGE: &str = "usage: forge-sandbox exec --spec-fd N --seccomp-fd M [--status-fd S]\n       forge-sandbox holder --control-fd N\n       forge-sandbox check\n       forge-sandbox version";

/// The value of descriptor option *name*; every argument must be a known option.
fn fd_arg(args: &[String], name: &str) -> Result<Option<RawFd>, String> {
    const KNOWN: [&str; 4] = ["--spec-fd", "--seccomp-fd", "--status-fd", "--control-fd"];
    let mut found = None;
    let mut iter = args.iter();
    while let Some(arg) = iter.next() {
        if !KNOWN.contains(&arg.as_str()) {
            return Err(format!("unknown argument {arg}"));
        }
        let value = iter.next().ok_or_else(|| format!("{arg} needs a value"))?;
        let fd: RawFd = value
            .parse()
            .map_err(|_| format!("{arg}: not a descriptor: {value}"))?;
        if fd < 3 {
            return Err(format!("{arg} must be 3 or more, not {fd}"));
        }
        if arg == name {
            found = Some(fd);
        }
    }
    Ok(found)
}

fn exec_main(args: &[String]) -> ! {
    let status_fd = fd_arg(args, "--status-fd").unwrap_or_else(|e| exec::fail(None, &e));
    let load = || -> Result<exec::Launch, String> {
        let spec_fd = fd_arg(args, "--spec-fd")?.ok_or("--spec-fd is required")?;
        let seccomp_fd = fd_arg(args, "--seccomp-fd")?.ok_or("--seccomp-fd is required")?;
        let spec = spec::LaunchSpec::parse(&sys::read_fd_to_end(spec_fd)?)?;
        let program = sys::read_fd_to_end(seccomp_fd)?;
        seccomp::validate(&program)?;
        Ok(exec::Launch {
            spec,
            seccomp: program,
            status_fd,
        })
    };
    match load() {
        Ok(launch) => {
            sys::cloexec_from(3);
            exec::run(launch)
        }
        Err(message) => exec::fail(status_fd, &message),
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("exec") => exec_main(&args[1..]),
        Some("holder") => match fd_arg(&args[1..], "--control-fd") {
            Ok(Some(fd)) => holder::run(fd),
            Ok(None) => exec::fail(None, "--control-fd is required"),
            Err(e) => exec::fail(None, &e),
        },
        Some("check") => {
            let report = check::run();
            println!("{}", report.to_json());
            std::process::exit(if report.ok() { 0 } else { 1 });
        }
        Some("version") => println!(
            "forge-sandbox {} (launch spec {})",
            env!("CARGO_PKG_VERSION"),
            spec::SPEC_VERSION
        ),
        _ => {
            eprintln!("{USAGE}");
            std::process::exit(2);
        }
    }
}
