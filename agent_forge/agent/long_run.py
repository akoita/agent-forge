"""Long runs: handoff-file context resets, a done-condition file and an independent judge.

A run that outlasts one context window loses detail each time it is compacted.
Three opt-in pieces keep such a run on track (#300, ADR-049):

- **Context reset.** When the conversation passes
  ``AgentConfig.context_reset_tokens``, the harness writes a structured handoff
  file (goal, done condition, progress, open failures, next step) beside the run
  journal, and the next turn starts from a fresh context holding only the system
  prompt and that file. The reset is journaled.
- **Done-condition file.** ``AgentConfig.done_condition_file`` names a file
  written before the run starts. Its text is shown to the agent, its hash is
  recorded, and the completion contract checks that it is unchanged and, when it
  declares ``check: <command>``, that the command passes in the sandbox.
- **Judge.** With ``AgentConfig.judge_enabled``, a separate run with read-only
  tools reviews the change against the goal and done condition before the run
  may complete. The judge cannot edit files, so it cannot touch tests or the
  done-condition file.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.agent.context import estimate_messages_tokens
from agent_forge.agent.contracts import ClauseResult, CompletionContract, ContractClause
from agent_forge.agent.loop_journal import _record_message
from agent_forge.llm.base import Message, Role

if TYPE_CHECKING:
    from agent_forge.agent.context import ContextEngine
    from agent_forge.agent.contracts import ContractContext
    from agent_forge.agent.journal import RunJournal
    from agent_forge.agent.models import AgentRun
    from agent_forge.llm.base import LLMProvider
    from agent_forge.sandbox.base import Sandbox
    from agent_forge.tools.base import ToolRegistry

HANDOFF_SCHEMA = "handoff-v1"
DONE_CONDITION_MARKER = "[Done condition]"
_CHECK_LINE_RE = re.compile(r"^\s*check:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)
_MAX_NOTE_CHARS = 1500
_RECENT_ACTIONS = 8
_MAX_ARG_CHARS = 120

_JUDGE_PROMPT = """You are an independent judge. Another agent says it finished the task below.
Decide whether the change in the repository really meets the goal and the done
condition. You can read files but cannot change anything. Read the changed files
and the tests that cover them before you decide.

Goal:
{goal}

Done condition:
{done_condition}

Changed files (git status):
{status}

Diff (may be truncated):
{diff}

End with one JSON object and nothing after it:
{{"verdict": "pass" or "fail", "reasons": ["short reason", ...]}}"""


@dataclass(frozen=True)
class DoneCondition:
    """A done-condition file fixed before the run started.

    Attributes:
        path: Absolute path of the file.
        text: Its content when the run started.
        sha256: Hash of that content; a changed file fails the contract.
        check_command: Command from a ``check:`` line, run in the sandbox.
    """

    path: Path
    text: str
    sha256: str
    check_command: str = ""


def load_done_condition(path: str, repo_path: str) -> DoneCondition:
    """Read the done-condition file at *path*, relative to *repo_path* when not absolute.

    Raises:
        FileNotFoundError: The file does not exist.
    """
    resolved = Path(path)
    if not resolved.is_absolute():
        resolved = Path(repo_path) / resolved
    text = resolved.read_text(encoding="utf-8")
    match = _CHECK_LINE_RE.search(text)
    return DoneCondition(
        path=resolved.resolve(),
        text=text.strip(),
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        check_command=match.group(1) if match else "",
    )


@dataclass
class LongRunState:
    """Per-run state for resets, the done condition and the judge."""

    done_condition: DoneCondition | None = None
    resets: int = 0
    handoff_paths: list[str] = field(default_factory=list)
    judge: JudgeClause | None = None


_STATES: dict[str, LongRunState] = {}


def state_for(run_id: str) -> LongRunState | None:
    """Return the long-run state of a run in progress, if it has one."""
    return _STATES.get(run_id)


def start_long_run(
    run: AgentRun,
    journal: RunJournal,
    *,
    llm: LLMProvider,
    tools: ToolRegistry,
    sandbox: Sandbox,
) -> LongRunState | None:
    """Set up resets, the done condition and the judge for *run*, as its config asks.

    Shows the done condition to the agent once, as a user message, unless a
    resumed run already has it.

    Raises:
        FileNotFoundError: ``done_condition_file`` is set but the file is missing.
    """
    cfg = run.config
    if not (cfg.done_condition_file or cfg.context_reset_tokens or cfg.judge_enabled):
        return None
    state = LongRunState()
    if cfg.done_condition_file:
        state.done_condition = load_done_condition(cfg.done_condition_file, run.repo_path)
        if not any(DONE_CONDITION_MARKER in (m.content or "") for m in run.messages):
            _record_message(
                run,
                Message(
                    role=Role.USER,
                    content=(
                        f"{DONE_CONDITION_MARKER} The run is done only when this holds. "
                        "The file is fixed: do not edit it.\n\n" + state.done_condition.text
                    ),
                ),
                journal,
            )
    if cfg.judge_enabled:
        from agent_forge.agent.subagent import build_read_only_registry

        state.judge = JudgeClause(
            llm=llm,
            tools=build_read_only_registry(tools),
            sandbox=sandbox,
            model=cfg.judge_model or cfg.model,
            max_iterations=cfg.judge_max_iterations,
            done_condition=state.done_condition,
        )
    _STATES[run.id] = state
    return state


def finish_long_run(run: AgentRun) -> None:
    """Forget the run's long-run state."""
    _STATES.pop(run.id, None)


