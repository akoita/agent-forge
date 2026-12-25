"""One GitHub sign-in for Open PR and the agents, asked for where it is needed (#940)."""

from __future__ import annotations

import asyncio
import json
import stat
import subprocess
import time
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx
from click.testing import CliRunner
from fastapi.testclient import TestClient

from agent_forge.acp.server import ACPServer
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.agent.approvals import CONNECTION_CHANGE_CATEGORY, ApprovalGate
from agent_forge.agent.chat_super import ChatThreads, PullRequestAsker
from agent_forge.auth import CredentialStore, resolve_github_token
from agent_forge.cli import main
from agent_forge.config import ForgeConfig
from agent_forge.connections import ConnectionSetupError, ConnectionStore
from agent_forge.connections.github_sign_in import FORM_URL, sign_in, sign_in_offer
from agent_forge.connections.service import from_catalog
from agent_forge.super_agent import thread_pr
from agent_forge.super_agent.thread_pr import (
    GitHubSignInError,
    PullRequestError,
    open_pull_request,
)
from agent_forge.tools.base import ToolResult
from agent_forge.tools.create_pr import CreatePRTool
from agent_forge.tools.git_push import GitPushTool

from .test_super_threads import _FakeWorkers, _git, _init_repo

if TYPE_CHECKING:
    from pathlib import Path

_REPO_API = "https://api.github.com/repos/acme/app"
_PR = "https://github.com/acme/app/pull/7"
_PASTED = "tok-pasted-secret"
_FROM_GH = "tok-gh-secret"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )
    folder = _init_repo(tmp_path / "repo")
    _git(folder, "remote", "add", "origin", "https://github.com/acme/app.git")
    return folder


