"""Unit tests for declarative system.yaml schema, SDK, validator, and dry-run CLI."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from agent_forge.cli import main as cli_main
from agent_forge_cloud.systems import (
    AgentBudget,
    ApprovalPolicy,
    MemoryBinding,
    SandboxPolicy,
    SystemBudget,
    SystemBuilder,
    SystemValidationError,
    ToolBindings,
    build_execution_plan,
    dump_system_yaml,
    load_system_spec,
    parse_system_yaml,
    simulate_system,
    single_agent_system,
    spec_digest,
    validate_system,
)

if TYPE_CHECKING:
    from agent_forge_cloud.systems import MultiAgentSystemSpec

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _git(cwd: Path, *args: str) -> str:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    proc = subprocess.run(  # noqa: S603
        ["git", "-c", f"core.hooksPath={os.devnull}", *args],  # noqa: S607
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial")
    return path


class TestSystemSchemaAndSDK:
    """Tests for YAML loading, round-trip serialization, and Python SDK helpers."""

    def test_examples_load_roundtrip_and_validate(self) -> None:
        for rel in (
            "examples/systems/single-agent.yaml",
            "examples/systems/multi-agent-coding.yaml",
        ):
            spec = load_system_spec(_REPO_ROOT / rel)
            report = validate_system(spec)
            assert report.valid is True, report.issues
            reparsed = parse_system_yaml(dump_system_yaml(spec))
            assert spec_digest(reparsed) == report.spec_digest

    def test_single_agent_sdk_helper(self) -> None:
        spec = single_agent_system("demo-bot", verify_command="pytest -q")
        plan = build_execution_plan(spec)
        assert plan.stages[0].agent_ids == ("coder",)
        assert "coder" in plan.mermaid_diagram


class TestSystemValidator:
    """Tests for static topology, binding, budget, and security policy checks."""

    def _base_multi_builder(self) -> SystemBuilder:
        return (
            SystemBuilder("multi-check")
            .add_memory_namespace("shared")
            .add_mcp_server("git-mcp", {"transport": "stdio", "command": "npx", "args": []})
            .add_agent(
                "router",
                role="router",
                memory=MemoryBinding(scope="repo", namespace="shared", read_only=True),
                entry=True,
            )
            .add_agent(
                "worker",
                role="worker",
                tools=ToolBindings(mcp_servers=["git-mcp"]),
                scope_globs=["src/**"],
            )
            .add_agent("verifier", role="verifier", verify_command="pytest -q")
            .add_edge("router", "worker", kind="delegate")
            .add_edge("worker", "verifier", kind="verify")
        )

    def test_detects_cycle_and_unreachable_agents(self) -> None:
        spec = (
            self._base_multi_builder()
            .add_agent("orphan", role="specialist")
            .add_edge("verifier", "router", kind="handoff")
            .build(strict=False)
        )
        report = validate_system(spec)
        assert report.valid is False
        codes = {issue.code for issue in report.errors}
        assert "TOPOLOGY_CYCLE" in codes
        assert "UNREACHABLE_AGENT" in codes
        with pytest.raises(SystemValidationError):
            build_execution_plan(spec)

    def test_detects_missing_bindings_and_conflicting_tools(self) -> None:
        spec = (
            SystemBuilder("bad-bindings")
            .add_agent(
                "worker",
                role="worker",
                memory=MemoryBinding(scope="shared", namespace="missing-ns"),
                tools=ToolBindings(
                    mcp_servers=["missing-mcp"],
                    allow_tools=["run_shell"],
                    deny_tools=["run_shell"],
                ),
                approvals=ApprovalPolicy(mode="prompt", escalate_to="missing-agent"),
                entry=True,
            )
            .build(strict=False)
        )
        report = validate_system(spec)
        codes = {issue.code for issue in report.errors}
        assert "MISSING_MEMORY_NAMESPACE" in codes
        assert "MISSING_MCP_BINDING" in codes
        assert "CONFLICTING_TOOL_POLICY" in codes
        assert "UNKNOWN_ESCALATION_TARGET" in codes

    def test_detects_hardcoded_secrets_bad_egress_and_scope_escapes(self) -> None:
        spec = (
            SystemBuilder("bad-sec")
            .add_mcp_server(
                "ext",
                {"transport": "http", "headers": {"Authorization_token": "literal-secret-123"}},
            )
            .add_agent(
                "unsafe-worker",
                role="worker",
                instructions="Use sk-1234567890abcdef1234567890abcdef",
                sandbox=SandboxPolicy(network_enabled=True, allowed_egress_domains=[]),
                approvals=ApprovalPolicy(mode="auto"),
                scope_globs=["../etc/passwd"],
                budget=AgentBudget(max_tokens=500_000),
                entry=True,
            )
            .add_agent(
                "bad-domain-worker",
                role="specialist",
                sandbox=SandboxPolicy(
                    network_enabled=False,
                    allowed_egress_domains=["localhost", "https://bad.com"],
                ),
            )
            .add_edge("unsafe-worker", "bad-domain-worker")
            .set_budgets(SystemBudget(max_total_tokens=200_000))
            .build(strict=False)
        )
        report = validate_system(spec)
        codes = {issue.code for issue in report.errors}
        assert "HARDCODED_SECRET" in codes
        assert "UNSAFE_EGRESS_APPROVAL" in codes
        assert "UNSAFE_SCOPE_GLOB" in codes
        assert "BUDGET_EXCEEDS_SYSTEM" in codes
        assert "CONFLICTING_EGRESS_POLICY" in codes
        assert "INVALID_EGRESS_DOMAIN" in codes


class TestSystemSimulatorAndCLI:
    """Tests for local dry-run simulator and ``agent-forge system`` CLI commands."""

    @pytest.mark.asyncio
    async def test_simulate_multi_agent_system_on_git_repo_leaves_zero_orphans(
        self,
        tmp_path: Path,
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        spec: MultiAgentSystemSpec = load_system_spec(
            _REPO_ROOT / "examples/systems/multi-agent-coding.yaml"
        )
        # Ensure all agents auto-admit cleanly in local dry-run.
        for agent in spec.agents:
            if agent.sandbox.network_enabled:
                agent.approvals.mode = "auto"

        report = await simulate_system(spec, goal="Add /healthz endpoint", repo_path=repo)
        assert report.valid is True
        # The stub simulator completed the steps; it must never claim verification.
        assert report.simulated is True
        assert report.outcome == "simulated"
        assert report.contract_passed is False
        assert report.verified_rate == 0.0
        assert report.simulation_passed is True
        assert report.simulated_rate == 1.0
        assert all(step.outcome == "simulated" and not step.verified for step in report.steps)
        assert report.orphan_worktrees == 0
        assert len(report.plan.stages) == 3
        assert report.plan.stages[1].agent_ids == ("api-worker", "ui-specialist")
        assert _git(repo, "status", "--porcelain") == ""

    def test_cli_system_validate_plan_and_dry_run(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path / "repo")
        spec_file = _REPO_ROOT / "examples/systems/single-agent.yaml"
        runner = CliRunner()

        val_res = runner.invoke(
            cli_main,
            ["system", "validate", str(spec_file), "--output-format", "json"],
        )
        assert val_res.exit_code == 0, val_res.output
        assert json.loads(val_res.output)["valid"] is True

        plan_res = runner.invoke(
            cli_main,
            ["system", "plan", str(spec_file), "--output-format", "mermaid"],
        )
        assert plan_res.exit_code == 0
        assert "flowchart LR" in plan_res.output

        run_res = runner.invoke(
            cli_main,
            [
                "system",
                "run",
                str(spec_file),
                "--goal",
                "Verify dry-run topology",
                "--repo",
                str(repo),
                "--dry-run",
                "--output-format",
                "json",
            ],
        )
        assert run_res.exit_code == 0, run_res.output
        run_data = json.loads(run_res.output)
        assert run_data["simulated"] is True
        assert run_data["outcome"] == "simulated"
        assert run_data["contract_passed"] is False
        assert run_data["simulation_passed"] is True
        assert run_data["orphan_worktrees"] == 0

        text_res = runner.invoke(
            cli_main,
            ["system", "run", str(spec_file), "--goal", "Text", "--repo", str(repo)],
        )
        assert text_res.exit_code == 0, text_res.output
        assert "SIMULATED" in text_res.output
        assert "No model was called" in text_res.output

        bad_yaml = tmp_path / "bad.yaml"
        bad_yaml.write_text(
            "api_version: agent-forge.io/v1alpha1\nkind: AgentSystem\n"
            "metadata:\n  name: bad-spec\nentry_agent: missing\n"
            "agents:\n  - id: w1\n    role: worker\n",
            encoding="utf-8",
        )
        bad_res = runner.invoke(cli_main, ["system", "validate", str(bad_yaml)])
        assert bad_res.exit_code == 1


class TestSimulatedOutcomeHonesty:
    """A run is verified only when a real worker and a real check decide it."""

    @pytest.mark.asyncio
    async def test_real_worker_and_verifier_report_verified(self, tmp_path: Path) -> None:
        from agent_forge.orchestration.super_agent_dispatcher import (
            TicketVerificationResult,
            WorkerExecutionResult,
        )

        repo = _init_repo(tmp_path / "repo")
        spec = load_system_spec(_REPO_ROOT / "examples/systems/single-agent.yaml")

        async def _worker(ctx: Any) -> WorkerExecutionResult:
            (ctx.worktree_path / "out.txt").write_text("done\n", encoding="utf-8")
            return WorkerExecutionResult(success=True, summary="wrote out.txt")

        async def _verifier(*_args: Any) -> TicketVerificationResult:
            return TicketVerificationResult(passed=True, summary="ok", reason="verified")

        report = await simulate_system(
            spec,
            goal="Write out.txt",
            repo_path=repo,
            worker_fn=_worker,
            verifier_fn=_verifier,
        )
        assert report.simulated is False
        assert report.outcome == "verified"
        assert report.contract_passed is True
        assert report.verified_rate == 1.0
        assert all(step.outcome == "verified" for step in report.steps)

    @pytest.mark.asyncio
    async def test_real_worker_with_stub_verifier_stays_simulated(self, tmp_path: Path) -> None:
        from agent_forge.orchestration.super_agent_dispatcher import WorkerExecutionResult

        repo = _init_repo(tmp_path / "repo")
        spec = load_system_spec(_REPO_ROOT / "examples/systems/single-agent.yaml")
        spec.eval_contract.verify_command = ""

        async def _worker(ctx: Any) -> WorkerExecutionResult:
            (ctx.worktree_path / "out.txt").write_text("done\n", encoding="utf-8")
            return WorkerExecutionResult(success=True, summary="wrote out.txt")

        report = await simulate_system(
            spec, goal="Write out.txt", repo_path=repo, worker_fn=_worker
        )
        assert report.simulated is True
        assert report.contract_passed is False
        assert report.verified_rate == 0.0

    @pytest.mark.asyncio
    async def test_non_git_workspace_is_simulated(self, tmp_path: Path) -> None:
        spec = load_system_spec(_REPO_ROOT / "examples/systems/single-agent.yaml")
        report = await simulate_system(spec, goal="Anything", repo_path=tmp_path)
        assert report.simulated is True
        assert report.outcome == "simulated"
        assert report.to_dict()["steps"][0]["simulated"] is True
