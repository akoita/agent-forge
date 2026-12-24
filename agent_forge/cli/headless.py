"""Helpers for scripted (headless) use of the CLI (#628).

A script passes the prompt through a pipe or a file and reads one JSON object
per line from stdout. The event lines are the SDK stream events
(:mod:`agent_forge.stream`); the last line has ``"kind": "result"``.
"""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import redirect_stdout
from typing import TYPE_CHECKING, Any, TextIO

import click
from rich.markup import escape

from agent_forge.cli._console import err_console
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.stream import _STREAMED, to_stream_event

if TYPE_CHECKING:
    from collections.abc import Coroutine
    from pathlib import Path

    from agent_forge.orchestration.events import Event, EventBus

#: Value of ``--output-format`` that prints live JSON lines.
STREAM_JSON = "stream-json"

#: Output formats whose stdout must hold JSON only.
MACHINE_FORMATS = ("json", STREAM_JSON)


def read_prompt_text(
    value: str | None,
    file: Path | None,
    *,
    option: str,
    required: bool = True,
    stdin: TextIO | None = None,
) -> str | None:
    """Resolve prompt text from an inline value, ``-`` (stdin) or a file.

    Args:
        value: The inline option value; ``-`` reads standard input.
        file: The ``<option>-file`` path, if given.
        option: Option name for error messages, such as ``--task``.
        required: Whether missing or empty text is an error.
        stdin: Stream to read for ``-`` (defaults to ``sys.stdin``).

    Returns:
        The text, or ``None`` when nothing was given and it is not required.

    Raises:
        click.UsageError: Both sources were given, the file cannot be read, or
            required text is missing or empty.
    """
    if value is not None and file is not None:
        raise click.UsageError(f"Use either {option} or {option}-file, not both.")
    if file is not None:
        try:
            text: str | None = file.read_text(encoding="utf-8")
        except OSError as exc:
            raise click.UsageError(f"Cannot read {option}-file {file}: {exc}") from exc
    elif value == "-":
        text = (stdin or sys.stdin).read()
    else:
        text = value
    if text is None or not text.strip():
        if required:
            raise click.UsageError(
                f"{option} is empty. Pass text, '-' to read standard input, or {option}-file PATH."
            )
        return None
    return text.strip() if value == "-" or file is not None else text


def read_task_and_instructions(
    task: str | None,
    task_file: Path | None,
    instructions: str | None,
    instructions_file: Path | None,
) -> tuple[str, str | None]:
    """Resolve ``--task`` and ``--instructions`` from their inline, stdin or file form."""
    if task == "-" and instructions == "-":
        raise click.UsageError("Only one of --task and --instructions can read standard input.")
    resolved_task = read_prompt_text(task, task_file, option="--task") or ""
    resolved_instructions = read_prompt_text(
        instructions, instructions_file, option="--instructions", required=False
    )
    return resolved_task, resolved_instructions


class JsonlEventWriter:
    """Write a run's stream events to *out*, one JSON object per line."""

    def __init__(self, out: TextIO) -> None:
        self._out = out

    async def attach(self, bus: EventBus) -> None:
        """Subscribe to the events the SDK stream shows."""
        for event_type in _STREAMED:
            await bus.subscribe(event_type, self._on_event)

    async def _on_event(self, event: Event) -> None:
        translated = to_stream_event(event)
        if translated is not None:
            self.write(translated.to_dict())

    def write(self, payload: dict[str, Any]) -> None:
        """Write one line and flush, so a reader sees it at once."""
        self._out.write(json.dumps(payload, default=str) + "\n")
        self._out.flush()

    def write_error(self, message: str) -> None:
        """Write a closing ``error`` line when the run ends without a result."""
        self.write({"kind": "error", "message": message})

    def write_result(self, payload: dict[str, Any]) -> None:
        """Write the closing ``result`` line."""
        self.write({"kind": "result", **payload})


def run_headless(
    coro: Coroutine[Any, Any, Any],
    *,
    diagnostics: TextIO,
    event_writer: JsonlEventWriter | None,
    json_errors: bool = False,
) -> Any:
    """Run *coro* with prints sent to *diagnostics*, so stdout holds only the output.

    When the run exits before a result, the stream gets a closing ``error`` line.
    A sandbox that cannot start prints its reason, with no traceback, and exits 1;
    *json_errors* also prints it to stdout as one ``error`` object.
    """
    with redirect_stdout(diagnostics):
        try:
            return asyncio.run(coro)
        except SystemExit:
            if event_writer is not None:
                event_writer.write_error("The run ended without a result. See stderr.")
            raise
        except SandboxStartupError as exc:
            startup_error = str(exc)
        finally:
            diagnostics.flush()
    err_console.print(f"[red]{escape(startup_error)}[/red]")
    err_console.print("Run `agent-forge doctor` to check this machine.")
    if event_writer is not None:
        event_writer.write_error(startup_error)
    elif json_errors:
        click.echo(json.dumps({"kind": "error", "message": startup_error}))
    raise SystemExit(1)


#: Schema name of the object a scripted chat turn prints (#629).
CHAT_TURN_SCHEMA = "agent-forge-chat-turn-v1"


async def run_chat_turn(
    runtime: Any,
    prompt: str,
    *,
    event_writer: JsonlEventWriter | None = None,
) -> dict[str, Any]:
    """Run one turn of a saved chat session, close its sandbox, and summarize it.

    Args:
        runtime: The session's ``ChatSessionRuntime``.
        prompt: The user's message for this turn.
        event_writer: Receives the turn's live events, if given.

    Returns:
        A JSON-ready summary carrying the ``session_id`` to resume with.
    """
    from agent_forge.agent.chat import _extract_reply
    from agent_forge.orchestration.events import EventBus

    session = runtime.session
    summary: dict[str, Any] = {"schema_version": CHAT_TURN_SCHEMA, "session_id": session.id}
    try:
        left = runtime.session_budget_left()
        if left is not None and left <= 0:
            summary.update(
                state="budget_exceeded",
                reply="",
                error="Session spend cap reached. Raise --max-cost or start a new session.",
            )
        else:
            bus = EventBus()
            if event_writer is not None:
                await event_writer.attach(bus)
            run = await runtime.run_turn(
                prompt, event_bus=bus, stream_tokens=event_writer is not None
            )
            summary.update(
                run_id=run.id,
                state=run.state.value,
                reply=_extract_reply(run),
                error=run.error,
                turn_cost_usd=round(session.turns[-1].cost_usd, 6) if session.turns else 0.0,
            )
    finally:
        await runtime.close()
    summary["turns"] = len(session.turns)
    summary["session_cost_usd"] = round(session.total_cost_usd, 6)
    return summary
