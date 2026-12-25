//! Load the seccomp program the Python core built.
//!
//! The bytes are an array of `struct sock_filter`, the same format that
//! `bwrap --seccomp FD` reads, so both launchers apply the identical filter.

use crate::sys::Result;

#[repr(C)]
struct SockFprog {
    len: libc::c_ushort,
    filter: *const u8,
}

const SOCK_FILTER_SIZE: usize = 8;
const BPF_MAXINSNS: usize = 4096;

/// Check that *program* has the shape of a classic BPF program.
pub fn validate(program: &[u8]) -> Result<()> {
    if program.is_empty() {
        return Err("the seccomp program is empty; the sandbox will not run without it".into());
    }
    if program.len() % SOCK_FILTER_SIZE != 0 {
        return Err(format!(
            "the seccomp program has {} bytes, not a multiple of 8",
            program.len()
        ));
    }
    if program.len() / SOCK_FILTER_SIZE > BPF_MAXINSNS {
        return Err("the seccomp program is too long".into());
    }
    Ok(())
}

/// Install *program* for this thread and its children. Needs NO_NEW_PRIVS.
pub fn load(program: &[u8]) -> Result<()> {
    validate(program)?;
    let prog = SockFprog {
        len: (program.len() / SOCK_FILTER_SIZE) as libc::c_ushort,
        filter: program.as_ptr(),
    };
    let rc = unsafe {
        libc::prctl(
            libc::PR_SET_SECCOMP,
            libc::SECCOMP_MODE_FILTER as libc::c_ulong,
            &prog as *const SockFprog as libc::c_ulong,
            0,
            0,
        )
    };
    if rc < 0 {
        return Err(format!(
            "load the seccomp filter: {}",
            std::io::Error::last_os_error()
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::validate;

    #[test]
    fn refuses_malformed_programs() {
        assert!(validate(&[]).is_err());
        assert!(validate(&[0; 12]).is_err());
        assert!(validate(&vec![0; 8 * 4097]).is_err());
        assert!(validate(&[0; 16]).is_ok());
    }
}
