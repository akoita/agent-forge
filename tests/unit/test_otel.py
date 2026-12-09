"""OpenTelemetry GenAI span export (#288).

A scripted model drives a real run through the public ``Agent``; its journal
becomes ``invoke_agent`` → ``chat`` / ``execute_tool`` spans. One test sends
them over OTLP/HTTP to a local collector and decodes the protobuf request.
"""

from __future__ import annotations

import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

pytest.importorskip("opentelemetry.sdk")

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from opentelemetry.trace import SpanKind, StatusCode

from agent_forge import (
    Agent,
    ExecResult,
    FileSessionStore,
    LLMProvider,
    LLMResponse,
    Sandbox,
    TokenUsage,
    ToolCall,
)
from agent_forge.agent.journal import load_journal_entries, resolve_journal_path
from agent_forge.config import ForgeConfig
from agent_forge.observability import genai_semconv as sc
from agent_forge.observability.otel import export_run_journal, spans_from_journal
from agent_forge.observability.trace_context import (
    activate,
    deactivate,
    parse_traceparent,
    trace_for_run,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

FIXED_SOURCE = "def add(a, b):\n    return a + b\n"


class _ScriptedModel(LLMProvider):
    """Writes the fix, then stops."""

    def __init__(self) -> None:
        self.turn = 0

    async def complete(self, messages: Any, tools: Any = None, config: Any = None) -> LLMResponse:
        self.turn += 1
        if self.turn == 1:
            return LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="w1",
                        name="write_file",
                        arguments={"path": "calc.py", "content": FIXED_SOURCE},
                    )
                ],
                usage=TokenUsage(11, 7, 18),
                finish_reason="tool_calls",
                model="claude-haiku-5-5",
            )
        return LLMResponse(
            content="Fixed add().",
            tool_calls=[],
            usage=TokenUsage(13, 5, 18),
            finish_reason="stop",
            model="claude-haiku-5-5",
        )

    async def stream(self, messages: Any, tools: Any = None, config: Any = None) -> Any:
        yield await self.complete(messages, tools, config)


