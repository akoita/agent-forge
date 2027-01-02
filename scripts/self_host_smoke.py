#!/usr/bin/env python3
"""Follow docs/self-hosting.md exactly as written, so it cannot silently break.

    python3 scripts/self_host_smoke.py [--workdir DIR] [--keep]

It needs Linux, Docker and a user who is not root. It runs the guide's commands
from a fresh clone of this checkout: start the service in containers, submit a
task with ``agent-forge submit``, then again with ``curl``. The change is made
in a real sandbox and checked on a clean copy. Only the model is scripted
(``scripts/quickstart_stub_model.py``), so no key is needed and nothing is paid.

Three lines differ from the guide: ``git clone`` uses this checkout, the model
key line becomes the guide's local-model settings, and the status line is
repeated until the run ends. The containers are removed at the end, unless
``--keep`` is given.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "docs" / "self-hosting.md"
SECTIONS = ("## Start it", "## Send a task", "### From another program")
STUB_PORT = 8790
STUB_SETTINGS = f"""cat >> .env << 'SETTINGS'
AGENT_FORGE_AGENT_DEFAULT_PROVIDER=openai-compatible
AGENT_FORGE_AGENT_DEFAULT_MODEL=quickstart-stub
AGENT_FORGE_PROVIDERS_OPENAI_COMPATIBLE_BASE_URL=http://127.0.0.1:{STUB_PORT}/v1
SETTINGS"""


def guide_blocks(guide: str) -> list[str]:
    """Return the bash blocks of each section in :data:`SECTIONS`, in order."""
    blocks: list[str] = []
    for heading in SECTIONS:
        match = re.search(rf"^{re.escape(heading)}\n(.*?)(?=^##)", guide, flags=re.S | re.M)
        found = re.findall(r"```bash\n(.*?)```", match.group(1), flags=re.S) if match else []
        if not found:
            msg = f"{GUIDE.name} has no commands under {heading!r}"
            raise SystemExit(msg)
        blocks.extend(found)
    return blocks


def build_script(blocks: list[str], clone_source: Path) -> str:
    """Turn the guide's blocks into one script, with the documented changes."""
    lines = "\n".join(blocks).splitlines()
    out: list[str] = []
    for line in lines:
        if line.startswith("git clone "):
            out.append(
                f"git clone -q {shlex.quote(str(clone_source))} agent-forge && cd agent-forge"
            )
        elif re.match(r'echo "[A-Z_]+_API_KEY=', line):
            out.append(STUB_SETTINGS)
        elif line.startswith("API="):
            # The guide says "from the project's folder", with the task undone.
            out += ["cd /tmp/buggy-app && git checkout -q .", line]
        elif "jq .status" in line:
            status = line.split("#", 1)[0].strip().replace("jq .status", "jq -r .status")
            out += [
                "for _ in $(seq 1 60); do",
                f"  state=$({status}); echo $state",
                '  case "$state" in completed|failed|cancelled) break ;; esac; sleep 1',
                "done",
            ]
        else:
            out.append(line)
        if line.strip().startswith('--verify-command "'):
            out.append("(cd /tmp/buggy-app && python3 -m unittest && ! git diff --quiet)")
    out.append("python3 -m unittest && ! git diff --quiet")
    return "\n".join(out) + "\n"


def main() -> int:
    """Run the guide; return its exit code."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--workdir", type=Path, default=None)
    parser.add_argument("--keep", action="store_true", help="leave the service running")
    args = parser.parse_args()

    workdir = (args.workdir or Path(tempfile.mkdtemp(prefix="self-host-"))).resolve()
    home = workdir / "home"
    home.mkdir(parents=True, exist_ok=True)
    script = workdir / "self-host.sh"
    script.write_text(build_script(guide_blocks(GUIDE.read_text()), ROOT))
    print(f"--- {script} ---\n{script.read_text()}---", flush=True)

    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
    env["HOME"] = str(home)
    compose = ["docker", "compose"]
    model = [sys.executable, str(ROOT / "scripts" / "quickstart_stub_model.py")]
    stub = subprocess.Popen([*model, "--port", str(STUB_PORT)])  # noqa: S603 - fixed argv
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv
            ["bash", "-euo", "pipefail", str(script)],  # noqa: S607
            cwd=workdir,
            env=env,
            check=False,
        )
    finally:
        stub.terminate()
    clone = workdir / "agent-forge"
    if result.returncode != 0 and clone.is_dir():
        subprocess.run([*compose, "logs", "--tail", "80"], cwd=clone, env=env, check=False)  # noqa: S603
    if not args.keep and clone.is_dir():
        subprocess.run([*compose, "down"], cwd=clone, env=env, check=False)  # noqa: S603
    print(f"self-hosting guide exited {result.returncode}", flush=True)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
