"""LLM ticket planner for the Super-Agent router, with the heuristic split as fallback.

The router asks a planner to split one project input into :class:`TicketDraft`
items. :class:`LLMTicketPlanner` asks a chat model for a JSON plan, validates it
against the draft schema and falls back to :func:`heuristic_repartition` when the
call fails or the answer is invalid. Each call leaves a :class:`PlannerRecord`
(request, raw response, drafts, usage, cost) that the router journals on the
project input, so routing can be replayed with :func:`replay_planner`.
"""

from __future__ import annotations

import copy
import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agent_forge.agent.frozen_spec import describe_spec
from agent_forge.llm.base import LLMConfig, Message, Role
from agent_forge.observability.cost import lookup_model_pricing
from agent_forge.orchestration.super_agent import (
    _ANSWER_KINDS,
    _DESTRUCTIVE_KEYWORDS,
    ProjectContextSnapshot,
    ProjectInput,
    RiskLevel,
    TicketBudget,
    TicketDraft,
    TicketKind,
    TicketPlannerFn,
    heuristic_repartition,
)
from agent_forge.orchestration.super_agent_work import CHECK_COMMAND_KEY
from agent_forge.orchestration.super_spec import SPEC_KEY, input_spec, planned_checks
from agent_forge.token_budget import DEFAULT_TICKET_STEPS, DEFAULT_TICKET_TOKENS

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_forge.agent.frozen_spec import FrozenSpec
    from agent_forge.config import ForgeConfig
    from agent_forge.llm.base import LLMProvider
    from agent_forge.orchestration.super_agent import TicketLedger

PLANNER_METADATA_KEY = "planner"
"""Key under :attr:`ProjectInput.metadata` that holds the journaled planner record."""

_MAX_PROMPT_FILES = 200
_MAX_PROMPT_MEMORIES = 5
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)

_SYSTEM_PROMPT = """You plan coding work for a team of isolated worker agents.
Split the user's request into tickets. Each ticket runs in its own git worktree
and is verified on its own before it merges.

Rules:
- Use ONE ticket when the work is small or its parts touch the same code.
  Split only into parts that can be done and checked independently.
- A ticket that needs another ticket's result lists that ticket's index
  (0-based, always an earlier ticket) in depends_on.
- scope_globs are repository-relative paths or globs the ticket may change,
  such as "src/app.py" or "tests/**". Use ["**"] when you cannot tell.
- kind is one of: implement, fix, test, research, review, investigate.
  research and review only read; they never change files.
- risk is low, medium or high. Set requires_external_action to true for anything
  that pushes, deploys, deletes data or acts outside the repository.
- goal is a complete instruction for a worker who has not seen the request.
- check_command is a shell command that checks only this ticket's own change,
  such as the tests of its own scope ("pytest tests/test_app.py"). Each ticket
  is checked before the others merge, so the folder's whole check would fail
  on the tests other tickets still have to fix. When you split work that
  changes files, give every such ticket a check_command. Leave it out when
  you cannot name one, and use one ticket instead.

Answer with JSON only, no prose. Use "" for check_command when there is none:
{"tickets": [{"title": "...", "goal": "...", "kind": "implement",
"depends_on": [], "scope_globs": ["**"], "check_command": "...",
"risk": "medium", "requires_external_action": false}]}"""

_SPEC_RULES = """

A person approved a spec for this request, given below. Plan only what its goal
needs, and give no ticket work that its non-goals rule out. Add "spec_checks" to
each ticket: the ids of the acceptance checks that this ticket's change makes
pass. A check that needs several tickets goes to one that depends on all of
them. Do not list a check that a person does by hand. When you cannot tell which
ticket makes a check pass, use one ticket. Never plan an edit to a frozen file."""

_PLANNER_KINDS = ["implement", "fix", "test", "research", "review", "investigate"]

