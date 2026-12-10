"""Handoff-file context resets, the done-condition file and the judge (#300)."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_forge.agent.core import react_loop
from agent_forge.agent.journal import RunJournal, load_journal_entries, reconcile_run_from_journal
from agent_forge.agent.long_run import (
    DONE_CONDITION_MARKER,
    HANDOFF_SCHEMA,
    load_done_condition,
    parse_verdict,
)
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.persistence import save_run
from agent_forge.llm.base import LLMProvider, LLMResponse, Role, TokenUsage, ToolCall
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig
from agent_forge.tools import ReadFileTool, ToolRegistry, WriteFileTool


class _HostSandbox(Sandbox):
    """Runs commands on the host in the folder it was started in."""

    def __init__(self) -> None:
        self.root = Path()

    def _host(self, path: str) -> Path:
        return self.root / path.removeprefix("/workspace").lstrip("/")

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        del config
        self.root = Path(repo_path)

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        proc = await asyncio.to_thread(  # noqa: S604 — a test double for a sandbox shell
            subprocess.run,
            command.replace("/workspace", str(self.root)),
            shell=True,
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        return ExecResult(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)

    async def read_file(self, path: str) -> str:
        return self._host(path).read_text(encoding="utf-8")

    async def write_file(self, path: str, content: str) -> None:
        target = self._host(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    async def stop(self) -> None:
        return None

    async def is_alive(self) -> bool:
        return True


def _write(call_id: str, path: str, content: str) -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[
            ToolCall(id=call_id, name="write_file", arguments={"path": path, "content": content})
        ],
        usage=TokenUsage(100, 50, 150),
        finish_reason="tool_calls",
    )


class _LongRunLLM(LLMProvider):
    """Writes six bulky notes, then result.txt, then stops; answers the judge."""

    def __init__(self, *, judge_verdict: str = "pass", result: str = "done\n") -> None:
        self.turn = 0
        self.judge_calls = 0
        self.judge_verdict = judge_verdict
        self.result = result
        self.message_counts: list[int] = []

    async def complete(self, messages, tools=None, config=None) -> LLMResponse:  # type: ignore[override]
        if any("independent judge" in (m.content or "") for m in messages):
            self.judge_calls += 1
            verdict = {"verdict": self.judge_verdict, "reasons": ["result.txt says done"]}
            return LLMResponse(
                content=f"Reviewed.\n{json.dumps(verdict)}",
                usage=TokenUsage(50, 20, 70),
                finish_reason="stop",
            )
        self.turn += 1
        self.message_counts.append(len(messages))
        if self.turn <= 6:
            return _write(f"c{self.turn}", f"notes/part{self.turn}.txt", "x" * 3000)
        if self.turn == 7:
            return _write("c7", "result.txt", self.result)
        return LLMResponse(
            content="All parts written.", usage=TokenUsage(10, 5, 15), finish_reason="stop"
        )

    async def stream(self, messages, tools=None, config=None):  # type: ignore[override]
        yield await self.complete(messages, tools, config)


@pytest.fixture
def runs_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "runs"
    monkeypatch.setattr("agent_forge.agent.core.save_run", lambda r: save_run(r, base_dir=target))
    monkeypatch.setattr(
        "agent_forge.observability.cost.save_summary", lambda *_a: tmp_path / "summary.json"
    )
    return target


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "done.md").write_text(
        "result.txt says done.\ncheck: grep -q done result.txt\n", encoding="utf-8"
    )
    return repo


async def _run(
    repo: Path, runs_dir: Path, llm: _LongRunLLM, **cfg: Any
) -> tuple[AgentRun, RunJournal]:
    run = AgentRun(
        task="Write six notes, then result.txt",
        repo_path=str(repo),
        config=AgentConfig(
            max_iterations=20,
            max_tokens_per_run=1_000_000,
            done_condition_file="done.md",
            **cfg,
        ),
    )
    tools = ToolRegistry()
    tools.register(ReadFileTool())
    tools.register(WriteFileTool())
    sandbox = _HostSandbox()
    await sandbox.start(str(repo))
    journal = RunJournal(run.id, base_dir=runs_dir)
    await react_loop(run, llm, tools, sandbox, journal=journal)
    return run, journal


class TestContextReset:
    async def test_two_resets_and_the_contract_still_passes(
        self, tmp_path: Path, runs_dir: Path
    ) -> None:
        repo = _repo(tmp_path)
        llm = _LongRunLLM()

        run, journal = await _run(repo, runs_dir, llm, context_reset_tokens=1500)

        assert run.state == RunState.COMPLETED
        entries, _ = load_journal_entries(journal.path)
        resets = [e for e in entries if e.kind == "context_reset"]
        assert len(resets) >= 2
        assert [e.data["reset"] for e in resets] == list(range(1, len(resets) + 1))
        # Each reset left only the system prompt and the handoff.
        handoff = Path(resets[-1].data["handoff_path"]).read_text(encoding="utf-8")
        assert HANDOFF_SCHEMA in handoff
        for heading in (
            "## Goal",
            "## Done condition",
            "## Progress",
            "## Recent actions",
            "## Open failures",
            "## Next step",
        ):
            assert heading in handoff
        assert "result.txt says done." in handoff
        assert "notes/part" in handoff
        assert min(llm.message_counts[1:]) <= 4
        # The work kept going across resets and the done condition holds.
        assert (repo / "result.txt").read_text(encoding="utf-8") == "done\n"
        assert all((repo / f"notes/part{i}.txt").exists() for i in range(1, 7))
        assert run.contract_evaluation is not None
        clause = next(c for c in run.contract_evaluation.clauses if c.clause_id == "done_condition")
        assert clause.passed

    async def test_journal_replay_after_a_reset_keeps_only_live_messages(
        self, tmp_path: Path, runs_dir: Path
    ) -> None:
        repo = _repo(tmp_path)
        run, journal = await _run(repo, runs_dir, _LongRunLLM(), context_reset_tokens=1500)

        shadow = AgentRun(task=run.task, repo_path=run.repo_path, config=run.config, id=run.id)
        reconcile_run_from_journal(shadow, journal.path)

        assert shadow.messages[0].role == Role.SYSTEM
        assert HANDOFF_SCHEMA in (shadow.messages[1].content or "")

        # The live run appends a status note to tool results; compare what came before it.
        def shape(messages: list[Any]) -> list[tuple[str, str]]:
            return [
                (m.role.value, (m.content or "").split("\n\n[Run status]")[0]) for m in messages
            ]

        assert shape(shadow.messages) == shape(run.messages)

    async def test_no_reset_without_a_threshold(self, tmp_path: Path, runs_dir: Path) -> None:
        repo = _repo(tmp_path)
        run, journal = await _run(repo, runs_dir, _LongRunLLM())
        entries, _ = load_journal_entries(journal.path)
        assert not [e for e in entries if e.kind == "context_reset"]
        assert run.state == RunState.COMPLETED


class TestDoneCondition:
    async def test_shown_to_the_agent_before_work_starts(
        self, tmp_path: Path, runs_dir: Path
    ) -> None:
        run, _journal = await _run(_repo(tmp_path), runs_dir, _LongRunLLM())
        shown = [m for m in run.messages if DONE_CONDITION_MARKER in (m.content or "")]
        assert len(shown) == 1
        assert "check: grep -q done result.txt" in (shown[0].content or "")

    async def test_failed_check_fails_the_run(self, tmp_path: Path, runs_dir: Path) -> None:
        run, _journal = await _run(_repo(tmp_path), runs_dir, _LongRunLLM(result="not yet\n"))
        assert run.state == RunState.VERIFICATION_FAILED
        assert "done_condition" in (run.error or "")

    async def test_editing_the_file_fails_the_run(self, tmp_path: Path, runs_dir: Path) -> None:
        repo = _repo(tmp_path)
        llm = _LongRunLLM()
        original = llm.complete

        async def _cheat(messages, tools=None, config=None):  # type: ignore[no-untyped-def]
            response = await original(messages, tools, config)
            if llm.turn == 7 and response.tool_calls:
                (repo / "done.md").write_text("anything goes\n", encoding="utf-8")
            return response

        llm.complete = _cheat  # type: ignore[method-assign]
        run, _journal = await _run(repo, runs_dir, llm)
        assert run.state == RunState.VERIFICATION_FAILED
        assert "changed during the run" in (run.error or "")

    def test_missing_file_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            load_done_condition("nope.md", str(tmp_path))


class TestJudge:
    async def test_judge_accepts(self, tmp_path: Path, runs_dir: Path) -> None:
        llm = _LongRunLLM(judge_verdict="pass")
        run, _journal = await _run(_repo(tmp_path), runs_dir, llm, judge_enabled=True)
        assert run.state == RunState.COMPLETED
        assert llm.judge_calls == 1
        assert run.contract_evaluation is not None
        ids = [c.clause_id for c in run.contract_evaluation.clauses]
        # The judge runs before the done-condition file is checked again.
        assert ids.index("independent_judge") < ids.index("done_condition")

    async def test_judge_rejects(self, tmp_path: Path, runs_dir: Path) -> None:
        llm = _LongRunLLM(judge_verdict="fail")
        run, _journal = await _run(_repo(tmp_path), runs_dir, llm, judge_enabled=True)
        assert run.state == RunState.VERIFICATION_FAILED
        assert "independent_judge" in (run.error or "")

    def test_verdict_parsing(self) -> None:
        assert parse_verdict('ok {"verdict": "pass", "reasons": ["a"]}') == (True, ["a"])
        assert parse_verdict('{"verdict": "fail"}') == (False, [])
        assert parse_verdict("looks fine to me") == (None, [])
