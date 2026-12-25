# Release runbook

Every finished delivery milestone ships as a tagged GitHub release. A maintainer, or an agent with merge approval, prepares one release PR; closing the milestone does the rest.

## How it works

```mermaid
flowchart LR
    A[All milestone issues closed] --> B[Release PR: version bump + CHANGELOG section]
    B -->|CI green, merged| C[Close the milestone]
    C --> D[milestone-release.yml: check milestone, tag main vX.Y.Z]
    D -->|workflow_dispatch on the tag| E[release.yml: validate, integration, desktop installers, packages]
    E --> F[GitHub Release: CHANGELOG notes, both wheels, sdists, desktop installers, SHA256SUMS.txt]
    F --> G[first-verified-fix.yml: install the release by the guide, time a first fix]
```

- `.github/workflows/milestone-release.yml` runs when a milestone closes. It refuses a milestone with open issues or a version on `main` that is already tagged.
- It creates the annotated tag `v<X.Y.Z>` on `main`, titled `v<X.Y.Z> — <milestone name>`, then dispatches `release.yml` on that tag. A tag created with `GITHUB_TOKEN` starts no workflow by itself.
- `release.yml` publishes the GitHub Release. Its notes are the `CHANGELOG.md` section for the version, followed by GitHub's list of merged PRs.
- `first-verified-fix.yml` then follows the [user guide](docs/guide/install.md) on Linux, macOS and Windows with WSL, from the download to a first fix whose tests pass. A scripted model stands in for a real one. The run's page lists the minutes of each step, and Linux must stay under 10.
- To close a milestone without a release, such as one closed as not planned, put a line `release: none` in its description first.

Nothing is published to PyPI. Never push release commits directly to `main`, never force-push tags, and never re-tag a published version.

## Preconditions

- `gh` is authenticated with maintainer permissions on `akoita/agent-forge`.
- All issues in milestone `<M>` are closed:

  ```bash
  gh issue list --repo akoita/agent-forge --milestone <M> --state open
  ```

## Procedure

1. Pick the version. Use a minor bump (`0.9.0` → `0.10.0`) for a feature milestone and a patch bump for a fix-only one.
2. On a feature branch from `main`, prepare the release:

   ```bash
   python3 scripts/milestone_release.py prepare <X.Y.Z>
   ```

   This bumps `pyproject.toml`, `agent_forge/__init__.py`, the ACP manifest `agent.json`, and the `agent-forge-cloud` package (its version and its `agent-forge==` pin, [ADR-048](docs/adr/048-core-and-cloud-package-split.md)), and turns `## [Unreleased]` in `CHANGELOG.md` into `## [<X.Y.Z>] - <today>`.
3. Edit the new CHANGELOG section so it leads with what the milestone delivered for users. Check the notes render as expected:

   ```bash
   python3 scripts/milestone_release.py notes <X.Y.Z>
   make check
   ```

4. Open the PR (`chore(release): v<X.Y.Z> — <milestone name>`) and merge it once CI is green.
5. Close the milestone:

   ```bash
   gh api -X PATCH repos/akoita/agent-forge/milestones/<M> -f state=closed
   ```

Expected: a `Milestone Release` run tags `main`, then a `Release` run on `v<X.Y.Z>` publishes the release.

## Verification

```bash
gh run list --repo akoita/agent-forge --workflow milestone-release.yml --limit 3
gh run list --repo akoita/agent-forge --workflow release.yml --limit 3
gh release view v<X.Y.Z> --repo akoita/agent-forge
```

Expected: both runs succeed, the three **First verified fix** jobs pass, the wheel smoke test prints `<X.Y.Z>`, the Studio smoke test loads the UI from the wheel, and the release has the `agent_forge` and `agent_forge_cloud` `.whl` and `.tar.gz` files, the desktop app as `.deb`, `.dmg` and `.exe`, and `SHA256SUMS.txt`.

## When it fails

| Failure | What to do |
| --- | --- |
| `Milestone Release` says the milestone has open issues | Close or move them, then rerun: Actions → Milestone Release → Run workflow, with the milestone number. |
| `Milestone Release` says the version is already released | Merge the release PR from step 2, then rerun the workflow for the milestone. |
| `Release` fails before publishing | Fix the defect by PR, prepare `v<X.Y.(Z+1)>`, and rerun `Milestone Release`. Delete the unpublished tag only if no release was published. |
| **First verified fix** fails | The release is already published. The job's page names the step that failed, and its artifact holds a picture of Studio. If the guide is wrong, correct it by PR. If the release is wrong, follow the next row. |
| A defect is found after publishing | Never move or delete the tag. Mark the release as a pre-release (`gh release edit v<X.Y.Z> --prerelease`), note the defect, and ship `v<X.Y.(Z+1)>`. |

To publish a release by hand, for example when Actions is unavailable, tag `main` and push the tag. The push starts `release.yml` directly:

```bash
git pull --ff-only origin main
python3 scripts/check_release.py --tag v<X.Y.Z>
git tag -a v<X.Y.Z> -m "v<X.Y.Z> — <milestone name>"
git push origin v<X.Y.Z>
```

## Dry run

When `release.yml`, `hatch_build.py` or the launcher changed since the last release, try the release run before you tag:

```bash
gh workflow run release.yml --repo akoita/agent-forge --ref <branch>
```

On a branch it builds and tests everything a release holds, and publishes nothing. Expected: every job passes, and **Publish Release** and **First verified fix** are skipped.
