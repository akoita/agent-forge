"""Studio remembers a signed-in browser across restarts (ADR-056)."""

from __future__ import annotations

import json
import stat
import sys
import types
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from agent_forge.acp import browser_signin
from agent_forge.acp.browser_signin import (
    COOKIE_MAX_AGE,
    GRACE_SECONDS,
    MAX_BROWSERS,
    BrowserSignInStore,
)
from agent_forge.acp.server import ACPServer
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.cli import main
from agent_forge.config import ForgeConfig

if TYPE_CHECKING:
    from pathlib import Path

_DAY = 24 * 3600
_SESSION = "af_acp_session_8765"
_BROWSER = "af_acp_browser_8765"


class _Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def time(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(browser_signin, "time", fake)
    return fake


@pytest.fixture
def store(tmp_path: Path) -> BrowserSignInStore:
    return BrowserSignInStore(tmp_path / "home" / "browsers.json")


class TestStore:
    def test_file_is_private_and_never_holds_the_token(self, store: BrowserSignInStore) -> None:
        first = store.remember()
        assert first is not None
        second = store.renew(first.token)
        assert second is not None

        text = store.path.read_text(encoding="utf-8")
        assert first.token not in text
        assert second.token not in text
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600

    def test_token_is_replaced_and_the_old_one_dies_once_the_new_one_is_used(
        self, store: BrowserSignInStore, clock: _Clock
    ) -> None:
        first = store.remember()
        assert first is not None
        second = store.renew(first.token)
        assert second is not None
        assert second.token not in ("", first.token)

        # Two tabs reconnecting together: the late one must not replace the cookie.
        late = store.renew(first.token)
        assert late is not None
        assert (late.id, late.token) == (first.id, "")

        assert store.renew(second.token) is not None
        clock.now += GRACE_SECONDS
        assert store.renew(first.token) is None

    def test_a_lost_answer_does_not_sign_the_browser_out(
        self, store: BrowserSignInStore, clock: _Clock
    ) -> None:
        first = store.remember()
        assert first is not None
        lost = store.renew(first.token)  # a reload dropped this answer
        assert lost is not None
        clock.now += GRACE_SECONDS
        again = store.renew(first.token)
        assert again is not None
        assert again.token not in ("", first.token)
        assert store.renew(lost.token) is None
        assert store.renew(again.token) is not None

    def test_a_sign_in_has_no_time_limit(self, store: BrowserSignInStore, clock: _Clock) -> None:
        signin = store.remember()
        for _ in range(3):
            clock.now += 390 * _DAY
            assert signin is not None
            signin = store.renew(signin.token)
        assert signin is not None

    def test_a_clock_that_moved_back_does_not_sign_out(
        self, store: BrowserSignInStore, clock: _Clock
    ) -> None:
        signin = store.remember()
        assert signin is not None
        clock.now -= _DAY
        assert store.renew(signin.token) is not None

    def test_a_changed_bridge_token_signs_browsers_out(self, tmp_path: Path) -> None:
        path = tmp_path / "browsers.json"
        signin = BrowserSignInStore(path, bridge_token="one").remember()  # noqa: S106
        assert signin is not None
        other = BrowserSignInStore(path, bridge_token="two")  # noqa: S106
        assert other.renew(signin.token) is None
        same = BrowserSignInStore(path, bridge_token="one")  # noqa: S106
        assert same.renew(signin.token) is not None

    def test_keeps_the_most_recently_used_browsers(
        self, store: BrowserSignInStore, clock: _Clock
    ) -> None:
        signins = []
        for _ in range(MAX_BROWSERS + 1):
            clock.now += 1
            signins.append(store.remember())
        assert signins[0] is not None
        assert signins[1] is not None
        assert store.renew(signins[0].token) is None
        assert store.renew(signins[1].token) is not None

    @pytest.mark.parametrize(
        "content",
        [
            "not json",
            "[]",
            '{"browsers": 3}',
            '{"browsers": [1, {"id": "x"}]}',
            '{"browsers": [{"id": "x", "token_hash": "", "last_used_at": NaN}]}',
        ],
    )
    def test_a_damaged_file_signs_nobody_in(self, store: BrowserSignInStore, content: str) -> None:
        store.path.parent.mkdir(parents=True)
        store.path.write_text(content, encoding="utf-8")
        assert store.renew("anything") is None
        assert store.renew("") is None
        assert store.remember() is not None

    def test_an_unwritable_folder_does_not_break_sign_in(self, tmp_path: Path) -> None:
        blocker = tmp_path / "file"
        blocker.write_text("", encoding="utf-8")
        assert BrowserSignInStore(blocker / "browsers.json").remember() is None


def _app(tmp_path: Path, store: BrowserSignInStore | None, token: str = "tok") -> Any:  # noqa: S107
    return create_acp_ws_app(
        workspace_root=tmp_path,
        server_factory=lambda: ACPServer(),
        bearer_token=token,
        browsers=store,
        cookie_suffix="_8765",
    )


def _sign_in(client: TestClient, token: str = "tok") -> str:  # noqa: S107
    resp = client.post("/auth/session", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    return str(resp.json()["csrfToken"])


def _restarted(client: TestClient, app: Any) -> TestClient:
    """The same browser (cookies included) talking to a new bridge process."""
    after = TestClient(app)
    after.cookies = client.cookies
    return after


class TestBridge:
    def test_browser_reconnects_after_a_restart_with_a_new_token(
        self, tmp_path: Path, store: BrowserSignInStore
    ) -> None:
        client = TestClient(_app(tmp_path, store, "first"))
        _sign_in(client, "first")

        after = _restarted(client, _app(tmp_path, store, "second"))
        # The session itself is gone: only the sign-in route takes the remembered cookie.
        assert after.get("/workspace/tree").status_code == 401
        resumed = after.post("/auth/session/resume")
        assert resumed.status_code == 200
        assert after.get("/workspace/tree").status_code == 200
        # Writes still need the CSRF token.
        assert after.post("/auth/logout").status_code == 403

    def test_cookie_is_scoped_and_protected(
        self, tmp_path: Path, store: BrowserSignInStore
    ) -> None:
        client = TestClient(_app(tmp_path, store))
        resp = client.post("/auth/session", headers={"Authorization": "Bearer tok"})
        cookie = next(
            value for value in resp.headers.get_list("set-cookie") if value.startswith(_BROWSER)
        ).lower()
        assert "httponly" in cookie
        assert "samesite=strict" in cookie
        assert "path=/auth/session" in cookie
        assert f"max-age={COOKIE_MAX_AGE}" in cookie

    def test_disconnect_forgets_the_browser_and_its_other_tabs(
        self, tmp_path: Path, store: BrowserSignInStore
    ) -> None:
        app = _app(tmp_path, store)
        client = TestClient(app)
        _sign_in(client)
        remembered = client.cookies.get(_BROWSER)
        csrf = client.post("/auth/session/resume").json()["csrfToken"]
        session = client.cookies.get(_SESSION)
        # A second tab resumed with the token the first one just replaced.
        tab = TestClient(app)
        tab.cookies.set(_BROWSER, str(remembered))
        assert tab.post("/auth/session/resume").status_code == 200
        assert tab.get("/workspace/tree").status_code == 200

        current = client.cookies.get(_BROWSER)
        assert client.post("/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
        assert client.cookies.get(_BROWSER) is None
        assert tab.get("/workspace/tree").status_code == 401
        # Copies of the cookies are dead too, here and after a restart.
        for target in (app, _app(tmp_path, store)):
            thief = TestClient(target)
            thief.cookies.set(_BROWSER, str(current))
            thief.cookies.set(_SESSION, str(session))
            assert thief.post("/auth/session/resume").status_code == 401

    def test_a_session_cannot_be_renewed_past_its_sign_in(
        self, tmp_path: Path, store: BrowserSignInStore
    ) -> None:
        app = _app(tmp_path, store)
        client = TestClient(app)
        _sign_in(client)
        only_session = TestClient(app)
        only_session.cookies.set(_SESSION, str(client.cookies.get(_SESSION)))
        renewed = only_session.post("/auth/session/resume")
        assert renewed.status_code == 200
        # A session alone never turns into a remembered browser.
        assert _BROWSER not in renewed.headers["set-cookie"]
        store.clear()
        assert only_session.post("/auth/session/resume").status_code == 401

    def test_signing_in_again_replaces_the_old_record(
        self, tmp_path: Path, store: BrowserSignInStore
    ) -> None:
        client = TestClient(_app(tmp_path, store))
        for _ in range(3):
            _sign_in(client)
        assert len(json.loads(store.path.read_text(encoding="utf-8"))["browsers"]) == 1

    def test_other_origins_cannot_resume(self, tmp_path: Path, store: BrowserSignInStore) -> None:
        client = TestClient(_app(tmp_path, store))
        _sign_in(client)
        # An app preview is same-site with Studio, but not the same origin.
        resp = client.post("/auth/session/resume", headers={"Origin": "http://127.0.0.1:41234"})
        assert resp.status_code == 403

    def test_without_a_store_a_restart_signs_out(self, tmp_path: Path) -> None:
        client = TestClient(_app(tmp_path, None))
        _sign_in(client)
        assert client.cookies.get(_BROWSER) is None
        after = _restarted(client, _app(tmp_path, None))
        assert after.post("/auth/session/resume").status_code == 401


class TestCommand:
    @pytest.fixture
    def launch(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
        apps: list[Any] = []
        fake = types.ModuleType("uvicorn")
        fake.run = lambda app, **_kw: apps.append(app)  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "uvicorn", fake)
        monkeypatch.delenv("AGENT_FORGE_ACP_TOKEN", raising=False)
        monkeypatch.chdir(tmp_path)

        def _run(*args: str) -> tuple[Any, str]:
            with patch("agent_forge.cli.runs.load_config", return_value=ForgeConfig()):
                result = CliRunner().invoke(main, ["studio", "--no-rebuild-ui", "--no-open", *args])
            assert result.exit_code == 0, result.output
            link = result.output.split("#token=")[1].split()[0]
            return apps[-1], link

        return _run

    def test_browser_stays_signed_in_across_launches(self, launch: Any) -> None:
        app, token = launch()
        client = TestClient(app)
        _sign_in(client, token)
        app, second = launch()
        assert second != token
        assert _restarted(client, app).post("/auth/session/resume").status_code == 200

    def test_no_remember_browser_signs_every_browser_out(self, launch: Any) -> None:
        app, token = launch()
        client = TestClient(app)
        _sign_in(client, token)
        app, _ = launch("--no-remember-browser")
        assert app.state.acp_auth.browsers is None
        app, _ = launch()
        assert _restarted(client, app).post("/auth/session/resume").status_code == 401

    def test_a_network_host_never_remembers_browsers(self, launch: Any) -> None:
        app, _ = launch("--host", "0.0.0.0")  # noqa: S104
        assert app.state.acp_auth.browsers is None