@pytest.fixture
def gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A signed-in GitHub CLI. Returns the file that records its calls."""
    folder = tmp_path / "bin"
    folder.mkdir()
    calls = tmp_path / "gh-calls"
    program = folder / "gh"
    program.write_text(f'#!/bin/sh\necho "$@" >> {calls}\necho {_FROM_GH}\n')
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(folder), prepend=":")
    return calls


@pytest.fixture
def pushed(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """Fake the push and the new pull request; returns the token each push would use."""
    tokens: list[str | None] = []

    async def _push(_self: object, _args: dict[str, Any], _sandbox: Any) -> ToolResult:
        tokens.append(resolve_github_token()[0])
        return ToolResult(output="", exit_code=0)

    async def _create(_self: object, _args: dict[str, Any], _sandbox: Any) -> ToolResult:
        return ToolResult(output=f"Created {_PR}", exit_code=0)

    monkeypatch.setattr(thread_pr.GitPushTool, "execute", _push)
    monkeypatch.setattr(thread_pr.CreatePRTool, "execute", _create)
    return tokens


def _github(status: int = 200, *, push: bool = True) -> respx.Route:
    return respx.get(_REPO_API).respond(status, json={"permissions": {"push": push}})


# --- signing in ---------------------------------------------------------------


@respx.mock
async def test_one_sign_in_serves_pull_requests_and_the_agents(repo: Path) -> None:
    route = _github()
    await sign_in("acme/app", source="token", token=f" {_PASTED}\n")
    assert route.calls.last.request.headers["authorization"] == f"Bearer {_PASTED}"
    assert resolve_github_token() == (_PASTED, "store")
    store = ConnectionStore()
    assert store.token(from_catalog("github"))[0] == _PASTED
    assert stat.S_IMODE(CredentialStore().path.stat().st_mode) == 0o600


def test_a_token_given_to_the_github_connection_opens_pull_requests_too() -> None:
    store = ConnectionStore()
    store.save_token(from_catalog("github"), _PASTED)
    assert resolve_github_token() == (_PASTED, "store")


def test_a_token_the_connection_kept_for_itself_still_counts() -> None:
    ConnectionStore().set_token("github", "tok-earlier")
    assert resolve_github_token() == ("tok-earlier", "store")
    ConnectionStore().save_token(from_catalog("github"), _PASTED)
    assert ConnectionStore().token(from_catalog("github"))[0] == _PASTED


def test_only_the_github_connection_shares_its_token() -> None:
    from agent_forge.auth import resolve_service_token

    CredentialStore().set("connection.npm", "tok-other-service")
    assert resolve_service_token("npm") == (None, "none")


@respx.mock
@pytest.mark.parametrize(
    ("status", "push", "why"),
    [
        (401, True, "did not accept"),
        (404, True, "cannot reach acme/app"),
        (200, False, "cannot push to acme/app"),
        (500, True, "answered 500"),
    ],
)
async def test_a_sign_in_that_does_not_work_keeps_the_one_before(
    status: int, push: bool, why: str
) -> None:
    CredentialStore().set("github", "tok-before")
    _github(status, push=push)
    with pytest.raises(ConnectionSetupError, match=why) as failed:
        await sign_in("acme/app", source="token", token=_PASTED)
    assert _PASTED not in str(failed.value)
    assert resolve_github_token()[0] == "tok-before"


@respx.mock
async def test_a_network_error_says_so_without_the_token() -> None:
    respx.get(_REPO_API).mock(side_effect=httpx.ConnectError("no route"))
    with pytest.raises(ConnectionSetupError, match="Could not reach GitHub"):
        await sign_in("acme/app", source="token", token=_PASTED)
    for bad in ("", "two words", "tök"):
        with pytest.raises(ConnectionSetupError):
            await sign_in("acme/app", source="token", token=bad)


def test_the_offer_checks_gh_without_reading_its_token(gh: Path) -> None:
    offer = sign_in_offer("acme/app")
    assert offer.gh
    assert offer.token_url == FORM_URL
    assert _FROM_GH not in json.dumps(offer.as_dict())
    assert gh.read_text().split() == ["auth", "token", "--hostname", "github.com"]
    assert CredentialStore().get("github") is None


# --- opening a pull request -----------------------------------------------------


async def test_nothing_is_pushed_before_the_sign_in(repo: Path, pushed: list[str | None]) -> None:
    with pytest.raises(GitHubSignInError, match="Sign in to GitHub") as needed:
        await open_pull_request(repo, branch="b", title="T", body="")
    assert needed.value.repo == "acme/app"
    assert pushed == []


@pytest.mark.parametrize(
    ("step", "error", "needs"),
    [
        ("GitPushTool", "Permission to acme/app.git denied to me. error: 403", "Contents"),
        ("CreatePRTool", "GitHub API error (403): not accessible", "Pull requests"),
    ],
)
async def test_a_missing_permission_is_named(
    repo: Path,
    pushed: list[str | None],
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    error: str,
    needs: str,
) -> None:
    async def _refuse(*_args: Any) -> ToolResult:
        return ToolResult(output="", error=error, exit_code=1)

    monkeypatch.setattr(getattr(thread_pr, step), "execute", _refuse)
    ConnectionStore().save_token(from_catalog("github"), _PASTED)
    with pytest.raises(GitHubSignInError, match=f"read and write access to {needs}"):
        await open_pull_request(repo, branch="b", title="T", body="")
    # A new sign-in cannot replace a token from the environment, so none is offered.
    monkeypatch.setenv("GITHUB_TOKEN", "tok-env")
    with pytest.raises(PullRequestError, match="The token in GITHUB_TOKEN") as refused:
        await open_pull_request(repo, branch="b", title="T", body="")
    assert not isinstance(refused.value, GitHubSignInError)


# --- agents still ask -------------------------------------------------------------


@pytest.mark.parametrize("tool", [GitPushTool(), CreatePRTool()])
async def test_an_agent_asks_before_each_write_with_this_sign_in(tool: Any) -> None:
    asked: list[str] = []

    async def _no(request: Any) -> bool:
        asked.append(request.category)
        return False

    ConnectionStore().save_token(from_catalog("github"), _PASTED)
    full_access = ApprovalGate(mode="auto", callback=_no)
    _, decision = await full_access.evaluate(tool.name, {"title": "T"}, tool=tool)
    assert decision is not None
    assert not decision.approved
    assert asked == [CONNECTION_CHANGE_CATEGORY]
    _, alone = await ApprovalGate(mode="auto").evaluate(tool.name, {"title": "T"}, tool=tool)
    assert alone is not None
    assert not alone.approved
    assert "GITHUB_TOKEN" in alone.reason


@pytest.mark.parametrize("tool", [GitPushTool(), CreatePRTool()])
async def test_a_token_set_for_automation_follows_the_approval_mode(
    tool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    CredentialStore().set("github", "tok-cli")  # agent-forge auth login github
    _, decision = await ApprovalGate(mode="auto").evaluate(tool.name, {"title": "T"}, tool=tool)
    assert decision is not None
    assert decision.approved
    _, asked = await ApprovalGate(mode="prompt").evaluate(tool.name, {"title": "T"}, tool=tool)
    assert asked is not None
    assert not asked.approved
    ConnectionStore().save_token(from_catalog("github"), _PASTED)
    monkeypatch.setenv("GITHUB_TOKEN", "tok-env")
    _, decision = await ApprovalGate(mode="auto").evaluate(tool.name, {"title": "T"}, tool=tool)
    assert decision is not None
    assert decision.approved


# --- Studio and the terminal --------------------------------------------------------


@respx.mock
def test_studio_signs_in_and_carries_on(
    repo: Path, gh: Path, pushed: list[str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    titles: list[str] = []

    async def _create(_self: object, args: dict[str, Any], _sandbox: Any) -> ToolResult:
        titles.append(args["title"])
        return ToolResult(output=f"Created {_PR}", exit_code=0)

    monkeypatch.setattr(thread_pr.CreatePRTool, "execute", _create)
    respx.route(host="testserver").pass_through()
    _github()
    app = create_acp_ws_app(
        workspace_root=repo,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token="t" * 32,
        sandbox_idle_timeout_seconds=None,
        config_loader=ForgeConfig,
        super_dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}),
    )
    with TestClient(app) as client:
        login = client.post("/auth/session", headers={"Authorization": "Bearer " + "t" * 32})
        headers = {"X-CSRF-Token": login.json()["csrfToken"]}
        threads = app.state.thread_service
        started = client.portal.call(_start, threads, repo)  # type: ignore[union-attr]
        url = f"/workspace/super/threads/{started}"
        deadline = time.monotonic() + 30
        while client.get(url).json()["status"] != "ready":
            assert time.monotonic() < deadline
            time.sleep(0.05)

        said = client.get(f"{url}/pull-request").json()
        assert said["title"] == "Bump"
        assert "none ran on this change" in said["body"]
        assert "Set VALUE to 2." not in said["body"]  # the task prompt
        assert client.post(f"{url}/pull-request", json=said).status_code == 403  # no CSRF
        blank = client.post(f"{url}/pull-request", json={**said, "title": " "}, headers=headers)
        assert blank.status_code == 400
        said["title"] = "Bump VALUE to 2"
        refused = client.post(f"{url}/pull-request", json=said, headers=headers)
        assert refused.status_code == 409
        offer = client.get(url).json()["integration"]
        assert offer["status"] == "sign_in"
        assert offer["sign_in"]["gh"] is True
        assert pushed == []

        sign_in_url = f"{url}/pull-request/sign-in"
        assert client.post(sign_in_url, json={"source": "gh"}).status_code == 403  # no CSRF
        unknown = client.post(sign_in_url, json={"source": "x"}, headers=headers)
        assert unknown.status_code == 400
        assert CredentialStore().get("github") is None

        done = client.post(sign_in_url, json={"source": "gh"}, headers=headers)
        assert done.status_code == 200, done.text
        assert done.json()["thread"]["pr_url"] == _PR
        assert pushed == [_FROM_GH]
        assert titles == ["Bump VALUE to 2"]  # what the user wrote outlives the sign-in
        assert _FROM_GH not in done.text + refused.text + client.get(url).text


async def _start(threads: Any, root: Path) -> str:
    item = await threads.start_thread(root, title="Bump", instructions="Set VALUE to 2.")
    return str(item["id"])


@respx.mock
@pytest.mark.parametrize("answer", [("token", _PASTED), None, "nobody"])
async def test_the_terminal_asks_and_carries_on(
    repo: Path, pushed: list[str | None], answer: Any
) -> None:
    _github()
    offers: list[Any] = []

    async def _ask(offer: Any) -> Any:
        offers.append(offer)
        return answer

    async def _yes(_text: Any) -> bool:
        return True

    chat = ChatThreads(
        str(repo),
        ForgeConfig(),
        say=lambda _line: None,
        dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}),
        ask_pr=None if answer == "nobody" else PullRequestAsker(sign_in=_ask, confirm=_yes),
    )
    thread_id = await _start(chat.service, repo)
    async with asyncio.timeout(30):
        while chat.service.list_threads(repo)[0]["status"] != "ready":
            await asyncio.sleep(0.02)
    said = await chat.command(f"{thread_id} pr")
    await chat.aclose()
    assert _PASTED not in said
    if answer == "nobody":
        assert "agent-forge auth login github" in said
    elif answer is None:
        assert "not signed in" in said
        assert offers[0].repo == "acme/app"
    else:
        assert said == f"Pull request: {_PR}"
    assert pushed == ([_PASTED] if isinstance(answer, tuple) else [])


async def test_the_terminal_opens_nothing_when_the_user_says_no(
    repo: Path, pushed: list[str | None]
) -> None:
    shown: list[Any] = []

    async def _no(text: Any) -> bool:
        shown.append(text)
        return False

    async def _never(_offer: Any) -> None:
        raise AssertionError

    chat = ChatThreads(
        str(repo),
        ForgeConfig(),
        say=lambda _line: None,
        dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}),
        ask_pr=PullRequestAsker(confirm=_no, sign_in=_never),
    )
    thread_id = await _start(chat.service, repo)
    async with asyncio.timeout(30):
        while chat.service.list_threads(repo)[0]["status"] != "ready":
            await asyncio.sleep(0.02)
    assert "No pull request was opened" in await chat.command(f"{thread_id} pr")
    await chat.aclose()
    assert shown[0].title == "Bump"
    assert pushed == []


def test_removing_github_signs_out_of_both() -> None:
    store = ConnectionStore()
    store.save(from_catalog("github"))
    store.save_token(store.get("github"), _PASTED)
    store.remove("github")
    assert resolve_github_token() == (None, "none")


@respx.mock
def test_a_sign_in_can_be_deleted_without_a_connection(repo: Path) -> None:
    respx.route(host="testserver").pass_through()
    CredentialStore().set("github", _PASTED, asks_each_time=True)
    CredentialStore().set("connection.github", "tok-earlier")
    app = create_acp_ws_app(
        workspace_root=repo,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token="t" * 32,
        sandbox_idle_timeout_seconds=None,
        config_loader=ForgeConfig,
    )
    with TestClient(app) as client:
        login = client.post("/auth/session", headers={"Authorization": "Bearer " + "t" * 32})
        headers = {"X-CSRF-Token": login.json()["csrfToken"]}
        done = client.post(
            "/settings/connections/sign-out", json={"name": "github"}, headers=headers
        )
    assert done.status_code == 200, done.text
    assert _PASTED not in done.text
    assert resolve_github_token() == (None, "none")


def test_auth_logout_signs_out_of_an_earlier_connection_token_too() -> None:
    CredentialStore().set("connection.github", "tok-earlier")
    assert CliRunner().invoke(main, ["auth", "logout", "github"]).exit_code == 0
    assert resolve_github_token() == (None, "none")


def test_gh_that_is_missing_or_signed_out_is_not_offered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_forge.connections.github_sign_in.find_program", lambda _name: None)
    assert not sign_in_offer("acme/app").gh
    monkeypatch.setattr(
        "agent_forge.connections.github_sign_in.find_program", lambda _name: "/usr/bin/gh"
    )

    def _slow(*_a: Any, **_k: Any) -> None:
        raise subprocess.TimeoutExpired("gh", 10)

    monkeypatch.setattr("agent_forge.connections.github_sign_in.subprocess.run", _slow)
    assert not sign_in_offer("acme/app").gh
