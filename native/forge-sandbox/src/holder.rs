//! `forge-sandbox holder`: own the user and network namespace that all of a
//! sandbox's commands share.
//!
//! Same protocol as the Python holder in `agent_forge/sandbox/bwrap_netns.py`,
//! on the control socket passed as `--control-fd`:
//!
//! - on start, send this process's PID as 4 little-endian bytes;
//! - each request is 8 bytes: a 4-byte operation and a little-endian port;
//!   `LIST` answers with a socket listening on 127.0.0.1, `CONN` with a socket
//!   connected to that port inside the namespace;
//! - success is `ok` with the socket attached (SCM_RIGHTS); failure is `er`
//!   and a 200-byte reason.
//!
//! The holder runs no agent command. Commands join its namespaces with
//! `forge-sandbox exec`.

use crate::sys::{self, Result};
use std::os::fd::RawFd;

const CONNECT_TIMEOUT_MS: libc::c_int = 5000;

pub fn run(control: RawFd) -> ! {
    match serve(control) {
        Ok(()) => unsafe { libc::_exit(0) },
        Err(message) => {
            eprintln!("forge-sandbox holder: {message}");
            unsafe { libc::_exit(crate::exec::SETUP_FAILED) }
        }
    }
}

fn serve(control: RawFd) -> Result<()> {
    sys::prctl(
        libc::PR_SET_PDEATHSIG,
        libc::SIGKILL as libc::c_ulong,
        "PDEATHSIG",
    )?;
    sys::check(unsafe { libc::setsid() }, || "setsid".into())?;
    let (uid, gid) = sys::uid_gid();
    sys::unshare(libc::CLONE_NEWUSER, "user namespace")?;
    sys::map_self(uid, gid)?;
    sys::unshare(
        libc::CLONE_NEWNET | libc::CLONE_NEWIPC | libc::CLONE_NEWUTS,
        "network, IPC and UTS namespaces",
    )?;
    crate::net::loopback_up()?;
    sys::write_all(control, &unsafe { libc::getpid() }.to_le_bytes())?;

    let mut req = [0u8; 8];
    loop {
        if !read_exact(control, &mut req)? {
            return Ok(());
        }
        let port = u32::from_le_bytes([req[4], req[5], req[6], req[7]]);
        let answer = match &req[..4] {
            b"LIST" => listen_loopback(),
            b"CONN" => connect_loopback(port),
            _ => Err("unknown request".to_string()),
        };
        match answer {
            Ok(fd) => {
                let sent = send_fd(control, fd);
                unsafe { libc::close(fd) };
                sent?;
            }
            Err(reason) => {
                let mut msg = b"er".to_vec();
                let mut text = reason.into_bytes();
                text.resize(200, b' ');
                msg.extend_from_slice(&text);
                sys::write_all(control, &msg)?;
            }
        }
    }
}

/// Fill *buf*; `false` when the peer closed the socket first.
fn read_exact(fd: RawFd, buf: &mut [u8]) -> Result<bool> {
    let mut got = 0;
    while got < buf.len() {
        let n = unsafe { libc::read(fd, buf[got..].as_mut_ptr().cast(), buf.len() - got) };
        if n < 0 {
            if sys::last_errno() == libc::EINTR {
                continue;
            }
            return Err(format!(
                "read control socket: {}",
                std::io::Error::last_os_error()
            ));
        }
        if n == 0 {
            return Ok(false);
        }
        got += n as usize;
    }
    Ok(true)
}

fn os_err(what: &str) -> String {
    format!("{what}: {}", std::io::Error::last_os_error())
}

fn listen_loopback() -> Result<RawFd> {
    let fd = unsafe { libc::socket(libc::AF_INET, libc::SOCK_STREAM | libc::SOCK_CLOEXEC, 0) };
    if fd < 0 {
        return Err(os_err("socket"));
    }
    let one: libc::c_int = 1;
    let addr = inet4(0);
    let ok = unsafe {
        libc::setsockopt(
            fd,
            libc::SOL_SOCKET,
            libc::SO_REUSEADDR,
            (&one as *const libc::c_int).cast(),
            std::mem::size_of::<libc::c_int>() as libc::socklen_t,
        ) == 0
            && libc::bind(
                fd,
                (&addr as *const libc::sockaddr_in).cast(),
                std::mem::size_of::<libc::sockaddr_in>() as libc::socklen_t,
            ) == 0
            && libc::listen(fd, 128) == 0
    };
    if !ok {
        let e = os_err("listen on 127.0.0.1");
        unsafe { libc::close(fd) };
        return Err(e);
    }
    Ok(fd)
}

