# ADR-055: Thread Requests to Reach Named Hosts

- **Status:** Accepted
- **Date:** 2026-12-21 (point 4 amended 2026-12-24)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-052](052-dependencies-for-thread-builds.md) (thread network), RFC-008 (network modes), [ADR-019](019-declarative-tool-approvals-and-egress-proxy.md) (egress proxy)

## Context

A Super-Agent thread's sandbox reaches nothing, or only package registries (ADR-052). Some checks need one other public host, such as `upload.wikimedia.org` for a test image or a public API. The thread could only fail and say so, and the user had nowhere to allow that one host.

The Studio chat already has `request_sandbox_permission`, but threads could not use it. Their approval gate had no person behind it, so every prompted request was refused. That tool can also switch to `open`, which a thread running unattended must never get.

## Decision

1. **A narrow tool for threads.** Worker and investigate threads get `request_host_access(hosts, reason)`. It names one to five exact public hostnames. Wildcards, IP literals, `localhost`, schemes, ports and paths are refused. It cannot open the network or pick a mode. Read-only threads have no shell and do not get it.
2. **Only the user answers.** The request appears on the thread in Studio with **Allow for this run** and **Decline**, and the thread shows **Needs you**. The Super-Agent chat has no tool to answer it. The answer names the request it saw, so it never covers a newer one.
3. **Every request asks.** The tool always prompts, whatever the thread's approval mode. Its category (`sandbox_network_host`) is never granted for a session. A thread can have one open request at a time.
4. **Scope: this thread, this run.** An allowed host joins the thread sandbox's egress allowlist through the existing proxy. A thread with no network gets exactly the named hosts, with no package registries. A thread on registries keeps them and adds the hosts. Hosts allowed earlier in the run stay; the grant ends when the sandbox stops. The check of that run's own work gets the same hosts (amended 2026-12-24): it runs the same code in the same kind of sandbox, and without them it failed on the download the user had just allowed. The hosts are not stored on the thread. Other threads, later runs and the check of several threads applied together never get them.
5. **No answer is a decline.** A request waits 10 minutes. Then the thread goes on without the host and reports what it could not check.
6. **The gate stays closed for everything else.** The thread's approval gate passes only this category to Studio (`callback_categories`). Other prompted actions are still refused, as before.
7. **Offered only when someone can answer.** The tool and its prompt note are added only when the gate can reach a person. The CLI dispatcher has no approver, so its threads do not get the tool.

```mermaid
sequenceDiagram
    participant W as Thread worker
    participant G as Approval gate
    participant S as Studio (thread card)
    participant U as User
    participant P as Egress proxy
    W->>G: request_host_access(["upload.wikimedia.org"], reason)
    G->>S: open request on this thread
    S->>U: Wants to reach upload.wikimedia.org
    alt Allow for this run
        U->>S: Allow
        S->>G: approved
        G->>W: run tool
        W->>P: allowlist += upload.wikimedia.org
    else Decline, or 10 minutes pass
        G->>W: refused
    end
```

## Grounding

- Claude Code's sandbox starts with an empty host allowlist and asks the user before a command reaches a host outside it, in its manual mode ([Bash sandboxing reference](https://code.claude.com/docs/en/sandbox-reference.md)). Its proxy checks hostnames only and warns about domain fronting.
- OpenAI Codex keeps agent internet access off by default and recommends allowing "only the domains and HTTP methods you need". It names prompt injection and code or secret exfiltration as the risks ([Codex agent internet access](https://developers.openai.com/codex/cloud/agent-internet)).
- OWASP's Top 10 for LLM applications lists excessive agency (LLM06). It calls for least privilege and human approval of high-impact actions. NIST SP 800-207 (zero trust) grants access per session and per resource.

## Consequences

- **Positive:** A thread's test that needs one public host runs after one click, and the network stays closed to every other host. The grant is visible in the thread's steps ("You allowed … until this run ends"). Checked live on the Docker sandbox: offline, the host had no DNS; after the grant it connected through the proxy, and `www.google.com` still got 403.
- **Accepted costs:**
  - An allowed host can receive data the thread sends it. The proxy cannot see inside HTTPS, so it cannot limit methods there. The card says what is allowed and for how long. The user decides with the thread's reason in front of them.
  - On a registries thread, a grant switches to RFC-008's allowlist mode, which drops the registries' `GET`-only rule for plain HTTP.
  - A request that nobody answers holds the worker for up to 10 minutes of its time budget.
- **Not covered:** The Studio chat keeps `request_sandbox_permission`. The CLI's `agent-forge super` threads cannot ask, because no one is there to answer.
