# Setting up a Studio workspace

Pick the folder the agent works in, give Studio your model keys, and keep the editor in step with files the agent changes. Start Studio first with `agent-forge studio` ([ACP IDE interop and Studio](acp-and-studio.md)).

## Choosing the workspace folder

`--workspace` is optional. Without it, Studio starts with no folder open. The welcome screen suggests one, and the rest of Studio (API keys, settings, extensions) stays usable until you pick it:

```mermaid
flowchart LR
    A[agent-forge studio] --> B[Browser opens connected]
    B -->|--workspace given| D[Load files, start agent session]
    B -->|no folder open| W[Welcome screen suggests a folder]
    W -->|Start without a project| N[Conversation in a private folder]
    W -->|Open folder or Open Folder in top bar| C[Folder picker]
    C -->|Cancel or Esc| W
    C -->|Open existing folder| D
    C -->|Create and open new folder| D
    D -->|Open Folder in top bar| C
```

- The agent starts its session once a folder is open, because it works only inside that folder. **Start without a project** gives it a private one ([guide](studio-projects.md#conversations-without-a-project)).

- The picker starts in the directory where you ran `agent-forge studio` and lists its visible subfolders.
- **Open** accepts any absolute path, including `~/...`. **Create and open** makes the folder first.
- Opening another folder adds it as a project tab and keeps the first one open, with its agents running. See [Several projects in Studio](studio-projects.md).

## Setting API keys

Click **API Keys** in the top bar to add, test, replace or remove a key for Anthropic, OpenAI, Gemini, DeepSeek, Mistral, Moonshot (Kimi) or OpenRouter. When the provider of the open conversation has no key, the prompt box shows **Add key**, which opens the same dialog on that provider.

```mermaid
flowchart LR
    A[Paste key in API Keys] --> B[Bridge tests it: one read-only model-list call]
    B -->|rejected: HTTP 401| C[Not saved, error shown]
    B -->|accepted, refused 403 or unreachable| D[Saved to ~/.agent-forge/credentials.json, mode 0600]
    D --> E[Next prompt uses it]
```

- **Precedence:** an environment variable such as `ANTHROPIC_API_KEY` always wins. A saved key applies only when the variable is unset or empty. The dialog says which one is in use.
- **What Studio shows:** whether a key is set, where it comes from, and its last four characters. The bridge never sends a key back, and the browser never stores one.
- **Where it lives:** the key file sits on the computer that runs `agent-forge studio`, readable only by your user. Set `AGENT_FORGE_CREDENTIALS_FILE` to use another path. `agent-forge run` and `chat` read the same file.
- **Test** sends one request that lists models, so it costs no tokens. Save tests first and refuses a key the provider rejects with HTTP 401.
- **HTTP 403** means the provider refused the request, not the key: a network policy, region rule or missing key permission also answers 403. The key is saved, and the dialog quotes the provider's own message.
- Removing a saved key does not unset an environment variable; restart Studio without it to stop using it.

## Live file sync

Studio follows `/ws/workspace/watch` while a folder is open. When the agent, the terminal or another editor changes a file, the tree, git badges and open tabs update within about a second. A tab with unsaved edits keeps them and shows a conflict bar:

- **Load disk version** replaces your edits with the file on disk.
- **Keep my edits** keeps your text; **Save** then overwrites the disk version.
- `--workspace` must name an existing folder; a missing one exits with an error instead of starting.

## Related

- [ACP IDE interop and Studio](acp-and-studio.md)
- [Studio layout](studio-layout.md)
- [Configuration](../configuration.md)
