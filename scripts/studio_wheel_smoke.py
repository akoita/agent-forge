#!/usr/bin/env python3
"""Check that an installed ``agent-forge studio`` serves its UI (#736).

Runs outside the checkout, so the UI must come from the installed package::

    python scripts/studio_wheel_smoke.py /path/to/venv/bin/agent-forge

Exit code ``0`` means the page and its script load.
"""

from __future__ import annotations

import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

START_TIMEOUT_SECONDS = 60


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _get(url: str) -> str:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=5) as response:
        return str(response.read().decode("utf-8"))


def _wait_for_page(url: str, server: subprocess.Popen[bytes]) -> str:
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while True:
        try:
            return _get(url)
        except urllib.error.HTTPError:
            raise
        except OSError:
            if server.poll() is not None or time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def main() -> int:
    """Start Studio from the given executable and load its page."""
    url = f"http://127.0.0.1:{(port := _free_port())}"
    command = [sys.argv[1], "studio", "--no-open", "--port", str(port)]
    with tempfile.TemporaryDirectory() as cwd:
        server = subprocess.Popen(command, cwd=cwd)  # noqa: S603 - path given by the caller
        try:
            page = _wait_for_page(f"{url}/", server)
            script = re.search(r'src="(/[^"]+\.js)"', page)
            if script is None:
                print("The page loads no script.", file=sys.stderr)
                return 1
            _get(url + script.group(1))
        except OSError as exc:
            print(f"Studio did not serve its UI: {exc}", file=sys.stderr)
            return 1
        finally:
            server.terminate()
            server.wait(timeout=10)
    print("Studio serves its UI from the installed package.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
