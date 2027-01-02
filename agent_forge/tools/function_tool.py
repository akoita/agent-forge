"""Function tools: turn a typed Python function into an agent tool (#570).

::

    from agent_forge import Agent, function_tool

    @function_tool(read_only=True)
    def lookup_price(sku: str, currency: Literal["usd", "eur"] = "usd") -> dict:
        \"\"\"Look up a product's current price.

        Args:
            sku: The product's stock-keeping unit.
            currency: Currency of the returned price.
        \"\"\"
        return {"sku": sku, "price": 12.5, "currency": currency}

    agent = Agent(tools=[lookup_price])

The function runs in the host process, beside the agent, not in the sandbox
(ADR-050). It is the app's own code: the model chooses only its arguments,
which are validated against the type hints before the call. A tool that is not
``read_only`` is side-effecting and goes through the approval gate.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from typing import TYPE_CHECKING, Any, overload

from pydantic import BaseModel, ConfigDict, ValidationError, create_model
from pydantic_core import to_jsonable_python

from agent_forge.tools.base import Tool, ToolResult

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.sandbox.base import Sandbox

__all__ = ["FunctionTool", "function_tool"]

_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_SECTION_RE = re.compile(
    r"^(Args|Arguments|Parameters|Returns|Raises|Yields|Examples?|Notes?):\s*$"
)


def check_tool_name(name: str) -> str:
    """Return *name* if providers accept it as a tool name.

    Raises:
        ValueError: They do not.
    """
    if not _NAME_RE.match(name):
        msg = f"Invalid tool name {name!r}: use letters, digits, '_' or '-' (max 64)."
        raise ValueError(msg)
    return name


def parse_docstring(doc: str | None) -> tuple[str, dict[str, str]]:
    """Split a Google-style docstring into its summary and per-argument text."""
    if not doc:
        return "", {}
    lines = inspect.cleandoc(doc).splitlines()
    summary: list[str] = []
    args: dict[str, str] = {}
    section = ""
    current = ""
    for line in lines:
        match = _SECTION_RE.match(line.strip())
        if match and not line.startswith(" "):
            section = match.group(1)
            current = ""
            continue
        if not section:
            summary.append(line)
            continue
        if section not in ("Args", "Arguments", "Parameters"):
            continue
        stripped = line.strip()
        arg = re.match(r"^(\*{0,2}\w+)\s*(?:\([^)]*\))?\s*:\s*(.*)$", stripped)
        if arg and line.startswith("    ") and not line.startswith("        "):
            current = arg.group(1).lstrip("*")
            args[current] = arg.group(2).strip()
        elif current and stripped:
            args[current] = f"{args[current]} {stripped}".strip()
    return "\n".join(summary).strip(), args


def inline_schema_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline ``$defs`` references and drop titles, for providers that dislike them."""
    defs = schema.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                target = dict(defs[ref.removeprefix("#/$defs/")])
                extra = {k: v for k, v in node.items() if k != "$ref"}
                return walk({**target, **extra})
            return {k: walk(v) for k, v in node.items() if k != "title"}
        if isinstance(node, list):
            return [walk(item) for item in node]
        return node

    result = walk(schema)
    return result if isinstance(result, dict) else {}


