#!/usr/bin/env bash
# Set up and start Agent Forge on this machine, in Docker. Safe to run again.
#
#     scripts/self-host.sh            set up, start, and wait until it answers
#     scripts/self-host.sh --setup    only write the settings, start nothing
#
# It keeps its settings in .env and its data in ~/.agent-forge/self-host.
# Guide: docs/self-hosting.md
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
env_file=.env
fail() { echo "self-host: $*" >&2; exit 1; }

[ "$(uname -s)" = Linux ] || fail "this setup needs Linux or WSL 2."
[ "$(id -u)" != 0 ] || [ "${AGENT_FORGE_ALLOW_ROOT:-}" = 1 ] ||
  fail "run it as your own user, not as root: runs would get root's files."
command -v docker > /dev/null || fail "Docker is missing: https://docs.docker.com/engine/install/"
docker compose version > /dev/null 2>&1 || fail "the Docker Compose plugin is missing: https://docs.docker.com/compose/install/"
docker info > /dev/null 2>&1 || fail "Docker does not answer. Start it, and check that you may use it: docker info"
[ -S /var/run/docker.sock ] || fail "no Docker socket at /var/run/docker.sock."

# Add NAME=value to .env, unless .env already has NAME.
keep() {
  grep -q "^$1=" "$env_file" || printf '%s=%s\n' "$1" "$2" >> "$env_file"
}
value_of() { sed -n "s/^$1=//p" "$env_file" | tail -n 1; }

(umask 077 && touch "$env_file")
chmod 600 "$env_file"
[ -z "$(tail -c 1 "$env_file")" ] || echo >> "$env_file"
keep AGENT_FORGE_UID "$(id -u)"
keep AGENT_FORGE_GID "$(id -g)"
keep AGENT_FORGE_DOCKER_GID "$(stat -Lc %g /var/run/docker.sock)"
keep AGENT_FORGE_DATA_DIR "$HOME/.agent-forge/self-host"
keep AGENT_FORGE_LOCAL_CLIENT_KEY "$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')"

data=$(value_of AGENT_FORGE_DATA_DIR)
case "$data" in /*) ;; *) fail "AGENT_FORGE_DATA_DIR in .env must be a full path." ;; esac
(umask 077 && mkdir -p "$data/service" "$data/home" "$data/tmp")
if [ ! -e "$data/clients.toml" ]; then
  cat > "$data/clients.toml" << 'TOML'
# Who may use this server. Restart it after a change.
[clients.me]
api_key_env = "AGENT_FORGE_LOCAL_CLIENT_KEY"
allowed_profiles = ["thorough", "general"]
allowed_report_schemas = []
allowed_source_kinds = ["upload"]
max_active_runs = 1
max_runs_per_day = 25
TOML
fi
echo "Settings: $env_file, $data/clients.toml"
[ "${1:-}" != --setup ] || exit 0

has_model=
for name in GEMINI_API_KEY OPENAI_API_KEY ANTHROPIC_API_KEY DEEPSEEK_API_KEY MISTRAL_API_KEY \
  MOONSHOT_API_KEY OPENROUTER_API_KEY AGENT_FORGE_PROVIDERS_OPENAI_COMPATIBLE_BASE_URL; do
  [ -z "${!name:-}$(value_of "$name")" ] || has_model=1
done
[ -n "$has_model" ] || fail "add a model key to $env_file, such as GEMINI_API_KEY=..., then run this again."

docker compose build agent-forge-service
docker compose run --rm --no-deps agent-forge-service agent-forge sandbox-image
docker compose up --detach --wait agent-forge-service

port=$(value_of AGENT_FORGE_PORT)
cat << DONE

Agent Forge answers on http://127.0.0.1:${port:-8000}
Send it a task: docs/self-hosting.md#send-a-task
DONE
