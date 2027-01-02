"""Score your own agent on a file of cases (#1037).

A case is an input and the checks its answer must pass::

    cases:
      - id: refund
        input: "I was charged twice. Can I get my money back?"
        checks:
          - contains: refund
          - output: {area: billing}
          - function: is_polite
          - command: "test $(wc -w < answer.txt) -le 80"

The thing to score is an :class:`~agent_forge.Agent`, or a function in your
program: one without arguments that returns an agent, or one that takes the
:class:`Case` and returns an agent, a :class:`~agent_forge.RunResult` or any
other answer. ``agent-forge score`` is the command for it.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import importlib.util
import inspect
import json
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import to_jsonable_python

from agent_forge.sdk import Agent, RunResult

__all__ = [
    "Answer",
    "Case",
    "Check",
    "CheckResult",
    "Comparison",
    "ScoreReport",
    "Scored",
    "compare",
    "load_cases",
    "load_report",
    "load_target",
    "score",
]

SCHEMA = "agent-score-v1"
ANSWER_CHARS = 2_000
COMMAND_SECONDS = 120


class Check(BaseModel):
    """One thing an answer must satisfy. Set exactly one field."""

    model_config = ConfigDict(extra="forbid")

    contains: str | None = None
    """Text the answer has, whatever its case."""
    not_contains: str | None = None
    """Text the answer does not have, whatever its case."""
    output: Any = None
    """The typed result. For an object, only the keys given here are compared."""
    function: str | None = None
    """A function beside the target. It gets the :class:`Answer` and returns
    ``True``, or ``False`` or the reason it fails."""
    command: str | None = None
    """A shell command that must exit 0. It runs in the sandbox, in a folder with
    ``answer.txt``, ``output.json``, ``change.patch`` and the run's output files."""

    @model_validator(mode="after")
    def _exactly_one(self) -> Check:
        if len(self.model_fields_set) != 1:
            names = ", ".join(type(self).model_fields)
            msg = f"a check needs exactly one of: {names}"
            raise ValueError(msg)
        return self

    def label(self) -> str:
        """The check as one line."""
        (name,) = self.model_fields_set
        return f"{name}: {json.dumps(getattr(self, name), ensure_ascii=False)}"


class Case(BaseModel):
    """One input, the folder or files it needs, and what the answer must satisfy."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    input: str = Field(min_length=1)
    checks: list[Check] = []
    repo: str | None = None
    """A repository to work on, relative to the case file. It is not changed."""
    files: dict[str, str] | None = None
    """Files for a scratch folder, for a case without a repository."""
    verify_command: str | None = None
    """As in ``Agent.run``: a command that must pass on a clean copy with the change."""
    outputs: list[str] | None = None
    protected_paths: list[str] | None = None
    _folder: Path = PrivateAttr(default_factory=Path)

    @property
    def repo_path(self) -> Path | None:
        """The absolute path of :attr:`repo`."""
        return (self._folder / self.repo).resolve() if self.repo is not None else None

    @field_validator("id", mode="before")
    @classmethod
    def _number_as_text(cls, value: Any) -> Any:
        return str(value) if isinstance(value, int) else value

    @model_validator(mode="after")
    def _can_fail(self) -> Case:
        if not self.checks and self.verify_command is None:
            msg = f"case {self.id!r} needs checks or a verify_command, or it could never fail"
            raise ValueError(msg)
        if self.files is not None and self.repo is not None:
            msg = f"case {self.id!r} has both repo and files; keep one"
            raise ValueError(msg)
        return self

    def digest(self) -> str:
        """Changes when the case does, so that two reports are compared on equal cases."""
        text = json.dumps(self.model_dump(exclude_unset=True), sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Answer:
    """What a check function gets."""

    case: Case
    text: str
    output: Any = None
    result: RunResult | None = None
    """The agent's run, or ``None`` when the target returned its answer directly."""


@dataclass(frozen=True)
class CheckResult:
    """How one check ended."""

    check: str
    passed: bool
    detail: str = ""


@dataclass(frozen=True)
class Scored:
    """How one try of a case ended."""

    case: str
    digest: str
    passed: bool
    reason: str = ""
    """Why it did not pass."""
    checks: list[CheckResult] = field(default_factory=list)
    answer: str = ""
    cost_usd: float = 0.0
    tokens: int = 0
    seconds: float = 0.0
    run_id: str = ""


