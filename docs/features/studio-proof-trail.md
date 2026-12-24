# The proof trail in Studio

See what every turn of a conversation proved, and jump to any of them, from one strip of marks (`available`).

## What it does

Each prompt opens a chapter: it reads as a heading, with the work it led to below. From the second turn on, a trail of marks runs down the left edge of the conversation, one per turn. Each state has its own shape, so the trail reads without colour:

| Mark | The turn |
| --- | --- |
| Check | Passed its verify command |
| Cross | Failed its verify command, or ended in an error |
| Dashed ring | Changed files, and no verify command ran |
| Small dot | Changed no files |
| Diamond | Started threads (Super-Agent); their cards carry the proof |
| Pulsing dot | Is running |
| Exclamation mark | Waits for your approval |

A blue ring shows the turn you are reading.

## Where it runs

The conversation in Agent Forge Studio (`agent-forge studio`), with every execution target. A Super-Agent turn that started threads gets a diamond; its thread cards carry each thread's state.

## How to use it

1. Point at a mark, or reach it with `Tab`, to see the prompt and its receipt in short.
2. Click it, or press `Enter`, to go to that turn.
3. Hover the prompt there to [rewind or fork](studio-rewind.md) from it.

## How to test it

```bash
cd apps/studio
npx vitest run src/__tests__/ProofTrail.test.tsx
npm run build && npx playwright test e2e/proof-trail.spec.ts
```

## Limits

- The marks come from the [turn receipts](studio-turn-timeline.md#reading-the-turn-receipt). A turn without a receipt shows as a small dot.
- The dashed ring means no verify command ran. The agent may still have run tests; its receipt lists them.

## Related

- [Following the agent's turn](studio-turn-timeline.md)
- [Studio layout, themes and activity bar](studio-layout.md)