fn inet4(port: u16) -> libc::sockaddr_in {
    libc::sockaddr_in {
        sin_family: libc::AF_INET as libc::sa_family_t,
        sin_port: port.to_be(),
        sin_addr: libc::in_addr {
            s_addr: u32::from_be_bytes([127, 0, 0, 1]).to_be(),
        },
        sin_zero: [0; 8],
    }
}

fn inet6(port: u16) -> libc::sockaddr_in6 {
    let mut addr: libc::sockaddr_in6 = unsafe { std::mem::zeroed() };
    addr.sin6_family = libc::AF_INET6 as libc::sa_family_t;
    addr.sin6_port = port.to_be();
    addr.sin6_addr.s6_addr[15] = 1;
    addr
}

fn connect_loopback(port: u32) -> Result<RawFd> {
    let port = u16::try_from(port).map_err(|_| format!("invalid port {port}"))?;
    let v4 = inet4(port);
    match connect_with_timeout(
        libc::AF_INET,
        (&v4 as *const libc::sockaddr_in).cast(),
        std::mem::size_of::<libc::sockaddr_in>(),
    ) {
        Ok(fd) => Ok(fd),
        Err(_) => {
            let v6 = inet6(port);
            connect_with_timeout(
                libc::AF_INET6,
                (&v6 as *const libc::sockaddr_in6).cast(),
                std::mem::size_of::<libc::sockaddr_in6>(),
            )
        }
    }
}

fn connect_with_timeout(
    family: libc::c_int,
    addr: *const libc::sockaddr,
    len: usize,
) -> Result<RawFd> {
    let fd = unsafe {
        libc::socket(
            family,
            libc::SOCK_STREAM | libc::SOCK_CLOEXEC | libc::SOCK_NONBLOCK,
            0,
        )
    };
    if fd < 0 {
        return Err(os_err("socket"));
    }
    let fail = |what: &str| {
        let e = os_err(what);
        unsafe { libc::close(fd) };
        Err(e)
    };
    if unsafe { libc::connect(fd, addr, len as libc::socklen_t) } < 0 {
        if sys::last_errno() != libc::EINPROGRESS {
            return fail("connect");
        }
        let mut pfd = libc::pollfd {
            fd,
            events: libc::POLLOUT,
            revents: 0,
        };
        if unsafe { libc::poll(&mut pfd, 1, CONNECT_TIMEOUT_MS) } <= 0 {
            unsafe { libc::close(fd) };
            return Err("connect: timed out".into());
        }
        let mut soerr: libc::c_int = 0;
        let mut size = std::mem::size_of::<libc::c_int>() as libc::socklen_t;
        unsafe {
            libc::getsockopt(
                fd,
                libc::SOL_SOCKET,
                libc::SO_ERROR,
                (&mut soerr as *mut libc::c_int).cast(),
                &mut size,
            )
        };
        if soerr != 0 {
            unsafe { libc::close(fd) };
            return Err(format!(
                "connect: {}",
                std::io::Error::from_raw_os_error(soerr)
            ));
        }
    }
    // The caller gets a blocking socket, as Python's create_connection returns.
    let flags = unsafe { libc::fcntl(fd, libc::F_GETFL) };
    unsafe { libc::fcntl(fd, libc::F_SETFL, flags & !libc::O_NONBLOCK) };
    Ok(fd)
}

fn send_fd(control: RawFd, fd: RawFd) -> Result<()> {
    let payload = *b"ok";
    let mut iov = libc::iovec {
        iov_base: payload.as_ptr() as *mut _,
        iov_len: payload.len(),
    };
    let space = unsafe { libc::CMSG_SPACE(std::mem::size_of::<RawFd>() as u32) } as usize;
    let mut cmsg_buf = vec![0u8; space];
    let mut msg: libc::msghdr = unsafe { std::mem::zeroed() };
    msg.msg_iov = &mut iov;
    msg.msg_iovlen = 1;
    msg.msg_control = cmsg_buf.as_mut_ptr().cast();
    msg.msg_controllen = space as _;
    unsafe {
        let cmsg = libc::CMSG_FIRSTHDR(&msg);
        (*cmsg).cmsg_level = libc::SOL_SOCKET;
        (*cmsg).cmsg_type = libc::SCM_RIGHTS;
        (*cmsg).cmsg_len = libc::CMSG_LEN(std::mem::size_of::<RawFd>() as u32) as _;
        std::ptr::write_unaligned(libc::CMSG_DATA(cmsg).cast::<RawFd>(), fd);
    }
    if unsafe { libc::sendmsg(control, &msg, 0) } < 0 {
        return Err(os_err("send socket"));
    }
    Ok(())
}
