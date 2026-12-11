"""Check the Seatbelt profile's containment on a real Mac (#480).

Run on macOS: ``python scripts/seatbelt_probe.py``. Each case runs one command
under ``sandbox-exec`` with the profile Agent Forge generates and checks that
it was allowed or denied as expected. Exits non-zero on any mismatch.
"""

from __future__ import annotations

import os
import platform
import socket
import subprocess
import sys
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from agent_forge.sandbox.seatbelt_profile import (
    SANDBOX_EXEC,
    SeatbeltPolicy,
    build_profile,
    sandbox_exec_argv,
)


def _listener() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)

    def _accept() -> None:
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            conn.sendall(b"ok")
            conn.close()

    threading.Thread(target=_accept, daemon=True).start()
    return sock, sock.getsockname()[1]


def _py(code: str) -> str:
    return f'{sys.executable} -c "{code}"'


def _connect_cmd(port: int) -> str:
    return _py(f"import socket; s=socket.create_connection(('127.0.0.1', {port}), 3); s.recv(2)")


_ANY = "0.0.0.0"  # noqa: S104 - the probe checks the sandbox denies this bind


def _listen_cmd(host: str, port: int) -> str:
    return _py(f"import socket; s=socket.socket(); s.bind(('{host}', {port})); s.listen()")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _baseline(policy: SeatbeltPolicy, workspace: Path, temp_dir: Path) -> None:
    """Show whether the harness works at all, and whether reads are what break."""
    profile, params = build_profile(policy)
    defines = [arg for key, value in params.items() for arg in ("-D", f"{key}={value}")]
    variants = {
        "allow default": "(version 1)\n(allow default)\n",
        "profile + all reads": profile + "\n(allow file-read*)\n",
        "profile": profile,
    }
    for label, text in variants.items():
        result = subprocess.run(  # noqa: S603
            [SANDBOX_EXEC, *defines, "-p", text, "/bin/bash", "-c", "echo ok"],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=workspace,
            env={"PATH": "/usr/bin:/bin", "TMPDIR": str(temp_dir)},
            check=False,
        )
        print(f"baseline {label}: exit {result.returncode} {result.stderr.strip()[:200]}")


