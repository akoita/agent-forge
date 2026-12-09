# Verify and ship a change

Use this guide for day-to-day branch workflow, running the local quality gate before opening a PR, and cleaning up after merge.

## Before you start

Read [AGENTS.md](../../AGENTS.md) (§ 1 Quality gates and § 2 Change delivery & git workflow) and [.agents/workflows/finish-issue.md](../../.agents/workflows/finish-issue.md). Never push directly to `main`.

## Steps

1. Create a feature branch (or isolated git worktree for parallel tasks) from up-to-date `main`:

   ```bash
   git fetch origin && git checkout -b feat/<issue-number>-<short-description> origin/main
   ```

2. Implement the change and update matching docs (`docs/features/`, `docs/configuration.md`, `docs/spec/`, or `docs/adr/`) in the same branch.
3. Run the single-command quality gate and deterministic evals before committing:

   ```bash
   make check
   make eval
   ```

   If `apps/studio/` changed, also run:

   ```bash
   (cd apps/studio && npm run typecheck && npm run test && npm run build && npm run test:e2e)
   ```

4. Commit with [Conventional Commits](https://www.conventionalcommits.org/) (`feat(#N): ...`, `fix(#N): ...`), push your feature branch, and open a PR targeting `main` using [the PR template](../../.github/PULL_REQUEST_TEMPLATE.md).
5. Wait for green CI (`build` status check) and developer approval before merging; after squash-merge with `--delete-branch`, remove any linked worktree and run:

   ```bash
   git fetch --prune origin
   python3 scripts/cleanup_git.py --apply
   ```

## Check your change

```bash
make check
```

Expected: formatting, `ruff`, `mypy`, `check_boundaries.py`, `check_module_size.py`, `check_release.py`, `docs_check.py`, and `tests/unit` all pass with exit code `0`.

## Common mistakes

- **Leaving broken links or oversized doc pages:** Run `python3 scripts/docs_check.py` after editing Markdown.
- **Merging without approval or green CI:** Both CI (`build`) and developer approval are required by `AGENTS.md`.
- **Forgetting `cleanup_git.py`:** Stale worktrees and merged local branches accumulate across parallel runs.

## Related

- [Testing guide](../testing.md)
- [Release runbook](../../RELEASING.md)
- [Start-issue workflow](../../.agents/workflows/start-issue.md)
