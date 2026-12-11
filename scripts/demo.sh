#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
# Agent Forge — scripted terminal replay for the README (assets/demo.svg).
#
# It prints what the real commands print, with made-up run data. No model is
# called and nothing is installed. Re-record with: bash scripts/record-demo.sh
#
# Scenes: the three pillars, a verified run, terminal chat, Studio,
# the Super-Agent, and a system.yaml plan with its deploy.
# Requires: bash 4+, no external deps.
# ─────────────────────────────────────────────────────────────
set -euo pipefail

# ── Colours & Formatting ────────────────────────────────────
RESET="\033[0m"
BOLD="\033[1m"
DIM="\033[2m"
GREEN="\033[32m"
CYAN="\033[36m"
YELLOW="\033[33m"
MAGENTA="\033[35m"
BLUE="\033[34m"

# ── Timing (DEMO_FAST=1 skips the pauses, for tests) ────────
if [[ "${DEMO_FAST:-0}" == "1" ]]; then
    TYPING_DELAY=0; LINE_PAUSE=0; SECTION_PAUSE=0; PROMPT_PAUSE=0; SCALE=0
else
    TYPING_DELAY=0.025; LINE_PAUSE=0.06; SECTION_PAUSE=3.2; PROMPT_PAUSE=0.5; SCALE=1
fi

# ── Helpers ─────────────────────────────────────────────────
pause() { [[ "$SCALE" == "0" ]] || sleep "$1"; }

