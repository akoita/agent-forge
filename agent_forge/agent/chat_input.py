"""Reading one entry of the terminal chat, which may span several lines."""

from __future__ import annotations

import asyncio
import inspect
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


async def _read_repl_line(
    prompt_text: str,
    input_fn: Callable[[str], str | Awaitable[str]],
) -> str | None:
    try:
        raw = input_fn(prompt_text)
        if inspect.isawaitable(raw):
            return str(await raw)
        return str(raw)
    except (EOFError, KeyboardInterrupt):
        return None


async def _read_triple_quoted_block(
    first_body: str,
    continuation_prompt: str,
    input_fn: Callable[[str], str | Awaitable[str]],
) -> str:
    if '"""' in first_body:
        return first_body.split('"""', 1)[0]
    block_lines = [first_body] if first_body else []
    while True:
        nxt = await _read_repl_line(continuation_prompt, input_fn)
        if nxt is None:
            break
        if '"""' in nxt:
            before = nxt.split('"""', 1)[0]
            if before:
                block_lines.append(before)
            break
        block_lines.append(nxt)
    return "\n".join(block_lines)


async def read_entry(
    prompt_text: str,
    input_fn: Callable[[str], str | Awaitable[str]],
    *,
    continuation_prompt: str = "... ",
) -> str | None:
    """Read one entry: a line, lines joined by a trailing backslash, or a triple-quoted block."""
    first = await _read_repl_line(prompt_text, input_fn)
    if first is None:
        return None

    stripped_leading = first.lstrip()
    if stripped_leading.startswith('"""'):
        return await _read_triple_quoted_block(stripped_leading[3:], continuation_prompt, input_fn)

    if not first.endswith("\\"):
        return first

    parts = [first[:-1]]
    while True:
        nxt = await _read_repl_line(continuation_prompt, input_fn)
        if nxt is None:
            break
        parts.append(nxt[:-1] if nxt.endswith("\\") else nxt)
        if not nxt.endswith("\\"):
            break
    return "\n".join(parts)


async def read_stdin(prompt_text: str) -> str:
    """Read a line from standard input without blocking the event loop."""
    return await asyncio.to_thread(input, prompt_text)
