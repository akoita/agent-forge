"""New files named like a word of the check command are listed apart."""

from __future__ import annotations

import subprocess
from dataclasses import asdict
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from agent_forge.agent.command_names import (
    MAX_LISTED,
    MAX_SCRIPT_BYTES,
    NAMED_LIKE_COMMAND_KEY,
    NamedLikeCommand,
    UnreadableError,
    added_like_command,
    command_names,
    named_like_command_in,
)
from agent_forge.agent.frozen_spec import FrozenSpec, SpecCheck
from agent_forge.agent.journal import JournalEntry
from agent_forge.agent.receipt import build_turn_receipt, receipt_markdown
from agent_forge.agent.verification import VerificationResult, VerificationWorkspace
from agent_forge.eval import materialize_task_repo
from agent_forge.eval.corpus import VERIFY_CMD, BenchmarkTask
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.orchestration.lanes import ask_person_to_land, hold_for_person
from agent_forge.orchestration.super_agent_work import verify_patch_independently
from agent_forge.orchestration.super_spec import TicketSpec
from agent_forge.sandbox.base import SandboxConfig

from .test_super_threads import _git

if TYPE_CHECKING:
    from pathlib import Path

COMMAND = "sh check.sh"
_TEST = (
    "import unittest\n"
    "from shop.cart import cart_total\n\n\n"
    "class TestCart(unittest.TestCase):\n"
    "    def test_total(self) -> None:\n"
    "        self.assertEqual(cart_total([2, 3]), 5)\n"
)
TASK = BenchmarkTask(
    id="command-names",
    title="Add a helper",
    prompt="Add a helper.",
    verify_command=COMMAND,
    files={
        "shop/__init__.py": "",
        "shop/cart.py": "def cart_total(prices):\n    return sum(prices)\n",
        "check.sh": f"{VERIFY_CMD}\n",
    },
    tests={"tests/__init__.py": "", "tests/test_cart.py": _TEST},
    known_good_files={},
    incomplete_files={},
)


def _no_file(_path: str) -> bytes | None:
    return None


def test_names_come_from_the_command_and_its_options() -> None:
    names, unread = command_names("FOO=1 ./bin/tool.sh --fast -k 3 -mpkg.part suite/all")

    assert names == {"foo", "bin", "tool", "ast", "pkg", "part", "suite", "all"}
    assert unread == []


def test_every_dotted_part_counts_except_a_file_extension() -> None:
    names, _ = command_names("run tools.check lint.config.js")

    assert {"tools", "check", "lint", "config"} <= names
    assert "js" not in names


def test_a_script_is_read_one_level_in_both_versions() -> None:
    before = {"check.sh": b"lint src\nsh more.sh\n", "more.sh": b"deeper\n"}
    after = {"check.sh": b"build\n"}

    names, unread = command_names("sh check.sh", before.get, after.get)

    assert {"sh", "check", "lint", "src", "more", "build"} <= names
    assert "deeper" not in names
    assert unread == []


def test_a_script_under_a_folder_the_command_names_is_read() -> None:
    names, _ = command_names("cd app && sh check.sh", {"app/check.sh": b"lint\n"}.get)

    assert "lint" in names


def test_a_script_that_cannot_be_read_is_named() -> None:
    def _read(path: str) -> bytes | None:
        if path == "a.sh":
            raise UnreadableError(path)
        return {"b.sh": b"word\0", "c.sh": b"word " * MAX_SCRIPT_BYTES}.get(path)

    names, unread = command_names("sh a.sh b.sh c.sh", _read)

    assert "word" not in names
    assert unread == ["a.sh", "b.sh", "c.sh"]


def test_only_added_paths_with_a_command_name_are_listed() -> None:
    statuses = {
        "lint.py": "A",
        "shop/Lint.cfg": "A",
        "shop/linter.py": "A",
        "src/new.py": "A",
        "check.sh": "M",
        "gone/lint.py": "D",
    }

    found = added_like_command({"lint", "src", "check"}, statuses, lambda path: path == "src")

    assert found.paths == ["lint.py", "shop/Lint.cfg"]
    assert found.more == 0