class _FolderSandbox(Sandbox):
    """Maps /workspace onto a folder. Test stand-in, not isolated."""

    root: Path | None = None

    async def start(self, repo_path: str, config: Any = None) -> None:
        self.root = Path(repo_path)

    def _path(self, path: str) -> Path:
        assert self.root is not None
        return self.root / str(path).replace("/workspace", "", 1).lstrip("/")

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        proc = subprocess.run(  # noqa: S603
            ["bash", "-c", command.replace("/workspace", str(self.root))],  # noqa: S607
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        return ExecResult(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)

    async def read_file(self, path: str) -> str:
        return self._path(path).read_text()

    async def write_file(self, path: str, content: str) -> None:
        target = self._path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    async def stop(self) -> None:
        return None

    async def is_alive(self) -> bool:
        return self.root is not None


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TRACEPARENT", raising=False)
    path = tmp_path / "repo"
    path.mkdir()
    (path / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    git = ["git", "-C", str(path), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)  # noqa: S603
    subprocess.run([*git, "add", "-A"], check=True)  # noqa: S603
    subprocess.run([*git, "commit", "-qm", "init"], check=True)  # noqa: S603
    return path


def _run(repo: Path, store: Path, *, otel: bool = False, capture: bool = False) -> str:
    config = ForgeConfig()
    config.skills.enabled = False
    config.telemetry.otel_enabled = otel
    config.telemetry.capture_content = capture
    agent = Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        config=config,
        sandbox_factory=lambda _cfg: _FolderSandbox(),
        provider_factory=lambda _provider, _key: _ScriptedModel(),
        session_store=FileSessionStore(store),
        max_iterations=4,
    )
    check = "python3 -c 'from calc import add; assert add(2, 3) == 5'"
    result = agent.run_sync("Fix add()", repo=repo, verify_command=check)
    assert result.state == "completed"
    return result.run_id


def _entries(run_id: str, store: Path) -> list[Any]:
    entries, _ = load_journal_entries(resolve_journal_path(run_id, base_dir=store))
    return entries


def test_journal_becomes_an_invoke_agent_tree(repo: Path, tmp_path: Path) -> None:
    store = tmp_path / "store"
    run_id = _run(repo, store)
    spans = spans_from_journal(_entries(run_id, store), provider="anthropic")

    root, *children = spans
    assert root.name == "invoke_agent agent-forge"
    assert root.parent_span_id == ""
    assert root.attributes[sc.OPERATION_NAME] == "invoke_agent"
    assert root.attributes[sc.CONVERSATION_ID] == run_id
    assert root.attributes[sc.USAGE_INPUT_TOKENS] == 24
    assert root.attributes[sc.USAGE_OUTPUT_TOKENS] == 12
    assert not root.error
    names = [span.name for span in children]
    assert names.count("chat claude-haiku-5-5") == 2
    assert "execute_tool write_file" in names
    assert {span.parent_span_id for span in children} == {root.span_id}
    assert {span.trace_id for span in spans} == {root.trace_id}
    tool = next(span for span in children if span.name == "execute_tool write_file")
    assert tool.attributes[sc.TOOL_CALL_ID] == "w1"
    for span in spans:
        assert span.start_ns <= span.end_ns
        assert sc.OUTPUT_MESSAGES not in span.attributes
        assert sc.TOOL_CALL_ARGUMENTS not in span.attributes


def test_content_is_added_only_when_asked(repo: Path, tmp_path: Path) -> None:
    store = tmp_path / "store"
    run_id = _run(repo, store)
    spans = spans_from_journal(_entries(run_id, store), provider="anthropic", capture_content=True)
    tool = next(span for span in spans if span.name == "execute_tool write_file")
    assert "return a + b" in tool.attributes[sc.TOOL_CALL_ARGUMENTS]
    chat = next(span for span in spans if span.name.startswith("chat"))
    assert sc.OUTPUT_MESSAGES in chat.attributes


def test_sdk_exports_the_same_ids(repo: Path, tmp_path: Path) -> None:
    store = tmp_path / "store"
    run_id = _run(repo, store)
    entries = _entries(run_id, store)
    exporter = InMemorySpanExporter()
    sent = export_run_journal(entries, provider="anthropic", exporter=exporter)

    finished = exporter.get_finished_spans()
    assert len(finished) == sent
    root = next(span for span in finished if span.name.startswith("invoke_agent"))
    trace = entries[0].data["trace"]
    assert format(root.context.trace_id, "032x") == trace["trace_id"]
    assert format(root.context.span_id, "016x") == trace["span_id"]
    assert root.parent is None
    chat = next(span for span in finished if span.name.startswith("chat"))
    assert chat.kind == SpanKind.CLIENT
    assert chat.parent is not None and chat.parent.span_id == root.context.span_id
    assert root.status.status_code != StatusCode.ERROR
    assert root.resource.attributes["service.name"] == "agent-forge"


def test_child_runs_nest_under_the_active_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRACEPARENT", raising=False)
    parent = trace_for_run("parent-run")
    assert parent.parent_span_id == ""
    token = activate(parent)
    try:
        child = trace_for_run("child-run")
    finally:
        deactivate(token)
    assert child.trace_id == parent.trace_id
    assert child.parent_span_id == parent.span_id
    assert trace_for_run("child-run") == trace_for_run("child-run")
    assert trace_for_run("other-run").trace_id != parent.trace_id


def test_traceparent_places_a_run_under_an_outside_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    outside = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    monkeypatch.setenv("TRACEPARENT", outside)
    trace = trace_for_run("run-1")
    assert (trace.trace_id, trace.parent_span_id) == parse_traceparent(outside)
    assert trace.traceparent.startswith("00-0af7651916cd43dd8448eb211c80319c-")
    assert parse_traceparent("00-" + "0" * 32 + "-b7ad6b7169203331-01") is None
    assert parse_traceparent("garbage") is None


class _Collector(BaseHTTPRequestHandler):
    requests: ClassVar[list[ExportTraceServiceRequest]] = []

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        request = ExportTraceServiceRequest()
        request.ParseFromString(body)
        type(self).requests.append(request)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-protobuf")
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        return None


@pytest.fixture
def collector(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[ExportTraceServiceRequest]]:
    _Collector.requests = []
    server = HTTPServer(("127.0.0.1", 0), _Collector)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", f"http://{host}:{port}")
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    try:
        yield _Collector.requests
    finally:
        server.shutdown()


def test_run_with_telemetry_on_reaches_an_otlp_collector(
    repo: Path, tmp_path: Path, collector: list[ExportTraceServiceRequest]
) -> None:
    run_id = _run(repo, tmp_path / "store", otel=True)

    spans = [
        span
        for request in collector
        for resource in request.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]
    by_name = {span.name: span for span in spans}
    root = by_name["invoke_agent agent-forge"]
    assert root.parent_span_id == b""
    attrs = {a.key: a.value for a in root.attributes}
    assert attrs[sc.CONVERSATION_ID].string_value == run_id
    assert attrs[sc.PROVIDER_NAME].string_value == "anthropic"
    tool = by_name["execute_tool write_file"]
    assert tool.parent_span_id == root.span_id
    chat = by_name["chat claude-haiku-5-5"]
    assert chat.parent_span_id == root.span_id
    assert chat.kind == chat.SPAN_KIND_CLIENT
    resource_attrs = {
        a.key: a.value.string_value for a in collector[0].resource_spans[0].resource.attributes
    }
    assert resource_attrs["service.name"] == "agent-forge"
    assert collector[0].resource_spans[0].scope_spans[0].schema_url == sc.SCHEMA_URL


def test_a_failing_collector_does_not_fail_the_run(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    assert _run(repo, tmp_path / "store", otel=True)
    assert os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"].endswith(":9")


def test_environment_turns_telemetry_and_other_sections_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_forge.config import load_config

    monkeypatch.setenv("AGENT_FORGE_TELEMETRY_OTEL_ENABLED", "true")
    monkeypatch.setenv("AGENT_FORGE_TELEMETRY_CAPTURE_CONTENT", "true")
    monkeypatch.setenv("AGENT_FORGE_SKILLS_ENABLED", "false")
    monkeypatch.setenv("AGENT_FORGE_HOOKS_ENABLED", "false")
    config = load_config()
    assert config.telemetry.otel_enabled
    assert config.telemetry.capture_content
    assert not config.skills.enabled
    assert not config.hooks.enabled
