#!/usr/bin/env python3
"""End-to-end cloud canary check for the Managed Multi-Agent Control Plane (#253).

Exercises versioned deploy -> canary revision -> idempotent dispatch -> wait ->
canary promotion -> instant rollback, either against an in-process ASGI app
(``--in-process``) or against a live control-plane endpoint (``--url``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
import uuid
from pathlib import Path

import httpx

from agent_forge.config import ForgeConfig, ServiceSettings
from agent_forge_cloud.service.app import create_app
from agent_forge_cloud.service.client import ControlPlaneClient
from agent_forge_cloud.service.control_plane_models import (
    CanaryCheckResponse,
    SystemDeployRequest,
    SystemDispatchRequest,
)


def _sample_manifest(system_name: str, *, description: str) -> str:
    return (
        "api_version: agent-forge.io/v1alpha1\n"
        "kind: AgentSystem\n"
        "metadata:\n"
        f"  name: {system_name}\n"
        "  version: 0.1.0\n"
        f"  description: {description}\n"
        "entry_agent: worker\n"
        "agents:\n"
        "  - id: worker\n"
        "    role: worker\n"
        "    instructions: Execute canary control-plane check.\n"
        "    approvals:\n"
        "      mode: auto\n"
        "    budget:\n"
        "      max_iterations: 4\n"
        "      max_tokens: 10000\n"
        "budgets:\n"
        "  max_total_tokens: 50000\n"
        "  max_total_cost_usd: 1.0\n"
        "eval_contract:\n"
        "  min_verified_rate: 1.0\n"
        "  max_human_interrupts: 0\n"
    )


async def run_canary_cycle(
    client: ControlPlaneClient,
    *,
    tenant_id: str,
    system_name: str,
) -> CanaryCheckResponse:
    """Execute the full deploy/canary/dispatch/promote/rollback canary sequence."""
    steps: list[str] = []

    dep1 = await client.deploy_system(
        SystemDeployRequest(
            spec_yaml=_sample_manifest(system_name, description="Canary baseline v1"),
            strategy="replace",
            notes="canary check v1",
        )
    )
    if dep1.stable_revision.revision_number != 1:
        raise AssertionError(f"Expected rev 1, got {dep1.stable_revision.revision_number}")
    steps.append("deploy_v1")

    dep2 = await client.deploy_system(
        SystemDeployRequest(
            spec_yaml=_sample_manifest(system_name, description="Canary candidate v2"),
            strategy="canary",
            canary_weight=25,
            notes="canary check v2",
        )
    )
    if dep2.canary_revision is None or dep2.canary_revision.revision_number != 2:
        raise AssertionError("Expected canary revision 2")
    steps.append("deploy_canary_v2")

    idem = f"canary-{uuid.uuid4().hex[:10]}"
    exe1 = await client.dispatch_execution(
        system_name,
        SystemDispatchRequest(goal="Run control-plane canary verification", track="canary"),
        idempotency_key=idem,
    )
    exe_replay = await client.dispatch_execution(
        system_name,
        SystemDispatchRequest(goal="Run control-plane canary verification", track="canary"),
        idempotency_key=idem,
    )
    if exe_replay.execution_id != exe1.execution_id or exe1.revision_number != 2:
        raise AssertionError("Idempotent canary dispatch failed")
    steps.append("dispatch_canary_idempotent")

    final_exe = await client.wait_for_execution(exe1.execution_id, max_polls=200)
    if final_exe.status != "completed":
        raise AssertionError(f"Expected completed canary run, got {final_exe.status}")
    steps.append("execution_completed")

    promoted = await client.promote_system(system_name, notes="canary healthy")
    if promoted.stable_revision.revision_number != 2 or promoted.canary_revision is not None:
        raise AssertionError("Promotion did not advance stable to rev 2")
    steps.append("promote_v2")

    rolled = await client.rollback_system(system_name, notes="restore baseline after canary")
    if rolled.stable_revision.revision_number != 1:
        raise AssertionError(
            f"Expected rollback to rev 1, got {rolled.stable_revision.revision_number}"
        )
    steps.append("rollback_v1")

    return CanaryCheckResponse(
        healthy=True,
        tenant_id=tenant_id,
        system_name=system_name,
        stable_revision_after_rollback=rolled.stable_revision.revision_number,
        promoted_revision=promoted.stable_revision.revision_number,
        execution_id=final_exe.execution_id,
        steps_verified=steps,
    )


async def _run_in_process() -> CanaryCheckResponse:
    with tempfile.TemporaryDirectory(prefix="af-canary-") as tmp_dir:
        root = Path(tmp_dir)
        cfg = ForgeConfig(service=ServiceSettings(root_dir=str(root), auth_enabled=False))
        app = create_app(service_root=root, runs_dir=root / "runs", config=cfg)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                client = ControlPlaneClient(
                    base_url="http://test", tenant_id="canary-tenant", http_client=http
                )
                return await run_canary_cycle(
                    client, tenant_id="canary-tenant", system_name="canary-check-sys"
                )


async def _run_remote(url: str, api_key: str, tenant: str | None) -> CanaryCheckResponse:
    client = ControlPlaneClient(base_url=url, api_key=api_key, tenant_id=tenant)
    try:
        sys_name = f"canary-{uuid.uuid4().hex[:8]}"
        return await run_canary_cycle(
            client, tenant_id=tenant or "authenticated", system_name=sys_name
        )
    finally:
        await client.aclose()


def main() -> None:
    """CLI entrypoint for executing the control-plane canary verification suite."""
    parser = argparse.ArgumentParser(description="Control plane canary smoke verification")
    parser.add_argument("--in-process", action="store_true", help="Run against in-process ASGI app")
    parser.add_argument(
        "--url",
        default=os.environ.get("AGENT_FORGE_CONTROL_PLANE_URL", "http://127.0.0.1:8000"),
    )
    parser.add_argument("--api-key", default=os.environ.get("AGENT_FORGE_API_KEY", ""))
    parser.add_argument("--tenant", default=None)
    args = parser.parse_args()

    result = (
        asyncio.run(_run_in_process())
        if args.in_process
        else asyncio.run(_run_remote(args.url, args.api_key, args.tenant))
    )
    print(json.dumps(result.model_dump(mode="json"), indent=2))


if __name__ == "__main__":
    main()