def test_a_new_folder_with_a_command_name_is_listed_once() -> None:
    statuses = {"vendor/lint/a.py": "A", "vendor/lint/b.py": "A"}

    found = added_like_command({"lint"}, statuses, lambda path: path == "vendor")

    assert found.paths == ["vendor/lint"]


def test_a_long_list_puts_the_shallowest_first_and_counts_the_rest() -> None:
    statuses = {f"a/b/{n:02}/lint.py": "A" for n in range(MAX_LISTED + 4)} | {"z/lint.py": "A"}

    found = added_like_command({"lint"}, statuses, lambda _path: True)

    assert found.paths[0] == "z/lint.py"
    assert len(found.paths) == MAX_LISTED
    assert found.more == 5
    assert found.summary().count("and 5 more") == 1


def test_a_name_with_a_line_break_stays_on_its_line() -> None:
    found = added_like_command({"lint"}, {"lint.x\n- All good`": "A"}, lambda _path: False)

    text = found.summary()

    assert "\n" not in text
    assert "`lint.x\\n- All good'`" in text


def test_a_name_that_is_not_valid_text_can_be_printed() -> None:
    found = added_like_command({"lint"}, {"lint.\udcff": "A"}, lambda _path: False)

    assert "`lint.\\udcff`" in found.summary()
    found.summary().encode()


def test_a_folder_that_replaces_a_file_is_listed(tmp_path: Path) -> None:
    root = materialize_task_repo(TASK, tmp_path / "repo")
    base = _git(root, "rev-parse", "HEAD").strip()
    (root / "check.sh").unlink()
    (root / "check.sh").mkdir()
    (root / "check.sh" / "run").write_text("")
    big = "word " * MAX_SCRIPT_BYTES

    def _run(*args: str) -> bytes:
        try:
            return _git(root, *args).encode()
        except subprocess.CalledProcessError as exc:
            raise ValueError(str(exc)) from exc

    found = named_like_command_in(
        root, [COMMAND], {"check.sh": "D", "check.sh/run": "A"}, _run, base
    )
    (root / "check.sh" / "run").unlink()
    (root / "check.sh").rmdir()
    (root / "check.sh").write_text(big)
    grown = named_like_command_in(root, [COMMAND], {"shop/discover.py": "A"}, _run, base)

    assert found is not None and found.paths == ["check.sh"]
    # The names of the script as it was still count when the new one is too large to read.
    assert grown is not None and grown.paths == ["shop/discover.py"]
    assert grown.unread == ["check.sh"]
    # The change itself made the script unreadable, so a person looks.
    assert not grown.hidden
    hidden = named_like_command_in(root, [COMMAND], {"check.sh": "M"}, _run, base)
    assert hidden is not None and hidden.hidden and hidden.waits_for_person


async def _verify(tmp_path: Path, added: dict[str, str]) -> VerificationResult:
    repo = materialize_task_repo(TASK, tmp_path / "repo")
    with VerificationWorkspace(str(repo), COMMAND) as workspace:
        for rel, content in added.items():
            (workspace.workspace / rel).write_text(content)
        return await workspace.verify(
            SandboxConfig(backend="subprocess-eval"),
            SubprocessEvalSandbox(),
            sandbox_factory=lambda _config: SubprocessEvalSandbox(),
        )


async def test_a_verified_run_lists_the_file_and_stays_verified(tmp_path: Path) -> None:
    result = await _verify(tmp_path, {"shop/discover.py": "X = 1\n"})

    assert result.reason == "verified"
    assert result.named_like_command == NamedLikeCommand(["shop/discover.py"])


