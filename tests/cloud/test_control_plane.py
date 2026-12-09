"""Unit and in-process integration tests for the Managed Multi-Agent Control Plane (#253)."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from agent_forge.cli import main as cli_main
from agent_forge.config import ForgeConfig, ServiceSettings
from agent_forge_cloud.service import ControlPlaneClient, create_app
from agent_forge_cloud.service.control_plane_models import (
    SystemDeployRequest,
    SystemDispatchRequest,
)
from agent_forge_cloud.service.secrets_broker import (
    HostSecretBroker,
    SecretLeaseError,
    SecretPolicyError,
)
from agent_forge_cloud.systems import parse_system_yaml

if TYPE_CHECKING:
    from pathlib import Path


def _system_yaml(
    name: str = "demo-system",
    *,
    description: str = "Managed test system",
    max_tokens: int = 10_000,
    max_total_tokens: int = 40_000,
    max_cost: float = 1.0,
    network_enabled: bool = False,
    allowed_egress: list[str] | None = None,
    env_var_name: str | None = None,
    scope_kind: str = "host_only",
) -> str:
    egress_block = ""
    if allowed_egress is not None:
        items = "\n".join(f"        - {d}" for d in allowed_egress)
        egress_block = f"      allowed_egress_domains:\n{items}\n"
    secrets_block = ""
    if env_var_name is not None:
        secrets_block = (
            "    secrets:\n"
            "      - name: api_token\n"
            f"        env_var: {env_var_name}\n"
            "        required: true\n"
            f"        scope: {scope_kind}\n"
        )
    approval_mode = "prompt" if (network_enabled and not allowed_egress) else "auto"
    return (
        "api_version: agent-forge.io/v1alpha1\n"
        "kind: AgentSystem\n"
        "metadata:\n"
        f"  name: {name}\n"
        "  version: 0.1.0\n"
        f"  description: {description}\n"
        "entry_agent: worker\n"
        "agents:\n"
        "  - id: worker\n"
        "    role: worker\n"
        "    instructions: Execute bounded control-plane verification task.\n"
        "    sandbox:\n"
        "      backend: docker\n"
        f"      network_enabled: {'true' if network_enabled else 'false'}\n"
        f"{egress_block}"
        f"{secrets_block}"
        "    approvals:\n"
        f"      mode: {approval_mode}\n"
        "    budget:\n"
        "      max_iterations: 4\n"
        f"      max_tokens: {max_tokens}\n"
        "budgets:\n"
        f"  max_total_tokens: {max_total_tokens}\n"
        f"  max_total_cost_usd: {max_cost}\n"
        "eval_contract:\n"
        "  min_verified_rate: 1.0\n"
        "  max_human_interrupts: 1\n"
    )


def _write_rbac_clients(path: Path) -> None:
    path.write_text(
        """
[clients.alpha-admin]
api_key_env = "CP_ALPHA_ADMIN_KEY"
tenant_id = "tenant-alpha"
roles = ["admin"]
allowed_profiles = ["default"]
allowed_report_schemas = ["v1"]
allowed_egress_domains = ["pypi.org", "api.github.com"]
allowed_secret_env_vars = ["TENANT_ALPHA_TOKEN"]
max_systems = 2
max_concurrent_system_runs = 2
max_daily_tokens = 100000
max_daily_spend_usd = 2.5

[clients.alpha-operator]
api_key_env = "CP_ALPHA_OPERATOR_KEY"
tenant_id = "tenant-alpha"
roles = ["operator"]
allowed_profiles = ["default"]
allowed_report_schemas = ["v1"]
allowed_egress_domains = ["pypi.org", "api.github.com"]
allowed_secret_env_vars = ["TENANT_ALPHA_TOKEN"]
max_systems = 2
max_concurrent_system_runs = 2
max_daily_tokens = 100000
max_daily_spend_usd = 2.5

[clients.alpha-viewer]
api_key_env = "CP_ALPHA_VIEWER_KEY"
tenant_id = "tenant-alpha"
roles = ["viewer"]
allowed_profiles = ["default"]
allowed_report_schemas = ["v1"]

