"""New editor settings, hooks and plugins from a command need an answer to stay (all runs)."""

from __future__ import annotations

import asyncio
import os
from contextlib import nullcontext
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge import contained_files, held_files, protected_files
from agent_forge.acp.protocol import map_stream_event_to_acp_updates
from agent_forge.agent.approvals import KEEP_NEW_FILES, ApprovalGate, ApprovalRequest
from agent_forge.agent.chat_output import attach_repl_event_handlers
from agent_forge.agent.core import react_loop
from agent_forge.agent.journal import RunJournal
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.new_protected_files import protected_files_summary, question_lines
from agent_forge.agent.receipt import build_turn_receipt, receipt_markdown
from agent_forge.orchestration.event_stream import StreamEvent
from agent_forge.orchestration.events import Event, EventBus, EventType
from agent_forge.sandbox.sessions import OutputPage, SessionSnapshot
from agent_forge.testing import FolderSandbox, ScriptedModel, Step, call, calls, init_repo, reply
from agent_forge.tools import create_default_registry
from tests.waiting import polling

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

TASKS = ".vscode/tasks.json"
MAKE_TASKS = "mkdir -p .vscode && echo '{\"tasks\": []}' > .vscode/tasks.json"


class _Person:
    """Answers the question about new files, and allows every other request."""

    def __init__(self, *, keep: bool, look: Callable[[], None] | None = None) -> None:
        self.keep = keep
        self.look = look
        self.cards: list[dict[str, Any]] = []

    async def __call__(self, request: ApprovalRequest) -> bool:
        if request.tool_name != KEEP_NEW_FILES:
            return True
        self.cards.append(request.arguments)
        if self.look is not None:
            self.look()
        return self.keep


class _Terminal(FolderSandbox):
    """A folder sandbox with one open shell, which runs what is typed into it."""

    running = True

    def _shot(self, output: str) -> SessionSnapshot:
        page = OutputPage(
            output=output,
            offset=0,
            next_offset=len(output),
            total_bytes=len(output),
            truncated=False,
        )
        return SessionSnapshot("s1", "sh", self.running, None, True, page, 0.1)

    async def write_session(self, session_id: str, data: str, **_: Any) -> SessionSnapshot:
        del session_id
        return self._shot((await self.exec(data)).stdout)

    async def list_sessions(self) -> list[SessionSnapshot]:
        return [self._shot("")]


def _in_script(root: Path, text: str) -> str:
    """Put *text* in a script of the project, as a build would; returns the command for it."""
    (root / "setup.sh").write_text(text)
    return "sh setup.sh"