@dataclass(frozen=True)
class ScoreReport:
    """Every try of every case."""

    target: str
    results: list[Scored]
    not_run: list[str] = field(default_factory=list)
    """Cases left out because the cost limit was reached. They count as not passed."""
    schema: str = SCHEMA

    @property
    def passed(self) -> int:
        """Tries that passed."""
        return sum(r.passed for r in self.results)

    @property
    def total(self) -> int:
        """Tries asked for, run or not."""
        return len(self.results) + len(self.not_run)

    @property
    def pass_rate(self) -> float:
        """Share of the tries that passed, from 0 to 1."""
        return self.passed / self.total if self.total else 0.0

    @property
    def cost_usd(self) -> float:
        """Estimated cost of every run."""
        return sum(r.cost_usd for r in self.results)

    @property
    def seconds(self) -> float:
        """Time of every run, added up."""
        return sum(r.seconds for r in self.results)

    def to_json(self) -> dict[str, Any]:
        """The report as JSON data, readable by :func:`load_report`."""
        return {
            **asdict(self),
            "passed": self.passed,
            "total": self.total,
            "pass_rate": round(self.pass_rate, 4),
            "cost_usd": round(self.cost_usd, 6),
            "seconds": round(self.seconds, 2),
        }


def load_cases(path: str | Path) -> list[Case]:
    """Read the cases of a YAML, JSON or JSON Lines file.

    Raises:
        ValueError: The file is not a list of valid cases with different ids.
    """
    source = Path(path)
    text = source.read_text(encoding="utf-8")
    try:
        if source.suffix == ".jsonl":
            data: Any = [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            data = yaml.safe_load(text)  # JSON is YAML too
    except (yaml.YAMLError, json.JSONDecodeError) as exc:
        msg = f"{source}: {exc}"
        raise ValueError(msg) from exc
    if isinstance(data, dict):
        data = data.get("cases")
    if not isinstance(data, list) or not data:
        msg = f"{source}: expected a list of cases, or a mapping with 'cases'"
        raise ValueError(msg)
    cases = []
    for number, item in enumerate(data, 1):
        try:
            case = Case.model_validate(item)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(part) for part in first["loc"])
            name = item.get("id", number) if isinstance(item, dict) else number
            msg = f"{source}: case {name}: {where + ': ' if where else ''}{first['msg']}"
            raise ValueError(msg) from exc
        if case.repo is not None:
            case._folder = source.parent
        cases.append(case)
    ids = [case.id for case in cases]
    twice = sorted({i for i in ids if ids.count(i) > 1})
    if twice:
        msg = f"{source}: two cases have the id {', '.join(twice)}"
        raise ValueError(msg)
    return cases


def load_target(spec: str) -> tuple[Any, Any]:
    """Import ``path/to/app.py:name`` or ``package.module:name``.

    Returns:
        The named object and its module, where check functions are looked up.

    Raises:
        ValueError: There is no such module or name.
    """
    place, _, name = spec.rpartition(":")
    if not place or not name:
        msg = f"{spec!r} should look like path/to/app.py:agent or package.module:agent"
        raise ValueError(msg)
    if place.endswith(".py"):
        file = Path(place).resolve()
        found = importlib.util.spec_from_file_location(file.stem, file)
        if not file.is_file() or found is None or found.loader is None:
            msg = f"There is no file {place}"
            raise ValueError(msg)
        if str(file.parent) not in sys.path:
            sys.path.insert(0, str(file.parent))  # as `python file.py` does
        module = importlib.util.module_from_spec(found)
        sys.modules[file.stem] = module
        found.loader.exec_module(module)
    else:
        if "" not in sys.path:
            sys.path.insert(0, "")
        try:
            module = importlib.import_module(place)
        except ModuleNotFoundError as exc:
            msg = f"There is no module {exc.name}"
            raise ValueError(msg) from exc
    if not hasattr(module, name):
        msg = f"{place} has no {name!r}"
        raise ValueError(msg)
    return getattr(module, name), module


