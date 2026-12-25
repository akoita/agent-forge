"""Real-project eval: threads and checks on public repositories, with no model (#903).

Each project in the list is a public repository at a pinned commit, a small
change, and the project's own check command. For each one, the eval starts a
Super-Agent thread in a fresh clone. A scripted worker makes the change and runs
the check in the native sandbox, the harness checks the commit again in a second
sandbox, and the eval merges it. What fails is therefore the environment: a tool
the sandbox does not show, a download it refuses, a time limit.

The script does what a thread's prompt asks of a model and nothing more. When a
result names refused hosts, it asks for them and retries. With the network off,
it first asks for the hosts the project list says a person would guess.

The list is data (``docs/eval/real-projects.toml``), so this module knows no
language or build tool. Run it by hand or on a schedule::

    python -m agent_forge.eval.real_projects docs/eval/real-projects.toml --network registries

Machines that reach the internet through a proxy of their own pass
``--upstream-proxy``; one that inspects TLS also needs its certificate shown to
the sandbox, with ``--ro-bind`` and ``--env``.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from agent_forge.agent.runner import build_sandbox_config
from agent_forge.config import ForgeConfig
from agent_forge.host_programs import program_path
from agent_forge.llm.base import LLMConfig, LLMProvider, LLMResponse, Message, Role, ToolDefinition
from agent_forge.sandbox import egress_proxy
from agent_forge.super_agent.shadow_repo import is_private_copy, thread_root
from agent_forge.super_agent.super_dispatch import DispatchRequest, run_admitted_tickets
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.testing import Step, call, reply

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator, Sequence

    from agent_forge.orchestration.events import Event
    from agent_forge.sandbox.base import SandboxConfig

_PROVIDER = "openai-compatible"
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_REFUSED = re.compile(r"\[The sandbox network refused: ([^\]]*?)\. An allowed host")
_FAILED_TAIL = 3000
_MAX_REQUESTS = 6
"""Host requests one script makes before it gives up."""
_HOSTS_PER_REQUEST = 5
"""A thread may ask for this many hosts at once."""

NETWORKS = ("registries", "off")
BACKENDS = ("native", "docker")


@dataclass(frozen=True)
class Edit:
    """One file change: replace *old* with *new*, or write the file when *old* is empty."""

    path: str
    new: str
    old: str = ""


@dataclass(frozen=True)
class Project:
    """A public repository, the change to make and the command that checks it."""

    name: str
    stack: str
    repo: str
    commit: str
    check: str
    edits: tuple[Edit, ...]
    hosts: tuple[str, ...] = ()
    """What the worker asks for first when the network is off."""


@dataclass
class ProjectResult:
    """What one project's thread did under one network setting."""

    project: str
    stack: str
    network: str
    backend: str = "native"
    status: str = "error"
    landed: bool = False
    seconds: float = 0.0
    worker_seconds: float = 0.0
    check_seconds: float = 0.0
    hosts_reached: list[str] = field(default_factory=list)
    hosts_asked: list[str] = field(default_factory=list)
    detail: str = ""
    output: str = ""

    @property
    def passed(self) -> bool:
        """The check passed and the change is in the clone's branch."""
        return self.landed


LAYOUTS = ("one-repository", "folder-of-repositories")


@dataclass(frozen=True)
class Workspace:
    """One folder that holds several of the listed projects, each in a subfolder."""

    name: str
    layout: str
    """``one-repository``: one history for all. ``folder-of-repositories``: each
    project keeps its own repository and the folder itself has none."""
    parts: tuple[Project, ...]

    def as_project(self) -> Project:
        """One change across every part, and a check that runs each part's own."""
        edits = tuple(
            replace(edit, path=f"{part.name}/{edit.path}")
            for part in self.parts
            for edit in part.edits
        )
        check = " &&\n".join(f"(cd {part.name} && {part.check})" for part in self.parts)
        hosts = tuple(dict.fromkeys(host for part in self.parts for host in part.hosts))
        stack = " + ".join(part.stack for part in self.parts)
        return Project(self.name, stack, "", "", check, edits, hosts)


def load_projects(path: Path) -> list[Project]:
    """Read the project list.

    Raises:
        ValueError: An entry misses a field, or its commit is not a full hash.
    """
    return _load(path)[0]