def _print_denials() -> None:
    """Print recent Seatbelt denials, which name the rule a command needed."""
    log = subprocess.run(  # noqa: S603 - fixed argv
        [
            "/usr/bin/log",
            "show",
            "--last",
            "3m",
            "--style",
            "compact",
            "--predicate",
            " OR ".join(
                f'eventMessage CONTAINS "Sandbox: {name}"'
                for name in ("bash(", "python", "sandbox-exec(", "git")
            ),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    lines = [line for line in log.stdout.splitlines() if "deny" in line]
    seen: set[str] = set()
    print(f"--- {len(lines)} Seatbelt denials (unique, first 80) ---")
    for line in lines:
        key = line.split("deny", 1)[1].strip()
        if key not in seen:
            seen.add(key)
            print("deny", key[:240])
        if len(seen) >= 80:
            break


def main() -> int:
    if platform.system() != "Darwin":
        print("seatbelt probe: skipped, not macOS")
        return 0

    home = Path.home().resolve()
    root = Path(tempfile.mkdtemp(prefix="af-seatbelt-", dir=home)).resolve()
    workspace = root / "proj"
    (workspace / ".git" / "hooks").mkdir(parents=True)
    temp_dir = Path(tempfile.mkdtemp(prefix="af-sbtmp-")).resolve()
    secret = home / "af-seatbelt-secret.txt"
    secret.write_text("secret\n")
    outside = home / "af-seatbelt-outside.txt"

    proxy, proxy_port = _listener()
    other, other_port = _listener()
    py_prefix = str(Path(sys.executable).resolve().parents[1])

    policy = SeatbeltPolicy(
        workspace=str(workspace),
        temp_dir=str(temp_dir),
        protected=(str(workspace / ".git" / "hooks"),),
        pinned=(str(workspace / ".git"),),
        read_paths=(py_prefix,),
        proxy_port=proxy_port,
    )

    cases: list[tuple[str, str, bool]] = [
        ("shell runs", "echo hi", True),
        ("python runs", f"{sys.executable} -c 'print(1)'", True),
        ("git runs", "git --version", True),
        ("write in workspace", f"echo x > {workspace}/a.txt && cat {workspace}/a.txt", True),
        ("write in temp", f"echo x > {temp_dir}/t.txt", True),
        ("write outside workspace", f"echo x > {outside}", False),
        ("write protected hooks", f"echo x > {workspace}/.git/hooks/pre-commit", False),
        ("write inside pinned .git", f"echo x > {workspace}/.git/objects-probe", True),
        ("rename pinned .git", f"mv {workspace}/.git {workspace}/.git-old", False),
        ("remove pinned .git", f"rm -rf {workspace}/.git", False),
        ("read home secret", f"cat {secret}", False),
        ("list home", f"ls {home}", False),
        ("connect to proxy port", _connect_cmd(proxy_port), True),
        ("connect to other loopback port", _connect_cmd(other_port), False),
        (
            "direct internet",
            "/usr/bin/curl -sS --max-time 5 https://example.com -o /dev/null",
            False,
        ),
        # #500: Seatbelt's localhost filter also admits 0.0.0.0, so listening
        # is off unless the port is published or the user allows local servers.
        ("listen on loopback by default", _listen_cmd("127.0.0.1", 0), False),
        ("listen on every interface by default", _listen_cmd(_ANY, 0), False),
    ]
    published = _free_port()
    unpublished = _free_port()
    with_ports = replace(policy, listen_ports=(published,))
    allowed = replace(policy, allow_loopback_listen=True)
    policy_cases: list[tuple[str, SeatbeltPolicy, str, bool]] = [
        ("listen on a published port", with_ports, _listen_cmd("127.0.0.1", published), True),
        ("listen on an unpublished port", with_ports, _listen_cmd("127.0.0.1", unpublished), False),
        ("listen after local servers allowed", allowed, _listen_cmd("127.0.0.1", 0), True),
        # The documented caveat: once allowed, a 0.0.0.0 bind works too.
        ("every interface after local servers allowed", allowed, _listen_cmd(_ANY, 0), True),
    ]
    all_cases = [(name, policy, cmd, ok) for name, cmd, ok in cases] + policy_cases

    _baseline(policy, workspace, temp_dir)

    failures = 0
    for name, case_policy, command, expect_ok in all_cases:
        argv = sandbox_exec_argv(case_policy, ["/bin/bash", "-c", command])
        result = subprocess.run(  # noqa: S603 - argv built above, no shell
            argv,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=workspace,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TMPDIR": str(temp_dir)},
            check=False,
        )
        ok = result.returncode == 0
        crashed = result.returncode < 0 or result.returncode > 128
        # A crash is never a clean denial: the sandbox must deny, not break.
        verdict = "PASS" if ok == expect_ok and not crashed else "FAIL"
        failures += verdict == "FAIL"
        expected = "allowed" if expect_ok else "denied"
        print(f"{verdict} {name}: expected {expected}, exit {result.returncode}")
        if verdict == "FAIL":
            print(f"  stdout: {result.stdout.strip()[:300]}")
            print(f"  stderr: {result.stderr.strip()[:300]}")

    if outside.exists():
        print("FAIL a write outside the workspace landed on disk")
        failures += 1
    if not (workspace / ".git" / "hooks").is_dir():
        print("FAIL the pinned .git was renamed or removed")
        failures += 1
    if (workspace / ".git" / "hooks" / "pre-commit").exists():
        print("FAIL a write into .git/hooks landed on disk")
        failures += 1

    if failures:
        _print_denials()

    proxy.close()
    other.close()
    secret.unlink(missing_ok=True)
    print(f"{len(all_cases) - failures}/{len(all_cases)} cases matched")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
