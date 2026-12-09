"""Tasks whose result is output files, not a patch (#291)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge import Agent
from agent_forge.agent.contracts import resolve_completion_contract
from agent_forge.agent.persistence import save_run
from agent_forge.agent.verification import normalize_output_patterns
from agent_forge.config import ForgeConfig
from agent_forge.llm.base import LLMProvider, LLMResponse, TokenUsage, ToolCall
from tests.unit.test_otel import _FolderSandbox

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

CHECK = (
    "python3 -c \"import json; d=json.load(open('out/totals.json')); assert d=={'a': 3, 'b': 4}\""
)


class _Writer(LLMProvider):
    """Writes the given files with write_file, one turn, then stops."""

    def __init__(self, files: dict[str, str]) -> None:
        self.files = files
        self.turn = 0

    async def complete(self, messages: Any, tools: Any = None, config: Any = None) -> LLMResponse:
        self.turn += 1
        if self.turn == 1:
            calls = [
                ToolCall(id=f"w{i}", name="write_file", arguments={"path": p, "content": c})
                for i, (p, c) in enumerate(self.files.items())
            ]
            return LLMResponse(
                content="",
                tool_calls=calls,
                usage=TokenUsage(10, 5, 15),
                finish_reason="tool_calls",
            )
        return LLMResponse(
            content="Done.", tool_calls=[], usage=TokenUsage(10, 5, 15), finish_reason="stop"
        )

    async def stream(self, messages: Any, tools: Any = None, config: Any = None) -> Any:
        yield await self.complete(messages, tools, config)


def _agent(model: Callable[[], LLMProvider]) -> Agent:
    config = ForgeConfig()
    config.skills.enabled = False
    return Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        config=config,
        sandbox_factory=lambda _cfg: _FolderSandbox(),
        provider_factory=lambda _p, _k: model(),
        max_iterations=4,
    )


@pytest.fixture
def data_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A plain folder, not a Git repository: the inputs of a data task."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "sales.csv").write_text("name,amount\na,1\nb,4\na,2\n", encoding="utf-8")
    return folder


def test_non_git_run_verifies_its_outputs_independently(data_folder: Path) -> None:
    files = {
        "out/totals.json": json.dumps({"a": 3, "b": 4}),
        # The agent also tampers with an input; the verifier must not see it.
        "sales.csv": "name,amount\n",
    }
    result = _agent(lambda: _Writer(files)).run_sync(
        "Sum amounts per name into out/totals.json",
        repo=data_folder,
        verify_command=CHECK + " && grep -q 'b,4' sales.csv",
        outputs=["out/*.json"],
    )
    assert result.state == "completed", (result.error, result.run.verification)
    assert result.verified
    assert result.patch == ""
    assert json.loads(result.artifacts["out/totals.json"]) == {"a": 3, "b": 4}
    assert set(result.artifacts) == {"out/totals.json"}
    assert result.run.contract_evaluation is not None
    assert result.run.contract_evaluation.contract_id == "artifact-task-v1"
    # The folder itself is untouched, and the run directory keeps a copy.
    assert not (data_folder / "out").exists()
    saved = save_run(result.run, base_dir=data_folder.parent / "runs")
    assert json.loads((saved / "artifacts" / "out" / "totals.json").read_text()) == {"a": 3, "b": 4}


def test_missing_output_fails_verification(data_folder: Path) -> None:
    result = _agent(lambda: _Writer({"notes.txt": "hello"})).run_sync(
        "Write out/totals.json",
        repo=data_folder,
        verify_command=CHECK,
        outputs=["out/totals.json"],
    )
    assert result.state == "verification_failed"
    assert not result.verified
    verification = result.run.verification
    assert verification is not None
    assert verification.reason == "missing_artifacts"
    assert verification.exit_code is None
    assert result.artifacts == {}


def test_wrong_output_fails_the_check(data_folder: Path) -> None:
    result = _agent(lambda: _Writer({"out/totals.json": "{}"})).run_sync(
        "Sum amounts", repo=data_folder, verify_command=CHECK, outputs=["out/totals.json"]
    )
    assert result.state == "verification_failed"
    assert result.run.verification is not None
    assert result.run.verification.reason == "check_failed"


def test_outputs_need_a_verify_command(data_folder: Path) -> None:
    with pytest.raises(ValueError, match="verify_command"):
        _agent(lambda: _Writer({})).run_sync("x", repo=data_folder, outputs=["a.txt"])


@pytest.mark.parametrize("bad", ["/etc/passwd", "../x", "a/../../b", ".git/config", ""])
def test_output_paths_must_stay_in_the_workspace(bad: str) -> None:
    with pytest.raises(ValueError, match="Output path"):
        normalize_output_patterns([bad])


def test_auto_contract_follows_the_result_kind() -> None:
    artifacts = resolve_completion_contract(
        has_verifier=True, has_outputs=True, extension_contracts={}
    )
    patch = resolve_completion_contract(has_verifier=True, extension_contracts={})
    assert artifacts is not None and artifacts.id == "artifact-task-v1"
    assert patch is not None and patch.id == "coding-fix-v1"
