"""Hide a task repository's later Git history from the agent during a trial.

Some benchmark images ship the full upstream clone, so the commit that fixed
the task is one ``git log --all`` away. With ``isolate_git_history`` the
adapter copies ``.git`` to the host, keeps only what ``HEAD`` reaches, runs the
agent, and then puts the pruned objects back so the verifier can still check
out files from later commits.

The copy lives on the host, outside the container, so the agent cannot read it.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from plugins.harbor_adapter.sandbox import HarborEnvironmentLike

_CONTAINER_TAR = "/tmp/af-git-history.tar"  # noqa: S108 - path inside the task container
_CONTAINER_TIPS = "/tmp/af-git-tips"  # noqa: S108 - path inside the task container
_HOST_TAR = "git-history.tar"

# Delete every ref except the branch HEAD points to, then drop what HEAD cannot reach.
_PRUNE = r"""
set -e
head_ref=$(git symbolic-ref -q HEAD || true)
git for-each-ref --format='%(refname)' | while read -r ref; do
  [ "$ref" = "$head_ref" ] || git update-ref --no-deref -d "$ref"
done
for remote in $(git remote); do git remote remove "$remote"; done
rm -f .git/FETCH_HEAD .git/ORIG_HEAD .git/MERGE_HEAD .git/info/refs
git reflog expire --expire=now --all
git gc --prune=now --quiet
"""

_COUNT = "git rev-list --all --count; git rev-list HEAD --count"


@dataclass(frozen=True)
class HiddenHistory:
    """Where the full ``.git`` copy is kept while the agent runs."""

    repo_root: str
    host_tar: Path
    commits_before: int
    commits_after: int
    tips: tuple[str, ...] = ()


async def _run(env: HarborEnvironmentLike, command: str, timeout: int) -> str:
    res = await env.exec(command, timeout_sec=timeout)
    code = getattr(res, "return_code", 0)
    if code != 0:
        err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
        msg = f"Git history isolation failed ({code}): {err[-500:]}"
        raise RuntimeError(msg)
    return (getattr(res, "stdout", "") or "").strip()


async def hide_git_history(
    env: HarborEnvironmentLike, host_dir: Path, *, timeout: int = 900
) -> HiddenHistory | None:
    """Prune refs and objects that ``HEAD`` cannot reach, keeping a host copy.

    Returns:
        The hidden history, or None when the working directory is not in a Git repository.
    """
    probe = await env.exec("git rev-parse --show-toplevel 2>/dev/null", timeout_sec=60)
    root = (getattr(probe, "stdout", "") or "").strip()
    if getattr(probe, "return_code", 1) != 0 or not root:
        return None
    q_root = shlex.quote(root)
    before = int((await _run(env, f"cd {q_root} && git rev-list --all --count", 300)) or 0)
    refs = await _run(env, f"cd {q_root} && git for-each-ref --format='%(objectname)'", 300)
    await _run(env, f"tar -C {q_root} -cf {_CONTAINER_TAR} .git", timeout)
    host_dir.mkdir(parents=True, exist_ok=True)
    host_tar = host_dir / _HOST_TAR
    await env.download_file(_CONTAINER_TAR, host_tar)
    await _run(env, f"rm -f {_CONTAINER_TAR}", 60)
    await _run(env, f"cd {q_root} && bash -c {shlex.quote(_PRUNE)}", timeout)
    counts = (await _run(env, f"cd {q_root} && {_COUNT}", 300)).split()
    reachable_all, reachable_head = int(counts[0]), int(counts[1])
    if reachable_all != reachable_head:
        msg = f"Refs still reach {reachable_all - reachable_head} commits beyond HEAD."
        raise RuntimeError(msg)
    return HiddenHistory(
        repo_root=root,
        host_tar=host_tar,
        commits_before=before,
        commits_after=reachable_all,
        tips=tuple(sorted(set(refs.split()))),
    )


def _write_tips(hidden: HiddenHistory) -> Path:
    path = hidden.host_tar.with_name("git-tips.txt")
    path.write_text("".join(f"{tip}\n" for tip in hidden.tips), encoding="utf-8")
    return path


async def restore_git_objects(
    env: HarborEnvironmentLike, hidden: HiddenHistory, *, timeout: int = 900
) -> None:
    """Put the pruned objects back without touching the agent's HEAD, index or branches.

    Object files are named after their content, so extracting over ``.git/objects``
    never changes one the agent created. The verifier reads later commits, so a
    restore that leaves an original ref unreadable must fail the trial as an
    infrastructure error instead of letting it be graded as a wrong answer.

    Raises:
        RuntimeError: The objects could not be restored, or an original ref is still missing.
    """
    await env.upload_file(hidden.host_tar, _CONTAINER_TAR)
    q_root = shlex.quote(hidden.repo_root)
    # Not `cp -n`: BusyBox (Alpine images) skips the whole tree and still exits 0.
    await _run(
        env,
        f"tar -C {q_root} -xf {_CONTAINER_TAR} .git/objects && rm -f {_CONTAINER_TAR}",
        timeout,
    )
    if hidden.tips:
        await env.upload_file(_write_tips(hidden), _CONTAINER_TIPS)
        readable = await _run(
            env,
            f"cd {q_root} && git cat-file --batch-check < {_CONTAINER_TIPS} "
            f"| grep -vc ' missing$'; rm -f {_CONTAINER_TIPS}",
            300,
        )
        if readable != str(len(hidden.tips)):
            msg = f"Git history restore: {readable} of {len(hidden.tips)} original refs readable."
            raise RuntimeError(msg)
    hidden.host_tar.unlink(missing_ok=True)


__all__ = ["HiddenHistory", "hide_git_history", "restore_git_objects"]