PLANNER_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "tickets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "goal": {"type": "string"},
                    "kind": {"type": "string", "enum": _PLANNER_KINDS},
                    "depends_on": {"type": "array", "items": {"type": "integer"}},
                    "scope_globs": {"type": "array", "items": {"type": "string"}},
                    "check_command": {"type": "string"},
                    "risk": {"type": "string", "enum": ["low", "medium", "high"]},
                    "requires_external_action": {"type": "boolean"},
                },
                "required": [
                    "title",
                    "goal",
                    "kind",
                    "depends_on",
                    "scope_globs",
                    "check_command",
                    "risk",
                    "requires_external_action",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["tickets"],
    "additionalProperties": False,
}
"""JSON schema of the plan, sent as the request's structured-output format.

Providers that support structured outputs return JSON that matches it; the
parser still validates every answer, so a provider without the feature works too.
"""


def planner_response_schema(spec: FrozenSpec | None) -> dict[str, Any]:
    """Return the plan's JSON schema; with *spec*, each ticket also names its checks."""
    if spec is None:
        return PLANNER_RESPONSE_SCHEMA
    schema = copy.deepcopy(PLANNER_RESPONSE_SCHEMA)
    ticket = schema["properties"]["tickets"]["items"]
    ids = [check.id for check in spec.commands]
    ticket["properties"]["spec_checks"] = {
        "type": "array",
        "items": {"type": "string", "enum": ids},
    }
    ticket["required"].append("spec_checks")
    return schema


SPLIT_MERGED_KEY = "split_merged"
"""Planner record key set when a split was planned as one ticket instead."""


class PlannerOutputError(ValueError):
    """The model's plan is not valid JSON or does not match the ticket schema."""


@dataclass
class PlannerRecord:
    """What one planning call asked, answered and cost, for the ledger journal.

    Attributes:
        planner: ``llm`` when the model's plan was used, else ``heuristic``.
        model: Model asked, empty for the heuristic.
        request: Messages sent to the model, as ``{"role", "content"}`` dicts.
        response: The model's raw answer text.
        drafts: The drafts the router received, as JSON dicts.
        prompt_tokens: Input tokens the planning call used.
        completion_tokens: Output tokens the planning call used.
        cost_usd: What the planning call cost, when the model has known pricing.
        latency_ms: How long the planning call took.
        fallback_reason: Why the heuristic answered instead of the model.
    """

    planner: str
    model: str = ""
    request: list[dict[str, str]] = field(default_factory=list)
    response: str = ""
    drafts: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    fallback_reason: str = ""

    @property
    def total_tokens(self) -> int:
        """Tokens the planning call used in total."""
        return self.prompt_tokens + self.completion_tokens

    def to_dict(self) -> dict[str, Any]:
        """Return the record as JSON-safe data, with ``total_tokens`` included."""
        data = asdict(self)
        data["total_tokens"] = self.total_tokens
        data["cost_usd"] = round(self.cost_usd, 6)
        return data


def _context_text(context: ProjectContextSnapshot) -> str:
    files = list(context.files[:_MAX_PROMPT_FILES])
    more = len(context.files) - len(files)
    listing = "\n".join(files) if files else "(no files)"
    if more > 0:
        listing += f"\n... and {more} more files"
    parts = [f"Repository files:\n{listing}"]
    memories = [entry.text for entry in context.memory_entries[-_MAX_PROMPT_MEMORIES:]]
    if memories:
        parts.append("Project memory:\n" + "\n".join(f"- {text}" for text in memories))
    return "\n\n".join(parts)


def build_planner_messages(
    project_input: ProjectInput,
    context: ProjectContextSnapshot,
    max_tickets: int,
    *,
    verify_command: str = "",
) -> list[Message]:
    """Return the system and user messages the planner sends for *project_input*.

    *verify_command* is the folder's whole check, named so the model can pick
    each ticket's own part of it. An approved spec on *project_input* is given
    in full.
    """
    spec = input_spec(project_input.metadata)
    check = (
        f"The folder's whole check is `{verify_command.strip()}`. It runs once more "
        "after every ticket has merged.\n\n"
        if verify_command.strip()
        else ""
    )
    user = (
        f"Request:\n{project_input.raw_text}{describe_spec(spec)}\n\n"
        f"{_context_text(context)}\n\n"
        f"{check}Use at most {max_tickets} tickets."
    )
    return [
        Message(role=Role.SYSTEM, content=_SYSTEM_PROMPT + (_SPEC_RULES if spec else "")),
        Message(role=Role.USER, content=user),
    ]


def _mentions_external_action(text: str) -> bool:
    lower = text.lower()
    return any(marker in lower for marker in _DESTRUCTIVE_KEYWORDS)