def extend_contract(
    contract: CompletionContract | None, run: AgentRun
) -> CompletionContract | None:
    """Add the judge and done-condition clauses to *contract* for a long run.

    The judge goes before the done-condition clause, so the file is checked
    again after the judge ran.
    """
    state = _STATES.get(run.id)
    if state is None:
        return contract
    extra: list[ContractClause] = []
    if state.judge is not None:
        extra.append(state.judge)
    if state.done_condition is not None:
        extra.append(DoneConditionClause(state.done_condition))
    if not extra:
        return contract
    if contract is None:
        return CompletionContract(id="long-run", clauses=tuple(extra))
    return replace(contract, clauses=(*contract.clauses, *extra))


# ---------------------------------------------------------------------------
# Context reset
# ---------------------------------------------------------------------------


def _last_assistant_text(run: AgentRun) -> str:
    for msg in reversed(run.messages):
        if msg.role == Role.ASSISTANT and msg.content:
            return msg.content.strip()
    return ""


def _recent_actions(run: AgentRun, limit: int = _RECENT_ACTIONS) -> list[str]:
    lines: list[str] = []
    for inv in run.tool_invocations[-limit:]:
        arg = next(
            (
                str(inv.arguments[key])
                for key in ("command", "path", "file_path", "pattern", "query")
                if key in inv.arguments
            ),
            "",
        )
        arg = " ".join(arg.split())[:_MAX_ARG_CHARS]
        lines.append(f"- {inv.tool_name} {arg}".rstrip())
    return lines


def build_handoff(run: AgentRun, engine: ContextEngine | None, state: LongRunState) -> str:
    """Return the handoff document a fresh context starts from."""
    ws = engine.working_set if engine is not None else None
    modified = list(ws.modified_files) if ws is not None else []
    if not modified:
        for inv in run.tool_invocations:
            path = inv.arguments.get("path") or inv.arguments.get("file_path")
            is_write = inv.tool_name in {"write_file", "edit_file"}
            if is_write and isinstance(path, str) and path not in modified:
                modified.append(path)
    failures = [
        f"- {f.tool_name} {f.target}: {f.summary}" for f in (ws.active_failures if ws else [])
    ]
    verification = ws.last_verification if ws is not None else None
    done = state.done_condition.text if state.done_condition else "(none declared)"
    last = _last_assistant_text(run)[:_MAX_NOTE_CHARS] or "(no notes yet)"
    lines = [
        f"<!-- {HANDOFF_SCHEMA} run={run.id} reset={state.resets + 1} "
        f"iteration={run.iterations} -->",
        "# Handoff",
        "",
        "Your context was reset to save space. This file is everything you know about",
        "the work so far. Continue from the next step; do not start over.",
        "",
        "## Goal",
        run.task.strip(),
        "",
        "## Done condition",
        done,
        "",
        "## Progress",
        f"- Steps taken: {run.iterations}",
        "- Files changed: " + (", ".join(modified) if modified else "none yet"),
    ]
    if verification is not None:
        lines.append(
            f"- Last check: `{verification.command}` exited {verification.exit_code}"
            f" ({verification.summary})"
        )
    lines += [
        "",
        "## Recent actions",
        *(_recent_actions(run) or ["none yet"]),
        "",
        "## Open failures",
        *(failures or ["none"]),
        "",
        "## Next step",
        "Continue after the recent actions above. Your last note was:",
        last,
    ]
    return "\n".join(lines) + "\n"


