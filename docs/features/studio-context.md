# Giving the agent context in Studio

Attach files, symbols, the editor selection, terminal output, problems, unreviewed changes or a turn receipt to a prompt, without typing a path. Run agent actions on a selection, and edit lines in place with a diff you accept or reject by keyboard (`available`).

## What it does

Type `@` to open the picker, keep typing to filter it, and press `Enter` or `Tab` to attach the highlighted item. Each item becomes a chip above the prompt; `×` on a chip removes it. The sent message keeps its chips in the timeline.

| Item | Offered when | What the agent gets |
| --- | --- | --- |
| File or folder | Always | A link to the path. The agent reads it with its tools. |
| Symbol | Always, from the folder's source files | A link to the definition's file and line, with its signature |
| Selection | Text is selected in the editor | The selected text and its lines |
| Terminal output | The terminal is open | Its last 200 lines |
| Problems | The editor shows errors or warnings | Every problem as `path:line:col severity message` |
| Changes not reviewed | The Changes view has hunks | Those hunks as a unified diff |
| Receipt of turn N | The turn's receipt is in the timeline | The receipt: files, commands, verification |

- With nothing typed after `@`, the live items come first, then files.
- Files, folders and symbols also leave `@name` in the text, so the sentence still reads naturally.
- Text items are captured when you attach them and cut at 20,000 characters.
- Studio sends files, folders and symbols as ACP `resource_link` blocks, and text items as embedded `resource` blocks. The bridge names each one by its path in the folder, which is also the agent's view.

## Selection actions in the editor

Right-click in the editor, or use a shortcut. The actions need a session; the ones marked "selection" need selected text.

| Action | Shortcut | What happens |
| --- | --- | --- |
| Agent: Edit inline… | `Ctrl/Cmd+I` | Opens an instruction box above the selection, or the cursor's line |
| Agent: Ask about the selection | `Ctrl/Cmd+L` | Attaches the selection as a chip in the prompt box (selection) |
| Agent: Explain this | none | Sends the selection with a request to explain it (selection) |
| Agent: Fix this | none | Sends the selection and the problems on its lines, asking for a fix (selection) |
| Agent: Write a test for this | none | Sends the selection, asking for a test that runs (selection) |

## Inline edit

1. Select lines, press `Ctrl/Cmd+I`, type what to change, and press `Enter`. `Esc` cancels.
2. The instruction runs as a normal agent turn on those lines, so the agent's verification runs too. The turn also shows in the agent panel.
3. The result appears in place: added lines in green, removed lines in red above them. A bar under the change shows the instruction and whether verification passed.
4. Press `Ctrl/Cmd+Enter` to accept or `Ctrl/Cmd+Backspace` to reject. Rejecting restores the lines.

```mermaid
stateDiagram-v2
    [*] --> Prompting: Ctrl/Cmd+I
    Prompting --> [*]: Esc
    Prompting --> Running: Enter
    Running --> Reviewing: turn ends with changes in the file
    Running --> [*]: turn fails or changes nothing
    Reviewing --> [*]: Ctrl/Cmd+Enter accepts
    Reviewing --> [*]: Ctrl/Cmd+Backspace rejects
```

- If the turn changed other files, the bar has a `+N other files` button that opens the Changes view.
- In staged mode the result opens in the Changes view instead of in place.
- Accept and reject apply to every unreviewed hunk in the file, as the Changes view would.

## Where it runs

Agent Forge Studio, on every execution target. Symbols come from `GET /workspace/symbols` on the bridge, which lists the definitions in the folder's source files. Other ACP clients can send the same `resource_link` and `resource` blocks.

```mermaid
sequenceDiagram
    participant U as You
    participant S as Studio
    participant B as Bridge
    participant A as Agent
    U->>S: @ then pick an item
    S->>B: GET /workspace/symbols (first time the picker opens)
    U->>S: Enter
    S->>B: session/prompt [text, resource_link, resource]
    B->>A: prompt text with "[Attached file: src/app.py]" and fenced captured text
```


## Attaching images to a prompt

Paste a screenshot into the prompt box, drop an image file on it, or click the paperclip (**Attach image**). Thumbnails appear above the box; click **×** to remove one. Send works with images alone.

```mermaid
flowchart LR
    A[Paste, drop, or Attach image] --> B[Downscale to 1568 px, preview]
    B --> C[session/prompt with image + text blocks]
    C --> D{Model declares vision?}
    D -->|yes| E[Images sent with the user message]
    D -->|no| F[Turn fails with a clear error]
```

- Formats: PNG, JPEG, GIF, and WebP. At most 8 images per message and 5 MB per image.
- Claude 5.5+, GPT 6.x on the OpenAI API, Gemini Helium and 4, DeepSeek Flash, Kimi K3.1 Pro, Mistral 5 Nano, and OpenRouter models are treated as vision-capable.
- `openai-compatible` endpoints are not, by default. If your local model reads images, add `vision = true` to its `capabilities`; see [Configuration](../configuration.md).
- Images stay in the session history, so follow-up turns still see them. Reloading a session shows its text only.

## How to test it

```bash
pytest tests/unit/test_prompt_context.py -v
(cd apps/studio && npx vitest run src/__tests__/mentions.test.ts src/__tests__/PromptComposer.test.tsx)
(cd apps/studio && npx vitest run src/__tests__/inlineEdit.test.ts)
(cd apps/studio && npm run build && npx playwright test e2e/mentions.spec.ts e2e/inline-edit.spec.ts)
```

`test_prompt_context.py` checks how the bridge names each kind of context and the symbols route. `mentions.spec.ts` selects lines in the editor, attaches them and a symbol from the picker, and checks the blocks Studio sends. `inline-edit.spec.ts` runs an inline edit, then accepts it with `Ctrl+Enter` and rejects another with `Ctrl+Backspace`; it also checks `Ctrl+L` and the context menu.

## Limits

- Chips are not kept in a draft across a page reload, and earlier messages lose their chips after a reload.
- Symbols cover up to 500 source files and are listed again after each turn.
- Pasting images is separate; see [Working with the agent](studio-agent-workflow.md).

## Related

- [Working with the agent in Studio](studio-agent-workflow.md)
- [ACP IDE interop and Studio](acp-and-studio.md)