def _string_list(value: Any, name: str, idx: int) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise PlannerOutputError(f"ticket {idx}: {name} must be a list of strings")
    return [item.strip() for item in value if item.strip()]


def _check_command(value: Any, idx: int) -> str:
    if value is not None and not isinstance(value, str):
        raise PlannerOutputError(f"ticket {idx}: check_command must be a string")
    return (value or "").strip()


def _spec_checks(value: Any, spec: FrozenSpec | None, idx: int) -> dict[str, Any]:
    """Return the ticket metadata for the spec checks the model gave a ticket."""
    if spec is None:
        return {}
    checks = _string_list(value, "spec_checks", idx)
    unknown = sorted(set(checks) - {check.id for check in spec.commands})
    if unknown:
        raise PlannerOutputError(f"ticket {idx}: the spec has no command check {unknown[0]!r}")
    return {SPEC_KEY: {"checks": list(dict.fromkeys(checks))}} if checks else {}


def parse_planner_output(
    text: str,
    *,
    max_tickets: int,
    spec: FrozenSpec | None = None,
    default_max_iterations: int = DEFAULT_TICKET_STEPS,
    default_max_tokens: int = DEFAULT_TICKET_TOKENS,
) -> list[TicketDraft]:
    """Validate a model's JSON plan and turn it into ticket drafts.

    The model cannot clear the external-action flag: a ticket whose text names a
    destructive action is flagged even when the model says otherwise.

    Raises:
        PlannerOutputError: The text has no JSON object, the object has no
            tickets, there are more than *max_tickets*, or a ticket breaks the
            schema (unknown kind or risk, a dependency on itself or a later ticket,
            a check that *spec* does not have).
    """
    cleaned = _FENCE_RE.sub("", text.strip())
    match = _JSON_OBJECT_RE.search(cleaned)
    if match is None:
        raise PlannerOutputError("the answer has no JSON object")
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise PlannerOutputError(f"the answer is not valid JSON: {exc.msg}") from exc
    raw_tickets = data.get("tickets") if isinstance(data, dict) else None
    if not isinstance(raw_tickets, list) or not raw_tickets:
        raise PlannerOutputError("the answer has no tickets")
    if len(raw_tickets) > max_tickets:
        raise PlannerOutputError(f"the plan has {len(raw_tickets)} tickets, over {max_tickets}")
    drafts: list[TicketDraft] = []
    for idx, raw in enumerate(raw_tickets):
        if not isinstance(raw, dict):
            raise PlannerOutputError(f"ticket {idx} is not an object")
        deps = raw.get("depends_on") or []
        if not isinstance(deps, list) or not all(isinstance(d, int) for d in deps):
            raise PlannerOutputError(f"ticket {idx}: depends_on must be a list of indices")
        if any(d < 0 or d >= idx for d in deps):
            raise PlannerOutputError(f"ticket {idx}: depends_on may name only earlier tickets")
        title = str(raw.get("title") or "").strip()[:120]
        goal = str(raw.get("goal") or "").strip()
        check = _check_command(raw.get("check_command"), idx)
        external = bool(raw.get("requires_external_action")) or _mentions_external_action(
            f"{title}\n{goal}"
        )
        try:
            drafts.append(
                TicketDraft(
                    title=title,
                    goal=goal,
                    kind=TicketKind(str(raw.get("kind") or "implement").lower()),
                    depends_on_indices=sorted(set(deps)),
                    scope_globs=_string_list(raw.get("scope_globs"), "scope_globs", idx) or ["**"],
                    risk_level=RiskLevel.HIGH
                    if external
                    else RiskLevel(str(raw.get("risk") or "medium").lower()),
                    requires_external_action=external,
                    budget=TicketBudget(
                        max_iterations=default_max_iterations, max_tokens=default_max_tokens
                    ),
                    metadata={
                        **({CHECK_COMMAND_KEY: check} if check else {}),
                        **_spec_checks(raw.get("spec_checks"), spec, idx),
                    },
                )
            )
        except (ValueError, ValidationError) as exc:
            raise PlannerOutputError(f"ticket {idx}: {exc}") from exc
    return drafts


