"""End a command, and every process it started, inside a container or a machine.

Closing the connection to a command in a container leaves the command running.
Each command therefore gets its own id in its environment, which its children
inherit. Killing the marked processes, and every session that one of them leads,
reaches children that moved to another process group or cleared their
environment. A session led by an unmarked process, such as the provider's own
service, is never touched.

A command that clears its environment in the shell's own process, as the only
thing it does (``env -i program``), carries no mark and is not found.
"""

from __future__ import annotations

import uuid

EXEC_ID_VAR = "AGENT_FORGE_EXEC_ID"


def new_exec_id() -> str:
    """A fresh value for :data:`EXEC_ID_VAR`."""
    return uuid.uuid4().hex


def kill_script(exec_id: str) -> str:
    """A POSIX shell script that kills the processes of *exec_id*.

    It looks again until none is left, because a process can start another
    while the script reads the list, and gives up after about two seconds.
    """
    return f"""
i=0
while [ "$i" -lt 20 ]; do
  sessions=" "
  pids=""
  for file in $(grep -lF '{EXEC_ID_VAR}={exec_id}' /proc/[0-9]*/environ 2>/dev/null); do
    dir=${{file%/environ}}
    pid=${{dir#/proc/}}
    pids="$pids $pid"
    read -r stat 2>/dev/null < "$dir/stat" || continue
    set -- ${{stat##*) }}
    [ "$4" = "$pid" ] && sessions="$sessions$pid "
  done
  for dir in /proc/[0-9]*; do
    read -r stat 2>/dev/null < "$dir/stat" || continue
    set -- ${{stat##*) }}
    [ "$1" = Z ] && continue
    case "$sessions" in *" $4 "*) pids="$pids ${{dir#/proc/}}" ;; esac
  done
  [ -n "$pids" ] || exit 0
  kill -9 $pids 2>/dev/null
  i=$((i + 1))
  sleep 0.1
done
exit 1
"""
