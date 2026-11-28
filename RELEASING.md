# Release runbook

Procedure for cutting, verifying, and publishing a tagged `agent-forge` GitHub release.

## Purpose and safety boundary

Use this runbook when a delivery milestone reaches its exit criteria and is ready for a versioned tag (`vX.Y.Z`) and release artifacts. Never push release commits directly to `main`, never force-push tags, and never re-tag a version once published.

## Preconditions

- `gh` CLI is installed and authenticated with maintainer permissions on `akoita/agent-forge`.
- Local `main` is clean and fast-forwarded to `origin/main`.
- All tracking issues for the target milestone are closed.

## Procedure

1. Confirm zero open issues remain in milestone `<M>`:

   ```bash
   gh issue list --repo akoita/agent-forge --milestone <M> --state open
   ```

2. On a feature branch, bump `[project].version` in `pyproject.toml` and `__version__` in `agent_forge/__init__.py` to `<X.Y.Z>`, verify parity, run the local gate, and merge the PR to `main` with green CI:

   ```bash
   python3 scripts/check_release.py
   make check
   ```

3. Close the GitHub milestone once the version-bump PR merges:

   ```bash
   gh api -X PATCH repos/akoita/agent-forge/milestones/<M> -f state=closed
   ```

4. Optionally run a validation-only dry run of `.github/workflows/release.yml` via `workflow_dispatch` on `main`.
5. From an up-to-date `main` checkout, verify tag parity, create an annotated tag, and push it to trigger `.github/workflows/release.yml`:

   ```bash
   git pull --ff-only origin main
   python3 scripts/check_release.py --tag v<X.Y.Z>
   git tag -a v<X.Y.Z> -m "v<X.Y.Z> — <Milestone title>"
   git push origin v<X.Y.Z>
   ```

6. Curate the published GitHub release notes once the workflow finishes:

   ```bash
   gh release edit v<X.Y.Z> --repo akoita/agent-forge --title "v<X.Y.Z> — <Milestone title>" --notes-file -
   ```

## Verification

Monitor the release workflow run and confirm all three stages (`validate` across Python 3.11–3.13, `integration`, and `release` wheel smoke-test + `SHA256SUMS.txt` upload) succeed:

```bash
gh run list --repo akoita/agent-forge --workflow release.yml --limit 3
gh release view v<X.Y.Z> --repo akoita/agent-forge
```

Expected: `release.yml` completes with `success`, `agent-forge --version` in the wheel smoke-test matches `<X.Y.Z>`, and `.whl`, `.tar.gz`, and `SHA256SUMS.txt` are attached to the GitHub Release.

## Rollback or recovery

- **Failed workflow before publish:** Fix the defect via PR to `main`, bump to `v<X.Y.(Z+1)>` (or delete the unpublished remote tag only if no release or artifact was published), and re-tag.
- **Defect discovered after publish:** Never overwrite or delete a published tag. Mark the flawed release as a pre-release (`gh release edit v<X.Y.Z> --prerelease`), document the issue in the release notes, and ship a patch release `v<X.Y.(Z+1)>`.

## Escalation

If `release.yml` fails during `integration` or `release` artifact publishing, collect the workflow run URL (`gh run view <run-id> --log-failed`) and escalate to the repository maintainers in a GitHub issue.
