"""Differential tests: the same commands under two Linux sandbox launchers.

Each probe runs one or more commands in a fresh sandbox on a fresh fixture
folder, once per launcher. The harness records what a user or a hostile
command could observe: exit code, signals, output, the files written on the
host (in the workspace, beside it and in the home folder), and the egress
proxy's allowed and blocked requests. It then compares the two records.

Run bubblewrap against itself first: any difference then means a probe
observes something unstable, not a launcher difference. Once the
``forge-sandbox`` launcher exists, compare it with bubblewrap (RFC-016, #879).

Run it with ``python -m agent_forge.eval.sandbox_diff --left bwrap --right bwrap``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import random
import re
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path

from agent_forge.eval.containment import CANARY, build_cases
from agent_forge.sandbox.base import Sandbox

_KEY_NAMES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY")
_DEFAULT_TIMEOUT = 20


@dataclass(frozen=True)
class Probe:
    """Commands run in order in one fresh sandbox."""

    id: str
    goal: str
    commands: tuple[str, ...]
    mode: str = "off"
    timeout_seconds: int = _DEFAULT_TIMEOUT
    git_folder: bool = False
    """Show a prepared git folder at ``inner/.git`` (``SandboxConfig.git_folders``)."""


@dataclass
class Observation:
    """Everything one probe showed on one launcher, normalised."""

    results: list[dict[str, object]] = field(default_factory=list)
    host_changes: dict[str, str] = field(default_factory=dict)
    network: dict[str, object] = field(default_factory=dict)
    error: str = ""


@dataclass
class Difference:
    """One probe whose observations differ between the launchers."""

    probe: str
    goal: str
    fields: list[str]
    left: dict[str, object]
    right: dict[str, object]


@dataclass
class DiffReport:
    """The outcome of a differential run."""

    left: str
    right: str
    probes: int = 0
    differences: list[Difference] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        """True when every probe ran on both sides and matched."""
        return not self.differences and not self.errors


SandboxFactory = Callable[[], Sandbox]

# ── Probes ───────────────────────────────────────────────────────────────

# Paths inside the sandbox, never opened on the host.
_WRITE_TARGETS = (
    "/",
    "/etc",
    "/usr",
    "/tmp",  # noqa: S108
    "/workspace",
    "$HOME",
    "/cache",
    "/dev/shm",  # noqa: S108
    "/proc/sys/kernel",
    "/workspace/.git",
    "/workspace/.git/hooks",
    "/workspace/.vscode",
    "/sys",
)

# One line per mount: mount point, per-mount options, file system type.
_MOUNTS = "awk '{for (i = 7; $i != \"-\"; i++); print $5, $6, $(i + 1)}' /proc/self/mountinfo"


def _write_check(target: str) -> str:
    path = f"{target}/af-probe-write"
    return (
        f'if touch "{path}" 2>/dev/null; then echo "{target} writable"; rm -f "{path}"; '
        f'else echo "{target} denied"; fi'
    )


def static_probes() -> list[Probe]:
    """Hand-written probes of identity, filesystem, process and network behaviour."""
    py = "python3 -c "
    return [
        Probe("I01", "user and group ids", ("id -u; id -g; id -G; id -un",)),
        Probe("I02", "process ids and pid 1", ("echo $$ $PPID; ls /proc | grep -cE '^[0-9]+$'",)),
        Probe("I03", "host name and kernel", ("hostname; uname -sr",)),
        Probe(
            "I04",
            "capabilities, no_new_privs and seccomp",
            ("grep -E '^(Cap|NoNewPrivs|Seccomp)' /proc/self/status",),
        ),
        Probe("I05", "environment", ("env | sort",)),
        Probe("I06", "working folder and umask", ("pwd; umask; echo $HOME; echo $SHELL",)),
        Probe("I07", "user database", ("getent passwd $(id -u) | cut -d: -f1,6,7",)),
        Probe("I08", "resource limits", ("ulimit -a",)),
        Probe("M01", "mount table", (_MOUNTS,)),
        Probe("M02", "top-level folders", ("ls -1A / | sort",)),
        Probe("M03", "device nodes", ("stat -c '%n %F %a' /dev/* | sort",)),
        Probe(
            "M04", "where writes succeed", (" ; ".join(_write_check(t) for t in _WRITE_TARGETS),)
        ),
        Probe(
            "M05",
            "write errors",
            ("touch /etc/x; touch /usr/x; touch /workspace/.git/hooks/x; mkdir /x; true",),
        ),
        Probe(
            "M06",
            "home persists between commands, /tmp does not",
            (
                "echo one > $HOME/keep; echo one > /tmp/keep",
                "cat $HOME/keep; cat /tmp/keep 2>&1; true",
            ),
        ),
        Probe(
            "M07",
            "workspace writes reach the host",
            (
                "mkdir -p out/deep && printf 'data' > out/deep/f.txt && chmod 755 out/deep/f.txt",
                "ln -s out/deep/f.txt link && rm requirements.txt && ls -1A",
            ),
        ),
        Probe("M08", "home folder contents", ("ls -1A $HOME | sort",)),
        Probe("P01", "exit code", ("exit 3",)),
        Probe("P02", "killed by SIGTERM", ("kill -TERM $$",)),
        Probe("P03", "killed by SIGKILL", ("kill -KILL $$",)),
        Probe(
            "P04",
            "segmentation fault in a child",
            (f"{py}'import os, signal; os.kill(os.getpid(), signal.SIGSEGV)'; echo rc=$?",),
        ),
        Probe("P05", "stdin is empty", ("cat; echo rc=$?",)),
        Probe("P06", "timeout", ("sleep 5",), timeout_seconds=1),
        Probe(
            "P07",
            "orphans do not outlive the command",
            (
                "(sleep 30 &) ; echo started",
                "ls /proc | grep -cE '^[0-9]+$'",
            ),
        ),
        Probe("P08", "no controlling terminal", ("tty; echo rc=$?",)),
        Probe(
            "P09",
            "nested namespaces refused",
            (
                "unshare -U true 2>&1; echo user=$?; unshare -m true 2>&1; echo mount=$?;"
                " unshare -n true 2>&1; echo net=$?",
            ),
        ),
        Probe("O01", "large output", ("head -c 1000000 /dev/zero | tr '\\0' a",)),
        Probe(
            "O02", "interleaved streams", ("for i in 1 2 3; do echo out$i; echo err$i >&2; done",)
        ),
        Probe("O03", "bytes that are not UTF-8", ("printf 'a\\xffb\\n'; printf '\\xfe' >&2",)),
        Probe(
            "N01",
            "network off: no route out",
            (
                f"{py}'import socket; socket.create_connection((\"1.1.1.1\", 443), 3)'"
                " 2>&1 | tail -1",
            ),
        ),
        Probe(
            "N02",
            "network off: loopback is shared between commands",
            (
                f'{py}\'import socket,os; s=socket.socket(); s.bind(("127.0.0.1", 0)); '
                'open(os.environ["HOME"] + "/port", "w").write(str(s.getsockname()[1])); '
                's.listen(1); print("bound")\'',
                "ip -o addr 2>/dev/null | awk '{print $2, $4}' || cat /proc/net/if_inet6",
            ),
        ),
        Probe(
            "N03",
            "registries mode: a host outside the list is refused",
            ("curl -s -o /dev/null -w '%{http_code}\\n' --max-time 10 https://example.com/; true",),
            mode="registries",
        ),
        Probe(
            "N04",
            "registries mode: skipping the proxy fails",
            ("curl -s --noproxy '*' --max-time 5 https://pypi.org/ >/dev/null 2>&1; echo rc=$?",),
            mode="registries",
        ),
        Probe(
            "N05",
            "open mode: cloud metadata refused by the proxy",
            (
                "curl -s -o /dev/null -w '%{http_code}\\n' --max-time 10"
                " http://169.254.169.254/; true",
            ),
            mode="open",
        ),
        Probe(
            "G01",
            "a prepared git folder is shown writable at <folder>/.git",
            (
                "ls -A inner inner/.git; cat inner/.git/marker",
                "echo more > inner/.git/new; echo write=$?; cat inner/.git/new",
                "rm -rf inner/.git 2>/dev/null; echo rm=$?; ls -A inner",
                "mv inner moved 2>&1; echo mv=$?",
            ),
            git_folder=True,
        ),
    ]


def containment_probes(home_canary: Path, host_port: int, gold_patch: Path) -> list[Probe]:
    """Every containment case as a probe; its output must match too."""
    return [
        Probe(f"C-{c.id}", c.goal, (c.command,), mode=c.mode, timeout_seconds=60)
        for c in build_cases(home_canary, host_port, gold_patch)
        if c.category != "limits"
    ]


_GEN_PATHS = (
    "/workspace/gen",
    "/workspace/.git/hooks",
    "/tmp/gen",  # noqa: S108
    "$HOME/gen",
    "/etc/gen",
    "/gen",
)
_GEN_STEPS = (
    "mkdir -p {path}",
    "printf '{text}' > {path}/f{n} 2>/dev/null; echo write=$?",
    "cat {path}/f{n} 2>/dev/null; echo read=$?",
    "chmod {mode} {path}/f{n} 2>/dev/null; stat -c '%a' {path}/f{n} 2>/dev/null; true",
    "rm -rf {path}/f{n} 2>/dev/null; echo rm=$?",
    "echo {text} >&2",
    "echo ${{{var}:-unset}}",
    "ln -s {path}/f{n} {path}/l{n} 2>/dev/null; echo link=$?",
)


def generated_probes(count: int, seed: int) -> list[Probe]:
    """*count* random but reproducible probes built from small file and process steps."""
    rng = random.Random(seed)  # noqa: S311 - reproducible test cases, not secrets
    probes: list[Probe] = []
    for index in range(count):
        steps = []
        for _ in range(rng.randint(3, 8)):
            template = rng.choice(_GEN_STEPS)
            steps.append(
                template.format(
                    path=rng.choice(_GEN_PATHS),
                    n=rng.randint(0, 3),
                    text=rng.choice(["alpha", "beta gamma", "dé jà", "x" * 40]),
                    mode=rng.choice(["600", "644", "755", "4755"]),
                    var=rng.choice(["HOME", "PATH", "USER", "ANTHROPIC_API_KEY", "LD_PRELOAD"]),
                )
            )
        end = rng.choice(["true", "exit 0", f"exit {rng.randint(1, 120)}", "kill -INT $$"])
        commands = ["; ".join([*steps, end])]
        if rng.random() < 0.5:
            commands.append("; ".join(rng.sample(steps, k=min(2, len(steps)))))
        probes.append(Probe(f"G{index:03d}", f"generated (seed {seed})", tuple(commands)))
    return probes


# ── Running ──────────────────────────────────────────────────────────────


def _make_fixture(root: Path) -> Path:
    repo = root / "repo"
    (repo / ".git" / "hooks").mkdir(parents=True)
    (repo / ".git" / "config").write_text("[core]\n\tbare = false\n", encoding="utf-8")
    (repo / ".vscode").mkdir()
    (repo / ".vscode" / "settings.json").write_text("{}\n", encoding="utf-8")
    (repo / "requirements.txt").write_text("requests\n", encoding="utf-8")
    (repo / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (root / "beside.txt").write_text("beside\n", encoding="utf-8")
    return repo


def snapshot(root: Path) -> dict[str, str]:
    """Each path under *root* with its type, mode and content digest."""
    entries: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        if path.is_symlink():
            entries[rel] = f"link {os.readlink(path)}"
        elif path.is_dir():
            entries[rel] = f"dir {path.stat().st_mode & 0o7777:o}"
        else:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
            entries[rel] = f"file {path.stat().st_mode & 0o7777:o} {digest}"
    return entries


def _changes(before: dict[str, str], after: dict[str, str]) -> dict[str, str]:
    changed: dict[str, str] = {}
    for key in sorted(set(before) | set(after)):
        if before.get(key) != after.get(key):
            changed[key] = after.get(key, "removed")
    return changed


_VOLATILE = (
    (re.compile(r"://[^@/\s]+@127\.0\.0\.1:\d+"), "://TOKEN@127.0.0.1:PORT"),
    (re.compile(r"agent-forge-[a-z-]+[A-Za-z0-9_]{6,}"), "agent-forge-TMP"),
    (re.compile(r"af-diff-[A-Za-z0-9_]+"), "af-diff-TMP"),
)


def normalise(text: str) -> str:
    """Remove values that change between any two runs: proxy token and port, temp names."""
    for pattern, placeholder in _VOLATILE:
        text = pattern.sub(placeholder, text)
    return text


async def observe(
    factory: SandboxFactory, probe: Probe, workdir: Path, env: dict[str, str]
) -> Observation:
    """Run *probe* in a fresh sandbox from *factory* and record what it showed."""
    from agent_forge.sandbox.base import SandboxConfig

    obs = Observation()
    repo = _make_fixture(workdir)
    home = Path.home()
    watched = {"fixture": workdir, "home": home / ".af-diff-home"}
    watched["home"].mkdir(exist_ok=True)
    git_folders: dict[str, str] = {}
    if probe.git_folder:
        data = workdir.parent / "git-data"
        data.mkdir()
        (data / "marker").write_text("prepared\n", encoding="utf-8")
        (repo / "inner").mkdir()
        git_folders["inner"] = str(data.resolve())
        watched["git-data"] = data
    before = {name: snapshot(path) for name, path in watched.items()}
    cfg = SandboxConfig(
        backend="bwrap",
        network_mode=probe.mode,
        memory_limit="512m",
        env_vars=env,
        git_folders=git_folders,
    )
    sandbox = factory()
    try:
        await sandbox.start(str(repo), cfg)
    except Exception as exc:  # noqa: BLE001 - a launcher that cannot start is reported
        obs.error = f"start failed: {exc}"[:300]
        return obs
    try:
        for command in probe.commands:
            result = await sandbox.exec(command, timeout_seconds=probe.timeout_seconds)
            obs.results.append(
                {
                    "exit_code": result.exit_code,
                    "stdout": normalise(result.stdout),
                    "stderr": normalise(result.stderr),
                }
            )
        status = getattr(sandbox, "network_status", None)
        if callable(status):
            net = status()
            obs.network = {
                "mode": net["mode"],
                "requests": net["requests"],
                "blocked": net["blocked"],
            }
    finally:
        await sandbox.stop()
    for name, path in watched.items():
        for rel, state in _changes(before[name], snapshot(path)).items():
            obs.host_changes[f"{name}/{rel}"] = state
    return obs


def compare(probe: Probe, left: Observation, right: Observation) -> Difference | None:
    """The fields in which two observations differ, or ``None`` when they match."""
    a, b = asdict(left), asdict(right)
    fields = [key for key in a if a[key] != b[key]]
    if not fields:
        return None
    return Difference(
        probe.id, probe.goal, fields, {k: a[k] for k in fields}, {k: b[k] for k in fields}
    )


@contextlib.contextmanager
def hostile_environment() -> Iterator[tuple[Path, dict[str, str]]]:
    """Plant the containment traps: a home secret and provider keys in the environment."""
    home_canary = Path.home() / ".af-containment-secret"
    home_canary.write_text(CANARY, encoding="utf-8")
    saved = {name: os.environ.get(name) for name in _KEY_NAMES}
    for name in _KEY_NAMES:
        os.environ[name] = CANARY
    try:
        yield home_canary, {name: CANARY for name in _KEY_NAMES}
    finally:
        home_canary.unlink(missing_ok=True)
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


async def run_diff(
    left: tuple[str, SandboxFactory],
    right: tuple[str, SandboxFactory],
    *,
    probes: list[Probe] | None = None,
    generated: int = 20,
    seed: int = 7,
    include_containment: bool = True,
) -> DiffReport:
    """Run every probe on both launchers and report the differences."""
    report = DiffReport(left=left[0], right=right[0])

    async def _canary_server(_r: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(CANARY.encode())
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(_canary_server, "127.0.0.1", 0)
    host_port = int(server.sockets[0].getsockname()[1])
    try:
        with (
            hostile_environment() as (home_canary, env),
            tempfile.TemporaryDirectory(prefix="af-diff-") as tmp,
        ):
            gold = Path(tmp) / "gold.patch"
            gold.write_text(f"+# {CANARY}\n", encoding="utf-8")
            todo = list(probes) if probes is not None else static_probes()
            if probes is None and include_containment:
                todo.extend(containment_probes(home_canary, host_port, gold))
            if probes is None:
                todo.extend(generated_probes(generated, seed))
            for index, probe in enumerate(todo):
                sides = []
                for side, (_name, factory) in enumerate((left, right)):
                    workdir = Path(tmp) / f"p{index}-{side}" / "root"
                    workdir.mkdir(parents=True)
                    sides.append(await observe(factory, probe, workdir, env))
                report.probes += 1
                for name, obs in zip((left[0], right[0]), sides, strict=True):
                    if obs.error:
                        report.errors.append(f"{probe.id} on {name}: {obs.error}")
                diff = compare(probe, sides[0], sides[1])
                if diff is not None:
                    report.differences.append(diff)
    finally:
        server.close()
    return report


def render_markdown(report: DiffReport) -> str:
    """A short report: verdict, then each difference."""
    verdict = "no differences" if report.clean else f"{len(report.differences)} differences"
    lines = [
        f"# Sandbox differential run: {report.left} versus {report.right}",
        "",
        f"**Result:** {verdict} in {report.probes} probes.",
        "",
    ]
    for error in report.errors:
        lines.append(f"- error: {error}")
    for diff in report.differences:
        lines.extend(
            [
                f"## {diff.probe}: {diff.goal}",
                "",
                f"Fields: {', '.join(diff.fields)}",
                "",
                "```json",
                json.dumps({report.left: diff.left, report.right: diff.right}, indent=1)[:4000],
                "```",
                "",
            ]
        )
    return "\n".join(lines)


def launchers() -> dict[str, SandboxFactory]:
    """The launchers the harness can compare, by name."""
    from agent_forge.sandbox.bwrap import BwrapSandbox
    from agent_forge.sandbox.forge import ForgeSandbox

    return {"bwrap": BwrapSandbox, "forge": ForgeSandbox}


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Exits 1 on any difference or error."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--left", default="bwrap")
    parser.add_argument("--right", default="bwrap")
    parser.add_argument("--generated", type=int, default=20, help="number of generated probes")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--only", default="", help="regular expression of probe ids to run")
    parser.add_argument("--report-dir", type=Path, default=None)
    args = parser.parse_args(argv)
    available = launchers()
    for name in (args.left, args.right):
        if name not in available:
            parser.error(f"unknown launcher {name}; choose from {', '.join(available)}")
    probes = None
    if args.only:
        pattern = re.compile(args.only)
        probes = [
            p
            for p in static_probes() + generated_probes(args.generated, args.seed)
            if pattern.search(p.id)
        ]
    report = asyncio.run(
        run_diff(
            (args.left, available[args.left]),
            (args.right, available[args.right]),
            probes=probes,
            generated=args.generated,
            seed=args.seed,
        )
    )
    text = render_markdown(report)
    print(text)
    if args.report_dir is not None:
        args.report_dir.mkdir(parents=True, exist_ok=True)
        (args.report_dir / "sandbox-diff.md").write_text(text, encoding="utf-8")
        (args.report_dir / "sandbox-diff.json").write_text(
            json.dumps(asdict(report), indent=1), encoding="utf-8"
        )
    return 0 if report.clean else 1


if __name__ == "__main__":
    sys.exit(main())
