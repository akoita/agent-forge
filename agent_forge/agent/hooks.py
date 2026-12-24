"""Lifecycle hooks: deterministic checks attached to the agent loop (#286, ADR-041).

A hook is a host command or a Python callable. It receives one JSON event and
answers allow, deny or modify, with a reason. Events:

``session_start``  A run starts. Informational.
``pre_tool``       Before a tool call. Can deny it or rewrite its arguments.
                   The built-in approval policy runs after the configured hooks,
                   as the last step of the same chain.
``post_tool``      After a tool call. Can add text the model reads with the result.
``stop``           The model wants to finish. Can send it back to work with a reason.
``session_end``    A run ends. Informational.

The protocol follows Claude Code's hooks so existing scripts work unchanged:
exit code 0 with optional JSON on stdout, exit code 2 to block with the reason
on stderr, any other exit code is an error. ``pre_tool`` hooks fail closed: an
error or a timeout denies the call. Errors in other events are journaled and
ignored.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import importlib
import inspect
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from agent_forge.agent.hook_compat import (
    from_standard_input,
    standard_tool_names,
    to_standard_payload,
)

HookEvent = Literal["session_start", "pre_tool", "post_tool", "stop", "session_end"]
HOOK_EVENTS: tuple[HookEvent, ...] = (
    "session_start",
    "pre_tool",
    "post_tool",
    "stop",
    "session_end",
)

#: Environment variables never passed to a hook command.
_SCRUBBED_ENV = re.compile(r"(?i)(API_KEY|_TOKEN|SECRET|PASSWORD|CREDENTIAL)")
_PLAIN_MATCHER = re.compile(r"^[A-Za-z0-9_\-|, ]*$")
_MAX_OUTPUT = 64 * 1024
#: A stop hook may send the model back to work at most this many times per run.
MAX_STOP_CONTINUATIONS = 3


@dataclass(frozen=True)
class Hook:
    """One configured hook.

    Attributes:
        event: Event the hook listens to.
        command: Shell command run on the host in the workspace folder.
        entry_point: ``module:function`` called in-process, instead of a command.
        matcher: Tool names for ``pre_tool``/``post_tool``: empty or ``*`` for all,
            ``a|b`` or ``a,b`` for a list, anything else is a regular expression.
        timeout_seconds: Time limit for one call.
        name: Label used in the journal and in messages to the model.
        wire: ``standard`` for a hook read from a cross-agent ``hooks.json``: its
            matcher also sees the standard tool name and its event uses standard names.
        source: Where the hook was configured, for listings.
        env: Extra environment variables for the command, as pairs.
    """

    event: HookEvent
    command: str = ""
    entry_point: str = ""
    matcher: str = ""
    timeout_seconds: float = 30.0
    name: str = ""
    wire: Literal["native", "standard"] = "native"
    source: str = ""
    env: tuple[tuple[str, str], ...] = ()

    @property
    def label(self) -> str:
        """Name shown in the journal and to the model."""
        if self.name or self.entry_point:
            return self.name or self.entry_point
        words = self.command.split()
        return words[0] if words else self.event

    def matches(self, tool_name: str | None) -> bool:
        """Whether this hook applies to *tool_name* (always true outside tool events)."""
        pattern = self.matcher.strip()
        if tool_name is None or pattern in ("", "*"):
            return True
        candidates = (tool_name, *(standard_tool_names(tool_name) if self.standard else ()))
        if _PLAIN_MATCHER.match(pattern):
            names = {p.strip() for p in re.split(r"[|,]", pattern) if p.strip()}
            return any(c in names for c in candidates)
        try:
            return any(re.search(pattern, c) is not None for c in candidates)
        except re.error:
            return False

    @property
    def standard(self) -> bool:
        """Whether the hook speaks the cross-agent names."""
        return self.wire == "standard"


@dataclass(frozen=True)
class HookDecision:
    """What one hook answered.

    Attributes:
        hook: The hook's label.
        event: The event it ran for.
        decision: ``allow``, ``deny``, ``modify``, ``block`` (stop: keep working)
            or ``error``.
        reason: Text for the model or the journal.
        updated_input: New tool arguments for ``modify``.
        context: Extra text a ``post_tool`` hook adds for the model.
    """

    hook: str
    event: str
    decision: str
    reason: str = ""
    updated_input: dict[str, Any] | None = None
    context: str = ""

    def to_journal(self) -> dict[str, Any]:
        """Serialize for ``RunJournal``."""
        data: dict[str, Any] = {
            "hook": self.hook,
            "event": self.event,
            "decision": self.decision,
            "reason": self.reason,
        }
        if self.updated_input is not None:
            data["updated_input"] = self.updated_input
        if self.context:
            data["context"] = self.context
        return data


@dataclass
class PreToolOutcome:
    """Result of the ``pre_tool`` chain for one call."""

    allowed: bool
    arguments: dict[str, Any]
    decisions: list[HookDecision] = field(default_factory=list)

    @property
    def denial(self) -> HookDecision | None:
        """The decision that denied the call, if any."""
        return next((d for d in self.decisions if d.decision in ("deny", "error")), None)


def hooks_from_specs(specs: list[dict[str, Any]] | None) -> list[Hook]:
    """Build hooks from plain dicts, as stored in ``AgentConfig.hooks``.

    Raises:
        ValueError: A spec names an unknown event or has neither command nor entry point.
    """
    hooks: list[Hook] = []
    for spec in specs or []:
        event = str(spec.get("event", ""))
        if event not in HOOK_EVENTS:
            msg = f"Unknown hook event '{event}'. Use one of: {', '.join(HOOK_EVENTS)}."
            raise ValueError(msg)
        command = str(spec.get("command") or "").strip()
        entry_point = str(spec.get("entry_point") or "").strip()
        if bool(command) == bool(entry_point):
            msg = f"A {event} hook needs exactly one of 'command' or 'entry_point'."
            raise ValueError(msg)
        hooks.append(
            Hook(
                event=event,
                command=command,
                entry_point=entry_point,
                matcher=str(spec.get("matcher") or ""),
                timeout_seconds=float(spec.get("timeout_seconds") or 30.0),
                name=str(spec.get("name") or ""),
                wire="standard" if spec.get("wire") == "standard" else "native",
                source=str(spec.get("source") or ""),
                env=tuple(
                    (str(k), str(v))
                    for k, v in (spec.get("env") or {}).items()
                    if not _SCRUBBED_ENV.search(str(k))
                ),
            )
        )
    return hooks


def _hook_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not _SCRUBBED_ENV.search(k)}


def _load_entry_point(spec: str) -> Any:
    module_name, _, attr = spec.partition(":")
    if not module_name or not attr:
        msg = f"Entry point must look like 'module:function', got '{spec}'."
        raise ValueError(msg)
    target: Any = importlib.import_module(module_name)
    for part in attr.split("."):
        target = getattr(target, part)
    return target


def _parse_answer(event: str, data: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None, str]:
    """Normalize a hook's JSON answer to (decision, reason, updated_input, context).

    Accepts Agent Forge's shape (``decision``, ``reason``, ``updated_input``,
    ``additional_context``) and Claude Code's (``hookSpecificOutput`` with
    ``permissionDecision``/``updatedInput``/``additionalContext``, top-level
    ``decision: block``).
    """
    specific = data.get("hookSpecificOutput")
    specific = specific if isinstance(specific, dict) else {}
    decision = str(data.get("decision") or specific.get("permissionDecision") or "allow").lower()
    reason = str(
        data.get("reason")
        or specific.get("permissionDecisionReason")
        or data.get("stopReason")
        or ""
    )
    updated = data.get("updated_input", specific.get("updatedInput"))
    context = str(data.get("additional_context") or specific.get("additionalContext") or "")
    if decision in ("approve", "ask", "defer"):
        decision = "allow"
    if isinstance(updated, dict) and decision == "allow" and event == "pre_tool":
        decision = "modify"
    if event == "stop" and decision == "deny":
        decision = "block"
    if decision not in ("allow", "deny", "modify", "block"):
        decision = "allow"
    return decision, reason, updated if isinstance(updated, dict) else None, context


class HookRunner:
    """Runs the hooks configured for one run."""

    def __init__(self, hooks: list[Hook], *, cwd: str | None = None, run_id: str = "") -> None:
        """Create a runner.

        Args:
            hooks: Hooks in the order they run.
            cwd: Host folder commands run in (the workspace).
            run_id: Run identifier included in every event.
        """
        self.hooks = list(hooks)
        self.cwd = cwd
        self.run_id = run_id

    @classmethod
    def from_specs(
        cls, specs: list[dict[str, Any]] | None, *, cwd: str | None = None, run_id: str = ""
    ) -> HookRunner:
        """Build a runner from plain dict specs."""
        return cls(hooks_from_specs(specs), cwd=cwd, run_id=run_id)

    def has(self, event: HookEvent) -> bool:
        """Whether any hook listens to *event*."""
        return any(h.event == event for h in self.hooks)

    def for_event(self, event: HookEvent, tool_name: str | None = None) -> list[Hook]:
        """Hooks for *event* that match *tool_name*."""
        return [h for h in self.hooks if h.event == event and h.matches(tool_name)]

    def _payload(self, event: str, extra: dict[str, Any]) -> dict[str, Any]:
        return {"hook_event_name": event, "run_id": self.run_id, "cwd": self.cwd or "", **extra}

    async def _invoke(self, hook: Hook, payload: dict[str, Any]) -> HookDecision:
        if not hook.standard:
            return await self._invoke_wired(hook, payload)
        decision = await self._invoke_wired(hook, to_standard_payload(payload))
        original = payload.get("tool_input")
        if decision.updated_input is not None and isinstance(original, dict):
            updated = from_standard_input(decision.updated_input, original)
            decision = HookDecision(
                decision.hook,
                decision.event,
                decision.decision,
                decision.reason,
                updated,
                decision.context,
            )
        return decision

    async def _invoke_wired(self, hook: Hook, payload: dict[str, Any]) -> HookDecision:
        event = hook.event
        try:
            if hook.entry_point:
                func = _load_entry_point(hook.entry_point)
                answer = func(payload)
                if inspect.isawaitable(answer):
                    answer = await asyncio.wait_for(answer, timeout=hook.timeout_seconds)
                if answer is None:
                    return HookDecision(hook.label, event, "allow")
                if not isinstance(answer, dict):
                    msg = "entry point must return a dict or None"
                    raise TypeError(msg)
                decision, reason, updated, context = _parse_answer(event, answer)
                return HookDecision(hook.label, event, decision, reason, updated, context)
            return await self._run_command(hook, payload)
        except TimeoutError:
            return HookDecision(
                hook.label, event, "error", f"timed out after {hook.timeout_seconds:g}s"
            )
        except Exception as exc:  # noqa: BLE001 - any hook failure is reported, never raised
            return HookDecision(hook.label, event, "error", f"{type(exc).__name__}: {exc}")

    async def _run_command(self, hook: Hook, payload: dict[str, Any]) -> HookDecision:
        proc = await asyncio.create_subprocess_shell(
            hook.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.cwd or None,
            env={**_hook_env(), **dict(hook.env)},
        )
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(json.dumps(payload).encode("utf-8")),
                timeout=hook.timeout_seconds,
            )
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            raise
        stdout = out[:_MAX_OUTPUT].decode("utf-8", "replace").strip()
        stderr = err[:_MAX_OUTPUT].decode("utf-8", "replace").strip()
        event = hook.event
        if proc.returncode == 2:
            blocked = {"pre_tool": "deny", "stop": "block"}.get(event, "allow")
            context = stderr if event == "post_tool" else ""
            return HookDecision(hook.label, event, blocked, stderr, context=context)
        if proc.returncode != 0:
            detail = stderr or stdout or "no output"
            return HookDecision(hook.label, event, "error", f"exit {proc.returncode}: {detail}")
        if stdout.startswith("{"):
            try:
                data = json.loads(stdout)
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict):
                decision, reason, updated, context = _parse_answer(event, data)
                return HookDecision(hook.label, event, decision, reason, updated, context)
        return HookDecision(hook.label, event, "allow")

    async def run_pre_tool(self, tool_name: str, arguments: dict[str, Any]) -> PreToolOutcome:
        """Run ``pre_tool`` hooks in order; a deny or an error stops the chain.

        A ``modify`` answer replaces the arguments the next hook and the tool see.
        """
        current = dict(arguments)
        decisions: list[HookDecision] = []
        for hook in self.for_event("pre_tool", tool_name):
            payload = self._payload("pre_tool", {"tool_name": tool_name, "tool_input": current})
            decision = await self._invoke(hook, payload)
            decisions.append(decision)
            if decision.decision in ("deny", "error"):
                return PreToolOutcome(False, current, decisions)
            if decision.decision == "modify" and decision.updated_input is not None:
                current = dict(decision.updated_input)
        return PreToolOutcome(True, current, decisions)

    async def run_post_tool(
        self, tool_name: str, arguments: dict[str, Any], output: str, error: str | None
    ) -> list[HookDecision]:
        """Run ``post_tool`` hooks; their ``context`` is appended to the tool result."""
        decisions = []
        for hook in self.for_event("post_tool", tool_name):
            payload = self._payload(
                "post_tool",
                {
                    "tool_name": tool_name,
                    "tool_input": arguments,
                    "tool_response": {"output": output, "error": error},
                },
            )
            decisions.append(await self._invoke(hook, payload))
        return decisions

    async def run_stop(self, last_message: str, *, stop_hook_active: bool) -> HookDecision | None:
        """Run ``stop`` hooks; return the first that blocks, or ``None`` to finish."""
        for hook in self.for_event("stop"):
            payload = self._payload(
                "stop",
                {"last_assistant_message": last_message, "stop_hook_active": stop_hook_active},
            )
            decision = await self._invoke(hook, payload)
            if decision.decision == "block":
                return decision
        return None

    async def run_lifecycle(self, event: HookEvent, extra: dict[str, Any]) -> list[HookDecision]:
        """Run informational hooks (``session_start``, ``session_end``)."""
        return [
            await self._invoke(hook, self._payload(event, extra)) for hook in self.for_event(event)
        ]


_ACTIVE: contextvars.ContextVar[HookRunner | None] = contextvars.ContextVar(
    "agent_forge_hooks", default=None
)


def active_hooks() -> HookRunner | None:
    """The hook runner of the run executing in this task, if it has hooks."""
    return _ACTIVE.get()


def set_active_hooks(runner: HookRunner | None) -> contextvars.Token[HookRunner | None]:
    """Make *runner* the active one for this task; reset with the returned token."""
    return _ACTIVE.set(runner)


def reset_active_hooks(token: contextvars.Token[HookRunner | None]) -> None:
    """Restore the hook runner that was active before :func:`set_active_hooks`."""
    _ACTIVE.reset(token)


__all__ = [
    "HOOK_EVENTS",
    "MAX_STOP_CONTINUATIONS",
    "Hook",
    "HookDecision",
    "HookEvent",
    "HookRunner",
    "PreToolOutcome",
    "active_hooks",
    "hooks_from_specs",
    "reset_active_hooks",
    "set_active_hooks",
]
