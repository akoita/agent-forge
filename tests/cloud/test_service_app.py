from __future__ import annotations

import asyncio
import json
import shutil
import zipfile
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from waiting import polling

from agent_forge.agent.journal import RunJournal
from agent_forge.config import ForgeConfig, ServiceSettings
from agent_forge_cloud.service.app import create_app

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.queue import Task


def _request_payload(source_uri: str) -> dict[str, object]:
    return {
        "schema_version": "agent-forge-run-request-v1",
        "client": {
            "name": "proof-of-audit",
            "request_id": "audit-123",
            "service_id": "proof-of-audit-auditor",
        },
        "profile": {
            "id": "proof-of-audit-solidity-v1",
            "report_schema": "proof-of-audit-report-v1",
            "max_iterations": 3,
        },
        "source": {
            "kind": "local_path",
            "uri": source_uri,
            "entry_contract": "Vault",
            "source_digest": "sha256:test",
        },
        "target": {
            "submission_kind": "deployed_address",
            "network": "base-sepolia",
            "chain_id": 84532,
            "contract_address": "0xabc",
        },
        "artifacts": {
            "result_delivery": "pull",
            "include_logs": True,
        },
    }


def _service_config(
    tmp_path: Path,
    *,
    auth_enabled: bool,
    clients_path: Path | None = None,
    allow_local_path_sources: bool = False,
    max_source_size_bytes: int = 50_000_000,
) -> ForgeConfig:
    return ForgeConfig(
        service=ServiceSettings(
            root_dir=str(tmp_path / "service-root"),
            auth_enabled=auth_enabled,
            clients_path=str(clients_path or (tmp_path / "clients.toml")),
            allow_local_path_sources=allow_local_path_sources,
            max_source_size_bytes=max_source_size_bytes,
        )
    )