async def score(
    target: Any,
    cases: Sequence[Case],
    *,
    name: str = "",
    functions: Any = None,
    repeat: int = 1,
    jobs: int = 1,
    max_cost_usd: float | None = None,
    on_scored: Callable[[Scored], None] | None = None,
) -> ScoreReport:
    """Run *target* on every case and check its answers.

    Args:
        target: The agent or function to score; see the module's description.
        cases: From :func:`load_cases`.
        name: How the report names the target.
        functions: Module, object or mapping that holds the check functions.
        repeat: How often to try each case. A model does not always answer the same.
        jobs: How many tries to run at the same time.
        max_cost_usd: Start no further try once this much is spent.
        on_scored: Called after each try.

    Raises:
        ValueError: A case names a check function that does not exist.
    """
    checkers = {
        check.function: _find_function(functions, check.function)
        for case in cases
        for check in case.checks
        if check.function is not None
    }
    slots = asyncio.Semaphore(max(1, jobs))
    results: list[Scored | None] = [None] * (len(cases) * max(1, repeat))
    spent = 0.0

    async def _try(index: int, case: Case) -> None:
        nonlocal spent
        async with slots:
            if max_cost_usd is not None and spent >= max_cost_usd:
                return
            scored = await _score_case(target, case, checkers)
            spent += scored.cost_usd
            results[index] = scored
            if on_scored is not None:
                on_scored(scored)

    tries = [case for case in cases for _ in range(max(1, repeat))]
    await asyncio.gather(*(_try(index, case) for index, case in enumerate(tries)))
    return ScoreReport(
        target=name,
        results=[r for r in results if r is not None],
        not_run=[case.id for case, r in zip(tries, results, strict=True) if r is None],
    )


def _find_function(place: Any, name: str) -> Callable[[Answer], Any]:
    found = place.get(name) if isinstance(place, Mapping) else getattr(place, name, None)
    if not callable(found):
        msg = f"The cases use the check function {name!r}, which is not beside the target"
        raise ValueError(msg)
    checker: Callable[[Answer], Any] = found
    return checker


async def _score_case(
    target: Any, case: Case, checkers: Mapping[str, Callable[[Answer], Any]]
) -> Scored:
    started = time.monotonic()
    agent: Agent | None = None
    try:
        given = await _ask(target, case)
        if isinstance(given, Agent):
            agent = given
            given = await _run_agent(agent, case)
    except Exception as exc:  # noqa: BLE001 - one broken case must not end the others
        return Scored(
            case.id,
            case.digest(),
            passed=False,
            reason=f"{type(exc).__name__}: {exc}",
            seconds=time.monotonic() - started,
        )
    seconds = time.monotonic() - started
    run = given if isinstance(given, RunResult) else None
    answer = Answer(case, run.message, run.output, run) if run else _direct_answer(case, given)
    if run is not None and not (run.ok and (case.verify_command is None or run.verified)):
        checks = [CheckResult("run", passed=False, detail=str(run))]  # no answer to check
    else:
        checks = [await _check(check, answer, checkers, agent) for check in case.checks]
    failed = [c for c in checks if not c.passed]
    return Scored(
        case.id,
        case.digest(),
        passed=not failed,
        reason="; ".join(f"{c.check}: {c.detail}" if c.detail else c.check for c in failed),
        checks=checks,
        answer=answer.text[:ANSWER_CHARS],
        cost_usd=run.cost_usd if run else 0.0,
        tokens=run.total_tokens if run else 0,
        seconds=seconds,
        run_id=run.run_id if run else "",
    )


async def _ask(target: Any, case: Case) -> Any:
    """The agent to run, or the answer, from whatever was given to score."""
    if isinstance(target, Agent):
        return target
    if not callable(target):
        msg = f"Cannot score a {type(target).__name__}: give an Agent or a function"
        raise TypeError(msg)
    arguments = [case] if inspect.signature(target).parameters else []
    if inspect.iscoroutinefunction(target):
        return await target(*arguments)
    # A thread, because run_sync needs a thread without an event loop.
    given = await asyncio.to_thread(target, *arguments)
    return await given if inspect.isawaitable(given) else given


async def _run_agent(agent: Agent, case: Case) -> RunResult:
    return await agent._run_on_copy(
        case.input,
        repo=case.repo_path,
        verify_command=case.verify_command,
        files=case.files,
        outputs=case.outputs,
        protected_paths=case.protected_paths,
    )


def _direct_answer(case: Case, given: Any) -> Answer:
    return Answer(case, given if isinstance(given, str) else _as_json(given), given)


def _as_json(value: Any) -> str:
    return json.dumps(to_jsonable_python(value, fallback=str), ensure_ascii=False)


async def _check(
    check: Check,
    answer: Answer,
    checkers: Mapping[str, Callable[[Answer], Any]],
    agent: Agent | None,
) -> CheckResult:
    label = check.label()
    try:
        detail = await _problem(check, answer, checkers, agent)
    except Exception as exc:  # noqa: BLE001 - a check that breaks is a check that fails
        detail = f"{type(exc).__name__}: {exc}"
    return CheckResult(label, passed=detail is None, detail=detail or "")


