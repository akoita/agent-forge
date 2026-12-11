"""Structured results: the run returns a validated object (#571).

``Agent.run(..., output_type=Invoice)`` adds a ``submit_result`` tool whose
parameters are the type's JSON Schema. The tool validates what the model sends;
an invalid result goes back to the model as a tool error, and a valid one is
kept as the run's output. A completion clause fails the run when it ends
without a valid result, after up to two reminders (ADR-050).

Any type Pydantic can validate works: a ``BaseModel``, a dataclass, a
``TypedDict``, or a plain type such as ``list[str]``. Types whose schema is not
an object are wrapped as ``{"result": ...}``, since tool parameters must be an
object.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, TypeAdapter, ValidationError

from agent_forge.agent.contracts import (
    ClauseResult,
    CompletionContract,
    ContractClause,
    ContractContext,
)
from agent_forge.tools.base import Tool, ToolResult
from agent_forge.tools.function_tool import inline_schema_refs

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox

SUBMIT_RESULT_TOOL = "submit_result"

#: Reminders sent when the model stops without a valid result.
MAX_RESULT_REMINDERS = 2

_WRAP_KEY = "result"


class SubmitResultTool(Tool):
    """Receives the run's final result and validates it against *output_type*."""

    def __init__(self, output_type: Any) -> None:
        """Accept results of *output_type*.

        Raises:
            TypeError: Pydantic cannot build a schema for *output_type*.
        """
        self.output_type = output_type
        try:
            self._adapter: TypeAdapter[Any] = TypeAdapter(output_type)
            schema = inline_schema_refs(self._adapter.json_schema())
        except Exception as exc:
            msg = f"output_type {output_type!r} has no JSON Schema: {exc}"
            raise TypeError(msg) from exc
        self._wrapped = schema.get("type") != "object"
        if self._wrapped:
            schema = {
                "type": "object",
                "properties": {_WRAP_KEY: schema},
                "required": [_WRAP_KEY],
                "additionalProperties": False,
            }
        schema.setdefault("properties", {})
        self._parameters = schema
        self.value: Any = None
        self.submitted = False
        self.last_error = ""

    @property
    def name(self) -> str:
        """Tool name."""
        return SUBMIT_RESULT_TOOL

    @property
    def description(self) -> str:
        """What the model reads."""
        return (
            "Submit the task's final result. Call it once, when the work is done, with the "
            "complete result; the run cannot finish without it. An invalid result is "
            "returned with the reasons so you can fix it and call again."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        """The result type's JSON Schema."""
        return self._parameters

    @property
    def side_effecting(self) -> bool:
        """Recording the result changes nothing outside the run."""
        return False

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Validate *arguments* and keep them as the run's result."""
        del sandbox
        payload = arguments.get(_WRAP_KEY) if self._wrapped else arguments
        try:
            value = self._adapter.validate_python(payload)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or 'result'}: {err['msg']}"
                for err in exc.errors()
            )
            self.last_error = problems
            return ToolResult(
                output="",
                error=f"The result is not valid: {problems}. Fix it and call {self.name} again.",
                exit_code=2,
            )
        self.value = value
        self.submitted = True
        self.last_error = ""
        return ToolResult(
            output="Result recorded. Finish now with one short sentence; call no more tools."
        )

    def dump(self) -> Any:
        """The submitted value as JSON-ready data, for journals and transports."""
        if not self.submitted:
            return None
        if isinstance(self.value, BaseModel):
            return self.value.model_dump(mode="json")
        return json.loads(self._adapter.dump_json(self.value))


class ResultSubmittedClause(ContractClause):
    """The run must end with a valid ``submit_result`` call."""

    def __init__(self, tool: SubmitResultTool) -> None:
        """Check *tool*."""
        self._tool = tool

    @property
    def clause_id(self) -> str:
        """Clause id."""
        return "result_submitted"

    @property
    def description(self) -> str:
        """Requirement text."""
        return f"A valid result was submitted with {SUBMIT_RESULT_TOOL}"

    async def evaluate(self, context: ContractContext) -> ClauseResult:
        """Pass when the tool holds a valid result."""
        del context
        if self._tool.submitted:
            return ClauseResult(clause_id=self.clause_id, description=self.description, passed=True)
        detail = (
            f"the last {SUBMIT_RESULT_TOOL} call was invalid: {self._tool.last_error}"
            if self._tool.last_error
            else f"the run ended without calling {SUBMIT_RESULT_TOOL}"
        )
        return ClauseResult(
            clause_id=self.clause_id,
            description=self.description,
            passed=False,
            detail=detail,
            error_code="result_missing",
        )


def result_contract(
    tool: SubmitResultTool, base: CompletionContract | None = None
) -> CompletionContract:
    """The contract for a structured-result run: *base*'s clauses plus the result."""
    clauses: tuple[ContractClause, ...] = (
        *(base.clauses if base else ()),
        ResultSubmittedClause(tool),
    )
    return CompletionContract(
        id=f"{base.id}+result" if base else "structured-result-v1",
        clauses=clauses,
        max_remediation_attempts=max(
            MAX_RESULT_REMINDERS, base.max_remediation_attempts if base else 0
        ),
        remediation_prompt=(
            f"The run is not finished. Call {SUBMIT_RESULT_TOOL} with a valid result, "
            "and resolve anything else listed below:"
        ),
    )


def describe_result_request() -> str:
    """The line appended to the task when a structured result is expected."""
    return f"\n\nWhen you are done, call {SUBMIT_RESULT_TOOL} with the result."