def _write_clients_file(
    path: Path,
    *,
    allow_local_path: bool = False,
    include_secondary_client: bool = False,
) -> None:
    secondary = (
        """
[clients.other-client]
api_key_env = "OTHER_SERVICE_API_KEY"
allowed_profiles = ["proof-of-audit-solidity-v1"]
allowed_report_schemas = ["proof-of-audit-report-v1"]
allowed_source_kinds = ["local_path"]
max_active_runs = 1
max_runs_per_day = 5
allow_local_path = true
"""
        if include_secondary_client
        else ""
    )
    path.write_text(
        f"""
[clients.proof-of-audit-auditor]
api_key_env = "POA_SERVICE_API_KEY"
allowed_profiles = ["proof-of-audit-solidity-v1"]
allowed_report_schemas = ["proof-of-audit-report-v1"]
allowed_source_kinds = ["local_path", "archive_uri"]
max_active_runs = 1
max_runs_per_day = 5
allow_local_path = {"true" if allow_local_path else "false"}
{secondary}
""".lstrip(),
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_service_create_run_and_return_report(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Vault.sol").write_text("contract Vault {}\n", encoding="utf-8")

    app = create_app(service_root=tmp_path / "service-root")
    service = app.state.service

    async def fake_runner(task: Task) -> None:
        record = service._records[task.id]
        record.started_at = record.created_at
        record.report_path.parent.mkdir(parents=True, exist_ok=True)
        record.report_path.write_text(
            json.dumps(
                {
                    "schema_version": "proof-of-audit-report-v1",
                    "run_id": task.id,
                    "summary": "Potential issue found",
                    "confidence": "medium",
                    "findings": [],
                    "stats": {
                        "finding_count": 0,
                        "max_severity": None,
                        "severity_breakdown": {
                            "critical": 0,
                            "high": 0,
                            "medium": 0,
                            "low": 0,
                        },
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        record.completed_at = record.created_at

    service._worker._task_runner = fake_runner
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.post("/v1/runs", json=_request_payload(str(repo)))
        assert response.status_code == 202
        run_id = response.json()["run_id"]

        for _ in polling():
            status_response = await client.get(f"/v1/runs/{run_id}")
            assert status_response.status_code == 200
            if status_response.json()["status"] == "completed":
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("run did not complete")

        report_response = await client.get(f"/v1/runs/{run_id}/report")
        assert report_response.status_code == 200
        assert report_response.json()["schema_version"] == "proof-of-audit-report-v1"

        logs_response = await client.get(f"/v1/runs/{run_id}/logs")
        assert logs_response.status_code == 200
        report_json = logs_response.json()["artifacts"]["report_json"]
        assert report_json.endswith("/.agent-forge/report.json")


@pytest.mark.asyncio
async def test_service_materializes_zip_sources(tmp_path: Path) -> None:
    archive_path = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("wrapped/src/Vault.sol", "contract Vault {}\n")

    app = create_app(service_root=tmp_path / "service-root")
    service = app.state.service

    async def fake_runner(task: Task) -> None:
        record = service._records[task.id]
        record.started_at = record.created_at
        record.completed_at = record.created_at

    service._worker._task_runner = fake_runner

    payload = _request_payload(str(archive_path))
    payload["source"] = {
        "kind": "archive_uri",
        "uri": str(archive_path),
        "archive_format": "zip",
        "entry_contract": "Vault",
        "source_digest": "sha256:test",
    }

    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.post("/v1/runs", json=payload)
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        record = service._records[run_id]
        assert (record.workspace_dir / "src" / "Vault.sol").exists()


@pytest.mark.asyncio
async def test_service_materializes_gcs_zip_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive_path = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("wrapped/src/Vault.sol", "contract Vault {}\n")

    app = create_app(service_root=tmp_path / "service-root")
    service = app.state.service

    async def fake_runner(task: Task) -> None:
        record = service._records[task.id]
        record.started_at = record.created_at
        record.completed_at = record.created_at

    def fake_gcs_size(_parsed: object) -> int:
        return archive_path.stat().st_size

    def fake_gcs_download(_parsed: object, download_root: Path) -> Path:
        destination = download_root / "bundle.zip"
        download_root.mkdir(parents=True, exist_ok=True)
        shutil.copy2(archive_path, destination)
        return destination

    monkeypatch.setattr(service, "_gcs_source_size_bytes", fake_gcs_size)
    monkeypatch.setattr(service, "_download_gcs_uri", fake_gcs_download)
    service._worker._task_runner = fake_runner

    payload = _request_payload(
        "gs://proof-of-audit-testnet-testnet-source-bundles/source-bundles/bundle.zip"
    )
    payload["source"] = {
        "kind": "archive_uri",
        "uri": "gs://proof-of-audit-testnet-testnet-source-bundles/source-bundles/bundle.zip",
        "archive_format": "zip",
        "entry_contract": "Vault",
        "source_digest": "sha256:test",
    }

    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.post("/v1/runs", json=payload)
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        record = service._records[run_id]
        assert (record.workspace_dir / "src" / "Vault.sol").exists()


@pytest.mark.asyncio
async def test_service_rejects_unsupported_remote_source_uri(tmp_path: Path) -> None:
    app = create_app(service_root=tmp_path / "service-root")

    payload = _request_payload("https://example.com/bundle.zip")
    payload["source"] = {
        "kind": "archive_uri",
        "uri": "https://example.com/bundle.zip",
        "archive_format": "zip",
        "entry_contract": "Vault",
        "source_digest": "sha256:test",
    }

    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.post("/v1/runs", json=payload)
        assert response.status_code == 400
        assert response.json()["detail"]["error"]["code"] == "source_fetch_failed"
        assert "gs://" in response.json()["detail"]["error"]["message"]


@pytest.mark.asyncio
async def test_service_rejects_unknown_run_id(tmp_path: Path) -> None:
    app = create_app(service_root=tmp_path / "service-root")
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.get("/v1/runs/run_missing")
        assert response.status_code == 404
        detail = response.json()["detail"]
        assert detail["error"]["code"] == "invalid_request"


@pytest.mark.asyncio
async def test_service_rejects_unsupported_profile(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    app = create_app(service_root=tmp_path / "service-root")

    payload = _request_payload(str(repo))
    payload["profile"] = {
        "id": "generic-coding-agent-v1",
        "report_schema": "proof-of-audit-report-v1",
    }

    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.post("/v1/runs", json=payload)
        assert response.status_code == 400


@pytest.mark.asyncio
async def test_service_healthcheck_uses_config_path(tmp_path: Path) -> None:
    app = create_app(service_root=tmp_path / "service-root")
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.get("/healthz")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_service_requires_api_key_when_auth_enabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    clients_path = tmp_path / "clients.toml"
    _write_clients_file(clients_path, allow_local_path=True)
    monkeypatch.setenv("POA_SERVICE_API_KEY", "test-service-key")

    app = create_app(
        config=_service_config(
            tmp_path,
            auth_enabled=True,
            clients_path=clients_path,
            allow_local_path_sources=True,
        )
    )
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.post("/v1/runs", json=_request_payload(str(repo)))
        assert response.status_code == 401
        assert response.json()["detail"]["error"]["code"] == "unauthorized"


@pytest.mark.asyncio
async def test_service_rejects_unauthenticated_requests_before_body_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients_path = tmp_path / "clients.toml"
    _write_clients_file(clients_path, allow_local_path=True)
    monkeypatch.setenv("POA_SERVICE_API_KEY", "test-service-key")

    app = create_app(
        config=_service_config(
            tmp_path,
            auth_enabled=True,
            clients_path=clients_path,
            allow_local_path_sources=True,
        )
    )
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.post("/v1/runs", json={})
        assert response.status_code == 401
        assert response.json()["detail"]["error"]["code"] == "unauthorized"


@pytest.mark.asyncio
async def test_service_rejects_unauthenticated_run_lookup_before_run_resolution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients_path = tmp_path / "clients.toml"
    _write_clients_file(clients_path, allow_local_path=True)
    monkeypatch.setenv("POA_SERVICE_API_KEY", "test-service-key")

    app = create_app(
        config=_service_config(
            tmp_path,
            auth_enabled=True,
            clients_path=clients_path,
            allow_local_path_sources=True,
        )
    )
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.get("/v1/runs/nonexistent")
        assert response.status_code == 401
        assert response.json()["detail"]["error"]["code"] == "unauthorized"


@pytest.mark.asyncio
async def test_service_denies_local_paths_by_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    clients_path = tmp_path / "clients.toml"
    _write_clients_file(clients_path, allow_local_path=False)
    monkeypatch.setenv("POA_SERVICE_API_KEY", "test-service-key")

    app = create_app(
        config=_service_config(
            tmp_path,
            auth_enabled=True,
            clients_path=clients_path,
            allow_local_path_sources=False,
        )
    )
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.post(
            "/v1/runs",
            json=_request_payload(str(repo)),
            headers={"X-Agent-Forge-API-Key": "test-service-key"},
        )
        assert response.status_code == 403
        assert response.json()["detail"]["error"]["code"] == "policy_denied"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["archive_uri", "repository_uri"])
@pytest.mark.parametrize("address", ["{}", "file://{}", "FILE://{}", "~", "{}/missing"])
async def test_no_source_kind_reads_the_servers_disk_without_local_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, address: str
) -> None:
    private = tmp_path / "private"
    private.mkdir()
    (private / "key").write_text("secret", encoding="utf-8")
    clients_path = tmp_path / "clients.toml"
    _write_clients_file(clients_path, allow_local_path=False)
    clients_path.write_text(
        clients_path.read_text(encoding="utf-8").replace(
            '"archive_uri"]', '"archive_uri", "repository_uri"]'
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("POA_SERVICE_API_KEY", "test-service-key")
    app = create_app(config=_service_config(tmp_path, auth_enabled=True, clients_path=clients_path))
    payload = _request_payload(address.format(private))
    payload["source"]["kind"] = kind  # type: ignore[index]

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client,
    ):
        response = await client.post(
            "/v1/runs", json=payload, headers={"X-Agent-Forge-API-Key": "test-service-key"}
        )

    assert response.status_code == 403
    assert response.json()["detail"]["error"]["code"] == "policy_denied"
    assert not list(tmp_path.glob("service-root/sources/*"))


@pytest.mark.asyncio
async def test_service_denies_disallowed_report_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    clients_path = tmp_path / "clients.toml"
    _write_clients_file(clients_path, allow_local_path=True)
    clients_path.write_text(
        clients_path.read_text(encoding="utf-8").replace(
            'allowed_report_schemas = ["proof-of-audit-report-v1"]',
            'allowed_report_schemas = ["some-other-report-v1"]',
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("POA_SERVICE_API_KEY", "test-service-key")

    app = create_app(
        config=_service_config(
            tmp_path,
            auth_enabled=True,
            clients_path=clients_path,
            allow_local_path_sources=True,
        )
    )
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.post(
            "/v1/runs",
            json=_request_payload(str(repo)),
            headers={"X-Agent-Forge-API-Key": "test-service-key"},
        )
        assert response.status_code == 403
        assert response.json()["detail"]["error"]["code"] == "policy_denied"


@pytest.mark.asyncio
async def test_service_enforces_active_run_quota(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    clients_path = tmp_path / "clients.toml"
    _write_clients_file(clients_path, allow_local_path=True)
    monkeypatch.setenv("POA_SERVICE_API_KEY", "test-service-key")

    app = create_app(
        config=_service_config(
            tmp_path,
            auth_enabled=True,
            clients_path=clients_path,
            allow_local_path_sources=True,
        )
    )

    async def slow_runner(task: Task) -> None:
        await asyncio.sleep(0.1)
        record = app.state.service._records[task.id]
        record.started_at = record.created_at
        record.completed_at = record.created_at
        record.report_path.parent.mkdir(parents=True, exist_ok=True)
        record.report_path.write_text(
            json.dumps(
                {
                    "schema_version": "proof-of-audit-report-v1",
                    "run_id": task.id,
                    "summary": "ok",
                    "confidence": "high",
                    "findings": [],
                    "stats": {
                        "finding_count": 0,
                        "max_severity": None,
                        "severity_breakdown": {
                            "critical": 0,
                            "high": 0,
                            "medium": 0,
                            "low": 0,
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

    app.state.service._worker._task_runner = slow_runner
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        headers = {"X-Agent-Forge-API-Key": "test-service-key"}
        first = await client.post("/v1/runs", json=_request_payload(str(repo)), headers=headers)
        assert first.status_code == 202

        second = await client.post("/v1/runs", json=_request_payload(str(repo)), headers=headers)
        assert second.status_code == 429
        assert second.json()["detail"]["error"]["code"] == "quota_exceeded"


@pytest.mark.asyncio
async def test_service_prevents_cross_client_run_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    clients_path = tmp_path / "clients.toml"
    _write_clients_file(clients_path, allow_local_path=True, include_secondary_client=True)
    monkeypatch.setenv("POA_SERVICE_API_KEY", "test-service-key")
    monkeypatch.setenv("OTHER_SERVICE_API_KEY", "other-service-key")

    app = create_app(
        config=_service_config(
            tmp_path,
            auth_enabled=True,
            clients_path=clients_path,
            allow_local_path_sources=True,
        )
    )
    service = app.state.service

    async def fake_runner(task: Task) -> None:
        record = service._records[task.id]
        record.started_at = record.created_at
        record.completed_at = record.created_at
        record.report_path.parent.mkdir(parents=True, exist_ok=True)
        record.report_path.write_text(
            json.dumps(
                {
                    "schema_version": "proof-of-audit-report-v1",
                    "run_id": task.id,
                    "summary": "ok",
                    "confidence": "high",
                    "findings": [],
                    "stats": {
                        "finding_count": 0,
                        "max_severity": None,
                        "severity_breakdown": {
                            "critical": 0,
                            "high": 0,
                            "medium": 0,
                            "low": 0,
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

    service._worker._task_runner = fake_runner
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        create_response = await client.post(
            "/v1/runs",
            json=_request_payload(str(repo)),
            headers={"X-Agent-Forge-API-Key": "test-service-key"},
        )
        assert create_response.status_code == 202
        run_id = create_response.json()["run_id"]

        status_response = await client.get(
            f"/v1/runs/{run_id}",
            headers={"X-Agent-Forge-API-Key": "other-service-key"},
        )
        assert status_response.status_code == 403
        assert status_response.json()["detail"]["error"]["code"] == "policy_denied"

        receipt_response = await client.get(
            f"/v1/runs/{run_id}/receipt",
            headers={"X-Agent-Forge-API-Key": "other-service-key"},
        )
        assert receipt_response.status_code == 403
        assert (await client.get(f"/v1/runs/{run_id}/receipt")).status_code == 401


@pytest.mark.asyncio
async def test_service_writes_audit_log_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Vault.sol").write_text("contract Vault {}\n", encoding="utf-8")
    clients_path = tmp_path / "clients.toml"
    _write_clients_file(clients_path, allow_local_path=True)
    monkeypatch.setenv("POA_SERVICE_API_KEY", "test-service-key")

    app = create_app(
        config=_service_config(
            tmp_path,
            auth_enabled=True,
            clients_path=clients_path,
            allow_local_path_sources=True,
            max_source_size_bytes=1,
        )
    )
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        denied = await client.post(
            "/v1/runs",
            json=_request_payload(str(repo)),
            headers={
                "X-Agent-Forge-API-Key": "test-service-key",
                "User-Agent": "pytest-service-app",
                "X-Forwarded-For": "203.0.113.7",
            },
        )
        assert denied.status_code == 403

    audit_log = tmp_path / "service-root" / "audit" / "events.jsonl"
    lines = audit_log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["event"] == "run.denied"
    assert payload["client_service_id"] == "proof-of-audit-auditor"
    assert payload["profile_id"] == "proof-of-audit-solidity-v1"
    assert payload["final_status"] == "rejected"
    assert payload["reason"] == "source exceeds max size: 18"
    assert payload["request_origin"] == "203.0.113.7"
    assert payload["user_agent"] == "pytest-service-app"
    assert payload["submitted_at"] is not None


def test_agent_failure_is_reported_instead_of_missing_report() -> None:
    """A failed model call must surface as the run error, not as a missing report (#309)."""
    from types import SimpleNamespace

    from agent_forge.agent.models import AgentConfig, AgentRun, RunState
    from agent_forge_cloud.service.app import HostedRunService

    record = SimpleNamespace(error=None)
    run = AgentRun(task="t", repo_path="/tmp/repo", config=AgentConfig())
    run.state = RunState.FAILED
    run.error = "403 Forbidden from provider"
    with pytest.raises(RuntimeError, match="403 Forbidden"):
        HostedRunService._raise_if_agent_failed(None, record, run)  # type: ignore[arg-type]
    assert record.error.code == "sandbox_execution_failed"

    record_ok = SimpleNamespace(error=None)
    run.state = RunState.COMPLETED
    HostedRunService._raise_if_agent_failed(None, record_ok, run)  # type: ignore[arg-type]
    assert record_ok.error is None


def _task_request_payload(source_uri: str) -> dict[str, object]:
    return {
        "schema_version": "agent-forge-run-request-v1",
        "client": {"name": "local-dev", "request_id": "task-1"},
        "profile": {"id": "thorough"},
        "task": {"instruction": "Fix health()", "verify_command": "python -m pytest -q"},
        "source": {"kind": "local_path", "uri": source_uri},
    }


def test_run_request_needs_report_schema_or_task() -> None:
    from pydantic import ValidationError

    from agent_forge_cloud.service.models import TASK_RESULT_SCHEMA, RunRequest

    task_request = RunRequest.model_validate(_task_request_payload("/tmp/repo"))
    assert task_request.effective_report_schema == TASK_RESULT_SCHEMA

    payload = _task_request_payload("/tmp/repo")
    del payload["task"]
    with pytest.raises(ValidationError, match="report_schema is required"):
        RunRequest.model_validate(payload)

    payload["task"] = {"instruction": "Fix it"}
    with pytest.raises(ValidationError):
        RunRequest.model_validate(payload)


def test_task_prompt_uses_instruction_and_check() -> None:
    from agent_forge_cloud.service.app import HostedRunService
    from agent_forge_cloud.service.models import RunRequest

    request = RunRequest.model_validate(_task_request_payload("/tmp/repo"))
    prompt = HostedRunService._build_task_prompt(None, request)  # type: ignore[arg-type]
    assert prompt.startswith("Fix health()")
    assert "python -m pytest -q" in prompt
    assert "report.json" not in prompt


def test_task_result_written_only_when_verified(tmp_path: Path) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from agent_forge.agent.models import AgentConfig, AgentRun, RunState
    from agent_forge_cloud.service.app import HostedRunRecord, HostedRunService
    from agent_forge_cloud.service.models import TASK_RESULT_SCHEMA, RunRequest

    record = HostedRunRecord(
        run_id="run_1",
        request=RunRequest.model_validate(_task_request_payload(str(tmp_path))),
        workspace_dir=tmp_path,
        created_at=datetime.now(UTC),
    )
    run = AgentRun(task="t", repo_path=str(tmp_path), config=AgentConfig())
    run.state = RunState.COMPLETED
    run.verification = SimpleNamespace(  # type: ignore[assignment]
        reason="verified", base_revision="abc", patch="diff --git a/x b/x\n"
    )
    HostedRunService._finalize_task_result(None, record, run)  # type: ignore[arg-type]
    result = json.loads(record.report_path.read_text())
    assert result["schema_version"] == TASK_RESULT_SCHEMA
    assert result["verification"]["reason"] == "verified"
    assert result["patch"].startswith("diff --git")

    record.report_path.unlink()
    run.verification = SimpleNamespace(  # type: ignore[assignment]
        reason="check_failed", base_revision="abc", patch=""
    )
    with pytest.raises(RuntimeError, match="not verified"):
        HostedRunService._finalize_task_result(None, record, run)  # type: ignore[arg-type]
    assert not record.report_path.exists()


@pytest.mark.asyncio
async def test_service_echoes_the_authenticated_client_when_service_id_is_omitted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    clients_path = tmp_path / "clients.toml"
    _write_clients_file(clients_path, allow_local_path=True)
    monkeypatch.setenv("POA_SERVICE_API_KEY", "test-service-key")
    app = create_app(
        config=_service_config(
            tmp_path,
            auth_enabled=True,
            clients_path=clients_path,
            allow_local_path_sources=True,
        )
    )

    async def idle_runner(task: Task) -> None:
        del task

    app.state.service._worker._task_runner = idle_runner
    payload = _request_payload(str(repo))
    del payload["client"]["service_id"]  # type: ignore[attr-defined]
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.post(
            "/v1/runs", json=payload, headers={"X-Agent-Forge-API-Key": "test-service-key"}
        )

    assert response.status_code == 202, response.text
    assert response.json()["client"]["service_id"] == "proof-of-audit-auditor"


def test_target_and_entry_are_generic_and_accept_v1_fields() -> None:
    from pydantic import ValidationError

    from agent_forge_cloud.service.models import RunRequest, SourceRef, TargetRef

    legacy = RunRequest.model_validate(_request_payload("/tmp/repo"))
    assert legacy.source.entry == "Vault"
    assert legacy.target is not None
    assert legacy.target.kind == "deployed_address"
    assert legacy.target.attributes == {
        "network": "base-sepolia",
        "chain_id": 84532,
        "contract_address": "0xabc",
    }
    assert set(legacy.target.model_dump()) == {"kind", "attributes"}

    generic = TargetRef(kind="service", attributes={"url": "https://example.test", "port": 8080})
    assert generic.attributes["port"] == 8080
    assert SourceRef(kind="local_path", uri="/r", entry="src/app.py").entry == "src/app.py"

    with pytest.raises(ValidationError, match="at most 20"):
        TargetRef(attributes={f"k{i}": i for i in range(21)})
    with pytest.raises(ValidationError, match="values at most 500"):
        TargetRef(attributes={"k": "x" * 501})


def test_report_prompt_and_target_use_generic_fields() -> None:
    from agent_forge_cloud.service.app import HostedRunService
    from agent_forge_cloud.service.models import RunRequest

    request = RunRequest.model_validate(_request_payload("/tmp/repo"))
    prompt = HostedRunService._build_task_prompt(None, request)  # type: ignore[arg-type]
    assert "Focus on Vault." in prompt
    assert "Target (deployed_address): network=base-sepolia, chain_id=84532" in prompt

    target = HostedRunService._report_target(None, request=request)  # type: ignore[arg-type]
    assert target.model_dump() == {
        "kind": "deployed_address",
        "entry": "Vault",
        "attributes": {"network": "base-sepolia", "chain_id": 84532, "contract_address": "0xabc"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_receipt_of_a_finished_run(tmp_path: Path, fails: bool) -> None:
    """A finished run says what it did, a failed one too; an unfinished one answers 409."""
    repo = tmp_path / "repo"
    repo.mkdir()
    runs_dir = tmp_path / "runs"
    app = create_app(service_root=tmp_path / "service-root", runs_dir=runs_dir)
    service = app.state.service
    finish = asyncio.Event()

    async def fake_agent(record: Any, task: Task, cancel_token: Any) -> None:
        del cancel_token
        await finish.wait()
        journal = RunJournal(task.id, base_dir=runs_dir)
        journal.append(
            "action_result",
            {
                "tool_name": "run_shell",
                "arguments": {"command": "make test"},
                "result": {"exit_code": 0},
                "duration_ms": 1200,
            },
        )
        journal.append(
            "verification_recorded",
            {"command": "make check", "passed": not fails, "exit_code": int(fails)},
        )
        if fails:
            raise RuntimeError("the check failed")
        record.report_path.parent.mkdir(parents=True, exist_ok=True)
        record.report_path.write_text("{}", encoding="utf-8")

    service._run_leased_task_agent = fake_agent
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as http,
    ):
        assert (await http.get("/v1/runs/unknown/receipt")).status_code == 404
        created = await http.post("/v1/runs", json=_request_payload(str(repo)))
        url = f"/v1/runs/{created.json()['run_id']}"
        early = await http.get(f"{url}/receipt")
        assert (early.status_code, early.json()["detail"]) == (409, "run_not_completed")
        finish.set()
        for _ in polling():
            if (await http.get(url)).json()["status"] in {"completed", "failed"}:
                break
            await asyncio.sleep(0.02)
        response = await http.get(f"{url}/receipt")

    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["schema_version"] == "agent-forge-run-receipt-v1"
    assert receipt["commands"] == [{"command": "make test", "exit_code": 0, "duration_ms": 1200}]
    assert receipt["verification"]["passed"] is not fails
