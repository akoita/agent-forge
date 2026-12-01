# Giving the agent context in Studio

Attach files, symbols, the editor selection, terminal output, problems, unreviewed changes or a turn receipt to a prompt, without typing a path (`available`).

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

## How to test it

```bash
pytest tests/unit/test_prompt_context.py -v
(cd apps/studio && npx vitest run src/__tests__/mentions.test.ts src/__tests__/PromptComposer.test.tsx)
(cd apps/studio && npm run build && npx playwright test e2e/mentions.spec.ts)
```

`test_prompt_context.py` checks how the bridge names each kind of context and the symbols route. The e2e test selects lines in the editor, attaches them and a symbol from the picker, and checks the blocks Studio sends.

## Limits

- Chips are not kept in a draft across a page reload, and earlier messages lose their chips after a reload.
- Symbols cover up to 500 source files and are listed again after each turn.
- Pasting images is separate; see [Working with the agent](studio-agent-workflow.md).

## Related

- [Working with the agent in Studio](studio-agent-workflow.md)
- [ACP IDE interop and Studio](acp-and-studio.md)
