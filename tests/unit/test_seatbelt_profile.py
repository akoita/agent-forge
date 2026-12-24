"""Seatbelt profile generation (#480). Containment itself is checked on macOS CI."""

from __future__ import annotations

import pytest

from agent_forge.sandbox.seatbelt_profile import (
    SANDBOX_EXEC,
    SeatbeltPolicy,
    build_profile,
    sandbox_exec_argv,
)


def _policy(**kwargs: object) -> SeatbeltPolicy:
    base: dict[str, object] = {"workspace": "/Users/a/proj", "temp_dir": "/private/var/t/af"}
    base.update(kwargs)
    return SeatbeltPolicy(**base)  # type: ignore[arg-type]


def test_profile_denies_by_default_and_keeps_paths_out_of_the_text() -> None:
    weird = '/Users/a/p") (allow default) ("'
    profile, params = build_profile(_policy(workspace=weird))
    assert profile.startswith("(version 1)\n(deny default)")
    assert "(allow default)" not in profile
    assert params["WORKSPACE"] == weird


def test_protected_paths_are_excluded_from_writes() -> None:
    profile, params = build_profile(_policy(protected=("/Users/a/proj/.git/hooks",)))
    assert '(require-not (subpath (param "PROTECTED_0")))' in profile
    assert params["PROTECTED_0"] == "/Users/a/proj/.git/hooks"


def test_network_is_off_without_a_proxy_and_one_port_with_it() -> None:
    off, _ = build_profile(_policy())
    assert "network-outbound" not in off
    on, _ = build_profile(_policy(proxy_port=40123))
    assert '(allow network-outbound (remote ip "localhost:40123"))' in on
    assert '(remote ip "localhost:*")' not in on


def test_home_is_not_readable_but_parents_are_statable() -> None:
    profile, params = build_profile(_policy())
    assert "/Users/a" not in [v for k, v in params.items() if k.startswith(("SYS_", "READ_"))]
    assert params["PARENT_0"] == "/Users/a"
    assert '(literal (param "PARENT_0"))' in profile


def test_hidden_paths_are_denied_after_the_reads_that_would_allow_them() -> None:
    profile, params = build_profile(
        _policy(read_paths=("/Users/a/.cargo",), hidden=("/Users/a/.cargo/credentials.toml",))
    )
    assert params["HIDDEN_0"] == "/Users/a/.cargo/credentials.toml"
    deny = profile.index('(deny file-read*\n    (subpath (param "HIDDEN_0")))')
    assert deny > profile.index('(subpath (param "READ_0"))')
    assert "HIDDEN" not in build_profile(_policy())[0]


@pytest.mark.parametrize("bad", ["relative/path", "", "/ok\x00bad"])
def test_paths_must_be_absolute(bad: str) -> None:
    with pytest.raises(ValueError, match="absolute"):
        _policy(workspace=bad)


def test_invalid_proxy_port_is_refused() -> None:
    with pytest.raises(ValueError, match="port"):
        _policy(proxy_port=70000)


def test_argv_passes_every_param() -> None:
    argv = sandbox_exec_argv(_policy(read_paths=("/Users/a/.cargo",)), ["/bin/bash", "-c", "x"])
    assert argv[0] == SANDBOX_EXEC
    assert "-D" in argv
    assert "READ_0=/Users/a/.cargo" in argv
    assert argv[-3:] == ["/bin/bash", "-c", "x"]


def test_listening_is_off_by_default() -> None:
    """#500: the localhost filter also admits 0.0.0.0, so servers ask first."""
    profile, _ = build_profile(_policy(proxy_port=40123))
    assert "network-bind" not in profile
    assert "network-inbound" not in profile


def test_published_ports_open_only_those_ports() -> None:
    profile, _ = build_profile(_policy(listen_ports=(3000, 5173, 3000)))
    assert profile.count('(allow network-bind (local ip "localhost:3000"))') == 1
    assert '(allow network-inbound (local ip "localhost:5173"))' in profile
    assert '"localhost:*"' not in profile


def test_allowed_local_servers_may_listen_on_any_port() -> None:
    profile, _ = build_profile(_policy(allow_loopback_listen=True, listen_ports=(3000,)))
    assert '(allow network-bind (local ip "localhost:*"))' in profile
    assert '"localhost:3000"' not in profile


@pytest.mark.parametrize("bad", [0, 70000, -1])
def test_invalid_listen_port_is_refused(bad: int) -> None:
    with pytest.raises(ValueError, match="listen port"):
        _policy(listen_ports=(bad,))