def maybe_reset_context(
    run: AgentRun,
    engine: ContextEngine | None,
    journal: RunJournal,
) -> bool:
    """Reset the context from a handoff file when the conversation is over the threshold.

    The reset happens between turns, so no tool call is left without its result.
    The system prompt stays; every other message is replaced by the handoff.

    Returns:
        True when the context was reset this turn.
    """
    threshold = run.config.context_reset_tokens
    state = _STATES.get(run.id)
    if state is None or threshold <= 0 or len(run.messages) < 3:
        return False
    before = estimate_messages_tokens(run.messages)
    if before <= threshold:
        return False
    handoff = build_handoff(run, engine, state)
    state.resets += 1
    target = journal.path.parent / f"handoff-{state.resets}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(handoff, encoding="utf-8")
    state.handoff_paths.append(str(target))
    system = [m for m in run.messages[:1] if m.role == Role.SYSTEM]
    dropped = len(run.messages) - len(system)
    run.messages[:] = system
    if engine is not None:
        engine.reset_for_handoff()
    journal.append(
        "context_reset",
        {
            "schema": HANDOFF_SCHEMA,
            "reset": state.resets,
            "handoff_path": str(target),
            "tokens_before": before,
            "messages_dropped": dropped,
            "threshold_tokens": threshold,
        },
        iteration=run.iterations,
    )
    _record_message(run, Message(role=Role.USER, content=handoff), journal)
    return True


# ---------------------------------------------------------------------------
# Contract clauses
# ---------------------------------------------------------------------------


class DoneConditionClause(ContractClause):
    """The done-condition file is unchanged and its ``check:`` command passes."""

    def __init__(self, condition: DoneCondition) -> None:
        self._condition = condition

    @property
    def clause_id(self) -> str:
        """Stable clause identifier."""
        return "done_condition"

    @property
    def description(self) -> str:
        """What the clause requires."""
        return "The done-condition file is unchanged and its check passes."

    def _fail(self, detail: str, code: str) -> ClauseResult:
        return ClauseResult(
            clause_id=self.clause_id,
            description=self.description,
            passed=False,
            detail=detail,
            error_code=code,
        )

    async def evaluate(self, context: ContractContext) -> ClauseResult:
        """Check the file's hash, then run its check command in the sandbox."""
        cond = self._condition
        try:
            current = cond.path.read_text(encoding="utf-8")
        except OSError:
            return self._fail(f"{cond.path.name} was removed during the run.", "done_missing")
        if hashlib.sha256(current.encode("utf-8")).hexdigest() != cond.sha256:
            return self._fail(
                f"{cond.path.name} changed during the run; it must stay as written.",
                "done_changed",
            )
        if cond.check_command:
            if context.sandbox is None:
                return self._fail("No sandbox to run the done-condition check.", "done_no_sandbox")
            result = await context.sandbox.exec(cond.check_command, timeout_seconds=600)
            if result.exit_code != 0:
                tail = (result.stdout + result.stderr).strip()[-800:]
                return self._fail(
                    f"Done-condition check `{cond.check_command}` exited "
                    f"{result.exit_code}.\n{tail}",
                    "done_check_failed",
                )
        return ClauseResult(
            clause_id=self.clause_id,
            description=self.description,
            passed=True,
            detail=f"`{cond.check_command}` passed" if cond.check_command else "unchanged",
        )