def draft_ancestors(drafts: Sequence[TicketDraft]) -> list[set[int]]:
    """Return, for each draft, the indices of the drafts that must merge before it."""
    found: list[set[int]] = []
    for draft in drafts:
        seen: set[int] = set()
        for dep in draft.depends_on_indices:
            if 0 <= dep < len(found):
                seen |= {dep} | found[dep]
        found.append(seen)
    return found


def split_needs_one_ticket(drafts: Sequence[TicketDraft]) -> bool:
    """Whether a split would check a ticket against work that has not merged yet.

    A ticket that changes files and has no ``check_command`` and no check of an
    approved spec is checked with the folder's whole check, or the whole spec.
    That passes only once every other ticket that changes files has merged, so
    each of them must come before it in ``depends_on``. When one does not, no
    order lets the split pass.
    """
    changing = [i for i, d in enumerate(drafts) if d.kind not in _ANSWER_KINDS]
    if len(changing) < 2:
        return False
    ancestors = draft_ancestors(drafts)
    return any(
        not str(drafts[i].metadata.get(CHECK_COMMAND_KEY) or "").strip()
        and not planned_checks(drafts[i])
        and not set(changing) - {i} <= ancestors[i]
        for i in changing
    )


_RISK_ORDER = (RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.HIGH)


def merge_drafts(drafts: Sequence[TicketDraft]) -> TicketDraft:
    """Return one ticket that does every draft's work, checked with the folder's check."""
    if len(drafts) == 1:
        return drafts[0]
    changing = [d for d in drafts if d.kind not in _ANSWER_KINDS]
    kinds = {d.kind for d in changing}
    kind = next(iter(kinds)) if len(kinds) == 1 else TicketKind.IMPLEMENT
    scopes: list[str] = []
    for draft in drafts:
        for glob in draft.scope_globs or ["**"]:
            if glob not in scopes:
                scopes.append(glob)
    steps = "\n\n".join(f"{n}. {d.title}\n{d.goal}" for n, d in enumerate(drafts, start=1))
    return TicketDraft(
        title="; ".join(d.title for d in drafts)[:120],
        goal=(
            "Do all of these parts in one change. The folder's whole check must pass "
            f"once they are all done.\n\n{steps}"
        ),
        kind=kind,
        scope_globs=["**"] if "**" in scopes else scopes,
        risk_level=max((d.risk_level for d in drafts), key=_RISK_ORDER.index),
        requires_external_action=any(d.requires_external_action for d in drafts),
        budget=TicketBudget(
            max_iterations=sum(d.budget.max_iterations for d in drafts),
            max_tokens=sum(d.budget.max_tokens for d in drafts),
        ),
    )


def _llm_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    pricing = lookup_model_pricing(model)
    if pricing is None:
        return 0.0
    return float(
        prompt_tokens * pricing["input_cost_per_token"]
        + completion_tokens * pricing["output_cost_per_token"]
    )


