# Scheduled live qualification

This page is for maintainers who run or read the weekly live check. The workflow
[`live-qualification.yml`](../../.github/workflows/live-qualification.yml) runs a small live
suite on each provider that has a key, under a hard spend cap, and flags a drop in verified
rate against [`live-qualification-baseline.json`](live-qualification-baseline.json).

## What runs

| Part | Tasks | Graded by |
| --- | --- | --- |
| In-repo smoke corpus | 4 tasks from `agent-forge models benchmark --suite smoke` | Clean-checkout verification |
| Terminal-Bench 2.0 smoke | `fix-git`, `prove-plus-comm`, `distribution-search` at commit `2fd12b8` | Harbor's verifier |

```mermaid
flowchart LR
    S["schedule or manual dispatch"] --> K{"provider secret set?"}
    K -->|no| SK["skip, noted in the job summary"]
    K -->|yes| R["scripts/live_qualification.py"]
    R --> C["smoke corpus"]
    R --> T["Terminal-Bench smoke via Harbor"]
    C --> L[("spend ledger")]
    T --> L
    R --> B{"drop > 0.25 vs baseline?"}
    B -->|yes| I["open a regression issue"]
    B -->|no| H["comment on the history issue"]
```

## Turn it on

The schedule spends money only when the repository variable `LIVE_QUALIFICATION_ENABLED` is
`true`. Manual dispatch works for the owner at any time.

1. Add the provider keys as repository secrets: `GEMINI_API_KEY` and `ANTHROPIC_API_KEY`.
   A missing secret skips that provider.
2. Set the variable: Settings, Secrets and variables, Actions, Variables,
   `LIVE_QUALIFICATION_ENABLED` = `true`.
3. Optional: open an issue titled `Live qualification history` with the label
   `live-qualification`. Each run posts its summary there as a comment.

## Spend

- Each provider gets its own ledger with a $0.25 cap per run (`spend_cap_usd` input on manual
  dispatch). The corpus reserves its worst case from its token cap before it starts; each
  Terminal-Bench trial reserves $0.10.
- A local run on Claude Haiku 5.5 cost $0.0092 for the corpus and one Terminal-Bench task.
- Weekly runs on two providers stay under $2 a month at the default cap.

## Run it locally

```bash
pip install -e ".[dev]" "harbor>=0.28,<0.29"
git clone https://github.com/harbor-framework/terminal-bench-2 tb2
git -C tb2 checkout 2fd12b88aafdd04a52c298e3940bcb189f9766d6
export ANTHROPIC_API_KEY=...   # never commit or print it
python scripts/live_qualification.py --profile anthropic-haiku55 --spend-cap-usd 0.25 \
  --out-dir live-qual --tb-dir tb2 --tb-task fix-git --tb-task prove-plus-comm \
  --tb-task distribution-search --sandbox-backend bwrap \
  --baseline docs/eval/live-qualification-baseline.json
```

Expected result: `live-qual/summary.md` with one row per part, and exit code 0. Exit code 3
means a regression beyond the threshold.

| Symptom | Fix |
| --- | --- |
| `Spend cap reached` | The ledger in `--out-dir` is spent. Use a new `--out-dir` or a higher cap. |
| Corpus `skipped: not enough budget` | The corpus worst case is larger than the cap left. Raise `--spend-cap-usd` or lower `--corpus-max-tokens`. |
| Terminal-Bench `error` with no trials | Harbor or Docker is missing. Check `harbor --version` and `docker info`. |
