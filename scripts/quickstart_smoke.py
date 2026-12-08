#!/usr/bin/env python3
"""Run the README quick start exactly as written, so it cannot silently break.

    python3 scripts/quickstart_smoke.py [--readme README.md] [--workdir DIR]

CI runs this on a fresh Ubuntu runner with the system Python. It copies the
``bash`` blocks of the README's "Quick start" section into one script and runs
it with ``bash -euo pipefail`` from a fresh clone of this checkout, in a fresh
``HOME``. Only three lines change, each for a reason a reader would accept:

- ``git clone <url>`` clones this checkout instead, so a pull request tests its
  own README.
- ``export <PROVIDER>_API_KEY=...`` is dropped. The model comes from
  ``scripts/quickstart_stub_model.py``, a scripted OpenAI-compatible server,
  through ``AGENT_FORGE_*`` variables, so no key is needed and no command line
  in the README changes.
- ``agent-forge studio ...`` runs in the background with ``--no-open``; the
  script waits until Studio serves its UI, then stops it.

The job fails when any command fails, including ``agent-forge doctor`` and the
verified ``agent-forge run``.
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
STUB_PORT = 8790
STUDIO_PORT = 8799
_KEY_EXPORT = re.compile(r"^export [A-Z_]+_API_KEY=")


def quickstart_blocks(readme: str) -> list[str]:
    """Return the bash code blocks of the README's Quick start section."""
    match = re.search(r"^## Quick start\n(.*?)(?=^## )", readme, flags=re.S | re.M)
    if match is None:
        msg = "README has no '## Quick start' section"
        raise SystemExit(msg)
    return re.findall(r"```bash\n(.*?)```", match.group(1), flags=re.S)


def _join_continuations(block: str) -> list[str]:
    lines: list[str] = []
    pending = ""
    for raw in block.splitlines():
        if raw.rstrip().endswith("\\"):
            pending += raw.rstrip()[:-1] + " "
            continue
        lines.append(pending + raw)
        pending = ""
    return lines


def build_script(blocks: list[str], clone_source: Path) -> str:
    """Turn the README blocks into one bash script, with the documented changes."""
    out: list[str] = []
    for block in blocks:
        for line in _join_continuations(block):
            stripped = line.strip()
            if stripped.startswith("git clone "):
                rest = stripped.split("&&", 1)
                clone = f"git clone -q {shlex.quote(str(clone_source))} agent-forge"
                out.append(clone + (f" &&{rest[1]}" if len(rest) > 1 else ""))
            elif _KEY_EXPORT.match(stripped):
                out.append("# (model key line skipped: the scripted model needs none)")
            elif stripped.startswith("agent-forge studio"):
                command = stripped.split("#", 1)[0].strip()
                served = f"curl -fs http://127.0.0.1:{STUDIO_PORT}/ | grep -q 'id=\"root\"'"
                out.append(
                    f"{command} --no-open --port {STUDIO_PORT} > studio.log 2>&1 &\n"
                    "studio_pid=$!\n"
                    f"for _ in $(seq 1 180); do {served} && break; sleep 1; done\n"
                    f"{served} || {{ cat studio.log; exit 1; }}\n"
                    "echo 'Studio served its UI.'\n"
                    "kill $studio_pid"
                )
            else:
                out.append(line)
    return "\n".join(out) + "\n"


def main() -> int:
    """Run the quick start; return its exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--readme", type=Path, default=ROOT / "README.md")
    parser.add_argument("--workdir", type=Path, default=None)
    args = parser.parse_args()

    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="quickstart-"))
    home = workdir / "home"
    home.mkdir(parents=True, exist_ok=True)
    script = build_script(quickstart_blocks(args.readme.read_text()), ROOT)
    (workdir / "quickstart.sh").write_text(script)
    print(f"--- quick start script ({workdir / 'quickstart.sh'}) ---\n{script}---", flush=True)

    env = {
        **os.environ,
        "HOME": str(home),
        "AGENT_FORGE_AGENT_DEFAULT_PROVIDER": "openai-compatible",
        "AGENT_FORGE_AGENT_DEFAULT_MODEL": "quickstart-stub",
        "AGENT_FORGE_PROVIDERS_OPENAI_COMPATIBLE_BASE_URL": f"http://127.0.0.1:{STUB_PORT}/v1",
    }
    for name in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        env.pop(name, None)
    stub = subprocess.Popen(  # noqa: S603 — fixed argv
        [
            sys.executable,
            str(ROOT / "scripts" / "quickstart_stub_model.py"),
            "--port",
            str(STUB_PORT),
        ]
    )
    try:
        result = subprocess.run(  # noqa: S603 — fixed argv
            ["bash", "-euo", "pipefail", str(workdir / "quickstart.sh")],  # noqa: S607
            cwd=workdir,
            env=env,
            check=False,
        )
    finally:
        stub.terminate()
    print(f"quick start exited {result.returncode}", flush=True)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
