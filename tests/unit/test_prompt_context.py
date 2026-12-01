"""Context Studio attaches to a prompt: files, symbols, selections and more (#342)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi.testclient import TestClient

from agent_forge.acp.protocol import extract_prompt_text
from agent_forge.agent.repo_map import list_symbols
from tests.unit.test_acp_ws_transport import _auth_headers, _make_app

if TYPE_CHECKING:
    from pathlib import Path


def test_workspace_context_is_named_by_its_path_in_the_folder(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    cwd = str(root)

    def embedded(uri: str, text: str) -> dict[str, object]:
        return {"type": "resource", "resource": {"uri": uri, "text": text}}

    text = extract_prompt_text(
        [
            {"type": "text", "text": "Why does this fail?"},
            {"type": "resource_link", "uri": f"file://{root}/src/", "name": "src/"},
            {"type": "resource_link", "uri": f"file://{root}/src/app.py", "name": "src/app.py"},
            {
                "type": "resource_link",
                "uri": f"file://{root}/src/app.py#L12",
                "name": "main",
                "description": "def main()",
            },
            embedded(f"file://{root}/src/app.py#L2-L3", "a\nb"),
            embedded("agentforge:terminal", "$ pytest\n1 failed"),
            embedded("agentforge:receipt/3", "```diff\n+x\n```"),
            {"type": "resource_link", "uri": "file:///elsewhere/x.py", "name": "x.py"},
        ],
        cwd,
    )
    assert text.startswith("Why does this fail?")
    assert "[Attached folder: src/]" in text
    assert "[Attached file: src/app.py]" in text
    assert "[Attached main in src/app.py, line 12]\ndef main()" in text
    assert "[Attached Selection from src/app.py, lines 2-3]\n```\na\nb\n```" in text
    assert "[Attached Terminal output]\n```\n$ pytest\n1 failed\n```" in text
    # A fence inside the text gets a longer fence around it.
    assert "[Attached Receipt of turn 3]\n````\n```diff\n+x\n```\n````" in text
    # A file outside the folder keeps its full URI.
    assert "[resource_link: x.py (file:///elsewhere/x.py)]" in text
    assert str(root) not in text.replace("file:///elsewhere", "")


def test_symbols_route_lists_definitions(tmp_path: Path) -> None:
    app, repo = _make_app(tmp_path)
    source = (
        "class Greeter:\n"
        "    def hello(self, name: str) -> str:\n"
        "        return name\n\n\n"
        "def main() -> None:\n"
        "    pass\n"
    )
    (repo / "src" / "service.py").write_text(source, encoding="utf-8")
    client = TestClient(app)
    body = client.get("/workspace/symbols", headers=_auth_headers()).json()
    found = {(s["name"], s["path"], s["line"], s["parent"]) for s in body["symbols"]}
    assert ("Greeter", "src/service.py", 1, None) in found
    assert ("hello", "src/service.py", 2, "Greeter") in found
    assert ("main", "src/service.py", 6, None) in found
    assert body["truncated"] is False
    assert client.get("/workspace/symbols").status_code == 401


def test_list_symbols_caps_files(tmp_path: Path) -> None:
    for n in range(3):
        (tmp_path / f"m{n}.py").write_text(f"def f{n}():\n    pass\n", encoding="utf-8")
    symbols, truncated = list_symbols(tmp_path, max_files=2)
    assert [s["name"] for s in symbols] == ["f0", "f1"]
    assert truncated is True