class LLMTicketPlanner:
    """Plan tickets with a chat model, falling back to the heuristic split.

    The instance is a :data:`TicketPlannerFn`. After each call,
    :meth:`take_record` returns what the call did, for the ledger journal.
    """

    def __init__(
        self,
        llm_factory: Callable[[], LLMProvider],
        model: str,
        *,
        max_output_tokens: int = 4096,
        default_max_iterations: int = DEFAULT_TICKET_STEPS,
        default_max_tokens: int = DEFAULT_TICKET_TOKENS,
        verify_command: str = "",
    ) -> None:
        self._factory = llm_factory
        self._verify_command = verify_command
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._default_max_iterations = default_max_iterations
        self._default_max_tokens = default_max_tokens
        self._record: PlannerRecord | None = None

    @property
    def model(self) -> str:
        """The model this planner asks."""
        return self._model

    def take_record(self) -> PlannerRecord | None:
        """Return the last call's record once, then forget it."""
        record, self._record = self._record, None
        return record

    async def __call__(
        self,
        project_input: ProjectInput,
        context: ProjectContextSnapshot,
        max_tickets: int,
    ) -> list[TicketDraft]:
        """Return the model's drafts, or the heuristic split when the model fails."""
        messages = build_planner_messages(
            project_input, context, max_tickets, verify_command=self._verify_command
        )
        record = PlannerRecord(
            planner="llm",
            model=self._model,
            request=[{"role": m.role.value, "content": m.content} for m in messages],
        )
        spec = input_spec(project_input.metadata)
        started = time.monotonic()
        llm: LLMProvider | None = None
        try:
            llm = self._factory()
            response = await llm.complete(
                messages,
                config=LLMConfig(
                    model=self._model,
                    max_tokens=self._max_output_tokens,
                    temperature=0.0,
                    response_schema=planner_response_schema(spec),
                ),
            )
            record.response = response.content or ""
            record.prompt_tokens = response.usage.prompt_tokens
            record.completion_tokens = response.usage.completion_tokens
            drafts = parse_planner_output(
                record.response,
                max_tickets=max_tickets,
                spec=spec,
                default_max_iterations=self._default_max_iterations,
                default_max_tokens=self._default_max_tokens,
            )
        except Exception as exc:  # noqa: BLE001 — any failure falls back to the heuristic
            record.planner = "heuristic"
            record.fallback_reason = f"{type(exc).__name__}: {exc}"[:500]
            drafts = await heuristic_repartition(
                project_input,
                context,
                max_tickets,
                default_max_iterations=self._default_max_iterations,
                default_max_tokens=self._default_max_tokens,
            )
        finally:
            if llm is not None:
                await llm.close()
        record.latency_ms = int((time.monotonic() - started) * 1000)
        record.cost_usd = _llm_cost(self._model, record.prompt_tokens, record.completion_tokens)
        record.drafts = [draft.model_dump(mode="json") for draft in drafts]
        self._record = record
        return drafts


def build_default_planner(
    cfg: ForgeConfig, *, verify_command: str | None = None
) -> LLMTicketPlanner | None:
    """Return the planner that ``super_agent.planner`` selects, or ``None`` for the heuristic.

    ``auto`` (the default) uses the LLM planner when the planner's provider has a
    key, or needs none, and the heuristic otherwise. ``llm`` requires the key.

    Raises:
        RuntimeError: ``planner = "llm"`` and the provider needs a key that is not set.
    """
    from agent_forge.llm.factory import create_provider, provider_kwargs_from_settings
    from agent_forge.orchestration.super_agent_runtime import resolve_worker_api_key

    sa = cfg.super_agent
    mode = sa.planner
    if mode == "heuristic":
        return None
    provider_name = sa.planner_provider or cfg.agent.default_provider
    model = sa.planner_model or cfg.agent.default_model
    try:
        api_key = resolve_worker_api_key(cfg, provider_name)
    except RuntimeError:
        if mode == "llm":
            raise
        return None
    kwargs = provider_kwargs_from_settings(provider_name, cfg.providers.get(provider_name))
    return LLMTicketPlanner(
        lambda: create_provider(provider_name, api_key=api_key, **kwargs),
        model,
        default_max_iterations=sa.default_ticket_max_iterations,
        default_max_tokens=sa.default_ticket_max_tokens,
        verify_command=sa.verify_command if verify_command is None else verify_command,
    )


def replay_planner(ledger: TicketLedger, input_id: str) -> TicketPlannerFn:
    """Return a planner that answers with the drafts journaled for *input_id*.

    Routing the same text again with this planner rebuilds the same ticket
    graph without calling a model.

    Raises:
        KeyError: The input is unknown or has no journaled planner record.
    """
    record = ledger.get_input(input_id).metadata.get(PLANNER_METADATA_KEY)
    if not isinstance(record, dict) or not isinstance(record.get("drafts"), list):
        raise KeyError(f"No planner record for input {input_id}")
    drafts = [TicketDraft.model_validate(item) for item in record["drafts"]]

    async def _replay(
        _input: ProjectInput, _context: ProjectContextSnapshot, max_tickets: int
    ) -> Sequence[TicketDraft]:
        return drafts[:max_tickets]

    return _replay


__all__ = [
    "PLANNER_METADATA_KEY",
    "SPLIT_MERGED_KEY",
    "LLMTicketPlanner",
    "PlannerOutputError",
    "PlannerRecord",
    "build_default_planner",
    "build_planner_messages",
    "draft_ancestors",
    "merge_drafts",
    "parse_planner_output",
    "planner_response_schema",
    "replay_planner",
    "split_needs_one_ticket",
]
