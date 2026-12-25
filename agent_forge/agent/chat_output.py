"""What the terminal chat prints while a turn runs."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from agent_forge.orchestration.events import Event, EventBus, EventType

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.agent.approvals import ApprovalDecision, ApprovalRequest

from agent_forge.agent.chat_status import (
    format_tool_call_status,
    format_tool_result_status,
    truncate_value,
)
from agent_forge.visible_text import one_line


class ReplOutput:
    """Coordinate streamed assistant tokens, tool status lines, and full-line replies."""

    def __init__(
        self,
        output_fn: Callable[[str], None],
        *,
        stream_fn: Callable[[str], None] | None = None,
        status_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.output_fn = output_fn
        self.stream_fn = stream_fn
        self.status_fn = status_fn
        self.in_stream_line = False
        self.streamed_any = False
        #: The prompt on screen while the person may be typing.
        self.prompt = ""
        #: A reply is being streamed, and the notices that wait for its end.
        self._replying = False
        self._notices: list[str] = []

    def reset_turn(self) -> None:
        self.in_stream_line = False
        self.streamed_any = False

    def emit_delta(self, text: str) -> None:
        if not text or self.stream_fn is None:
            return
        self.stream_fn(text)
        self.streamed_any = True
        self._replying = True
        self.in_stream_line = not text.endswith("\n")

    def finish_stream_line(self) -> None:
        if self.in_stream_line and self.stream_fn is not None:
            self.stream_fn("\n")
            self.in_stream_line = False
        self._replying = False
        notices, self._notices = self._notices, []
        for line in notices:
            self.emit_status(line)

    def emit_notice(self, line: str) -> None:
        """Print news from outside the turn, such as a finished thread, after the current reply."""
        if self._replying:
            self._notices.append(line)
        else:
            self.emit_status(line)

    def emit_status(self, line: str) -> None:
        self.finish_stream_line()
        if self.status_fn is None or not line:
            return
        # A thread can report while the prompt waits: keep off its line, then show it again.
        self.status_fn(f"\n{line}" if self.prompt else line)
        if self.prompt and self.stream_fn is not None:
            self.stream_fn(self.prompt)

    def emit_output(self, line: str) -> None:
        self.finish_stream_line()
        self.output_fn(line)


class ReplApprovalGate:
    """Flush any partial streamed line before delegating approval evaluation."""

    def __init__(self, inner: Any, coordinator: ReplOutput) -> None:
        self._inner = inner
        self._coordinator = coordinator

    @property
    def mode(self) -> str:
        return str(getattr(self._inner, "mode", "prompt"))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def evaluate(
        self, tool_name: str, arguments: dict[str, Any], *, tool: Any = None
    ) -> tuple[ApprovalRequest | None, ApprovalDecision | None]:
        self._coordinator.finish_stream_line()
        result: tuple[ApprovalRequest | None, ApprovalDecision | None] = await self._inner.evaluate(
            tool_name, arguments, tool=tool
        )
        return result

    async def decide(self, request: ApprovalRequest, *, tool: Any = None) -> ApprovalDecision:
        """Ask about a request that is not a tool call, on a line of its own."""
        self._coordinator.finish_stream_line()
        decision: ApprovalDecision = await self._inner.decide(request, tool=tool)
        return decision


async def attach_repl_event_handlers(
    event_bus: EventBus,
    coordinator: ReplOutput,
) -> None:
    async def _on_delta(event: Event) -> None:
        coordinator.emit_delta(str(event.data.get("delta", "")))

    async def _on_tool_called(event: Event) -> None:
        coordinator.emit_status(format_tool_call_status(event.data))

    async def _on_tool_completed(event: Event) -> None:
        coordinator.emit_status(format_tool_result_status(event.data))

    async def _on_approval_requested(event: Event) -> None:
        tool_name = str(event.data.get("tool_name", "tool"))
        prefix = "[code-mode] " if event.data.get("code_mode") else ""
        reason = one_line(str(event.data.get("reason", "")).strip())
        msg = (
            f"  [?] {prefix}Approval needed for {tool_name}: {reason}"
            if reason
            else f"  [?] {prefix}Approval needed for {tool_name}"
        )
        coordinator.emit_status(msg)

    async def _on_approval_decided(event: Event) -> None:
        tool_name = str(event.data.get("tool_name", "tool"))
        prefix = "[code-mode] " if event.data.get("code_mode") else ""
        verdict = "approved" if event.data.get("approved") else "denied"
        coordinator.emit_status(f"  [{verdict}] {prefix}{tool_name}")

    async def _on_subagent_started(event: Event) -> None:
        sid = str(event.data.get("subagent_id", "sub"))
        mode = str(event.data.get("mode", "research"))
        task = truncate_value(event.data.get("task", ""), max_len=48)
        coordinator.emit_status(f"  [subagent {sid} started ({mode})] {task}")

    async def _on_subagent_completed(event: Event) -> None:
        sid = str(event.data.get("subagent_id", "sub"))
        state = str(event.data.get("state", "completed"))
        tokens = int(event.data.get("total_tokens", 0) or 0)
        coordinator.emit_status(f"  [subagent {sid} {state}: {tokens:,} tokens]")

    async def _on_stuck_files(event: Event) -> None:
        coordinator.emit_status(f"  [!] {event.data.get('text', '')}")

    await event_bus.subscribe(EventType.PROTECTED_FILES_STUCK, _on_stuck_files)
    await event_bus.subscribe(EventType.ASSISTANT_DELTA, _on_delta)
    await event_bus.subscribe(EventType.TOOL_CALLED, _on_tool_called)
    await event_bus.subscribe(EventType.TOOL_COMPLETED, _on_tool_completed)
    await event_bus.subscribe(EventType.APPROVAL_REQUESTED, _on_approval_requested)
    await event_bus.subscribe(EventType.APPROVAL_DECIDED, _on_approval_decided)
    await event_bus.subscribe(EventType.SUBAGENT_STARTED, _on_subagent_started)
    await event_bus.subscribe(EventType.SUBAGENT_COMPLETED, _on_subagent_completed)


def default_stream_writer(chunk: str) -> None:
    sys.stdout.write(chunk)
    sys.stdout.flush()
