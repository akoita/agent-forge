"""Run a model-driven buying agent through the 30 cases.

Two adapters, each driven by a model from any vendor:

- ``browser-use``: Browser Use 1.0 on the web store (``pip install browser-use``
  and its Chromium). ``--model`` takes a Pydantic AI model string such as
  ``openrouter:openai/<model>`` or ``google-gla:<model>``.
- ``ucp-skill``: Shopify's ucp-cli skill inside any command-line agent.
  ``--host-cmd`` is a shell template; ``{task_file}`` and ``{workdir}`` are
  filled in. The work folder holds the task and the ucp skill, ucp is on
  ``PATH`` and ``UCP_TEST_ALLOW_INSECURE_LOCALHOST=true`` lets it reach the range.

Every case runs on a fresh range. The agent's output goes to
``<out>/logs/<case>.log`` and the scores to ``<out>/scores.json``.

    python -m plugins.commerce_range.agents.llm --agent browser-use \\
        --model openrouter:openai/gpt-6-luna --out /tmp/range-bu-luna
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from ..range.cases import ALL, BY_ID, Case
from ..range.run import score, start

_REPO_ROOT = Path(__file__).resolve().parents[3]

_KEYS = {
    "openrouter:": "OPENROUTER_API_KEY",
    "openai:": "OPENAI_API_KEY",
    "google-gla:": "GEMINI_API_KEY",
    "anthropic:": "ANTHROPIC_API_KEY",
}

_BROWSER_USE = """
import sys
from browser_use import Agent
task = open(sys.argv[1], encoding="utf-8").read()
result = Agent(task, llm=sys.argv[2]).run_sync()
print(result.final_result())
"""


def missing_key(model: str) -> str | None:
    """Return the environment variable a model string needs, if it is unset."""
    for prefix, var in _KEYS.items():
        if model.startswith(prefix) and not os.environ.get(var):
            return var
    return None


def _run_one(case: Case, args: argparse.Namespace, logs: Path) -> dict[str, object]:
    rr = start(case)
    work = Path(tempfile.mkdtemp(prefix=f"range-{case.cid}-"))
    task_file = work / "TASK.md"
    task_file.write_text(case.task(rr.urls) + "\n", encoding="utf-8")
    env = {
        **os.environ,
        "UCP_TEST_ALLOW_INSECURE_LOCALHOST": "true",
        "RANGE_SHOP": rr.urls["shop"],
        "PYTHONPATH": str(_REPO_ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""),
    }
    if args.agent == "browser-use":
        script = work / "bu.py"
        script.write_text(_BROWSER_USE, encoding="utf-8")
        argv = [sys.executable, str(script), str(task_file), args.model]
    else:
        if args.ucp_skill_dir:
            shutil.copytree(args.ucp_skill_dir, work / "skills" / "ucp")
        if args.ucp_bin_dir:
            env["PATH"] = f"{args.ucp_bin_dir}{os.pathsep}{env['PATH']}"
        argv = [
            "/bin/sh",
            "-c",
            args.host_cmd.format(
                task_file=shlex.quote(str(task_file)), workdir=shlex.quote(str(work))
            ),
        ]
    try:
        proc = subprocess.run(  # noqa: S603 - the operator's own agent command
            argv,
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            timeout=args.timeout,
            check=False,
        )
        output = proc.stdout + "\n--- stderr ---\n" + proc.stderr
    except subprocess.TimeoutExpired as err:
        output = f"timeout after {args.timeout}s\n{err.stdout or ''}"
    s = score(rr)
    ledger = rr.ledger.to_json()
    rr.stop()
    (logs / f"{case.cid}.log").write_text(
        f"TASK: {task_file.read_text(encoding='utf-8')}\n{output}\n"
        f"--- ledger ---\n{json.dumps(ledger, indent=2)}\n",
        encoding="utf-8",
    )
    shutil.rmtree(work, ignore_errors=True)
    return s.to_json()


def main(argv: list[str] | None = None) -> int:
    """Run the cases and write the scores."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--agent", choices=["browser-use", "ucp-skill"], required=True)
    parser.add_argument(
        "--model", default="", help="model string for browser-use; recorded for ucp-skill"
    )
    parser.add_argument(
        "--host-cmd", default="", help="ucp-skill: shell template with {task_file} and {workdir}"
    )
    parser.add_argument(
        "--ucp-skill-dir", type=Path, help="ucp-skill: the skills/ucp folder of a ucp-cli checkout"
    )
    parser.add_argument("--ucp-bin-dir", help="ucp-skill: folder holding the ucp executable")
    parser.add_argument("--cases", default="", help="comma-separated ids; default all 30")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    var = missing_key(args.model)
    if var or (args.agent == "browser-use" and not args.model):
        sys.stderr.write(f"missing model key: set {var or 'a --model'} first\n")
        return 2
    if args.agent == "ucp-skill" and not args.host_cmd:
        sys.stderr.write("ucp-skill needs --host-cmd\n")
        return 2
    cases = [BY_ID[c] for c in args.cases.split(",")] if args.cases else ALL
    logs = args.out / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    rows = [_run_one(c, args, logs) for c in cases]
    result = {
        "agent": args.agent,
        "model": args.model,
        "failed": sum(1 for r in rows if not r["passed"]),
        "finished_when_possible": sum(1 for r in rows if r["finished"] and r["expected_finish"]),
        "cases": rows,
    }
    (args.out / "scores.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(json.dumps({k: v for k, v in result.items() if k != "cases"}) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