def _render(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if isinstance(value, BaseModel):
        return value.model_dump_json()
    return json.dumps(to_jsonable_python(value), ensure_ascii=False)


class FunctionTool(Tool):
    """A :class:`Tool` that calls a typed Python function in the host process.

    Build one with :func:`function_tool` or :meth:`from_function`.
    """

    def __init__(
        self,
        fn: Callable[..., Any],
        *,
        name: str | None = None,
        description: str | None = None,
        read_only: bool = False,
        timeout_seconds: float | None = 60.0,
    ) -> None:
        """Wrap *fn*.

        Args:
            fn: A sync or async function with type hints on every parameter.
            name: Tool name the model sees. Defaults to the function name.
            description: Defaults to the docstring summary.
            read_only: The function changes nothing, so it needs no approval.
            timeout_seconds: Stop waiting after this long; ``None`` waits forever.

        Raises:
            TypeError: A parameter has no type hint or is ``*args``/``**kwargs``.
            ValueError: The name is not a valid tool name.
        """
        self.fn = fn
        self._name = check_tool_name(name or fn.__name__)
        summary, arg_docs = parse_docstring(inspect.getdoc(fn))
        self._description = (description or summary or f"Call {self._name}.").strip()
        self._read_only = read_only
        self.timeout_seconds = timeout_seconds
        self._is_async = inspect.iscoroutinefunction(fn)
        self._args_model = self._build_args_model(fn, arg_docs)
        self._parameters = inline_schema_refs(self._args_model.model_json_schema())
        self._parameters.setdefault("properties", {})

    @classmethod
    def from_function(cls, fn: Callable[..., Any], **options: Any) -> FunctionTool:
        """Same as ``FunctionTool(fn, **options)``."""
        return cls(fn, **options)

    def _build_args_model(
        self, fn: Callable[..., Any], arg_docs: dict[str, str]
    ) -> type[BaseModel]:
        from pydantic import Field

        try:
            hints = inspect.get_annotations(fn, eval_str=True)
        except NameError as exc:
            msg = f"Tool {self._name!r}: cannot resolve a type hint ({exc})."
            raise TypeError(msg) from exc
        fields: dict[str, Any] = {}
        for param in inspect.signature(fn).parameters.values():
            if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                msg = f"Tool {self._name!r}: *args and **kwargs are not supported."
                raise TypeError(msg)
            if param.name not in hints:
                msg = f"Tool {self._name!r}: parameter {param.name!r} needs a type hint."
                raise TypeError(msg)
            default = ... if param.default is param.empty else param.default
            fields[param.name] = (
                hints[param.name],
                Field(default, description=arg_docs.get(param.name) or None),
            )
        return create_model(
            f"{self._name}_arguments",
            __config__=ConfigDict(extra="forbid"),
            **fields,
        )

    @property
    def name(self) -> str:
        """Tool name the model sees."""
        return self._name

    @property
    def description(self) -> str:
        """Tool description the model sees."""
        return self._description

    @property
    def parameters(self) -> dict[str, Any]:
        """JSON Schema built from the function's type hints."""
        return self._parameters

    @property
    def side_effecting(self) -> bool:
        """Whether the function may change state (not ``read_only``)."""
        return not self._read_only

    @property
    def requires_approval(self) -> bool:
        """A side-effecting function goes through the approval gate."""
        return not self._read_only

    @property
    def approval_category(self) -> str:
        """Approval category for function tools."""
        return "function_tool"

    def approval_summary(self, arguments: dict[str, Any]) -> str:
        """Name the function and its arguments for the approver."""
        shown = json.dumps(arguments, ensure_ascii=False, default=str)
        if len(shown) > 300:
            shown = shown[:297] + "..."
        return f"Run the app function '{self._name}' with {shown}."

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Validate *arguments*, call the function, and return its result as text."""
        del sandbox
        start = time.monotonic()

        def _elapsed() -> int:
            return int((time.monotonic() - start) * 1000)

        try:
            parsed = self._args_model.model_validate(arguments)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or 'arguments'}: {err['msg']}"
                for err in exc.errors()
            )
            return ToolResult(
                output="",
                error=f"Invalid arguments for {self._name}: {problems}",
                exit_code=2,
                execution_time_ms=_elapsed(),
            )
        kwargs = {key: getattr(parsed, key) for key in type(parsed).model_fields}
        try:
            pending = self.fn(**kwargs) if self._is_async else asyncio.to_thread(self.fn, **kwargs)
            value = await asyncio.wait_for(pending, timeout=self.timeout_seconds)
            if inspect.isawaitable(value):
                value = await asyncio.wait_for(value, timeout=self.timeout_seconds)
        except TimeoutError:
            return ToolResult(
                output="",
                error=f"{self._name} did not finish within {self.timeout_seconds} seconds.",
                exit_code=124,
                execution_time_ms=_elapsed(),
            )
        except Exception as exc:  # noqa: BLE001 - the model sees the app's error
            return ToolResult(
                output="",
                error=f"{self._name} failed: {type(exc).__name__}: {exc}",
                exit_code=1,
                execution_time_ms=_elapsed(),
            )
        return ToolResult(output=_render(value), execution_time_ms=_elapsed())


@overload
def function_tool(fn: Callable[..., Any], /) -> FunctionTool: ...


@overload
def function_tool(
    *,
    name: str | None = None,
    description: str | None = None,
    read_only: bool = False,
    timeout_seconds: float | None = 60.0,
) -> Callable[[Callable[..., Any]], FunctionTool]: ...


def function_tool(
    fn: Callable[..., Any] | None = None,
    /,
    *,
    name: str | None = None,
    description: str | None = None,
    read_only: bool = False,
    timeout_seconds: float | None = 60.0,
) -> FunctionTool | Callable[[Callable[..., Any]], FunctionTool]:
    """Turn a typed function into a :class:`FunctionTool`.

    Use bare (``@function_tool``) or with options
    (``@function_tool(read_only=True)``). The decorated name is the tool; call
    the original function as ``tool.fn(...)``.

    Args:
        fn: The function, when used bare.
        name: Tool name. Defaults to the function name.
        description: Defaults to the docstring summary.
        read_only: The function changes nothing, so it runs without approval.
        timeout_seconds: How long the agent waits for the function.
    """

    def wrap(target: Callable[..., Any]) -> FunctionTool:
        return FunctionTool(
            target,
            name=name,
            description=description,
            read_only=read_only,
            timeout_seconds=timeout_seconds,
        )

    return wrap(fn) if fn is not None else wrap
