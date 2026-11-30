"""The system prompt states where edits land and what the user can reach."""

from __future__ import annotations

from agent_forge.agent.prompts import build_hosted_system_prompt, build_system_prompt


def _prompt(**kwargs: object) -> str:
    return build_system_prompt("Fix the bug", [], **kwargs)  # type: ignore[arg-type]


def test_prompt_says_edits_land_in_the_users_folder() -> None:
    prompt = _prompt()
    assert "## Where Your Work Lands" in prompt
    assert "live mount of the task's folder on the host, not a copy" in prompt
    assert "Do not invent facts about the environment." in prompt


def test_prompt_says_servers_are_unreachable_without_ports() -> None:
    prompt = _prompt(sandbox_backend="docker", network_enabled=False)
    assert "No sandbox port is reachable from the user's machine." in prompt
    assert "http://localhost" not in prompt


def test_prompt_lists_published_ports_as_user_urls() -> None:
    prompt = _prompt(sandbox_backend="docker", network_enabled=True, published_ports=["8080:8000"])
    assert "container port 8000 -> http://localhost:8080" in prompt
    assert "No sandbox port is reachable" not in prompt


def test_prompt_says_bwrap_with_network_shares_host_ports() -> None:
    prompt = _prompt(sandbox_backend="bwrap", network_enabled=True)
    assert "shares the host network" in prompt


def test_hosted_prompt_does_not_claim_a_user_folder() -> None:
    prompt = build_hosted_system_prompt("Fix the bug", [])
    assert "Where Your Work Lands" not in prompt
