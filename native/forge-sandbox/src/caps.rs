//! Drop every capability, from every set, as `bwrap --cap-drop ALL` does.

use crate::sys::{self, Result};

const LINUX_CAPABILITY_VERSION_3: u32 = 0x2008_0522;

#[repr(C)]
struct CapHeader {
    version: u32,
    pid: libc::c_int,
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct CapData {
    effective: u32,
    permitted: u32,
    inheritable: u32,
}

fn last_cap() -> u32 {
    std::fs::read_to_string("/proc/sys/kernel/cap_last_cap")
        .ok()
        .and_then(|s| s.trim().parse().ok())
        .unwrap_or(63)
}

/// Empty the bounding and ambient sets, then the effective, permitted and
/// inheritable sets. The bounding set goes first: dropping it needs
/// CAP_SETPCAP, which the last step removes.
pub fn drop_all() -> Result<()> {
    for cap in 0..=last_cap() {
        let rc = unsafe { libc::prctl(libc::PR_CAPBSET_DROP, cap as libc::c_ulong, 0, 0, 0) };
        if rc < 0 && sys::last_errno() != libc::EINVAL {
            return Err(format!(
                "drop capability {cap}: {}",
                std::io::Error::last_os_error()
            ));
        }
    }
    let rc = unsafe {
        libc::prctl(
            libc::PR_CAP_AMBIENT,
            libc::PR_CAP_AMBIENT_CLEAR_ALL as libc::c_ulong,
            0,
            0,
            0,
        )
    };
    if rc < 0 && sys::last_errno() != libc::EINVAL {
        return Err(format!(
            "clear ambient capabilities: {}",
            std::io::Error::last_os_error()
        ));
    }
    let header = CapHeader {
        version: LINUX_CAPABILITY_VERSION_3,
        pid: 0,
    };
    let data = [CapData::default(); 2];
    let rc = unsafe { libc::syscall(libc::SYS_capset, &header as *const CapHeader, data.as_ptr()) };
    sys::check(rc as libc::c_int, || "capset".into())?;
    Ok(())
}
