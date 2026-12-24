# Update the user guide

Use this guide when a change adds, changes or removes something a person sees in Studio, the desktop app or the terminal. The [user guide](../guide/README.md) changes in the same pull request.

## Who it is for

Someone who has never seen the project and does not read its code. They want to get a task done. Feature pages in `docs/features/` hold the full reference; the guide holds the few steps most people need.

## Steps

1. Find the page for the task:

   | You changed | Page in `docs/guide/` |
   | --- | --- |
   | Installers, updates, sandbox setup, keys | `install.md` |
   | The window or the first run | `first-task.md` |
   | The prompt box, context, plans, models, memory, preview, shortcuts | `ask-and-steer.md` |
   | Receipts, checks, Changes, Rewind, Fork | `review-and-undo.md` |
   | Access levels, approvals, network, cost limits | `stay-in-control.md` |
   | Projects, sessions, notifications | `projects-and-chats.md` |
   | Super-Agent and threads | `super-agent.md` |
   | Connections | `connect-services.md` |
   | `chat` and `run` | `terminal.md` |
   | An error message or a new way to fail | `troubleshooting.md` |

2. Edit the task it changes. Remove what is no longer true. Add a page only for a new kind of task, and link it from `docs/guide/README.md`.
3. Write button names exactly as the screen shows them, in bold. Say what the reader does and sees, not how it is built. Explain a technical word the first time, or leave it out.
4. Replace a picture in `docs/guide/images/` when the screen no longer looks like it. Use a sample project, no real names or keys, the light theme and a window of 1280 × 800.
5. Follow your own steps once in the running app.

## When the guide needs no change

Some entries in the changelog do not concern these readers, such as a new Python SDK option. Say so in a commit message of the branch:

```text
User-guide: none, only the Python SDK changes
```

## Check your change

Commit first, because the check reads commits:

```bash
python3 scripts/check_user_guide.py
python3 scripts/docs_check.py
```

Expected: `user guide check OK` and `0 errors`. The first fails when `CHANGELOG.md` has a new entry under **Added**, **Changed** or **Removed** and no page in `docs/guide/` changed. It cannot tell whether the page is right: that is the reviewer's job. CI runs both.
