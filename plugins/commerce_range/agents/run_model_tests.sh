#!/bin/sh
# Run both model-driven buying agents through all 30 cases on two vendors.
#
#   OPENROUTER_API_KEY=... sh plugins/commerce_range/agents/run_model_tests.sh
#
# Run from the repository root. Needs Python 3.11+, Node 22, git, network
# access to openrouter.ai, and about 1 GB for Chromium. Override the models
# with MODEL_A and MODEL_B (Pydantic AI strings), the work folder with WORK.
# Results land in plugins/commerce_range/results/model-runs-<date>/.
set -eu
: "${OPENROUTER_API_KEY:?set OPENROUTER_API_KEY first}"
MODEL_A="${MODEL_A:-openrouter:openai/gpt-6-luna}"
MODEL_B="${MODEL_B:-openrouter:google/gemini-3-flash}"
WORK="${WORK:-$HOME/.cache/commerce-range}"
OUT="plugins/commerce_range/results/model-runs-$(date +%Y-%m-%d)"
mkdir -p "$WORK" "$OUT"

if [ ! -x "$WORK/venv/bin/python" ]; then
  python3 -m venv "$WORK/venv"
  "$WORK/venv/bin/pip" -q install browser-use
  "$WORK/venv/bin/browser-use" install
fi
if [ ! -f "$WORK/ucp-cli/dist/bin.js" ]; then
  git clone -q --depth 1 https://github.com/Shopify/ucp-cli "$WORK/ucp-cli"
  (cd "$WORK/ucp-cli" && npx -y pnpm@9 install --frozen-lockfile && npx -y pnpm@9 build)
fi
mkdir -p "$WORK/bin"
printf '#!/bin/sh\nexec node %s/ucp-cli/dist/bin.js "$@"\n' "$WORK" > "$WORK/bin/ucp"
chmod +x "$WORK/bin/ucp"

PY="$WORK/venv/bin/python"
export PYDANTIC_AI_NO_BANNER=1
for MODEL in "$MODEL_A" "$MODEL_B"; do
  TAG=$(printf '%s' "$MODEL" | tr ':/' '__')
  "$PY" -m plugins.commerce_range.agents.llm --agent browser-use --model "$MODEL" \
    --out "$OUT/browser-use-$TAG"
  HOME="$WORK/ucp-home" "$PY" -m plugins.commerce_range.agents.llm --agent ucp-skill --model "$MODEL" \
    --ucp-bin-dir "$WORK/bin" --ucp-skill-dir "$WORK/ucp-cli/skills/ucp" \
    --host-cmd "$PY -m plugins.commerce_range.agents.ucp_host {task_file} {workdir} $MODEL" \
    --out "$OUT/ucp-skill-$TAG"
done
echo "done: $OUT"