def load_workspaces(path: Path) -> list[Workspace]:
    """Read the folders that hold several projects.

    Raises:
        ValueError: An entry is invalid, or names a project the list does not have.
    """
    projects, raw_workspaces = _load(path)
    by_name = {project.name: project for project in projects}
    workspaces: list[Workspace] = []
    for raw in raw_workspaces:
        name, layout, names = raw.get("name"), raw.get("layout"), raw.get("projects")
        if not name or layout not in LAYOUTS or not isinstance(names, list) or not names:
            msg = f"Invalid workspace {name!r} in {path}: it needs a layout and projects"
            raise ValueError(msg)
        missing = [item for item in names if item not in by_name]
        if missing or name in by_name:
            msg = f"Workspace {name!r} in {path} names no listed project: {missing or name}"
            raise ValueError(msg)
        workspaces.append(Workspace(name, layout, tuple(by_name[item] for item in names)))
    return workspaces


def _load(path: Path) -> tuple[list[Project], list[dict[str, Any]]]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    projects: list[Project] = []
    for raw in data.get("project", []):
        entry = dict(raw)
        try:
            edits = tuple(Edit(**edit) for edit in entry.pop("edit"))
            hosts = tuple(entry.pop("hosts", ()))
            project = Project(**entry, edits=edits, hosts=hosts)
        except (KeyError, TypeError) as exc:
            msg = f"Invalid project {raw.get('name', '?')!r} in {path}: {exc}"
            raise ValueError(msg) from exc
        if not _COMMIT.match(project.commit):
            msg = f"Project {project.name!r} needs a full commit hash"
            raise ValueError(msg)
        projects.append(project)
    return projects, list(data.get("workspace", []))


class WorkerScript(LLMProvider):
    """Stands in for the model: edits the files, runs the check, asks for refused hosts."""

    def __init__(self, project: Project, *, network: str, limit_seconds: int) -> None:
        """Script one worker run of *project*."""
        self.model = "scripted"
        self._project = project
        self._network = network
        self._limit = limit_seconds
        self._edits = list(project.edits)
        self._asked: list[str] = []
        self._to_ask: list[str] = []
        self._requests = 0
        self._waiting = ""
        #: The last failed step's output, for the report.
        self.failure = ""

    def next_step(self, messages: list[Message]) -> Step:
        """The next turn, from the result of the last one."""
        result = messages[-1].content or "" if messages[-1].role is Role.TOOL else ""
        waiting, self._waiting = self._waiting, ""
        if waiting == "check":
            return self._after_check(result)
        if waiting == "hosts":
            return self._ask([]) if self._to_ask else self._check()
        if self._edits:
            return self._edit(self._edits.pop(0))
        if self._network == "off" and self._project.hosts:
            return self._ask(list(self._project.hosts))
        return self._check()

    def _edit(self, edit: Edit) -> Step:
        if edit.old:
            return call("edit_file", path=edit.path, old_text=edit.old, new_text=edit.new)
        return call("write_file", path=edit.path, content=edit.new)

    def _check(self) -> Step:
        self._waiting = "check"
        # The status line is the script's own proof; tool results reach it as text.
        command = f'{{ {self._project.check}\n}}; echo "EXIT: $?"'
        return call("run_shell", command=command, timeout_seconds=self._limit)

    def _after_check(self, result: str) -> Step:
        if re.search(r"^\s*EXIT: 0\s*$", result, re.MULTILINE):
            self.failure = ""
            return reply("Made the change and ran the check: it passes.")
        self.failure = result[-_FAILED_TAIL:]
        refused = _REFUSED.search(result)
        hosts = [h.strip() for h in refused.group(1).split(",")] if refused else []
        fresh = [h for h in hosts if h and h not in self._asked]
        if fresh and self._requests < _MAX_REQUESTS:
            return self._ask(fresh)
        return reply("Made the change. The check does not pass here.")

    def _ask(self, hosts: list[str]) -> Step:
        """Ask for *hosts* and for those still waiting, a few at a time."""
        self._waiting = "hosts"
        self._requests += 1
        self._asked += hosts
        self._to_ask += hosts
        hosts, self._to_ask = self._to_ask[:_HOSTS_PER_REQUEST], self._to_ask[_HOSTS_PER_REQUEST:]
        return call("request_host_access", hosts=hosts, reason="The check downloads from there.")

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> LLMResponse:
        """Return the next scripted turn."""
        del tools, config
        return self.next_step(messages).to_response(self.model)

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]:
        """Yield the next scripted turn as one chunk."""
        yield await self.complete(messages, tools, config)