async def _problem(
    check: Check,
    answer: Answer,
    checkers: Mapping[str, Callable[[Answer], Any]],
    agent: Agent | None,
) -> str | None:
    """Why *answer* fails *check*, or ``None`` when it passes."""
    text = answer.text.casefold()
    if check.contains is not None:
        return None if check.contains.casefold() in text else "the answer does not have it"
    if check.not_contains is not None:
        return "the answer has it" if check.not_contains.casefold() in text else None
    if check.function is not None:
        given = await asyncio.to_thread(checkers[check.function], answer)
        given = await given if inspect.isawaitable(given) else given
        if isinstance(given, str):
            return given or None
        return None if given else "it said no"
    if check.command is not None:
        return await _command_problem(check.command, answer, agent)
    return _difference(check.output, to_jsonable_python(answer.output, fallback=str))


def _difference(expected: Any, given: Any) -> str | None:
    if isinstance(expected, dict) and isinstance(given, dict):
        wrong = {k: given.get(k) for k, v in expected.items() if k not in given or given[k] != v}
        return f"got {_as_json(wrong)}" if wrong else None
    return None if expected == given else f"got {_as_json(given)}"


async def _command_problem(command: str, answer: Answer, agent: Agent | None) -> str | None:
    """Run *command* in the sandbox: the folder holds files that a model wrote."""
    from agent_forge.agent.runner import build_sandbox_config
    from agent_forge.config import load_config
    from agent_forge.sandbox.factory import create_sandbox

    with tempfile.TemporaryDirectory(prefix="agent-forge-score-") as folder:
        root = Path(folder).resolve()
        files: dict[str, bytes] = dict(answer.result.artifacts) if answer.result else {}
        files["answer.txt"] = answer.text.encode()
        files["output.json"] = _as_json(answer.output).encode()
        files["change.patch"] = (answer.result.patch if answer.result else "").encode(
            errors="surrogateescape"
        )
        for name, content in files.items():
            target = (root / name).resolve()
            if not target.is_relative_to(root):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        config = build_sandbox_config(
            agent.config if agent is not None else load_config(), repo_path=folder
        )
        make = agent.sandbox_factory if agent is not None else None
        sandbox = (make or create_sandbox)(config)
        try:
            await sandbox.start(folder, config)
            done = await sandbox.exec(command, timeout_seconds=COMMAND_SECONDS)
        finally:
            await sandbox.stop()
    if done.exit_code == 0:
        return None
    printed = (done.stdout + done.stderr).strip()[-500:]
    return f"exit code {done.exit_code}" + (f": {printed}" if printed else "")


# -- Two reports -------------------------------------------------------------


@dataclass(frozen=True)
class Comparison:
    """What changed between two reports, on the cases both of them ran."""

    improved: list[str]
    worse: list[str]
    same: list[str]
    not_compared: list[str]
    """Cases that only one report has, or that changed in between."""
    before_rate: float
    after_rate: float
    before_cost_usd: float
    after_cost_usd: float


def load_report(path: str | Path) -> ScoreReport:
    """Read a report that ``agent-forge score run --report`` wrote.

    Raises:
        ValueError: The file is not such a report.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data["schema"] != SCHEMA:
            msg = f"{path}: expected a {SCHEMA} report"
            raise ValueError(msg)
        results = [
            Scored(**{**item, "checks": [CheckResult(**c) for c in item["checks"]]})
            for item in data["results"]
        ]
        return ScoreReport(data["target"], results, list(data["not_run"]))
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        msg = f"{path}: not a score report ({exc})"
        raise ValueError(msg) from exc


def compare(before: ScoreReport, after: ScoreReport) -> Comparison:
    """Compare two reports case by case, by the share of tries that passed."""
    old, new = _by_case(before), _by_case(after)
    shared = [key for key in new if key in old]
    improved: list[str] = []
    worse: list[str] = []
    same: list[str] = []
    for key in shared:
        was, now = _rate(old[key]), _rate(new[key])
        (improved if now > was else worse if now < was else same).append(key[0])
    return Comparison(
        improved=improved,
        worse=worse,
        same=same,
        not_compared=sorted({key[0] for key in {*old, *new} - set(shared)}),
        before_rate=_rate([r for key in shared for r in old[key]]),
        after_rate=_rate([r for key in shared for r in new[key]]),
        before_cost_usd=sum(r.cost_usd for key in shared for r in old[key]),
        after_cost_usd=sum(r.cost_usd for key in shared for r in new[key]),
    )


def _by_case(report: ScoreReport) -> dict[tuple[str, str], list[Scored]]:
    found: dict[tuple[str, str], list[Scored]] = {}
    for result in report.results:
        found.setdefault((result.case, result.digest), []).append(result)
    return found


def _rate(results: Sequence[Scored]) -> float:
    return sum(r.passed for r in results) / len(results) if results else 0.0
