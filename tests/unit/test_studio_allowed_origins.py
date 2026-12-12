"""Studio trusts only its own origin unless the user adds one."""

from __future__ import annotations

from agent_forge.cli.studio import _build_studio_allowed_origins


def test_only_studio_origin_by_default() -> None:
    origins = _build_studio_allowed_origins("127.0.0.1", 8765, ())
    assert origins == ("http://127.0.0.1:8765", "http://localhost:8765")
    assert not any(":5173" in origin for origin in origins)


def test_extra_origin_for_the_vite_dev_server() -> None:
    origins = _build_studio_allowed_origins("127.0.0.1", 8765, ("http://127.0.0.1:5173",))
    assert "http://127.0.0.1:5173" in origins