type_text() {
    local text="$1"
    if [[ "$TYPING_DELAY" == "0" ]]; then printf '%s' "$text"; return; fi
    for (( i=0; i<${#text}; i++ )); do
        printf '%s' "${text:$i:1}"
        sleep "$TYPING_DELAY"
    done
}

# type_command FIRST_LINE [CONTINUATION_LINE...]
type_command() {
    printf "${GREEN}${BOLD}❯${RESET} "
    pause "$PROMPT_PAUSE"
    type_text "$1"
    shift
    for line in "$@"; do
        printf ' \\\n    '
        type_text "$line"
    done
    printf '\n'
    pause 0.4
}

print_line() {
    printf '%b\n' "$1"
    pause "$LINE_PAUSE"
}

spinner() {
    # spinner LABEL SECONDS — Rich-style "dots" spinner, then clear the line.
    local label="$1" seconds="$2" i=0
    local frames=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏)
    local steps=$(( seconds * 10 ))
    [[ "$SCALE" == "0" ]] && steps=1
    while (( i < steps )); do
        printf '\r%b' "${GREEN}${frames[$(( i % 10 ))]}${RESET} ${BOLD}${GREEN}${label}${RESET}"
        pause 0.1
        i=$(( i + 1 ))
    done
    printf '\r\033[K'
}

scene() {
    # scene TITLE — clear the screen and show which pillar this is.
    pause "$SECTION_PAUSE"
    clear
    print_line "${DIM}── $1 ──${RESET}"
    print_line ""
}

# ── 1. What Agent Forge is ──────────────────────────────────
clear
pause 0.5
printf "${BOLD}${CYAN}"
cat << 'BANNER'
    _                    _     _____
   / \   __ _  ___ _ __ | |_  |  ___|__  _ __ __ _  ___
  / _ \ / _` |/ _ \ '_ \| __| | |_ / _ \| '__/ _` |/ _ \
 / ___ \ (_| |  __/ | | | |_  |  _| (_) | | | (_| |  __/
/_/   \_\__, |\___|_| |_|\__| |_|  \___/|_|  \__, |\___|
        |___/                                 |___/
BANNER
printf "${RESET}"
print_line ""
print_line "  ${BOLD}Build, run and host AI agents whose results are verified.${RESET}"
print_line ""
print_line "  ${CYAN}Studio${RESET}      an agentic coding Studio in your browser"
print_line "  ${CYAN}Framework${RESET}   verified runs, sandboxed tools, plugins, any model"
print_line "  ${CYAN}Systems${RESET}     Super-Agent, multi-agent system.yaml, self-hosting"
print_line ""
pause 1.5

type_command "agent-forge --help"
print_line "${BOLD}Usage:${RESET} agent-forge [OPTIONS] COMMAND [ARGS]..."
print_line ""
print_line "  Agent Forge — build, run and host AI agents whose results are verified."
print_line ""
print_line "${BOLD}Commands:${RESET} ${DIM}(abridged)${RESET}"
print_line "  ${GREEN}run${RESET}      Run an agent task on a repository."
print_line "  ${GREEN}chat${RESET}     Start or resume an interactive multi-turn terminal session..."
print_line "  ${GREEN}studio${RESET}   Launch Agent Forge Studio and its authenticated..."
print_line "  ${GREEN}super${RESET}    Orchestrate multi-ticket project inputs via the..."
print_line "  ${GREEN}system${RESET}   Validate, plan, and dry-run declarative multi-agent..."
print_line "  ${GREEN}deploy${RESET}   Deploy, promote, roll back, and run systems on the..."
print_line "  ${GREEN}replay${RESET}   Deterministically replay and verify a run journal or..."
print_line "  ${GREEN}doctor${RESET}   Check that this machine has what a real run needs, and..."

# ── 2. Framework: a verified run ────────────────────────────
scene "Framework: a run passes only when your check passes"
type_command "agent-forge run --repo /tmp/buggy-app" \
    "--task \"Make the health check return 200 with status ok\"" \
    "--verify-command \"python3 -m unittest\""
spinner "Agent running..." 4
print_line "${GREEN}╭──────────────────────────── ${BOLD}Agent Run Complete${RESET}${GREEN} ────────────────────────────╮${RESET}"
row() { printf '%b\n' "${GREEN}│${RESET} ${BOLD}$(printf '%-15s' "$1")${RESET}$(printf '%-60b' "$2")${GREEN}│${RESET}"; pause "$LINE_PAUSE"; }
row "Run ID"        "3f9c2a71-5d0e-4b8a-9e21-7c4f0d6b1a52"
row "State"         "completed"
row "Task"          "Make the health check return 200 with status ok"
row "Model"         "anthropic/claude-haiku-5-5"
row "Iterations"    "4"
row "Tokens"        "9,412"
row "Est. cost"     "\$0.0061"
row "Tool calls"    "read_file x2, edit_file x1, run_shell x1"
row "Duration"      "14.8s"
row "Verification"  "verified"
row "Base revision" "8d1e0b4"
row "Patch"         "saved (path below)"
print_line "${GREEN}╰────────────────────────────────────────────────────────────────────────────╯${RESET}"
print_line "Patch: ~/.agent-forge/runs/3f9c2a71-.../change.patch"
print_line "Your repository is unchanged. Apply the patch with: git -C /tmp/buggy-app apply ..."

# ── 3. Studio and chat: the same agent, interactively ───────
scene "Studio: the same agent in a terminal chat or a web editor"
type_command "agent-forge chat --repo /tmp/buggy-app"
pause 0.4
printf "you> "
type_text "Add a /version endpoint with a test"
printf '\n'
pause 0.6
print_line "${DIM}  -> read_file(path=app.py)${RESET}"
print_line "${DIM}  [ok] read_file (4ms)${RESET}"
print_line "${DIM}  -> edit_file(path=app.py)${RESET}"
print_line "${DIM}  [ok] edit_file (6ms)${RESET}"
print_line "${DIM}  -> run_shell(command=python3 -m unittest)${RESET}"
print_line "${DIM}  [ok] run_shell (412ms)${RESET}"
print_line "Added GET /version returning the package version, plus test_version."
print_line "All 4 tests pass."
print_line "${DIM}turn \$0.004 · session \$0.004${RESET}"
printf "you> "
pause 0.6
type_text "/exit"
printf '\n'
print_line ""
type_command "agent-forge studio --workspace /tmp/buggy-app"
print_line "${BOLD}${GREEN}Agent Forge Studio${RESET} -> http://127.0.0.1:8765 (workspace=/tmp/buggy-app, ...)"
print_line "Connect link (valid until Studio stops): http://127.0.0.1:8765/#token=••••••••"
print_line "${DIM}  agent panel · live turn timeline · approvals · checkpoints · review · preview${RESET}"

# ── 4. Systems: Super-Agent ─────────────────────────────────
scene "Systems: the Super-Agent splits a job across parallel agents"
type_command "agent-forge super run \"Add auth and rate limiting to the API\"" \
    "--repo /tmp/api --verify-command \"python -m pytest -q\""
spinner "Super-Agent working..." 4
print_line "${BOLD}Super-Agent Input:${RESET} inp-4c7e19a02b3d (admitted=3, blocked=0)"
print_line "${DIM}                                 Super-Agent Tickets${RESET}"
print_line "┏━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━┓"
print_line "┃ ${BOLD}Ticket${RESET}         ┃ ${BOLD}State${RESET}            ┃ ${BOLD}Kind${RESET}      ┃ ${BOLD}Risk${RESET} ┃ ${BOLD}Title${RESET}                     ┃"
print_line "┡━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━┩"
print_line "│ ${CYAN}tkt-1a9f03c2e7${RESET} │ ${GREEN}ready_for_review${RESET} │ implement │ low  │ Token auth middleware     │"
print_line "│ ${CYAN}tkt-5b20d8e41f${RESET} │ ${GREEN}ready_for_review${RESET} │ implement │ low  │ Per-client rate limiter   │"
print_line "│ ${CYAN}tkt-c3e7a1b905${RESET} │ ${GREEN}ready_for_review${RESET} │ test      │ low  │ Tests for auth and limits │"
print_line "└────────────────┴──────────────────┴───────────┴──────┴───────────────────────────┘"
print_line "${GREEN}Whole check:${RESET} Independent check passed: \`python -m pytest -q\`"

# ── 5. Systems: system.yaml, plan and deploy ────────────────
scene "Systems: declare a multi-agent system, plan it, deploy it"
type_command "agent-forge system plan examples/systems/multi-agent-coding.yaml"
print_line "${DIM}       System Execution Plan:${RESET}"
print_line "${DIM}        multi-agent-delivery${RESET}"
print_line "┏━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━┓"
print_line "┃ ${BOLD}Stage${RESET} ┃ ${BOLD}Agents${RESET}                    ┃"
print_line "┡━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━┩"
print_line "│     0 │ triage-router             │"
print_line "│     1 │ api-worker, ui-specialist │"
print_line "│     2 │ release-verifier          │"
print_line "└───────┴───────────────────────────┘"
print_line "Max concurrency: 2 | Est. max tokens: 280,000"
print_line ""
type_command "agent-forge deploy apply examples/systems/multi-agent-coding.yaml --strategy canary"
print_line "${GREEN}Deployed${RESET} multi-agent-delivery (tenant=acme): stable=rev 2 | canary=rev 3 (10%)"
print_line ""
pause 1.5
print_line "${DIM}Scripted replay, not a live model. ⭐ github.com/akoita/agent-forge${RESET}"
print_line ""
pause 3
