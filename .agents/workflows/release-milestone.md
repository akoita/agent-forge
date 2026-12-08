---
description: Release a delivery milestone by preparing the release PR and closing the milestone
---

# Release Milestone Workflow

Run this when every issue in a milestone is closed. Closing the milestone triggers the tag and the GitHub release. The full runbook, including failure handling, is [RELEASING.md](../../RELEASING.md).

## 1. Confirm the milestone is finished

```bash
gh issue list --repo akoita/agent-forge --milestone <M> --state open
```

Expected: no issues. Otherwise stop and report what is open.

## 2. Prepare and merge the release PR

On a feature branch from `main`:

```bash
python3 scripts/milestone_release.py prepare <X.Y.Z>
python3 scripts/milestone_release.py notes <X.Y.Z>
make check
```

Edit the new `CHANGELOG.md` section to lead with what the milestone delivered. Open `chore(release): v<X.Y.Z> — <milestone name>` and merge it once CI is green, under the merge gate in `AGENTS.md`.

## 3. Close the milestone

```bash
gh api -X PATCH repos/akoita/agent-forge/milestones/<M> -f state=closed
```

## 4. Verify the release

```bash
gh run list --repo akoita/agent-forge --workflow milestone-release.yml --limit 3
gh run list --repo akoita/agent-forge --workflow release.yml --limit 3
gh release view v<X.Y.Z> --repo akoita/agent-forge
```

Expected: both runs succeed and the release has the wheel, sdist and `SHA256SUMS.txt`. If a run fails, follow "When it fails" in `RELEASING.md`.