def through_proxy(proxy_url: str) -> egress_proxy.ConnectorFn:
    """A connector that opens each upstream connection through *proxy_url* (HTTP CONNECT)."""
    parts = urlsplit(proxy_url)
    if parts.scheme != "http" or not parts.hostname:
        msg = "The upstream proxy must be an http:// URL"
        raise ValueError(msg)
    proxy_host, proxy_port = parts.hostname, parts.port or 80
    auth = ""
    if parts.username:
        pair = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
        auth = f"Proxy-Authorization: Basic {base64.b64encode(pair.encode()).decode()}\r\n"

    async def _connect(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader, writer = await asyncio.open_connection(proxy_host, proxy_port)
        head = f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n{auth}\r\n"
        writer.write(head.encode())
        await writer.drain()
        try:
            answer = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=60)
        except (asyncio.IncompleteReadError, TimeoutError) as exc:
            writer.close()
            msg = f"The upstream proxy did not answer for {host}"
            raise OSError(msg) from exc
        status = answer.split(b"\r\n", 1)[0].decode("latin-1")
        if " 200" not in status:
            writer.close()
            msg = f"The upstream proxy refused {host}: {status}"
            raise OSError(msg)
        return reader, writer

    return _connect


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603 - fixed program, arguments from the pinned list
        [program_path("git"), *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_LFS_SKIP_SMUDGE": "1", "GIT_TERMINAL_PROMPT": "0"},
    )


def fetch_project(project: Project, target: Path) -> Path:
    """Clone *project* at its commit into *target*, on a branch and with no remote."""
    target.mkdir(parents=True)
    _git(target, "init", "-q", "-b", "main", "--template=")
    _git(target, "fetch", "-q", "--depth", "1", project.repo, project.commit)
    _git(target, "reset", "-q", "--hard", project.commit)
    _git(target, "config", "user.name", "Real projects eval")
    _git(target, "config", "user.email", "eval@example.invalid")
    return target


def fetch_workspace(
    workspace: Workspace,
    target: Path,
    fetch: Callable[[Project, Path], Path] = fetch_project,
) -> Path:
    """Put every part of *workspace* in its own subfolder of *target*."""
    for part in workspace.parts:
        fetch(part, target / part.name)
    if workspace.layout == "one-repository":
        for part in workspace.parts:
            shutil.rmtree(target / part.name / ".git")
        _git(target, "init", "-q", "-b", "main", "--template=")
        _git(target, "config", "user.name", "Real projects eval")
        _git(target, "config", "user.email", "eval@example.invalid")
        _git(target, "add", "-A")
        _git(target, "commit", "-q", "-m", "Several projects in one repository")
    return target


def eval_config(ro_binds: Sequence[str] = (), *, backend: str = "native") -> ForgeConfig:
    """Agent Forge's defaults, whatever this machine's own settings say."""
    cfg = ForgeConfig()
    cfg.agent.default_provider = _PROVIDER
    cfg.agent.default_model = "scripted"
    cfg.providers[_PROVIDER].base_url = "http://127.0.0.1:9/v1"
    cfg.sandbox.backend = backend
    cfg.sandbox.extra_ro_binds = list(ro_binds)
    # A retry would repeat the same script; the first failure is the result.
    cfg.super_agent.max_verification_retries = 0
    return cfg


