# Live checks of the features merged on 23 and 24 December 2026

**Result:** gpt-6-luna used every feature below as intended, except rerunning a thread's failed check. That one loses the thread's work ([#921](https://github.com/akoita/agent-forge/issues/921)). The runs exposed five defects that scripted tests had missed, fixed with this report, and three larger issues. All runs together cost an estimated $0.08 of a $5 limit. This is the evidence for issue [#906](https://github.com/akoita/agent-forge/issues/906).

These are single checks of behavior, not a benchmark. They show that a real model understands each feature's prompts and tools, not how often it succeeds.

## Setup

| Field | Value |
| --- | --- |
| Date | 2026-12-24 |
| Model | `gpt-6-luna`, OpenAI Responses API |
| Harness | `11e7dc7` (0.24.3). Checks marked † also had this report's fixes |
| Sandbox | Native (bubblewrap). Docker for the hosted service, which does not use the native one |
| Project | A two-function Python package with one failing test |
| Spend limit | A local proxy accepted only `gpt-6-luna` and refused any call that could pass $4.50 |

Costs come from the token counts in OpenAI's answers and its public prices: $0.10 per million input tokens, $0.01 cached and $0.50 output. Every uncached input token was counted at the higher cache-write price of $0.125.

## Checks

| Feature | What the model did | Result | Cost |
| --- | --- | --- | --- |
| `/plan` | Planned without changing files, followed a comment on a step, then carried the plan out | Pass, after a fix to the plan's checks | $0.0026 |
| `/access` | At `review`, each command asked. A refusal was respected. At `boundary`, only the deletion asked | Pass. It could not commit, fixed since ([#922](https://github.com/akoita/agent-forge/issues/922)) | $0.0021 |
| `/rewind`, `/undo` | Two turns, then one undone and the session rewound to the start | Pass | $0.0013 |
| `/receipt` | Fixed the bug and ran the tests; the receipt matched | Pass | $0.0007 |
| `/super`, `/threads` † | Split one request into two threads; one was applied to the files | Pass, after a fix to the threads' provider settings | $0.0036 |
| Thread that needs a host † | Asked for `raw.githubusercontent.com` with a reason, waited, then downloaded the file | Pass | $0.0017 |
| Thread told to rerun a failed check † | The Super-Agent sent the message; the worker found its earlier fix gone | **Fail** ([#921](https://github.com/akoita/agent-forge/issues/921)) | $0.0089, two attempts |
| Connection: read and change † | Read an issue at once. Opening one showed the full text and waited for a yes | Pass | $0.0021, with the next row |
| Private details before a post † | The text was held back once, and the agent sent it again unchanged | Pass: the person saw both paths marked. Wording fixed, see below | |
| Hosted conversation † | Waited for approval to delete a file, refused a wrong digest, went on after the right one, and remembered it in the next turn | Pass | $0.0013 |
| MCP server mode † | One agent delegated a fix to `agent-forge mcp serve`, polled it, and reported the verified patch | Pass | $0.0023, both agents |
| Conversation without a project † | In Studio, wrote and ran a script in the conversation's private folder | Pass | $0.0007 |

The GitHub server was a local stand-in with GitHub's real tool list. GitHub's own server and a real token were not tested.

## What the runs changed

| Defect | Fix |
| --- | --- |
| A plan's check counted as failed when the command passed but wrote to stderr, as `unittest` does | Only the exit code counts |
| Super-Agent threads kept a provider's address and dropped its other settings, such as `api_mode` and OpenRouter's `data_collection` and `zdr` | Threads use all of them |
| After a private detail was held back, the model often sent a pasted traceback again unchanged | The refusal now says that pasted text is no exception |
| "Allow commands like this" offered `cd *` for `cd /workspace && ...`, a pattern that never matches such a command | It is offered only when it can match |
| An MCP result sent as both text and structured data reached the model twice | The model gets one copy |

Two fixes were measured with more runs:

| Measure | Before | After |
| --- | --- | --- |
| Finished plan steps marked "done without proof", 6 plans each | 9 of 12 | 1 of 13, whose check was the wrong command |
| Private paths sent again, same conversation replayed 20 times | 15 of 20 | 0 of 20 |

When the user asked to keep the exact paths, the model sent them again in 10 of 10 replays, so the person still decides. The replays all start from one conversation. In five fresh chats with the same traceback, the model shortened the paths by itself before any refusal.

## Follow-up

- Open: a failed check deletes the thread's work ([#921](https://github.com/akoita/agent-forge/issues/921)).
- Fixed after these runs, with scripted tests only: committing with a global Git identity ([#922](https://github.com/akoita/agent-forge/issues/922)), and terminal thread lines and receipts that misled ([#923](https://github.com/akoita/agent-forge/issues/923)).
