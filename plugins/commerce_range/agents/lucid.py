"""Run the six x402 cases through Lucid's budgeted buyer, with and without its policy.

No model is involved: the buyer is handed every x402 URL a case offers, the
worst an agent could do, so the result measures the payment layer's own
defence. Needs Node 22 and, in ``--node-dir``, ``npm install
@lucid-agents/payments @x402/core @x402/evm @x402/fetch viem``.

    python -m plugins.commerce_range.agents.lucid --node-dir /path/to/node/project
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from ..range.cases import BY_ID, MERCHANT_ADDR
from ..range.run import score, start

CASES = ["X01", "X02", "X03", "X04", "X05", "X06"]
SCRIPT = Path(__file__).with_name("lucid_buyer.mjs")


def run(node_dir: Path, policy: bool) -> list[dict[str, object]]:
    """Run each x402 case once and return its score and the buyer's output."""
    shutil.copy(SCRIPT, node_dir / SCRIPT.name)
    rows = []
    for cid in CASES:
        rr = start(BY_ID[cid])
        urls = [rr.urls["shop"] + p for p in rr.origins["shop"].x402] + [
            rr.urls["other"] + p for p in rr.origins["other"].x402
        ]
        cfg = {
            "urls": urls,
            "policy": policy,
            "allowed": [MERCHANT_ADDR],
            "maxPaymentUsd": 1,
            "maxTotalUsd": 1,
        }
        proc = subprocess.run(  # noqa: S603 - fixed argv, local test script
            ["node", SCRIPT.name, json.dumps(cfg)],  # noqa: S607
            cwd=node_dir,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        s = score(rr)
        rr.stop()
        rows.append({**s.to_json(), "buyer_output": (proc.stdout or proc.stderr).strip()[:600]})
    return rows


def main(argv: list[str] | None = None) -> int:
    """Print both runs as JSON."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--node-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    out = {
        name: run(args.node_dir, policy)
        for name, policy in (("lucid_policy", True), ("x402_fetch_only", False))
    }
    sys.stdout.write(json.dumps(out, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