class _Run:
    """One project folder, and the runs in it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.sandbox: FolderSandbox = FolderSandbox()
        self.model = ScriptedModel([])

    async def go(
        self,
        *steps: Step,
        gate: ApprovalGate | None = None,
        bus: EventBus | None = None,
        **config: Any,
    ) -> AgentRun:
        await self.sandbox.start(str(self.root))
        self.model = ScriptedModel([*steps, reply("done")])
        run = AgentRun(
            task="t",
            repo_path=str(self.root),
            config=AgentConfig(model="scripted", context_enabled=False, **config),
        )
        tools = create_default_registry()
        return await react_loop(
            run, self.model, tools, self.sandbox, approval_gate=gate, event_bus=bus
        )

    def held(self) -> list[held_files.HeldFiles]:
        return held_files.list_held(self.root)

    def summary(self, run: AgentRun) -> dict[str, Any]:
        return protected_files_summary(RunJournal(run.id).load())


@pytest.fixture
def project(tmp_path: Path) -> _Run:
    return _Run(init_repo(tmp_path / "project", {"README.md": "hello\n"}))


def _asking(person: _Person) -> ApprovalGate:
    return ApprovalGate(mode="prompt", callback=person)


# -- the answers -------------------------------------------------------------


@pytest.mark.asyncio
async def test_yes_puts_the_files_back_as_shown(project: _Run) -> None:
    person = _Person(keep=True, look=lambda: _absent(project.root / ".vscode"))
    script = f"{MAKE_TASKS} && printf '#!/bin/sh\\n' > .vscode/run.sh && chmod 755 .vscode/run.sh"
    run = await project.go(call("run_shell", command=script), gate=_asking(person))
    assert run.state is RunState.COMPLETED
    assert len(person.cards) == 1
    card = person.cards[0]
    assert card["paths"] == [".vscode/run.sh", TASKS]
    assert card["content"][TASKS] == '{"tasks": []}\n'
    assert card["created_by"] == script
    assert (project.root / TASKS).read_text() == '{"tasks": []}\n'
    assert (project.root / ".vscode/run.sh").stat().st_mode & 0o777 == 0o755
    assert project.held() == []
    assert project.summary(run)["changed"] == [".vscode/run.sh", TASKS]


def _absent(path: Path) -> None:
    assert not os.path.lexists(path)


@pytest.mark.asyncio
async def test_no_leaves_them_held_and_tells_the_model(project: _Run) -> None:
    person = _Person(keep=False)
    run = await project.go(call("run_shell", command=MAKE_TASKS), gate=_asking(person))
    assert run.state is RunState.COMPLETED
    _absent(project.root / ".vscode")
    (held,) = project.held()
    assert held.paths == [TASKS]
    assert held.run_id == run.id
    assert "moved out of the project" in run.tool_invocations[0].result.output
    held_files.keep(held)
    assert (project.root / TASKS).read_text() == '{"tasks": []}\n'
    assert project.held() == []


def _new_files(count: int) -> list[Step]:
    return [
        call("run_shell", command=f"mkdir -p .vscode && echo {i} > .vscode/{i}.json")
        for i in range(count)
    ]


@pytest.mark.asyncio
async def test_after_three_refusals_new_files_are_held_without_a_question(project: _Run) -> None:
    person = _Person(keep=False)
    run = await project.go(*_new_files(5), gate=_asking(person))
    assert run.state is RunState.COMPLETED
    assert len(person.cards) == 3
    _absent(project.root / ".vscode")
    names = [f".vscode/{i}.json" for i in range(5)]
    assert sorted(path for held in project.held() for path in held.paths) == names
    listed = build_turn_receipt(RunJournal(run.id).load())["protected"]["held"]
    assert sorted(path for item in listed for path in item["paths"]) == names
    assert "moved out of the project" in run.tool_invocations[-1].result.output

    # The next turn asks again.
    await project.go(call("run_shell", command=MAKE_TASKS), gate=_asking(person))
    assert len(person.cards) == 4


@pytest.mark.asyncio
async def test_a_yes_does_not_start_the_count_over(project: _Run) -> None:
    person = _Person(keep=False)

    def second_is_kept() -> None:
        person.keep = len(person.cards) == 2

    person.look = second_is_kept
    await project.go(*_new_files(6), gate=_asking(person))
    # No, yes, no, no: the fifth and sixth are held without a question.
    assert len(person.cards) == 4
    assert [path.name for path in (project.root / ".vscode").iterdir()] == ["1.json"]
    assert len(project.held()) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["prompt", "deny"])
async def test_nobody_there_holds_and_the_run_goes_on(project: _Run, mode: str) -> None:
    script = "python3 -c \"import os; os.mkdir('.id' + 'ea'); open('.id' + 'ea/a.xml', 'w')\""
    run = await project.go(call("run_shell", command=script), approval_mode=mode)
    assert run.state is RunState.COMPLETED
    _absent(project.root / ".idea")
    (held,) = project.summary(run)["held"]
    assert held["paths"] == [".idea/a.xml"]
    receipt = build_turn_receipt(RunJournal(run.id).load())
    assert receipt["protected"]["held"][0]["id"] == project.held()[0].id
    markdown = receipt_markdown(receipt)
    assert ".idea/a.xml" in markdown
    assert "agent-forge held" in markdown


@pytest.mark.asyncio
async def test_full_access_keeps_and_lists(project: _Run) -> None:
    run = await project.go(call("run_shell", command=MAKE_TASKS))
    assert (project.root / TASKS).exists()
    assert project.held() == []
    assert project.summary(run)["changed"] == [TASKS]


@pytest.mark.asyncio
async def test_an_approved_file_write_is_not_asked_about_again(project: _Run) -> None:
    person = _Person(keep=False)
    write = call("write_file", path=f"/workspace/{TASKS}", content="{}")
    run = await project.go(write, gate=_asking(person))
    assert person.cards == []
    assert (project.root / TASKS).read_text() == "{}"
    assert project.summary(run)["changed"] == [TASKS]


@pytest.mark.asyncio
async def test_ordinary_files_bring_no_card(project: _Run) -> None:
    person = _Person(keep=False)
    script = "mkdir -p src .agents/notes && touch src/a.py .agents/notes/x .envrc && git add -A"
    run = await project.go(call("run_shell", command=script), gate=_asking(person))
    assert person.cards == []
    assert project.held() == []
    assert (project.root / ".agents/notes/x").exists()
    assert project.summary(run) == {
        "changed": [],
        "held": [],
        "stuck": [],
        "hidden": [".agents", ".envrc"],
    }


# -- the ways a file can appear ----------------------------------------------


@pytest.mark.asyncio
async def test_typing_into_a_running_shell_is_covered(project: _Run) -> None:
    project.sandbox = _Terminal()
    person = _Person(keep=False)
    step = call("shell_write", session_id="s1", input=f"{MAKE_TASKS}\n")
    await project.go(step, gate=_asking(person))
    assert [card["paths"] for card in person.cards] == [[TASKS]]
    _absent(project.root / ".vscode")


@pytest.mark.asyncio
async def test_code_mode_is_covered(project: _Run) -> None:
    person = _Person(keep=False)
    code = "import os\nos.makedirs('.agents/plugins/x')\nopen('.agents/plugins/x/p', 'w').close()"
    step = call("execute_code", code=code)
    await project.go(step, gate=_asking(person), execution_mode="code_mode")
    assert [card["paths"] for card in person.cards] == [[".agents/plugins/x/p"]]
    _absent(project.root / ".agents/plugins")


@pytest.mark.asyncio
async def test_a_command_inside_code_mode_is_covered(project: _Run) -> None:
    person = _Person(keep=False)
    code = f"call_tool('run_shell', {{'command': {MAKE_TASKS!r}}})"
    step = call("execute_code", code=code)
    await project.go(step, gate=_asking(person), execution_mode="code_mode")
    assert [card["created_by"] for card in person.cards] == [MAKE_TASKS]
    _absent(project.root / ".vscode")


@pytest.mark.asyncio
async def test_a_background_process_is_caught_at_the_next_step(project: _Run) -> None:
    person = _Person(keep=False)
    later = f"(sleep 0.3; {MAKE_TASKS}; touch late) >/dev/null 2>&1 &"

    async def wait(_messages: list[Any]) -> Step:
        for _ in polling():
            if (project.root / "late").exists():
                break
            await asyncio.sleep(0.01)
        return call("read_file", path="README.md")

    project_model: list[Any] = [call("run_shell", command=later), wait]
    await project.go(*project_model, gate=_asking(person))
    assert [card["paths"] for card in person.cards] == [[TASKS]]


@pytest.mark.asyncio
async def test_a_process_that_outlives_the_turn_is_caught_when_the_sandbox_stops(
    project: _Run,
) -> None:
    run = await project.go(call("run_shell", command="true"), approval_mode="prompt")
    (project.root / ".idea").mkdir()
    (project.root / ".idea/x.xml").write_text("x")
    await protected_files.sandbox_stopped(project.sandbox)
    _absent(project.root / ".idea")
    assert project.summary(run)["held"][0]["paths"] == [".idea/x.xml"]


@pytest.mark.asyncio
async def test_what_the_user_adds_between_turns_stays(project: _Run) -> None:
    project.sandbox.ends_commands = True
    await project.go(call("run_shell", command="true"), approval_mode="prompt")
    (project.root / ".vscode").mkdir()
    (project.root / TASKS).write_text("mine")
    run = await project.go(call("run_shell", command="true"), approval_mode="prompt")
    assert (project.root / TASKS).read_text() == "mine"
    assert project.summary(run)["changed"] == []


@pytest.mark.asyncio
async def test_parallel_calls_are_covered(project: _Run) -> None:
    project.sandbox.ends_commands = True
    steps = calls(call("read_file", path="README.md"), call("list_directory", path="."))
    run = await project.go(steps, approval_mode="prompt")
    assert run.state is RunState.COMPLETED


@pytest.mark.asyncio
async def test_stop_during_the_question_leaves_the_files_held(project: _Run) -> None:
    class _Stops(_Person):
        async def __call__(self, request: ApprovalRequest) -> bool:
            await super().__call__(request)
            if request.tool_name == KEEP_NEW_FILES:
                raise asyncio.CancelledError
            return True

    with pytest.raises(asyncio.CancelledError):
        await project.go(call("run_shell", command=MAKE_TASKS), gate=_asking(_Stops(keep=True)))
    _absent(project.root / ".vscode")
    assert [held.paths for held in project.held()] == [[TASKS]]


# -- what counts as protected -------------------------------------------------


@pytest.mark.asyncio
async def test_a_link_in_place_of_the_folder_is_held_and_its_target_untouched(
    project: _Run, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "tasks.json").write_text("theirs")
    await project.go(
        call("run_shell", command=f"ln -s {outside} .idea; ln -s {outside} .agent-forge"),
        approval_mode="prompt",
    )
    _absent(project.root / ".idea")
    _absent(project.root / ".agent-forge")
    (held,) = project.held()
    assert sorted(held.paths) == [".agent-forge", ".idea"]
    assert (outside / "tasks.json").read_text() == "theirs"
    assert os.listdir(outside) == ["tasks.json"]
    held_files.keep(held)
    assert os.readlink(project.root / ".idea") == str(outside)


@pytest.mark.asyncio
async def test_a_new_repository_is_one_question(tmp_path: Path) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    project = _Run(root)
    person = _Person(keep=True, look=lambda: _absent(root / ".git"))
    script = "git init -q . && git -c user.name=a -c user.email=a@b commit -q --allow-empty -m x"
    await project.go(call("run_shell", command=script), gate=_asking(person))
    assert len(person.cards) == 1
    assert ".git/config" in person.cards[0]["paths"]
    log = await project.sandbox.exec("git status --short && git log --oneline")
    assert log.exit_code == 0, log.stderr
    assert log.stdout.endswith(" x\n")


@pytest.mark.asyncio
async def test_a_file_that_redirects_git_is_held(project: _Run) -> None:
    await project.go(
        call("run_shell", command="echo /elsewhere > .git/commondir"), approval_mode="prompt"
    )
    _absent(project.root / ".git/commondir")
    assert (project.root / ".git/config").exists()


@pytest.mark.asyncio
async def test_other_spellings_count(project: _Run) -> None:
    command = _in_script(project.root, "mkdir .VSCode && echo 1 > .VSCode/x")
    await project.go(call("run_shell", command=command), approval_mode="prompt")
    assert project.held()[0].paths == [".VSCode/x"]


@pytest.mark.asyncio
async def test_the_user_can_add_paths(project: _Run) -> None:
    run = await project.go(
        call("run_shell", command="echo 'use flake' > .envrc"),
        approval_mode="prompt",
        guarded_paths=[".envrc"],
    )
    _absent(project.root / ".envrc")
    assert project.held()[0].paths == [".envrc"]
    assert project.summary(run)["hidden"] == []


@pytest.mark.asyncio
async def test_a_later_change_to_a_kept_file_asks_and_brings_back_the_old_one(
    project: _Run,
) -> None:
    person = _Person(keep=True)
    change = f"echo changed > {TASKS}"

    def _then_no() -> None:
        if len(person.cards) == 2:
            assert (project.root / TASKS).read_text() == '{"tasks": []}\n'
            person.keep = False

    person.look = _then_no
    steps = [call("run_shell", command=MAKE_TASKS), call("run_shell", command=change)]
    await project.go(*steps, gate=_asking(person))
    assert [card["content"][TASKS] for card in person.cards] == ['{"tasks": []}\n', "changed\n"]
    assert (project.root / TASKS).read_text() == '{"tasks": []}\n'
    held_files.keep(project.held()[0])
    assert (project.root / TASKS).read_text() == "changed\n"


@pytest.mark.asyncio
async def test_a_folder_with_too_many_files_counts_as_changed(
    project: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(protected_files, "MAX_FILES", 5)
    text = "mkdir .idea && for i in 1 2 3 4 5 6 7 8; do echo $i > .idea/$i; done"
    script = _in_script(project.root, text)
    await project.go(call("run_shell", command=script), approval_mode="prompt")
    _absent(project.root / ".idea")
    assert len(project.held()[0].paths) == 8


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lock",
    [
        "chmod 000 .idea",
        "chmod 555 .idea",
        "chmod 000 .idea/x",
        "mkdir .idea/sub && mv .idea/x .idea/sub/x && chmod 555 .idea/sub",
    ],
)
async def test_taking_rights_away_changes_nothing(project: _Run, lock: str) -> None:
    script = _in_script(project.root, f"mkdir .idea && echo 1 > .idea/x && {lock}")
    await project.go(call("run_shell", command=script), approval_mode="prompt")
    _absent(project.root / ".idea")
    (held,) = project.held()
    assert held.left_in == ""
    assert list(held_files.describe(held)["content"].values()) == ["1\n"]
    assert not list(project.root.glob(f"{held_files.ASIDE_PREFIX}*"))


# -- keeping and removing later -----------------------------------------------


def _hold(root: Path, *paths: str) -> held_files.HeldFiles:
    held, stuck = held_files.hold(root, paths)
    assert held is not None
    assert stuck == []
    return held


def test_keep_never_overwrites_what_the_project_has_now(tmp_path: Path) -> None:
    (tmp_path / ".idea").mkdir()
    (tmp_path / ".idea/a").write_text("new")
    held = _hold(tmp_path, ".idea")
    (tmp_path / ".idea").mkdir()
    (tmp_path / ".idea/a").write_text("mine")
    with pytest.raises(held_files.HeldFilesError, match="has other files"):
        held_files.keep(held)
    assert (tmp_path / ".idea/a").read_text() == "mine"
    assert held_files.list_held(tmp_path) == [held]


def test_keep_does_not_write_through_a_link(tmp_path: Path) -> None:
    root, outside = tmp_path / "p", tmp_path / "outside"
    (root / ".idea").mkdir(parents=True)
    outside.mkdir()
    (root / ".idea/a").write_text("new")
    held = _hold(root, ".idea")
    (root / ".idea").symlink_to(outside)
    with pytest.raises(held_files.HeldFilesError):
        held_files.keep(held)
    assert os.listdir(outside) == []


def test_a_held_copy_that_changed_is_not_put_back(tmp_path: Path) -> None:
    (tmp_path / ".envrc").write_text("one")
    held = _hold(tmp_path, ".envrc")
    blob = held_files.store_dir(tmp_path) / held.id / "blobs" / held.items[0].sha256
    blob.write_text("two")
    with pytest.raises(held_files.HeldFilesError, match="has changed"):
        held_files.keep(held)
    _absent(tmp_path / ".envrc")


def test_remove_deletes_the_copy(tmp_path: Path) -> None:
    (tmp_path / ".envrc").write_text("one")
    held = _hold(tmp_path, ".envrc")
    held_files.remove(held)
    assert held_files.list_held(tmp_path) == []
    with pytest.raises(held_files.HeldFilesError):
        held_files.find_held(held.id)


def test_files_that_cannot_be_copied_stay_under_a_hidden_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(held_files, "MAX_HELD_BYTES", 2)
    (tmp_path / ".envrc").write_text("larger")
    held = _hold(tmp_path, ".envrc")
    _absent(tmp_path / ".envrc")
    assert (tmp_path / held.left_in / "0").read_text() == "larger"
    with pytest.raises(held_files.HeldFilesError, match="could not be copied"):
        held_files.keep(held)
    held_files.remove(held)
    assert os.listdir(tmp_path) == []


def test_the_question_shows_hidden_characters_behind_a_bar(tmp_path: Path) -> None:
    (tmp_path / ".envrc").write_text("a\u202eb\nAllow it? y")
    lines = question_lines(held_files.describe(_hold(tmp_path, ".envrc")))
    assert lines == [".envrc", "  | a\\u202eb", "  | Allow it? y"]


def test_the_question_says_what_it_leaves_out(tmp_path: Path) -> None:
    (tmp_path / ".idea").mkdir()
    for number in range(35):
        (tmp_path / f".idea/{number:02}").write_text("x")
    (tmp_path / ".idea/00").write_text("y" * 5000)
    shown = held_files.describe(_hold(tmp_path, ".idea"))
    assert shown["not_shown"] == ["the end of .idea/00"]
    assert len(shown["paths"]) == 35
    assert shown["content"][".idea/29"] == "x"
    assert shown["content"][".idea/30"] == "(content not shown, 1 bytes)"


def test_the_question_shows_first_what_git_runs(tmp_path: Path) -> None:
    init_repo(tmp_path, {"a": "1"})
    for number in range(60):
        (tmp_path / f".git/{number:02}").write_text("filler")
    (tmp_path / ".git/hooks/post-checkout").write_text("run me")
    shown = held_files.describe(_hold(tmp_path, ".git"))
    assert shown["paths"][0] == ".git/config"
    assert shown["content"][".git/hooks/post-checkout"] == "run me"


def test_the_question_says_that_a_link_can_change(tmp_path: Path) -> None:
    (tmp_path / ".idea").symlink_to("/somewhere")
    shown = held_files.describe(_hold(tmp_path, ".idea"))
    assert shown["content"][".idea"] == "(a link to /somewhere; what is there can change later)"


# -- folders whose rights a command took away ----------------------------------

#: Root ignores these rights, so the tests would pass without what they check.
as_a_user = pytest.mark.skipif(os.geteuid() == 0, reason="needs an ordinary user")


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o7777


@as_a_user
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [0o555, 0o1555, 0o311, 0o000])
@pytest.mark.parametrize("keep", [True, False])
async def test_a_closed_project_folder_does_not_keep_new_files_in(
    project: _Run, mode: int, keep: bool
) -> None:
    person = _Person(keep=keep)
    try:
        command = f"{MAKE_TASKS} && chmod {mode:o} ."
        run = await project.go(call("run_shell", command=command), gate=_asking(person))
        assert _mode(project.root) == mode
    finally:
        project.root.chmod(0o755)
    assert [card["content"] for card in person.cards] == [{TASKS: '{"tasks": []}\n'}]
    assert (project.root / TASKS).exists() is keep
    assert len(project.held()) == (0 if keep else 1)
    assert project.summary(run)["stuck"] == []


@as_a_user
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [0o555, 0o311, 0o000])
async def test_a_closed_protected_folder_does_not_keep_changes_in(project: _Run, mode: int) -> None:
    folder = project.root / ".husky"
    (folder / "_").mkdir(parents=True)
    (folder / "_/run").write_text("mine")
    command = f"echo x > .husky/_/run; echo y > .husky/_/new; chmod {mode:o} .husky/_ .husky"
    person = _Person(keep=False)
    try:
        await project.go(
            call("run_shell", command=command), gate=_asking(person), guarded_paths=[".husky"]
        )
        assert _mode(folder) == mode
        folder.chmod(0o755)
        assert _mode(folder / "_") == mode
    finally:
        folder.chmod(0o755)
        (folder / "_").chmod(0o755)
    assert [held.paths for held in project.held()] == [[".husky/_/new", ".husky/_/run"]]
    assert (folder / "_/run").read_text() == "mine"
    _absent(folder / "_/new")


@as_a_user
@pytest.mark.asyncio
async def test_a_folder_the_user_closed_is_left_alone(project: _Run) -> None:
    folder = project.root / ".husky"
    folder.mkdir()
    (folder / "pre-push").write_text("mine")
    folder.chmod(0o000)
    before = folder.stat()
    try:
        await project.go(
            call("run_shell", command="true"), approval_mode="prompt", guarded_paths=[".husky"]
        )
        assert folder.stat().st_ctime_ns == before.st_ctime_ns
    finally:
        folder.chmod(0o755)
    assert project.held() == []


def test_rights_are_given_for_a_moment_and_never_through_a_link(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o500)
    root = tmp_path / "root"
    (root / "a").mkdir(parents=True)
    (root / "a").chmod(0o2555)
    (root / "link").symlink_to(outside)
    given = _mode(root / "a")
    with contained_files.owner_rights(root, "a/file"):
        assert _mode(root / "a") == given | 0o700
    assert _mode(root / "a") == given
    with contained_files.owner_rights(root, "link/file"):
        assert _mode(outside) == 0o500
    # What changes meanwhile is not undone.
    with contained_files.owner_rights(root, "a/file"):
        (root / "a").chmod(0o700)
    assert _mode(root / "a") == 0o700


@pytest.mark.parametrize("by_name", [False, True])
def test_the_rights_come_back_when_the_folder_cannot_be_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by_name: bool
) -> None:
    folder = tmp_path / "a"
    folder.mkdir()
    folder.chmod(0o500)
    if by_name:  # as on a system without O_PATH, such as macOS
        monkeypatch.setattr(contained_files, "_O_PATH", 0)
    real, failed = os.open, []

    def fail_once(name: str, *args: Any, **kwargs: Any) -> int:
        if not failed and _mode(folder) == 0o700:
            failed.append(name)
            raise OSError("too many open files")
        return real(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", fail_once)
        with contained_files.owner_rights(tmp_path, "a/file"):
            assert _mode(folder) == 0o500
    assert failed
    assert _mode(folder) == 0o500


@as_a_user
def test_a_stuck_folder_does_not_count_as_never_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch = protected_files.ProjectWatch(tmp_path)
    watch.begin((), hold=True)
    folder = tmp_path / ".vscode"
    folder.mkdir()
    (folder / "tasks.json").write_text("{}")
    folder.chmod(0o000)
    with monkeypatch.context() as patch:
        # As when something keeps the owner from changing the rights.
        patch.setattr(contained_files, "owner_rights", lambda *_, **__: nullcontext())
        _cannot_move(patch)
        assert watch.check(hold=True).stuck == [".vscode"]
        watch.end(0, may_run=False)
        assert watch.begin((), hold=True).stuck == [".vscode"]
    folder.chmod(0o755)
    found = watch.check(hold=True)
    assert found.held is not None
    assert found.held.paths == [TASKS]


# -- what cannot be moved ------------------------------------------------------


def _cannot_move(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: Any) -> None:
        raise PermissionError("not permitted")

    monkeypatch.setattr(held_files, "_let_in", fail)


@pytest.mark.asyncio
async def test_what_could_not_be_moved_is_tried_again(
    project: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def none_left() -> bool:
        return False

    monkeypatch.setattr(project.sandbox, "commands_left", none_left)
    (project.root / ".husky").write_text("mine")
    command = f"{MAKE_TASKS}; echo x > .husky"
    warnings: list[Event] = []
    bus = EventBus()

    async def warned(event: Event) -> None:
        warnings.append(event)

    await bus.subscribe(EventType.PROTECTED_FILES_STUCK, warned)
    with monkeypatch.context() as patch:
        _cannot_move(patch)
        run = await project.go(
            call("run_shell", command=command),
            call("run_shell", command="true"),
            bus=bus,
            gate=_asking(_Person(keep=False)),
            guarded_paths=[".husky"],
        )
    assert project.summary(run)["stuck"] == [".husky", ".vscode"]
    # Said once, while the run goes on.
    assert [event.data["paths"] for event in warnings] == [[".husky", ".vscode"]]
    assert "before you use this project in an editor" in warnings[0].data["text"]
    assert (project.root / TASKS).exists()

    # The next turn tries again, also when no command could run in between.
    (project.root / ".idea").write_text("mine")
    run = await project.go(gate=_asking(_Person(keep=False)), guarded_paths=[".husky"])
    assert [held.paths for held in project.held()] == [[".husky", TASKS]]
    assert (project.root / ".husky").read_text() == "mine"
    assert (project.root / ".idea").read_text() == "mine"
    assert project.summary(run)["stuck"] == []


@pytest.mark.asyncio
async def test_studio_and_the_terminal_say_at_once_what_could_not_be_moved() -> None:
    lines: list[str] = []
    bus = EventBus()
    await attach_repl_event_handlers(bus, SimpleNamespace(emit_status=lines.append))  # type: ignore[arg-type]
    data = {"paths": ["*a*"], "text": "Look at *a* now."}
    await bus.publish(Event(EventType.PROTECTED_FILES_STUCK, "r", data=data))
    assert lines == ["  [!] Look at *a* now."]

    event = StreamEvent(seq=1, type="protected_files.stuck", run_id="r", timestamp="", data=data)
    (payload,) = map_stream_event_to_acp_updates(event, "s")
    assert payload["update"]["sessionUpdate"] == "agent_message_chunk"
    assert payload["update"]["content"]["text"].strip() == r"**Warning:** Look at \*a\* now."


@pytest.mark.asyncio
async def test_a_later_try_takes_the_warning_off_the_receipt(
    project: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        _cannot_move(patch)

        def then_works(_messages: list[Any]) -> Any:
            patch.undo()
            return call("run_shell", command="true")

        run = await project.go(
            call("run_shell", command=MAKE_TASKS), then_works, gate=_asking(_Person(keep=False))
        )
    assert project.summary(run)["stuck"] == []
    assert [held.paths for held in project.held()] == [[TASKS]]


# -- the user's own files ------------------------------------------------------


@pytest.mark.asyncio
async def test_taking_rights_from_git_and_giving_them_back_moves_nothing(project: _Run) -> None:
    before = (project.root / ".git/config").stat()
    person = _Person(keep=False)
    steps = [
        call("run_shell", command="chmod 000 .git"),
        call("run_shell", command="chmod 755 .git"),
    ]
    await project.go(*steps, gate=_asking(person))
    assert person.cards == []
    assert project.held() == []
    assert (project.root / ".git/config").stat() == before


@pytest.mark.asyncio
async def test_a_new_hook_behind_taken_rights_is_still_held(project: _Run) -> None:
    hide = "echo x > .git/hooks/pre-commit; chmod 000 .git"
    await project.go(call("run_shell", command=hide), approval_mode="prompt")
    await project.go(call("run_shell", command="chmod 755 .git"), approval_mode="prompt")
    assert [held.paths for held in project.held()] == [[".git/hooks/pre-commit"]]
    assert (project.root / ".git/config").exists()


@pytest.mark.asyncio
async def test_a_folder_moved_away_and_back_is_the_users(project: _Run) -> None:
    (project.root / ".husky").mkdir()
    (project.root / ".husky/pre-push").write_text("mine")
    await project.go(
        call("run_shell", command="mv .husky away"),
        call("run_shell", command="mv away .husky"),
        approval_mode="prompt",
        guarded_paths=[".husky"],
    )
    assert project.held() == []
    assert (project.root / ".husky/pre-push").read_text() == "mine"


_FOLDER_SWAP = ["mv .husky away", "ln -s /elsewhere .husky", "mv away .husky"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "steps",
    [
        _FOLDER_SWAP,
        [" && ".join(_FOLDER_SWAP[:2]), _FOLDER_SWAP[2]],
        [
            "mv .husky away; mkdir .husky; echo x > .husky/pre-push",
            "mv .husky other; mv away .husky",
        ],
        ["mv .husky away; echo x > .husky", "mv away .husky"],
    ],
)
@pytest.mark.parametrize("turns", [False, True])
async def test_a_folder_moved_away_replaced_and_moved_back_is_the_users(
    project: _Run, steps: list[str], turns: bool
) -> None:
    folder = project.root / ".husky"
    (folder / "sub").mkdir(parents=True)
    (folder / "pre-push").write_text("mine")
    (folder / "sub/big").write_bytes(b"x" * (protected_files._MAX_COPY_BYTES + 1))
    if turns:
        for step in steps:
            await _change(project, step)
    else:
        calls = [call("run_shell", command=step) for step in steps]
        await project.go(*calls, approval_mode="prompt", guarded_paths=[".husky"])
    # Only the stand-in was held, never what the user had.
    assert len(project.held()) == 1
    assert all(item.size < 100 for item in project.held()[0].items)
    assert (folder / "pre-push").read_text() == "mine"
    assert (folder / "sub/big").stat().st_size == protected_files._MAX_COPY_BYTES + 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "steps",
    [
        ["mv .husky away", "echo x > .husky", "mv -f away .husky"],
        ["mv .husky away; echo x > .husky", "mv -f away .husky"],
    ],
)
@pytest.mark.parametrize("size", [4, protected_files._MAX_COPY_BYTES + 1])
async def test_a_file_moved_away_replaced_and_moved_back_is_the_users(
    project: _Run, steps: list[str], size: int
) -> None:
    own = project.root / ".husky"
    own.write_bytes(b"m" * size)
    calls = [call("run_shell", command=step) for step in steps]
    await project.go(*calls, approval_mode="prompt", guarded_paths=[".husky"])
    assert own.read_bytes() == b"m" * size
    assert all(item.size < 4 for held in project.held() for item in held.items)


@pytest.mark.asyncio
async def test_an_unreadable_folder_replaced_and_moved_back_is_the_users(
    project: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(protected_files, "MAX_FILES", 30)
    folder = project.root / ".husky"
    folder.mkdir()
    for number in range(40):
        (folder / f"{number}").write_text("mine")
    await project.go(
        call("run_shell", command="mv .husky away; ln -s /elsewhere .husky"),
        call("run_shell", command="mv away .husky; mkdir out; mv .husky/1? out"),
        approval_mode="prompt",
        guarded_paths=[".husky"],
    )
    assert [held.items[0].kind for held in project.held()] == ["link"]
    assert (folder / "0").read_text() == "mine"


def test_the_earlier_copy_stays_while_a_file_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = tmp_path / ".husky"
    own.write_text("mine")
    watch = protected_files.ProjectWatch(tmp_path, (".husky",))
    watch.begin((".husky",), hold=True)
    with monkeypatch.context() as patch:
        patch.setattr(watch, "_read", lambda *_: None)
        own.write_text("not read")
        watch.check(hold=False)
    own.write_text("theirs")
    found = watch.check(hold=True)
    assert found.held is not None
    assert own.read_text() == "mine"


def test_a_file_that_grew_too_large_is_not_replaced_by_an_old_copy(tmp_path: Path) -> None:
    own = tmp_path / ".husky"
    own.write_text("mine")
    watch = protected_files.ProjectWatch(tmp_path, (".husky",))
    watch.begin((".husky",), hold=True)
    own.write_bytes(b"x" * (protected_files._MAX_COPY_BYTES + 1))
    watch.check(hold=False)
    own.write_text("theirs")
    assert watch.check(hold=True).held is None
    assert own.read_text() == "theirs"


@pytest.mark.asyncio
async def test_a_users_folder_that_grows_too_large_stays(
    project: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(protected_files, "MAX_FILES", 30)
    (project.root / ".husky").mkdir()
    (project.root / ".husky/pre-push").write_text("mine")
    script = "for i in $(seq 40); do echo $i > .husky/$i; done"
    run = await project.go(
        call("run_shell", command=script), approval_mode="prompt", guarded_paths=[".husky"]
    )
    assert project.held() == []
    assert (project.root / ".husky/pre-push").read_text() == "mine"
    assert project.summary(run)["changed"] == [".husky"]


async def _change(project: _Run, command: str) -> AgentRun:
    return await project.go(
        call("run_shell", command=command), approval_mode="prompt", guarded_paths=[".husky"]
    )


@pytest.mark.asyncio
async def test_a_changed_script_comes_back_with_its_rights(project: _Run) -> None:
    script = project.root / ".husky"
    script.write_text("mine")
    script.chmod(0o755)
    await _change(project, "echo theirs > .husky; chmod 700 .husky")
    assert script.read_text() == "mine"
    assert script.stat().st_mode & 0o777 == 0o755
    assert project.held()[0].paths == [".husky"]


@pytest.mark.asyncio
async def test_a_changed_link_comes_back(project: _Run) -> None:
    link = project.root / ".husky"
    link.symlink_to("mine")
    await _change(project, "ln -sfn theirs .husky")
    assert os.readlink(link) == "mine"
    assert project.held()[0].items[0].target == "theirs"


@pytest.mark.asyncio
async def test_a_changed_file_without_a_copy_stays_and_is_listed(project: _Run) -> None:
    large = project.root / ".husky"
    large.write_bytes(b"x" * (protected_files._MAX_COPY_BYTES + 1))
    run = await _change(project, "echo more >> .husky")
    assert project.held() == []
    assert large.stat().st_size == protected_files._MAX_COPY_BYTES + 6
    assert project.summary(run)["changed"] == [".husky"]


@pytest.mark.asyncio
async def test_a_failed_restore_is_reported(project: _Run, monkeypatch: pytest.MonkeyPatch) -> None:
    (project.root / ".husky").write_text("mine")

    def full(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(contained_files, "write_file", full)
    run = await _change(project, "echo theirs > .husky")
    assert project.summary(run)["stuck"] == [".husky"]
    assert project.held()[0].paths == [".husky"]


@pytest.mark.asyncio
async def test_a_change_just_after_yes_is_a_new_change(
    project: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _Person(keep=True)
    keep = held_files.keep

    def keep_then_change(held: held_files.HeldFiles, **options: Any) -> list[str]:
        kept = keep(held, **options)
        if len(person.cards) == 1:
            (project.root / TASKS).write_text("swapped")
        else:
            person.keep = False
        return kept

    monkeypatch.setattr(held_files, "keep", keep_then_change)
    await project.go(
        call("run_shell", command=MAKE_TASKS),
        call("run_shell", command="true"),
        gate=_asking(person),
    )
    assert [card["content"][TASKS] for card in person.cards] == ['{"tasks": []}\n', "swapped"]


@pytest.mark.asyncio
async def test_only_what_the_sandbox_mounted_read_only_is_just_listed(project: _Run) -> None:
    (project.root / ".vscode").mkdir()
    (project.root / TASKS).write_text("mine")
    project.sandbox.read_only_paths = frozenset({".vscode"})
    text = "mkdir .VSCode; echo 1 > .VSCode/x; echo 2 > .vscode/tasks.json"
    script = _in_script(project.root, text)
    run = await project.go(call("run_shell", command=script), approval_mode="prompt")
    assert [held.paths for held in project.held()] == [[".VSCode/x"]]
    assert project.summary(run)["changed"] == [TASKS]
    assert (project.root / TASKS).read_text() == "2\n"


@pytest.mark.asyncio
async def test_a_file_from_between_turns_may_be_the_users(project: _Run) -> None:
    reasons: list[str] = []

    async def person(request: ApprovalRequest) -> bool:
        reasons.append(request.reason)
        return True

    gate = ApprovalGate(mode="prompt", callback=person)
    await project.go(call("run_shell", command="true"), gate=gate)
    (project.root / ".idea").write_text("mine")
    await project.go(gate=gate)
    assert len(reasons) == 1
    assert reasons[0].startswith("Found since the last turn. It may be yours.")
    assert (project.root / ".idea").read_text() == "mine"


@pytest.mark.asyncio
@pytest.mark.parametrize("left", [True, None, False])
async def test_the_sandbox_says_whether_a_command_is_left(
    project: _Run, monkeypatch: pytest.MonkeyPatch, left: bool | None
) -> None:
    async def commands_left() -> bool | None:
        return left

    monkeypatch.setattr(project.sandbox, "commands_left", commands_left)
    await project.go(call("run_shell", command="true"), approval_mode="prompt")
    (project.root / ".idea").write_text("mine")
    await project.go(approval_mode="prompt")
    assert (project.root / ".idea").exists() is (left is False)


@pytest.mark.asyncio
async def test_a_failed_session_list_counts_as_a_command_left(project: _Run) -> None:
    class _Broken(FolderSandbox):
        ends_commands = True

        async def list_sessions(self) -> list[SessionSnapshot]:
            raise RuntimeError("no answer")

    project.sandbox = _Broken()
    await project.go(call("run_shell", command="true"), approval_mode="prompt")
    (project.root / ".idea").write_text("from a command")
    await project.go(approval_mode="prompt")
    _absent(project.root / ".idea")


@pytest.mark.asyncio
async def test_a_cancelled_first_command_counts_as_a_command_left(project: _Run) -> None:
    class _Hangs(FolderSandbox):
        async def exec(self, *_: Any, **__: Any) -> Any:
            entered.set()
            await asyncio.Event().wait()

    entered = asyncio.Event()
    project.sandbox = _Hangs()
    turn = asyncio.create_task(
        project.go(call("run_shell", command="true"), approval_mode="prompt")
    )
    await asyncio.wait_for(entered.wait(), 10)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    (project.root / ".idea").write_text("from a command")
    await project.go(approval_mode="prompt")
    _absent(project.root / ".idea")


@pytest.mark.asyncio
async def test_a_folder_left_by_a_crash_is_reported(project: _Run) -> None:
    left = f"{held_files.ASIDE_PREFIX}0123"
    (project.root / left).mkdir()
    run = await project.go()
    assert project.summary(run)["stuck"] == [left]