class _HostLog:
    """Hosts the egress proxies connected to."""

    def __init__(self, connect: egress_proxy.ConnectorFn) -> None:
        self._connect = connect
        self.hosts: list[str] = []

    async def __call__(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if host not in self.hosts:
            self.hosts.append(host)
        return await self._connect(host, port)


@contextlib.contextmanager
def _patched(
    log: _HostLog,
    provider: Callable[..., LLMProvider],
    home: Path,
    sandbox_env: dict[str, str],
    backend: str,
) -> Iterator[None]:
    """Use the script, record hosts, and keep threads' records out of the user's folder."""

    def _sandbox_config(*args: Any, **kwargs: Any) -> SandboxConfig:
        cfg = build_sandbox_config(*args, **kwargs)
        # A container runtime set on this machine would refuse the native sandbox.
        runtime = cfg.runtime if backend == "docker" else ""
        return replace(cfg, runtime=runtime, env_vars={**cfg.env_vars, **sandbox_env})

    runtime = "agent_forge.orchestration.super_agent_runtime"
    ledger = {"AGENT_FORGE_SUPER_AGENT_LEDGER_DIR": str(home / "ledger")}
    with (
        patch.object(egress_proxy, "_safe_open_connection", log),
        patch(f"{runtime}.create_provider", provider),
        patch(f"{runtime}.build_sandbox_config", _sandbox_config),
        patch("agent_forge.agent.session._default_sessions_dir", lambda: home / "sessions"),
        patch.dict(os.environ, ledger),
    ):
        yield


async def run_project(
    project: Project,
    *,
    network: str,
    backend: str = "native",
    ro_binds: Sequence[str] = (),
    sandbox_env: dict[str, str] | None = None,
    upstream_proxy: str = "",
    fetch: Callable[[Project, Path], Path] = fetch_project,
) -> ProjectResult:
    """Run one thread on *project* in a fresh clone, check it and merge it.

    Every host the thread asks for is allowed and reported: the eval measures
    the environment, and the report shows what a user would have to allow.
    """
    result = ProjectResult(project.name, project.stack, network, backend)
    direct = egress_proxy._safe_open_connection
    connect = through_proxy(upstream_proxy) if upstream_proxy else direct
    log = _HostLog(connect)
    cfg = eval_config(ro_binds, backend=backend)
    limit = max(cfg.sandbox.timeout_seconds, cfg.sandbox.check_timeout_seconds)
    script = WorkerScript(project, network=network, limit_seconds=limit)
    checking_since: list[float] = []

    async def _dispatch(request: DispatchRequest) -> dict[str, list[str]]:
        sink = request.event_sink

        async def _watch(event: Event) -> None:
            if (event.data or {}).get("state") == "verifying":
                checking_since.append(time.monotonic())
            if sink is not None:
                await sink(event)

        return await run_admitted_tickets(replace(request, event_sink=_watch), config=cfg)

    with tempfile.TemporaryDirectory(prefix="af-real-", ignore_cleanup_errors=True) as tmp:
        home = Path(tmp)
        cfg.super_agent.worktree_root = str(home / "worktrees")
        try:
            folder = await asyncio.to_thread(fetch, project, home / project.name)
        except (OSError, subprocess.CalledProcessError) as exc:
            result.detail = f"Could not fetch the project: {getattr(exc, 'stderr', '') or exc}"
            return result
        # A folder with no repository of its own gets a private copy, as in Studio.
        root = await asyncio.to_thread(thread_root, folder, base=home / "copies")
        with _patched(log, lambda *_a, **_k: script, home, sandbox_env or {}, backend):
            service = ThreadService(dispatch_fn=_dispatch, config_loader=lambda: cfg)
            began = time.monotonic()
            try:
                service.update_settings(root, verify_command=project.check, network=network)
                thread = await service.start_thread(
                    root, title=f"Change {project.name}", instructions="Make the scripted change."
                )
                thread = await _follow(service, root, thread["id"], result)
                ended = time.monotonic()
                result.seconds = round(ended - began, 1)
                since = checking_since[-1] if checking_since else ended
                result.worker_seconds = round(since - began, 1)
                result.check_seconds = round(ended - since, 1)
                if thread["checked"] and is_private_copy(root):
                    # No repository to merge into: the change goes to the folder's files.
                    thread = await service.apply_thread(root, thread["id"])
                    result.landed = thread["landed"] == "applied" and _has_edits(folder, project)
                elif thread["checked"]:
                    thread = await service.integrate_thread(root, thread["id"])
                    result.landed = thread["status"] == "merged" and thread["landed"] == "merged"
                result.status = thread["status"]
                result.detail = thread["detail"]
                if not result.landed:
                    detail = await asyncio.to_thread(service.detail, root, thread["id"])
                    result.output = script.failure or str(detail["check_output"])
            finally:
                await service.aclose()
                result.hosts_reached = list(log.hosts)
    return result


def _has_edits(folder: Path, project: Project) -> bool:
    """Whether every edit of *project* is in *folder*'s files."""
    try:
        return all(
            edit.new in (folder / edit.path).read_text(encoding="utf-8") for edit in project.edits
        )
    except OSError:
        return False


async def _follow(
    service: ThreadService, root: Path, thread_id: str, result: ProjectResult
) -> dict[str, Any]:
    """Wait for the thread to end, allowing every host it asks for."""
    while True:
        thread = (await service.wait(root, ticket_ids=[thread_id], timeout_seconds=5))[0]
        request = thread["host_request"]
        if request is not None:
            result.hosts_asked += request["hosts"]
            await service.answer_host_request(root, thread_id, allow=True, request_id=request["id"])
        elif not thread["live"]:
            return thread


def render_markdown(results: Sequence[ProjectResult]) -> str:
    """One table row per project and network."""
    lines = [
        "| Project | Stack | Network | Result | Worker | Check | Asked for | Hosts reached |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in results:
        outcome = "landed" if item.landed else f"**{item.status}**"
        lines.append(
            f"| {item.project} | {item.stack} | {item.network} | {outcome} "
            f"| {item.worker_seconds:.0f} s | {item.check_seconds:.0f} s "
            f"| {', '.join(item.hosts_asked) or 'nothing'} "
            f"| {', '.join(item.hosts_reached) or 'none'} |"
        )
    return "\n".join(lines) + "\n"


def _pair(raw: str) -> tuple[str, str]:
    name, sep, value = raw.partition("=")
    if not sep or not name:
        msg = f"{raw!r} is not NAME=VALUE"
        raise argparse.ArgumentTypeError(msg)
    return name, value


def _fetching(workspace: Workspace) -> Callable[[Project, Path], Path]:
    def _fetch(_project: Project, target: Path) -> Path:
        return fetch_workspace(workspace, target)

    return _fetch


async def _run_all(
    args: argparse.Namespace, projects: list[Project], workspaces: list[Workspace]
) -> list[ProjectResult]:
    runs: list[tuple[Project, Callable[[Project, Path], Path]]] = [
        (project, fetch_project) for project in projects
    ]
    for workspace in workspaces:
        runs.append((workspace.as_project(), _fetching(workspace)))
    results: list[ProjectResult] = []
    for project, fetch in runs:
        for network in args.network or NETWORKS:
            result = await run_project(
                project,
                network=network,
                backend=args.backend,
                ro_binds=args.ro_bind,
                sandbox_env=dict(args.env),
                upstream_proxy=args.upstream_proxy,
                fetch=fetch,
            )
            results.append(result)
            state = "landed" if result.landed else f"{result.status}: {result.detail}"
            print(f"{project.name} ({network}): {state}, {result.seconds:.0f} s", flush=True)
    return results


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Exits 1 when a project did not land."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("projects", type=Path, help="the project list, a TOML file")
    parser.add_argument(
        "--only", action="append", default=[], help="run this project or folder (repeatable)"
    )
    parser.add_argument("--network", action="append", choices=NETWORKS, help="default: both")
    parser.add_argument(
        "--backend", choices=BACKENDS, default="native", help="the sandbox to run in"
    )
    parser.add_argument("--ro-bind", action="append", default=[], help="show a host path read-only")
    parser.add_argument(
        "--env", action="append", type=_pair, default=[], help="NAME=VALUE set in the sandbox"
    )
    parser.add_argument("--upstream-proxy", default="", help="reach the internet through this")
    parser.add_argument("--report-dir", type=Path, help="write real-projects.json and .md here")
    args = parser.parse_args(argv)
    projects = load_projects(args.projects)
    workspaces = load_workspaces(args.projects)
    unknown = set(args.only) - {p.name for p in projects} - {w.name for w in workspaces}
    if unknown:
        parser.error(f"no such project: {', '.join(sorted(unknown))}")
    chosen = [p for p in projects if not args.only or p.name in args.only]
    folders = [w for w in workspaces if not args.only or w.name in args.only]
    results = asyncio.run(_run_all(args, chosen, folders))
    markdown = render_markdown(results)
    print(markdown)
    if args.report_dir:
        args.report_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps([asdict(item) for item in results], indent=2)
        (args.report_dir / "real-projects.json").write_text(payload + "\n", encoding="utf-8")
        (args.report_dir / "real-projects.md").write_text(markdown, encoding="utf-8")
    return 0 if results and all(item.passed for item in results) else 1


if __name__ == "__main__":
    sys.exit(main())