def parse_verdict(text: str) -> tuple[bool | None, list[str]]:
    """Return ``(passed, reasons)`` from a judge's answer; ``None`` when it gave no verdict."""
    matches = list(_JSON_OBJECT_RE.finditer(text))
    for match in reversed(matches):
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("verdict") in {"pass", "fail"}:
            reasons = [str(r) for r in data.get("reasons") or [] if str(r).strip()]
            return data["verdict"] == "pass", reasons
    return None, []


class JudgeClause(ContractClause):
    """A separate read-only run reviews the change before the run may complete."""

    def __init__(
        self,
        *,
        llm: LLMProvider,
        tools: ToolRegistry,
        sandbox: Sandbox,
        model: str,
        max_iterations: int = 8,
        done_condition: DoneCondition | None = None,
    ) -> None:
        self._llm = llm
        self._tools = tools
        self._sandbox = sandbox
        self._model = model
        self._max_iterations = max_iterations
        self._done = done_condition
        self.verdicts: list[dict[str, Any]] = []

    @property
    def clause_id(self) -> str:
        """Stable clause identifier."""
        return "independent_judge"

    @property
    def description(self) -> str:
        """What the clause requires."""
        return "An independent read-only judge accepts the change."

    async def _git(self, command: str) -> str:
        result = await self._sandbox.exec(command, timeout_seconds=60)
        return result.stdout if result.exit_code == 0 else ""

    async def evaluate(self, context: ContractContext) -> ClauseResult:
        """Run the judge in a fresh context and read its verdict."""
        from agent_forge.agent.core import react_loop
        from agent_forge.agent.journal import RunJournal
        from agent_forge.agent.models import AgentConfig, AgentRun

        run = context.run
        status = await self._git("git status --short")
        diff = (await self._git("git diff HEAD"))[:12_000]
        prompt = _JUDGE_PROMPT.format(
            goal=run.task.strip(),
            done_condition=self._done.text if self._done else "(none declared)",
            status=status.strip() or "(no changes)",
            diff=diff.strip() or "(no diff)",
        )
        judge_cfg = AgentConfig(
            model=self._model,
            provider=run.config.provider,
            max_iterations=self._max_iterations,
            max_tokens_per_run=run.config.max_tokens_per_run,
            approval_mode="deny",
            base_url=run.config.base_url,
        )
        judge_run = AgentRun(task=prompt, repo_path=run.repo_path, config=judge_cfg)
        judge_run.id = f"{run.id}-judge-{len(self.verdicts) + 1}"
        journal_dir = Path(context.extra.get("journal_dir") or Path.cwd())
        await react_loop(
            judge_run,
            self._llm,
            self._tools,
            self._sandbox,
            emit_lifecycle=False,
            journal=RunJournal(judge_run.id, path=journal_dir / f"{judge_run.id}.jsonl"),
            raise_on_cancel=True,
        )
        run.total_tokens = run.total_tokens + judge_run.total_tokens
        answer = _last_assistant_text(judge_run)
        passed, reasons = parse_verdict(answer)
        self.verdicts.append(
            {
                "run_id": judge_run.id,
                "verdict": "pass" if passed else "fail" if passed is False else "none",
                "reasons": reasons,
                "tokens": judge_run.total_tokens.total_tokens,
            }
        )
        if passed is None:
            detail = "The judge gave no verdict, so the change is not accepted."
        else:
            detail = "; ".join(reasons) or ("accepted" if passed else "rejected")
        return ClauseResult(
            clause_id=self.clause_id,
            description=self.description,
            passed=bool(passed),
            detail=detail,
            error_code=None if passed else "judge_rejected",
        )


__all__ = [
    "DONE_CONDITION_MARKER",
    "HANDOFF_SCHEMA",
    "DoneCondition",
    "DoneConditionClause",
    "JudgeClause",
    "LongRunState",
    "build_handoff",
    "extend_contract",
    "finish_long_run",
    "load_done_condition",
    "maybe_reset_context",
    "parse_verdict",
    "start_long_run",
    "state_for",
]
