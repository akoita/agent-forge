//! Bring up loopback in a new network namespace.

use crate::sys::Result;

/// Set `lo` up, so 127.0.0.1 works inside the namespace.
pub fn loopback_up() -> Result<()> {
    let sock = unsafe { libc::socket(libc::AF_INET, libc::SOCK_DGRAM | libc::SOCK_CLOEXEC, 0) };
    if sock < 0 {
        return Err(format!("socket: {}", std::io::Error::last_os_error()));
    }
    let mut req: libc::ifreq = unsafe { std::mem::zeroed() };
    for (dst, src) in req.ifr_name.iter_mut().zip(b"lo\0") {
        *dst = *src as libc::c_char;
    }
    let result = (|| {
        if unsafe { libc::ioctl(sock, libc::SIOCGIFFLAGS as libc::Ioctl, &mut req) } < 0 {
            return Err(format!(
                "read loopback flags: {}",
                std::io::Error::last_os_error()
            ));
        }
        unsafe {
            req.ifr_ifru.ifru_flags |= (libc::IFF_UP | libc::IFF_RUNNING) as libc::c_short;
        }
        if unsafe { libc::ioctl(sock, libc::SIOCSIFFLAGS as libc::Ioctl, &req) } < 0 {
            return Err(format!(
                "bring loopback up: {}",
                std::io::Error::last_os_error()
            ));
        }
        Ok(())
    })();
    unsafe { libc::close(sock) };
    result
}