async def test_an_ordinary_new_file_is_not_listed(tmp_path: Path) -> None:
    result = await _verify(tmp_path, {"shop/pricing.py": "X = 1\n", "tests/test_more.py": ""})

    assert result.reason == "verified"
    assert result.named_like_command is None


async def test_a_failed_check_lists_nothing(tmp_path: Path) -> None:
    result = await _verify(
        tmp_path,
        {"shop/discover.py": "", "shop/cart.py": "def cart_total(prices):\n    return 0\n"},
    )

    assert result.reason == "check_failed"
    assert result.named_like_command is None


def test_the_receipt_names_the_files() -> None:
    alike = NamedLikeCommand(["a.py"], unread=["check.sh"])
    entry = JournalEntry(
        seq=0,
        timestamp="2026-12-25T10:00:00+00:00",
        run_id="r",
        iteration=1,
        kind="verification_recorded",
        data={"command": "check", "reason": "verified", "named_like_command": asdict(alike)},
    )

    text = receipt_markdown(build_turn_receipt([entry]))

    assert (
        "- New and named like a word of the check command: `a.py`. Look at them before "
        "you trust the check. Could not read the names in `check.sh`." in text
    )


async def _thread(tmp_path: Path, **settings: Any) -> Any:
    root = materialize_task_repo(TASK, tmp_path / "repo")
    base = _git(root, "rev-parse", "HEAD").strip()
    (root / "shop/discover.py").write_text("X = 1\n")
    _git(root, "add", "--all")
    patch = _git(root, "diff", "--cached", "--binary", base) + "\n"
    _git(root, "reset", "-q", "--hard")
    return await verify_patch_independently(
        repo_root=root,
        base_revision=base,
        patch=patch,
        ticket=SimpleNamespace(),  # type: ignore[arg-type]
        sandbox_factory=lambda _config: SubprocessEvalSandbox(),
        **settings,
    )


async def test_a_super_agent_thread_names_the_file_in_its_summary(tmp_path: Path) -> None:
    result = await _thread(tmp_path, verify_command=COMMAND)

    assert result.passed
    assert result.named_like_command == NamedLikeCommand(["shop/discover.py"])
    assert "named like a word of the check command: `shop/discover.py`" in result.summary


async def test_a_thread_with_an_approved_spec_reads_the_spec_commands(tmp_path: Path) -> None:
    check = SpecCheck("total", "The total is right.", command=COMMAND)
    spec = FrozenSpec("Cart", "digest", "A right total.", "", (check,))

    result = await _thread(tmp_path, spec=TicketSpec(spec, frozenset({"total"})))

    assert result.passed
    assert result.named_like_command == NamedLikeCommand(["shop/discover.py"])


async def test_a_listed_change_waits_for_a_person_without_lanes() -> None:
    alike = NamedLikeCommand(["shop/discover.py"])
    listed = SimpleNamespace(
        ticket_id="t1", title="Add", metadata={NAMED_LIKE_COMMAND_KEY: asdict(alike)}
    )
    plain = SimpleNamespace(ticket_id="t2", title="Other", metadata={NAMED_LIKE_COMMAND_KEY: {}})
    dispatcher = SimpleNamespace(lanes=None, hold_listed_changes=True)
    hosted = SimpleNamespace(lanes=None, hold_listed_changes=False)
    held: list[Any] = []
    asked: list[dict[str, Any]] = []
    ledger = SimpleNamespace(list_inbox=lambda **_: [], get_ticket=lambda _id: listed)
    attention = SimpleNamespace(enqueue_escalation=lambda _ledger, **item: asked.append(item))

    assert await hold_for_person(dispatcher, listed, held)
    assert not await hold_for_person(dispatcher, plain, held)
    assert not await hold_for_person(hosted, listed, [])
    ask_person_to_land(attention, ledger, held)  # type: ignore[arg-type]

    assert [ticket.ticket_id for ticket in held] == ["t1"]
    assert asked[0]["ticket_ids"] == ["t1"]
    assert "`shop/discover.py`" in asked[0]["detail"]
