# RFC 020 — From Merged to Running: Go Online, Watch, Repair

**Status:** Proposed · 2027-01-02 · Milestone [58](https://github.com/akoita/agent-forge/milestone/58), Epic [#1046](https://github.com/akoita/agent-forge/issues/1046)
**Related:** [RFC-019](019-guided-software-factory.md) (from an idea to merged work), [ADR-054](../adr/054-software-factory-decision-records-as-portable-skills.md) (records as skills), [release review](../features/release-review.md), [incident to fix](../features/incident-to-fix.md)

**Reader:** the contributor who builds the Software Factory steps that come after the merge.

**Recommendation:** add one record, the *running record*, that says how a product goes online, how anyone can tell it works, and how to undo it. A person starts each deployment in the product's own pipeline. Agent Forge prepares it, checks the live result and proposes the repair, and never holds the key to production.

## Problem

The guided plan ends at merged work. For a product people use, the risky part starts there.

| Evidence | Consequence here |
| --- | --- |
| A majority of incidents start with a new program or configuration being pushed ([Google SRE workbook](https://sre.google/workbook/canarying-releases/)) | Check right after each deployment, with a way back that was tried |
| In April 2026 a coding agent found a token in an unrelated file and deleted a production database in seconds. The backups were in the same volume ([case study](https://community.sap.com/t5/artificial-intelligence-blogs-posts/case-study-how-an-ai-coding-agent-deleted-a-production-database-in-9/ba-p/14388304)) | Agents get no production credential, and backups sit where that credential cannot reach |
| Pipelines should sign in with short-lived tokens, hold the least permission, and wait for a person before production ([OWASP CI/CD cheat sheet](https://cheatsheetseries.owasp.org/cheatsheets/CI_CD_Security_Cheat_Sheet.html)) | The product's pipeline deploys, not the agent |
| Makers covered by the EU Cyber Resilience Act must give an early warning within 24 hours of learning that a vulnerability is being exploited, since 11 September 2026 ([European Commission](https://digital-strategy.ec.europa.eu/en/policies/cra-reporting)) | Write down who receives reports before going online. A specialist says whether the law covers the product |

On paper, the pilot found that four lines added something to its host's own guide: how we know it works, how to go back, what is stored, and who receives problems. Where it runs, how it goes online and what it costs did not. Nothing has gone online yet.

## Goals and non-goals

| Goals | Non-goals |
| --- | --- |
| The same steps for any host and any stack | A deployment platform, or support for one host in the core |
| A person without an operations background knows what to answer | A monitoring product |
| A problem seen online becomes a tested fix | Agents that deploy, roll back or spend alone |
| A first trial that fits free plans | A claim of legal or standards compliance |

## Proposal

```mermaid
flowchart LR
    Merged["Merged work"] --> Ready{"Running record<br/>complete?"}
    Ready -->|"no"| Ask["The person answers<br/>what is open"]
    Ask --> Ready
    Ready -->|"yes"| Go["The person starts<br/>the product's pipeline"]
    Go --> Live["Live checks"]
    Live -->|"pass"| Watch["Checks on a schedule"]
    Live -->|"fail"| Back["Agent proposes the way back,<br/>the person starts it"]
    Watch -->|"fail, or a report"| Fix["Failing test, then fix"]
    Back --> Fix
    Fix --> Merged
```

### 1. The running record

One Markdown file per product, in the format of the `product-file` skill. It has eight lines to answer.

**When to ask.** Some answers change the design, so the plan asks them before the first item that stores data: the data's region, what logs and addresses may hold, and whether the older version can read what the newer one writes. The rest waits until something is about to go online. A pilot that filled in this record late had to change items it had not built yet.

| Line | What counts as answered |
| --- | --- |
| Where it runs | The host, the region and the account's owner |
| How it goes online | The pipeline or command that deploys one named version |
| How we know it works | One to four commands that read the live product, each with the expected answer |
| How to go back | The steps, the date someone tried them, and what happens to data the newer version wrote |
| What is stored | Nothing, or the region, where the backup is and the date a restore worked. Includes what the host itself keeps about visitors |
| How an update arrives | How people who already use the product get the new version, also an installed or offline copy |
| What it may cost | A monthly limit, and what stops or warns at the limit |
| Who receives problems | A private address for security reports, and who answers |

The check refuses "ready to go online" while a line is empty, or while a way back or a restore was never tried. "Not needed" is valid with a reason.

### 2. Which part does what

| Step | Agent Forge | Outside |
| --- | --- | --- |
| Prepare | Agents write the pipeline and the configuration, in the sandbox, as a normal pull request | The repository's review |
| Scan | The security skills of agent-toolkit | Any scanner the repository already runs |
| Prove what is deployed | [Signed run evidence](../features/signed-evidence.md) ties a check to a change | The pipeline signs or records the built version |
| Deploy | Nothing by default. The [`cloud_deploy` extension](../../plugins/cloud_deploy/README.md) plans, then applies after an approval, for teams that choose it | The product's pipeline, signed in with a short-lived identity |
| Check the live product | [Release review](../features/release-review.md) runs the record's commands with access to the named hosts only, and proposes keep, adjust or roll back | Nothing |
| Keep watching | The same checks on a schedule, once [#1038](https://github.com/akoita/agent-forge/issues/1038) exists | The host's own logs and alerts, or any OpenTelemetry backend |
| Read logs and traces | [Connections](../features/connections.md) with a read-only sign-in | The service that holds them |
| Repair | [Incident to fix](../features/incident-to-fix.md): a test that fails first, then the fix | The issue tracker |

Infrastructure for hosting Agent Forge itself stays in `agent-forge-iac`. A product's infrastructure stays in the product's repository.

### 3. What always stays with a person

| Decision | Enforced by |
| --- | --- |
| Go online, go back, delete data, take the product down | The pipeline's own approval. Agent Forge has no credential to do it |
| Spend, or raise a limit | The host's account, which agents cannot reach |
| Create accounts, give or renew secrets | Typed by the person at the host. Never in the plan, the chat or the sandbox |
| Publish a vulnerability, or notify an authority | The plan names the person. Agents only draft |

### 4. A vulnerability, from report to release

The stages follow the "respond to vulnerabilities" group of the [NIST SSDF](https://csrc.nist.gov/projects/SSDF).

1. **Receive** it privately. The report never becomes a public issue.
2. **Confirm** it with a test that fails, in a copy that is not pushed.
3. **Judge** who is affected and whether it is being used. If it is, the record's owner decides at once about going offline and about legal deadlines.
4. **Fix** it, re-run every earlier check, and look for the same mistake elsewhere.
5. **Release**, run the live checks, then tell the people affected.

Today's incident intake reads labelled repository issues, which are public in a public repository. It must refuse or warn for security reports until a private way in exists.

## Alternatives

| Option | For | Against |
| --- | --- | --- |
| **A record, the product's pipeline and live checks** (recommended) | Any host, no production credential, mostly existing parts | The person sets the host up once |
| Agents deploy through provider tools | Fewer steps | One tool set per provider, and credentials close to the agent |
| Agent Forge hosts the products | One button | A hosting business, with its cost and its security duties |
| Stop at the merge | Nothing to build | Leaves out the part most likely to hurt a small team |

## Delivery

| Step | Done when | Stop if |
| --- | --- | --- |
| 1. One product by hand, on a free plan | A small pilot product is online, was rolled back once and restored once, with the record filled in as Markdown | The eight lines changed nothing that the host's own guide would have missed |
| 2. The running record in agent-toolkit | The check refuses a record whose way back was never tried | Step 1 stops |
| 3. Live checks on a schedule | A check that starts failing becomes one proposed fix, not a stream of messages | More than half are false alarms |
| 4. Private way in for security reports | A made-up report goes from receipt to release with nothing public before the release | A host's private reporting already covers it |

Step 1 needs the maintainer's approval for the account and for going online. Steps 2 to 4 are built only from what step 1 shows.

## Risks

| Risk | Answer |
| --- | --- |
| Text in a log or a report gives orders to an agent | It is data. It can open a proposal, not change permissions or start a deployment |
| The live checks change real data | They read only. A check that must write uses an account made for it |
| A complete record is taken for a safe product | It says what was tried and when, and what a specialist must still confirm |
| A free plan stops the product | The cost line says what happens at the limit |

## Open questions

1. **May a failed live check start the way back alone?** Recommended: no, until one person has started it by hand several times without a wrong call.
2. **Does a product with no stored data need the whole record?** Recommended: yes, with "nothing stored" as the answer. It takes one line.
