#!/usr/bin/env bash
# Create (or reset) a fresh Git copy of examples/buggy-app for the README examples.
#
# Usage: bash examples/new-buggy-app.sh [TARGET_DIR]   (default: /tmp/buggy-app)
#
# Safe to run before every example: an existing demo copy is reset to its
# first commit, and any other existing directory is left untouched.
set -euo pipefail

target="${1:-/tmp/buggy-app}"
source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/buggy-app" && pwd)"
marker=".agent-forge-buggy-app"

if [ -e "$target" ]; then
    if [ ! -f "$target/$marker" ] || [ ! -d "$target/.git" ]; then
        echo "error: $target exists and is not a buggy-app demo copy; delete it or pick another directory." >&2
        exit 1
    fi
    first_commit="$(git -C "$target" rev-list --max-parents=0 HEAD)"
    git -C "$target" checkout -q -f "$(git -C "$target" symbolic-ref --short HEAD)"
    git -C "$target" reset -q --hard "$first_commit"
    git -C "$target" clean -q -fdx -e "$marker"
    echo "Reset $target to its first commit (health() returns 500 again)."
    exit 0
fi

mkdir -p "$target"
cp -R "$source_dir"/. "$target"/
find "$target" -name __pycache__ -type d -prune -exec rm -rf {} +
touch "$target/$marker"
git -C "$target" init -q
git -C "$target" add .
git -C "$target" -c user.name=demo -c user.email=demo@example.com commit -qm "initial"
echo "Created $target (one failing test: python3 -m unittest)."
