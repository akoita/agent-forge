"""The scripted worker and project list of the real-project eval (#903)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agent_forge.eval.real_projects import (
    Edit,
    Project,
    ProjectResult,
    WorkerScript,
    load_projects,
    render_markdown,
    through_proxy,
)
from agent_forge.llm.base import Message, Role

_LIST = Path(__file__).parents[2] / "docs" / "eval" / "real-projects.toml"
_PROJECT = Project(
    name="demo",
    stack="Any",
    repo="https://example.com/demo",
    commit="0" * 40,
    check="./check",
    edits=(Edit("a.txt", "new", old="old"), Edit("b.txt", "fresh")),
    hosts=("first.example.com",),
)
_REFUSED = (
    "EXIT: 1\n[The sandbox network refused: files.example.com. An allowed host may have "
    "redirected there. If the task or its check needs it, ask the user.]"
)


def _play(network: str, results: list[str]) -> list[tuple[str, dict[str, object]]]:
    """The tools the script calls when the commands answer *results*, in order."""
    script = WorkerScript(_PROJECT, network=network, limit_seconds=60)
    messages = [Message(role=Role.USER, content="go")]
    made: list[tuple[str, dict[str, object]]] = []
    while True:
        step = script.next_step(messages)
        if not step.tool_calls:
            return made
        name, arguments = step.tool_calls[0]
        made.append((name, arguments))
        output = results.pop(0) if name == "run_shell" else "done"
        messages.append(Message(role=Role.TOOL, content=output))


def test_the_script_edits_then_checks() -> None:
    made = _play("registries", ["ok\nEXIT: 0"])
    assert [name for name, _ in made] == ["edit_file", "write_file", "run_shell"]


def test_offline_it_asks_first_and_then_for_each_refused_host_once() -> None:
    made = _play("off", [_REFUSED, _REFUSED])
    asked = [args["hosts"] for name, args in made if name == "request_host_access"]
    assert asked == [["first.example.com"], ["files.example.com"]]
    assert [name for name, _ in made].count("run_shell") == 2


def test_the_project_list_is_pinned_and_covers_five_stacks() -> None:
    projects = load_projects(_LIST)
    assert len({p.stack for p in projects}) >= 5
    assert all(p.repo.startswith("https://") and p.check and p.edits for p in projects)


def test_a_project_needs_a_full_commit(tmp_path: Path) -> None:
    listed = tmp_path / "list.toml"
    listed.write_text(
        '[[project]]\nname="x"\nstack="s"\nrepo="r"\ncommit="main"\ncheck="c"\n'
        '[[project.edit]]\npath="a"\nnew="b"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="full commit hash"):
        load_projects(listed)


def test_the_table_names_a_result_that_did_not_land() -> None:
    table = render_markdown([ProjectResult("demo", "Any", "off", status="needs_you")])
    assert "| demo | Any | off | **needs_you** |" in table


@pytest.mark.parametrize("status", ["200 OK", "403 Forbidden"])
async def test_connections_go_through_the_upstream_proxy(status: str) -> None:
    heads: list[bytes] = []

    async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        heads.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(f"HTTP/1.1 {status}\r\n\r\nhello".encode())
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(_serve, "127.0.0.1", 0)
    connect = through_proxy(f"http://u:p@127.0.0.1:{server.sockets[0].getsockname()[1]}")
    try:
        if status.startswith("200"):
            reader, writer = await connect("example.com", 443)
            assert await reader.read() == b"hello"
            writer.close()
        else:
            with pytest.raises(OSError, match=r"refused example\.com"):
                await connect("example.com", 443)
    finally:
        server.close()
    assert heads[0].startswith(b"CONNECT example.com:443 HTTP/1.1\r\n")
    assert b"Proxy-Authorization: Basic dTpw\r\n" in heads[0]