[clients.beta-admin]
api_key_env = "CP_BETA_ADMIN_KEY"
tenant_id = "tenant-beta"
roles = ["admin"]
allowed_profiles = ["default"]
allowed_report_schemas = ["v1"]
max_systems = 5
max_concurrent_system_runs = 3
max_daily_tokens = 500000
max_daily_spend_usd = 10.0
""".strip()
        + "\n",
        encoding="utf-8",
    )


def _make_config(tmp_path: Path, *, auth_enabled: bool = True) -> ForgeConfig:
    clients_path = tmp_path / "clients.toml"
    if auth_enabled:
        _write_rbac_clients(clients_path)
    return ForgeConfig(
        service=ServiceSettings(
            root_dir=str(tmp_path / "service-root"),
            auth_enabled=auth_enabled,
            clients_path=str(clients_path),
        )
    )


@pytest.fixture
def auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CP_ALPHA_ADMIN_KEY", "alpha-admin-secret")
    monkeypatch.setenv("CP_ALPHA_OPERATOR_KEY", "alpha-op-secret")
    monkeypatch.setenv("CP_ALPHA_VIEWER_KEY", "alpha-view-secret")
    monkeypatch.setenv("CP_BETA_ADMIN_KEY", "beta-admin-secret")
    monkeypatch.setenv("TENANT_ALPHA_TOKEN", "top-secret-alpha-credential")
    monkeypatch.setenv("FORBIDDEN_SECRET_TOKEN", "should-never-be-leased")


class TestRegistryCanaryAndRollback:
    """Versioned registry, immutable revisions, canary routing, promotion, and rollback."""

    @pytest.mark.asyncio
    async def test_canary_deploy_deterministic_routing_promote_and_rollback(
        self,
        tmp_path: Path,
        auth_env: None,
    ) -> None:
        cfg = _make_config(tmp_path)
        app = create_app(
            service_root=tmp_path / "service-root", runs_dir=tmp_path / "runs", config=cfg
        )
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                client = ControlPlaneClient(
                    base_url="http://test", api_key="alpha-admin-secret", http_client=http
                )
                d1 = await client.deploy_system(
                    SystemDeployRequest(
                        spec_yaml=_system_yaml(
                            description="v1",
                            max_tokens=1_000,
                            max_total_tokens=2_000,
                            max_cost=0.05,
                        ),
                        strategy="replace",
                    )
                )
                assert d1.stable_revision.revision_number == 1
                assert d1.canary_revision is None

                d2 = await client.deploy_system(
                    SystemDeployRequest(
                        spec_yaml=_system_yaml(
                            description="v2 canary",
                            max_tokens=1_000,
                            max_total_tokens=2_000,
                            max_cost=0.05,
                        ),
                        strategy="canary",
                        canary_weight=50,
                    )
                )
                assert d2.stable_revision.revision_number == 1
                assert d2.canary_revision is not None
                assert d2.canary_revision.revision_number == 2
                assert d2.canary_weight == 50

                # Canary vs stable tracks are explicit and deterministic.
                e_canary = await client.dispatch_execution(
                    "demo-system",
                    SystemDispatchRequest(goal="Run canary", track="canary"),
                    idempotency_key="run-canary-1",
                )
                assert e_canary.revision_number == 2
                assert e_canary.track == "canary"

                e_stable = await client.dispatch_execution(
                    "demo-system",
                    SystemDispatchRequest(goal="Run stable", track="stable"),
                    idempotency_key="run-stable-1",
                )
                assert e_stable.revision_number == 1
                assert e_stable.track == "stable"

                # Deterministic hash routing assigns each routing_key consistently.
                tracks = set()
                for idx in range(20):
                    exe = await client.dispatch_execution(
                        "demo-system",
                        SystemDispatchRequest(goal=f"Auto route {idx}", routing_key=f"req-{idx}"),
                    )
                    tracks.add(exe.track)
                    done = await client.wait_for_execution(exe.execution_id, max_polls=200)
                    assert done.status == "completed"
                assert tracks == {"stable", "canary"}

                promoted = await client.promote_system("demo-system")
                assert promoted.stable_revision.revision_number == 2
                assert promoted.canary_revision is None
                assert promoted.previous_stable_revision_id == d1.stable_revision.revision_id

                # Rollback to previous stable (rev 1) and verify rev list remains immutable.
                rolled = await client.rollback_system("demo-system")
                assert rolled.stable_revision.revision_number == 1

                # Deploy v3, then explicitly rollback to target_revision=2.
                d3 = await client.deploy_system(
                    SystemDeployRequest(
                        spec_yaml=_system_yaml(description="v3"), strategy="replace"
                    )
                )
                assert d3.stable_revision.revision_number == 3
                rolled_explicit = await client.rollback_system("demo-system", target_revision=2)
                assert rolled_explicit.stable_revision.revision_number == 2

                revisions = await client.list_revisions("demo-system")
                assert [r.revision_number for r in revisions] == [3, 2, 1]


class TestMultiTenantIsolationAndRBAC:
    """Tenant workspace/state isolation, header anti-spoofing, and RBAC matrix."""

    @pytest.mark.asyncio
    async def test_tenant_isolation_and_rbac_roles(
        self,
        tmp_path: Path,
        auth_env: None,
    ) -> None:
        cfg = _make_config(tmp_path)
        app = create_app(
            service_root=tmp_path / "service-root", runs_dir=tmp_path / "runs", config=cfg
        )
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                # 1. Unauthenticated request returns 401.
                unauth = await http.get("/v1/systems")
                assert unauth.status_code == 401

                alpha_admin = ControlPlaneClient(
                    base_url="http://test", api_key="alpha-admin-secret", http_client=http
                )
                alpha_op = ControlPlaneClient(
                    base_url="http://test", api_key="alpha-op-secret", http_client=http
                )
                alpha_view = ControlPlaneClient(
                    base_url="http://test", api_key="alpha-view-secret", http_client=http
                )
                # Beta tries to spoof tenant-alpha via X-Agent-Forge-Tenant header.
                beta_spoof = ControlPlaneClient(
                    base_url="http://test",
                    api_key="beta-admin-secret",
                    tenant_id="tenant-alpha",
                    http_client=http,
                )

                await alpha_admin.deploy_system(
                    SystemDeployRequest(spec_yaml=_system_yaml(name="alpha-only"))
                )
                exe = await alpha_op.dispatch_execution(
                    "alpha-only", SystemDispatchRequest(goal="Alpha task")
                )
                done = await alpha_op.wait_for_execution(exe.execution_id, max_polls=200)
                assert done.status == "completed"
                assert done.tenant_id == "tenant-alpha"
                assert "tenants/tenant-alpha/workspaces/" in done.workspace_dir

                # Viewer can read but cannot dispatch, deploy, promote, rollback, or cancel.
                listed = await alpha_view.list_systems()
                assert [s.system_name for s in listed.systems] == ["alpha-only"]
                fetched = await alpha_view.get_execution(exe.execution_id)
                assert fetched.execution_id == exe.execution_id

                for bad_call in (
                    alpha_view.dispatch_execution(
                        "alpha-only", SystemDispatchRequest(goal="Denied")
                    ),
                    alpha_view.deploy_system(SystemDeployRequest(spec_yaml=_system_yaml(name="x"))),
                    alpha_view.cancel_execution(exe.execution_id),
                    alpha_op.deploy_system(SystemDeployRequest(spec_yaml=_system_yaml(name="x"))),
                    alpha_op.promote_system("alpha-only"),
                    alpha_op.rollback_system("alpha-only"),
                ):
                    resp = await _expect_client_error(bad_call)
                    assert resp.status_code == 403

                # Beta sees zero Alpha data or events even with spoof header.
                beta_systems = await beta_spoof.list_systems()
                assert beta_systems.tenant_id == "tenant-beta"
                assert beta_systems.systems == []
                err_get = await _expect_client_error(beta_spoof.get_system("alpha-only"))
                assert err_get.status_code == 404
                err_exec = await _expect_client_error(beta_spoof.get_execution(exe.execution_id))
                assert err_exec.status_code == 404
                err_cancel = await _expect_client_error(
                    beta_spoof.cancel_execution(exe.execution_id)
                )
                assert err_cancel.status_code == 404

                beta_events = await beta_spoof.list_events()
                assert beta_events.tenant_id == "tenant-beta"
                assert beta_events.events == []
                alpha_events = await alpha_view.list_events()
                assert any(e.action == "system.deploy" for e in alpha_events.events)


class TestSecurityQuotasAndSecretsBroker:
    """Egress allowlists, host-brokered short-lived secrets, and quota limits."""

    def test_host_secret_broker_lifecycle_and_env_scrubbing(
        self,
        auth_env: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "AIzaSySecretKeyNeverEnterSandbox123456")
        spec = parse_system_yaml(_system_yaml(env_var_name="TENANT_ALPHA_TOKEN"))
        broker = HostSecretBroker()
        t0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)

        leases = broker.issue_execution_leases(
            spec,
            tenant_id="tenant-alpha",
            execution_id="exec-1",
            allowed_env_vars=["TENANT_ALPHA_TOKEN"],
            ttl_seconds=60.0,
            now=t0,
        )
        assert len(leases) == 1
        assert "top-secret" not in json.dumps(leases[0].to_public_dict())
        assert broker.resolve_on_host(leases[0].lease_id, tenant_id="tenant-alpha", now=t0) == (
            "top-secret-alpha-credential"
        )

        # Cross-tenant resolution is denied, expired resolution fails.
        with pytest.raises(SecretPolicyError):
            broker.resolve_on_host(leases[0].lease_id, tenant_id="tenant-beta", now=t0)
        with pytest.raises(SecretLeaseError):
            broker.resolve_on_host(
                leases[0].lease_id,
                tenant_id="tenant-alpha",
                now=t0 + timedelta(seconds=61),
            )

        # Revoking execution wipes lease from host memory.
        assert broker.revoke_execution_leases("exec-1") == 1
        assert broker.active_lease_count() == 0

        # Worker container env strips all declared secrets and LLM keys.
        worker_env = broker.build_sanitized_worker_env(spec, {**os.environ, "PATH": "/usr/bin"})
        assert worker_env["PATH"] == "/usr/bin"
        assert "TENANT_ALPHA_TOKEN" not in worker_env
        assert "GEMINI_API_KEY" not in worker_env

    @pytest.mark.asyncio
    async def test_egress_secret_policy_and_quotas_enforced(
        self,
        tmp_path: Path,
        auth_env: None,
    ) -> None:
        cfg = _make_config(tmp_path)
        app = create_app(
            service_root=tmp_path / "service-root", runs_dir=tmp_path / "runs", config=cfg
        )
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                admin = ControlPlaneClient(
                    base_url="http://test", api_key="alpha-admin-secret", http_client=http
                )
                # Disallowed egress domain & unapproved secret env var return 422.
                bad_egress = await _expect_client_error(
                    admin.deploy_system(
                        SystemDeployRequest(
                            spec_yaml=_system_yaml(
                                name="bad-egress",
                                network_enabled=True,
                                allowed_egress=["evil.example.com"],
                            )
                        )
                    )
                )
                assert bad_egress.status_code == 422

                bad_secret = await _expect_client_error(
                    admin.deploy_system(
                        SystemDeployRequest(
                            spec_yaml=_system_yaml(
                                name="bad-secret", env_var_name="FORBIDDEN_SECRET_TOKEN"
                            )
                        )
                    )
                )
                assert bad_secret.status_code == 422

                bad_scope = await _expect_client_error(
                    admin.deploy_system(
                        SystemDeployRequest(
                            spec_yaml=_system_yaml(
                                name="bad-scope",
                                env_var_name="TENANT_ALPHA_TOKEN",
                                scope_kind="mcp_auth",
                            )
                        )
                    )
                )
                assert bad_scope.status_code == 422

                # Valid egress + valid host-only secret succeeds.
                await admin.deploy_system(
                    SystemDeployRequest(
                        spec_yaml=_system_yaml(
                            name="sys-one",
                            network_enabled=True,
                            allowed_egress=["pypi.org"],
                            env_var_name="TENANT_ALPHA_TOKEN",
                            max_total_tokens=40_000,
                            max_cost=1.5,
                        )
                    )
                )
                exe = await admin.dispatch_execution("sys-one", SystemDispatchRequest(goal="Run 1"))
                done = await admin.wait_for_execution(exe.execution_id, max_polls=200)
                assert done.status == "completed"
                # Active secret leases were cleaned up after execution completion.
                assert app.state.control_plane.secret_broker.active_lease_count() == 0

                # Second system fits under max_systems=2; third hits 429 quota_exceeded.
                await admin.deploy_system(
                    SystemDeployRequest(spec_yaml=_system_yaml(name="sys-two"))
                )
                over_sys = await _expect_client_error(
                    admin.deploy_system(
                        SystemDeployRequest(spec_yaml=_system_yaml(name="sys-three"))
                    )
                )
                assert over_sys.status_code == 429

                # Spend quota: 1.5 used out of 2.5 max_daily_spend_usd -> second 1.5 run hits 429.
                over_spend = await _expect_client_error(
                    admin.dispatch_execution(
                        "sys-one", SystemDispatchRequest(goal="Run 2 over cap")
                    )
                )
                assert over_spend.status_code == 429


class TestDurabilityRestartRecoveryAndCLI:
    """Idempotency conflicts, fencing-token lease expiry, restart recovery, and CLI/canary."""

    @pytest.mark.asyncio
    async def test_idempotency_conflict_lease_fencing_and_restart_recovery(
        self,
        tmp_path: Path,
        auth_env: None,
    ) -> None:
        cfg = _make_config(tmp_path, auth_enabled=False)
        root = tmp_path / "service-root"
        app1 = create_app(service_root=root, runs_dir=tmp_path / "runs", config=cfg)
        async with app1.router.lifespan_context(app1):
            cp1 = app1.state.control_plane
            # Pause worker so we can simulate an in-flight worker crash with expired lease.
            await cp1.stop()
            transport = httpx.ASGITransport(app=app1)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                client = ControlPlaneClient(
                    base_url="http://test", tenant_id="tenant-crash", http_client=http
                )
                await client.deploy_system(
                    SystemDeployRequest(spec_yaml=_system_yaml(name="crash-sys"))
                )
                exe = await client.dispatch_execution(
                    "crash-sys",
                    SystemDispatchRequest(goal="Recover me"),
                    idempotency_key="idem-recover",
                )
                # Mismatched payload with same idempotency key raises 409 conflict.
                conflict = await _expect_client_error(
                    client.dispatch_execution(
                        "crash-sys",
                        SystemDispatchRequest(goal="Different goal"),
                        idempotency_key="idem-recover",
                    )
                )
                assert conflict.status_code == 409

                # Simulate dead worker holding an expired lease (fencing check).
                lease = cp1.store.try_claim_lease(
                    exe.execution_id, worker_id="dead-worker", lease_ttl_seconds=-5.0
                )
                assert lease is not None and lease.attempt == 1

        # Fresh app boot recovers the expired running execution and runs it to completion!
        app2 = create_app(service_root=root, runs_dir=tmp_path / "runs", config=cfg)
        async with app2.router.lifespan_context(app2):
            cp2 = app2.state.control_plane
            transport2 = httpx.ASGITransport(app=app2)
            async with httpx.AsyncClient(transport=transport2, base_url="http://test") as http2:
                client2 = ControlPlaneClient(
                    base_url="http://test", tenant_id="tenant-crash", http_client=http2
                )
                recovered = await client2.wait_for_execution(exe.execution_id, max_polls=200)
                assert recovered.status == "completed"
                assert recovered.attempt >= 2

                # Stale lease token from crashed worker is fenced out.
                assert (
                    cp2.store.finalize_execution(
                        exe.execution_id,
                        lease_token=lease.lease_token,
                        status="failed",
                    )
                    is False
                )

    @pytest.mark.asyncio
    async def test_canary_smoke_script_in_process(self) -> None:
        cfg_root = await asyncio.to_thread(lambda: None)
        _ = cfg_root
        from scripts.canary_control_plane import _run_in_process

        summary = await _run_in_process()
        assert summary.healthy is True
        assert summary.promoted_revision == 2
        assert summary.stable_revision_after_rollback == 1
        assert summary.steps_verified == [
            "deploy_v1",
            "deploy_canary_v2",
            "dispatch_canary_idempotent",
            "execution_completed",
            "promote_v2",
            "rollback_v1",
        ]

    def test_cli_deploy_apply_list_promote_rollback_run(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        cfg = _make_config(tmp_path, auth_enabled=False)
        app = create_app(
            service_root=tmp_path / "service-root", runs_dir=tmp_path / "runs", config=cfg
        )
        spec_file = tmp_path / "system.yaml"
        spec_file.write_text(_system_yaml(name="cli-system", description="v1"), encoding="utf-8")

        with TestClient(app) as sync_client:

            class _PortalTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                    resp = sync_client.request(
                        method=request.method,
                        url=str(request.url.raw_path.decode("ascii")),
                        headers=dict(request.headers),
                        content=request.content,
                    )
                    return httpx.Response(
                        status_code=resp.status_code,
                        headers=resp.headers,
                        content=resp.content,
                    )

            class _AsgiClientProxy(ControlPlaneClient):
                def __init__(self, **kwargs: Any) -> None:
                    kwargs["http_client"] = httpx.AsyncClient(
                        transport=_PortalTransport(), base_url=kwargs["base_url"]
                    )
                    super().__init__(**kwargs)
                    self._owns_client = True

            monkeypatch.setattr(
                "agent_forge_cloud.service.client.ControlPlaneClient", _AsgiClientProxy
            )
            runner = CliRunner()
            r1 = runner.invoke(
                cli_main, ["deploy", "apply", str(spec_file), "--output-format", "json"]
            )
            assert r1.exit_code == 0, r1.output
            assert json.loads(r1.output)["stable_revision"]["revision_number"] == 1

            spec_file.write_text(
                _system_yaml(name="cli-system", description="v2 canary"), encoding="utf-8"
            )
            r2 = runner.invoke(
                cli_main,
                [
                    "deploy",
                    "apply",
                    str(spec_file),
                    "--strategy",
                    "canary",
                    "--canary-weight",
                    "20",
                    "--output-format",
                    "json",
                ],
            )
            assert r2.exit_code == 0, r2.output
            assert json.loads(r2.output)["canary_revision"]["revision_number"] == 2

            r_list = runner.invoke(cli_main, ["deploy", "list", "--output-format", "json"])
            assert r_list.exit_code == 0
            assert json.loads(r_list.output)["systems"][0]["system_name"] == "cli-system"

            r_run = runner.invoke(
                cli_main,
                [
                    "deploy",
                    "run",
                    "cli-system",
                    "--goal",
                    "Verify CLI run",
                    "--track",
                    "canary",
                    "--wait",
                    "--output-format",
                    "json",
                ],
            )
            assert r_run.exit_code == 0, r_run.output
            run_payload = json.loads(r_run.output)
            assert run_payload["status"] == "completed"
            # A default-configured control plane has no executor: the run is simulated.
            assert run_payload["simulated"] is True
            assert run_payload["outcome"] == "simulated"
            assert run_payload["result"]["verified_rate"] == 0.0
            assert run_payload["result"]["contract_passed"] is False

            r_text = runner.invoke(
                cli_main,
                ["deploy", "run", "cli-system", "--goal", "Text run", "--wait"],
            )
            assert r_text.exit_code == 0, r_text.output
            assert "outcome=simulated" in r_text.output
            assert "No model was called" in r_text.output

            r_prom = runner.invoke(
                cli_main, ["deploy", "promote", "cli-system", "--output-format", "json"]
            )
            assert r_prom.exit_code == 0
            assert json.loads(r_prom.output)["stable_revision"]["revision_number"] == 2

            r_roll = runner.invoke(
                cli_main, ["deploy", "rollback", "cli-system", "--output-format", "json"]
            )
            assert r_roll.exit_code == 0
            assert json.loads(r_roll.output)["stable_revision"]["revision_number"] == 1


async def _expect_client_error(coro: Any) -> Any:
    from agent_forge_cloud.service.client import HostedServiceClientError

    with pytest.raises(HostedServiceClientError) as exc_info:
        await coro
    return exc_info.value
