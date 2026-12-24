"""Every state-changing Studio route asks for a session and a CSRF token.

Two guards: a source check that each ``@app.post``-style handler starts by
calling ``authenticate_http(request, require_csrf=True)``, and a live check
that no such route does anything for a caller without credentials. The
Super-Agent thread routes also map service errors to HTTP statuses.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

import agent_forge.acp as acp_package
from agent_forge.acp import ACPServer
from agent_forge.acp.ws_transport import create_acp_ws_app

if TYPE_CHECKING:
    from collections.abc import Iterator

_WRITE_METHODS = {"post", "put", "patch", "delete"}
#: Routes that create or rotate the session itself, so they cannot require one.
_SESSION_ROUTES = {"/auth/session", "/auth/session/resume", "/auth/invite"}
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _write_route(node: ast.AST) -> str | None:
    """The path of an ``@app.post(...)``-style handler, else ``None``."""
    if not isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
        return None
    for decorator in node.decorator_list:
        if (
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr in _WRITE_METHODS
            and decorator.args
            and isinstance(decorator.args[0], ast.Constant)
        ):
            return str(decorator.args[0].value)
    return None


def _starts_with_csrf_check(node: ast.AsyncFunctionDef | ast.FunctionDef) -> bool:
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]  # docstring
    if not body:
        return False
    return bool(
        re.search(
            r"\.authenticate_http\(\s*request,\s*require_csrf=True\s*\)", ast.unparse(body[0])
        )
    )


def _write_handlers() -> list[tuple[str, str, bool]]:
    found = []
    for source in sorted(Path(acp_package.__file__).parent.glob("*.py")):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            path = _write_route(node)
            if path is not None:
                assert isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef)
                found.append((source.name, path, _starts_with_csrf_check(node)))
    return found


def test_every_write_handler_starts_with_the_csrf_check() -> None:
    handlers = _write_handlers()
    assert len(handlers) >= 30, "route discovery found too few handlers"

    unguarded = [
        f"{module}: {path}"
        for module, path, guarded in handlers
        if not guarded and path not in _SESSION_ROUTES
    ]

    assert unguarded == []


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENT_FORGE_ACP_TOKEN", "test-token")
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )
    root = tmp_path / "repo"
    root.mkdir()
    git = ["git", "-C", str(root), "-c", "user.email=t@example.com", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)  # noqa: S603
    (root / "app.py").write_text("x = 1\n")
    subprocess.run([*git, "add", "."], check=True)  # noqa: S603
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)  # noqa: S603
    return root


@pytest.fixture
def client(repo: Path) -> Iterator[TestClient]:
    app = create_acp_ws_app(workspace_root=repo, server_factory=lambda: ACPServer())
    with TestClient(app) as test_client:
        yield test_client


def _write_routes(client: TestClient) -> list[tuple[str, str]]:
    routes = []
    for route in client.app.routes:  # type: ignore[attr-defined]
        methods = set(getattr(route, "methods", None) or ()) - _SAFE_METHODS
        routes.extend((method, re.sub(r"\{[^}]+\}", "x", route.path)) for method in sorted(methods))
    return routes


def test_no_write_route_answers_a_caller_without_credentials(client: TestClient) -> None:
    routes = _write_routes(client)
    assert len(routes) >= 30

    # 401: refused. 422: the body was rejected before the handler ran.
    answered = {
        f"{method} {path}": status
        for method, path in routes
        if (status := client.request(method, path, json={}).status_code) not in {401, 422}
    }

    assert answered == {}


def test_the_list_of_routes_is_not_served(client: TestClient) -> None:
    for path in ("/openapi.json", "/docs", "/redoc"):
        assert client.get(path).status_code in {401, 404}


def test_a_session_without_the_csrf_token_cannot_write(client: TestClient) -> None:
    session = client.post("/auth/session", headers={"Authorization": "Bearer test-token"})
    assert session.status_code == 200

    statuses = {
        f"{method} {path}": client.request(method, path, json={}).status_code
        for method, path in _write_routes(client)
        if path not in _SESSION_ROUTES
    }

    assert {route: s for route, s in statuses.items() if s not in {403, 422}} == {}
    assert sum(1 for s in statuses.values() if s == 403) >= 15


# --- Super-Agent thread routes: service errors become HTTP statuses -----------


@pytest.fixture
def headers(client: TestClient) -> dict[str, str]:
    session = client.post("/auth/session", headers={"Authorization": "Bearer test-token"})
    return {"X-CSRF-Token": session.json()["csrfToken"]}


@pytest.mark.parametrize(
    ("action", "body"),
    [
        ("message", {"text": "hello"}),
        ("approve", None),
        ("retry", None),
        ("retry", {"fresh": True}),
        ("cancel", None),
        ("integrate", None),
        ("pull-request", None),
        ("apply", None),
        ("apply", {"paths": ["app.py"], "markers": True}),
        ("resolve", None),
    ],
)
def test_thread_actions_on_an_unknown_thread_are_404(
    client: TestClient, headers: dict[str, str], action: str, body: dict[str, Any] | None
) -> None:
    response = client.post(
        f"/workspace/super/threads/tkt-0000000000/{action}", json=body, headers=headers
    )

    assert response.status_code == 404, response.text
    assert client.get("/workspace/super/threads").json()["threads"] == []


@pytest.mark.parametrize("action", ["resolve", "fix"])
def test_inbox_actions_on_an_unknown_item_are_refused(
    client: TestClient, headers: dict[str, str], action: str
) -> None:
    body = {"decision": "approve"} if action == "resolve" else None

    response = client.post(
        f"/workspace/super/threads/inbox/inbox-missing/{action}", json=body, headers=headers
    )

    assert response.status_code in {404, 409, 422}, response.text


def test_refresh_pull_requests_returns_the_snapshot(
    client: TestClient, headers: dict[str, str]
) -> None:
    response = client.post("/workspace/super/threads/refresh-pull-requests", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["threads"] == []


def test_pull_without_a_remote_is_refused_with_a_reason(
    client: TestClient, headers: dict[str, str]
) -> None:
    response = client.post("/workspace/super/threads/pull", headers=headers)

    assert 400 <= response.status_code < 500, response.text
    assert response.json()["detail"]


def test_make_git_on_a_repository_is_refused(client: TestClient, headers: dict[str, str]) -> None:
    response = client.post("/workspace/super/folder/make-git", headers=headers)

    assert response.status_code == 409, response.text
