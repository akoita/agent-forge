"""TEMPORARY diagnostic for #500: how Seatbelt network-bind/inbound rules behave. Removed before merge."""

from __future__ import annotations

import platform
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest

from agent_forge.sandbox.seatbelt_profile import SANDBOX_EXEC, SeatbeltPolicy, build_profile

pytestmark = pytest.mark.skipif(platform.system() != "Darwin", reason="macOS only")

ALLOW = '(allow network-bind (local ip "localhost:*"))\n(allow network-inbound (local ip "localhost:*"))'
DENY_ALL_BIND = '(deny network-bind (local ip "*:*"))'
DENY_ALL_IN = '(deny network-inbound (local ip "*:*"))'
BIND = '(allow network-bind (local ip "localhost:*"))'
VARIANTS = {
    "A_current": ALLOW,
    "E_inbound_remote_localhost": BIND + '\n(allow network-inbound (remote ip "localhost:*"))',
    "F_inbound_local_and_remote": BIND
    + '\n(allow network-inbound (require-all (local ip "localhost:*") (remote ip "localhost:*")))',
    "H_inbound_remote_tcp": BIND + '\n(allow network-inbound (remote tcp "localhost:*"))',
}


def _lan_ip() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.1", 1))
        return s.getsockname()[0]


def _free() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


SERVER = (
    "import socket,sys\n"
    "s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
    "try:\n  s.bind((sys.argv[1], int(sys.argv[2]))); s.listen(5)\n"
    "except OSError as e:\n  print('BINDFAIL', e); sys.exit(0)\n"
    "print('LISTENING', flush=True)\n"
    "s.settimeout(4)\n"
    "n=0\n"
    "for _ in range(2):\n"
    "  try:\n    c,a=s.accept(); n+=1; print('ACCEPTED', a, flush=True); c.close()\n"
    "  except OSError as e:\n    print('ACCEPTFAIL', e, flush=True)\n"
)


def _run(profile_tail: str, bind_host: str, connect_to: list[str]) -> str:
    tmp = Path(tempfile.mkdtemp()).resolve()
    text, params = build_profile(SeatbeltPolicy(workspace=str(tmp), temp_dir=str(tmp), allow_loopback_listen=False))
    text += "\n" + profile_tail + "\n"
    script = tmp / "srv.py"
    script.write_text(SERVER)
    port = _free()
    argv = [SANDBOX_EXEC]
    for k, v in params.items():
        argv += ["-D", f"{k}={v}"]
    argv += ["-p", text, "/usr/bin/python3", str(script), bind_host, str(port)]
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    results = []

    def client() -> None:
        time.sleep(1.0)
        for host in connect_to:
            try:
                with socket.create_connection((host, port), timeout=2) as c:
                    results.append(f"connect {host}: ok recv={c.recv(2)!r}")
            except OSError as e:
                results.append(f"connect {host}: {e}")
            time.sleep(0.3)

    t = threading.Thread(target=client)
    t.start()
    out, _ = proc.communicate(timeout=20)
    t.join()
    return f"bind={bind_host} -> {out.strip()!r} | {results}"


def test_diag() -> None:
    lan = _lan_ip()
    report = [f"lan={lan}"]
    for name, tail in VARIANTS.items():
        report.append(f"[{name}] " + _run(tail, "127.0.0.1", ["127.0.0.1"]))
        report.append(f"[{name}] " + _run(tail, "0.0.0.0", ["127.0.0.1", lan]))
    raise AssertionError("\n".join(report))
