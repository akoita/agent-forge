"""Tests for a thread's request to reach named hosts (ADR-055)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.approvals import ApprovalGate, ApprovalRequest
from agent_forge.orchestration.events import Event, EventType
from agent_forge.orchestration.super_agent import TicketState
from agent_forge.orchestration.super_agent_dispatcher import _granted_hosts
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.orchestration.super_agent_work import (
    GRANTED_HOSTS_KEY,
    WorkerExecutionResult,
    _isolated_sandbox_config,
    _worker_scope,
)
from agent_forge.sandbox.network_policy import EgressPolicy
from agent_forge.super_agent.super_thread_network import lacked_network
from agent_forge.super_agent.super_threads import ThreadError, ThreadService
from agent_forge.super_agent.supervisor import _Actions
from agent_forge.tools.sandbox_permission import (
    HOST_ACCESS_CATEGORY,
    RequestHostAccessTool,
    is_session_grantable,
    validate_thread_host,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from agent_forge.super_agent.super_dispatch import DispatchRequest, DispatchResult

# The thread service tests share their git repo fixture and helpers.
from waiting import polling

from tests.unit.test_super_threads import _init_repo


class _NetworkSandbox:
    """Records the network modes a tool asks for, like a sandbox with an egress proxy."""

    supports_network_modes = True

    def __init__(self, network_mode: str = "off") -> None:
        self.network_mode = network_mode
        self.calls: list[tuple[str, list[str]]] = []

    async def set_network_mode(self, mode: str, *, extra_domains: Any = ()) -> EgressPolicy:
        self.calls.append((mode, list(extra_domains)))
        return EgressPolicy(mode="allowlist", domains=tuple(extra_domains))


class _OfflineOnlySandbox:
    supports_network_modes = False


def test_thread_hosts_must_be_exact_public_names() -> None:
    assert validate_thread_host("Upload.Wikimedia.org.") == "upload.wikimedia.org"
    for bad in ("*.wikimedia.org", "https://x.org", "x.org:443", "127.0.0.1", "localhost", ""):
        with pytest.raises(ValueError, match=r"."):
            validate_thread_host(bad)


def test_host_grants_add_up_within_a_run_and_never_open_the_network() -> None:
    async def scenario() -> None:
        tool = RequestHostAccessTool()
        sandbox = _NetworkSandbox()
        first = await tool.execute(
            {"hosts": ["upload.wikimedia.org"], "reason": "fetch a thumbnail"}, sandbox
        )
        assert first.exit_code == 0
        second = await tool.execute({"hosts": ["commons.wikimedia.org"], "reason": "API"}, sandbox)
        assert second.exit_code == 0
        # From no network, exactly the named hosts: no package registries come with them.
        assert sandbox.calls == [
            ("", ["upload.wikimedia.org"]),
            ("", ["upload.wikimedia.org", "commons.wikimedia.org"]),
        ]
        assert tool.granted_hosts == ("upload.wikimedia.org", "commons.wikimedia.org")
        assert "until this run ends" in first.output
        # An unknown-host error after a grant means the program ignores the proxy.
        assert "ignores HTTPS_PROXY" in first.output

    asyncio.run(scenario())


def test_host_grant_keeps_registries_a_thread_already_had() -> None:
    async def scenario() -> None:
        sandbox = _NetworkSandbox("registries")
        result = await RequestHostAccessTool().execute(
            {"hosts": ["api.example.com"], "reason": "x"}, sandbox
        )
        assert result.exit_code == 0
        assert sandbox.calls == [("allowlist", ["api.example.com"])]

    asyncio.run(scenario())


def test_exact_hosts_mode_allows_only_the_named_hosts(tmp_path: Path) -> None:
    from agent_forge.sandbox.network_policy import EXACT_HOSTS_MODE, resolve_egress_policy

    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    policy = resolve_egress_policy(
        EXACT_HOSTS_MODE,
        network_enabled=False,
        allowed_egress_domains=["upload.wikimedia.org"],
        repo_path=tmp_path,
    )
    assert policy is not None
    assert policy.domains == ("upload.wikimedia.org",)
    assert not policy.allow_any_public


def test_what_is_shown_is_what_is_granted() -> None:
    long_host = "docs." + "a" * 60 + "." + "b" * 60 + ".example.com"
    arguments = {
        "hosts": ["Docs.Python.org", " ", "", " ", " ", "other.example.com", long_host],
        "reason": "x",
    }
    hosts = ("docs.python.org", "other.example.com", long_host)

    async def scenario() -> None:
        tool = RequestHostAccessTool()
        service = ThreadService(dispatch_fn=None)
        request = ApprovalRequest(
            tool_name=tool.name,
            arguments={**arguments, "reason": "docs\x1b[2K\nonly"},
            category=HOST_ACCESS_CATEGORY,
            reason="",
        )
        asked = asyncio.create_task(service.ask_host_access("tkt-1", request))
        await asyncio.sleep(0)
        shown = service._rt("tkt-1").host_request
        answer = service._rt("tkt-1").host_answer
        assert shown is not None
        assert answer is not None
        assert tuple(shown["hosts"]) == hosts
        assert shown["reason"] == "docs [2K only"
        answer.set_result(True)
        assert await asked
        sandbox = _NetworkSandbox()
        await tool.execute(arguments, sandbox)
        assert sandbox.calls == [("", list(hosts))]
        assert all(host in tool.approval_summary(arguments) for host in hosts)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "hosts",
    [
        ["*.example.com"],
        ["a.example.com", "https://b.example.com"],
        [],
        [f"h{i}.io" for i in range(6)],
    ],
)
def test_an_invalid_request_is_refused_before_anyone_is_asked(hosts: list[str]) -> None:
    asked: list[ApprovalRequest] = []

    async def ask(request: ApprovalRequest) -> bool:
        asked.append(request)
        return True

    async def scenario() -> None:
        gate = ApprovalGate(mode="prompt", callback=ask)
        tool = RequestHostAccessTool()
        arguments = {"hosts": hosts, "reason": "x"}
        _request, decision = await gate.evaluate(tool.name, arguments, tool=tool)
        assert decision is not None
        assert not decision.approved
        assert decision.decided_by == "policy:invalid_request"
        assert decision.reason
        assert not gate.person_decides(tool.name, arguments, tool=tool)

    asyncio.run(scenario())
    assert asked == []


def test_host_request_refuses_wildcards_too_many_hosts_and_fixed_sandboxes() -> None:
    async def scenario() -> None:
        tool = RequestHostAccessTool()
        sandbox = _NetworkSandbox()
        wildcard = await tool.execute({"hosts": ["*.example.com"], "reason": "x"}, sandbox)
        assert wildcard.exit_code == 1
        many = await tool.execute({"hosts": [f"h{i}.example.com" for i in range(6)]}, sandbox)
        assert many.exit_code == 1
        none = await tool.execute({"hosts": [], "reason": "x"}, sandbox)
        assert none.exit_code == 1
        fixed = await tool.execute(
            {"hosts": ["example.com"], "reason": "x"},
            _OfflineOnlySandbox(),  # type: ignore[arg-type]
        )
        assert fixed.exit_code == 1
        assert sandbox.calls == []
        assert tool.granted_hosts == ()

    asyncio.run(scenario())


def test_host_request_always_asks_and_is_never_granted_for_the_session() -> None:
    tool = RequestHostAccessTool()
    assert tool.approval_mode == "prompt"
    assert tool.approval_category == HOST_ACCESS_CATEGORY
    assert not is_session_grantable(HOST_ACCESS_CATEGORY)
    summary = tool.approval_summary({"hosts": ["a.example.com"], "reason": "Read the API."})
    assert "a.example.com" in summary
    assert "until its run ends" in summary


def test_gate_passes_only_the_listed_categories_to_its_callback() -> None:
    asked: list[str] = []

    async def approver(request: ApprovalRequest) -> bool:
        asked.append(request.category)
        return True

    gate = ApprovalGate(
        mode="prompt", callback=approver, callback_categories=frozenset({HOST_ACCESS_CATEGORY})
    )
    assert gate.can_ask(HOST_ACCESS_CATEGORY)
    assert not gate.can_ask("file_deletion")
    assert not ApprovalGate(mode="prompt").can_ask(HOST_ACCESS_CATEGORY)
    assert not ApprovalGate(mode="deny", callback=approver).can_ask(HOST_ACCESS_CATEGORY)

    async def scenario() -> None:
        _req, allowed = await gate.evaluate(
            "request_host_access",
            {"hosts": ["a.example.com"], "reason": "x"},
            tool=RequestHostAccessTool(),
        )
        assert allowed is not None and allowed.approved and allowed.decided_by == "human"
        _req, refused = await gate.evaluate("run_shell", {"command": "rm -rf build"})
        assert refused is not None and not refused.approved
        assert refused.decided_by == "policy:no_approver"

    asyncio.run(scenario())
    assert asked == [HOST_ACCESS_CATEGORY]


def test_worker_prompt_mentions_host_requests_only_when_someone_can_answer() -> None:
    with_hosts = _worker_scope(
        is_read_only=False, is_investigation=True, thread_network="off", can_request_hosts=True
    )
    assert "request_host_access" in with_hosts
    without = _worker_scope(is_read_only=False, is_investigation=True, thread_network="off")
    assert "request_host_access" not in without
    read_only = _worker_scope(
        is_read_only=True, is_investigation=False, thread_network="off", can_request_hosts=True
    )
    assert "request_host_access" not in read_only


class _AskingWorker:
    """A fake dispatch whose worker asks to reach a host, then records the answer."""

    def __init__(self) -> None:
        self.answers: list[bool] = []
        self.categories: list[str] = []
        self.after_answer: Callable[[str], Awaitable[None]] | None = None

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        ledger, _ = load_super_ledger(request.root)
        ticket = next(
            t
            for t in ledger.list_tickets(parent_input_id=request.parent_input_id)
            if t.state == TicketState.ADMITTED
        )
        tid = ticket.ticket_id
        ledger.transition_ticket(tid, TicketState.DISPATCHED, attempts=1)
        if request.event_sink is not None:
            await request.event_sink(
                Event(type=EventType.ITERATION_STARTED, run_id=f"{tid}-a1", data={})
            )
        assert request.host_approver is not None
        other = ApprovalRequest(
            tool_name="run_shell", arguments={}, category="file_deletion", reason="rm"
        )
        self.answers.append(await request.host_approver(other))
        ask = ApprovalRequest(
            tool_name="request_host_access",
            arguments={"hosts": ["upload.wikimedia.org"], "reason": "Fetch the test image."},
            category=HOST_ACCESS_CATEGORY,
            reason="",
        )
        self.answers.append(await request.host_approver(ask))
        if self.after_answer is not None:
            await self.after_answer(tid)
        ledger.transition_ticket(tid, TicketState.FAILED, blocked_reason="done")
        return {"ready_for_review": [], "integrated": [], "blocked": [], "failed": [tid]}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )
    return _init_repo(tmp_path / "repo")


async def _wait_for_request(service: ThreadService, repo: Path, tid: str) -> dict[str, Any]:
    for _ in polling():
        item = next(t for t in service.list_threads(repo) if t["id"] == tid)
        if item.get("host_request"):
            return item
        await asyncio.sleep(0.01)
    raise AssertionError("the thread never asked")


@pytest.mark.parametrize("allow", [True, False])
def test_thread_shows_the_request_and_passes_the_users_answer(repo: Path, allow: bool) -> None:
    async def scenario() -> None:
        worker = _AskingWorker()
        service = ThreadService(dispatch_fn=worker)
        item = await service.start_thread(repo, title="Net", instructions="curl a host")
        tid = item["id"]
        waiting = await _wait_for_request(service, repo, tid)
        assert waiting["status"] == "needs_you"
        assert waiting["host_request"]["hosts"] == ["upload.wikimedia.org"]
        assert "upload.wikimedia.org" in waiting["detail"]
        with pytest.raises(ThreadError):
            await service.answer_host_request(repo, tid, allow=True, request_id="not-this-one")
        await service.answer_host_request(
            repo, tid, allow=allow, request_id=waiting["host_request"]["id"]
        )
        await service.wait(repo, ticket_ids=[tid], timeout_seconds=30)
        assert worker.answers == [False, allow]
        after = next(t for t in service.list_threads(repo) if t["id"] == tid)
        assert after["host_request"] is None
        texts = [a["text"] for a in service.detail(repo, tid)["activity"]]
        assert any(("allowed" if allow else "declined") in t for t in texts)
        # Without the host, the card offers the setting until the folder has a network.
        assert after["lacked_network"] is not allow
        service.update_settings(repo, verify_command=None, network="registries")
        assert not service.list_threads(repo)[0]["lacked_network"]
        with pytest.raises(ThreadError):
            await service.answer_host_request(repo, tid, allow=True)

    asyncio.run(scenario())


def test_unanswered_request_is_declined_after_the_timeout(repo: Path) -> None:
    async def scenario() -> None:
        worker = _AskingWorker()
        service = ThreadService(dispatch_fn=worker)
        service._host_request_timeout = 0.05
        item = await service.start_thread(repo, title="Net", instructions="curl a host")
        await service.wait(repo, ticket_ids=[item["id"]], timeout_seconds=30)
        assert worker.answers == [False, False]
        texts = [a["text"] for a in service.detail(repo, item["id"])["activity"]]
        assert any("No answer in time" in t for t in texts)
        assert service.list_threads(repo)[0]["lacked_network"]

    asyncio.run(scenario())


@pytest.mark.parametrize("allow", [True, False])
def test_the_super_agent_reads_what_the_user_answered(repo: Path, allow: bool) -> None:
    async def scenario() -> None:
        worker = _AskingWorker()
        service = ThreadService(dispatch_fn=worker)
        acts = _Actions(service=service, workspace=repo, provider=None, model=None)
        read: list[str] = []

        async def _read(tid: str) -> None:
            read.append(await acts.read({"thread_id": tid}))

        worker.after_answer = _read
        item = await service.start_thread(repo, title="Net", instructions="curl a host")
        waiting = await _wait_for_request(service, repo, item["id"])
        assert "waits for the user to allow or decline" in await acts.read(
            {"thread_id": item["id"]}
        )
        await service.answer_host_request(
            repo, item["id"], allow=allow, request_id=waiting["host_request"]["id"]
        )
        await service.wait(repo, ticket_ids=[item["id"]], timeout_seconds=30)
        said = "The user allowed for this run" if allow else "The user declined"
        assert f"{said}: upload.wikimedia.org" in read[0]

    asyncio.run(scenario())


def test_only_the_runs_own_check_gets_the_hosts_allowed_for_it() -> None:
    offline = _isolated_sandbox_config(None, "off", ["upload.wikimedia.org"])
    assert offline.allowed_egress_domains == ["upload.wikimedia.org"]
    assert (offline.network_mode, offline.network_enabled) == ("", False)
    registries = _isolated_sandbox_config(None, "registries", ["upload.wikimedia.org"])
    assert registries.network_mode == "allowlist"
    # A run that was allowed nothing leaves its check as closed as before.
    closed = _isolated_sandbox_config(None, "off", _granted_hosts(WorkerExecutionResult(True)))
    assert (closed.network_mode, closed.allowed_egress_domains) == ("off", [])
    granted = WorkerExecutionResult(True, metadata={GRANTED_HOSTS_KEY: ["a.example.com"]})
    assert _granted_hosts(granted) == ("a.example.com",)


def test_a_report_that_names_the_setting_offers_it_only_once_the_thread_stopped() -> None:
    report = ["Could not install. Pick Package registries only under Thread network."]
    assert lacked_network(None, "ready", report)
    assert not lacked_network(None, "running", report)
    assert not lacked_network(None, "merged", report)
    assert not lacked_network(None, "failed", ["2 tests failed"])


def test_offline_thread_that_can_ask_is_told_to_ask_not_to_give_up() -> None:
    from agent_forge.orchestration.super_agent_work import _worker_scope

    def scope(*, can_ask: bool) -> str:
        return _worker_scope(
            is_read_only=False,
            is_investigation=False,
            thread_network="off",
            can_request_hosts=can_ask,
        )

    assert "call request_host_access for the hosts" in scope(can_ask=True)
    # Telling it to finish and suggest a setting made threads never ask.
    assert "then ask for a rerun" not in scope(can_ask=True)
    assert "then ask for a rerun" in scope(can_ask=False)
    assert "request_host_access" not in scope(can_ask=False)
