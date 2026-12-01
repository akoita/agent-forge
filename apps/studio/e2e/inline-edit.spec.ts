import { expect, type Page, test } from "@playwright/test";
import { type AcpRequest, connect, mockBridge } from "./bridge";

const before = "def total(items):\n    x = 0\n    for i in items:\n        x += i\n    return x\n";
const after = "def total(items):\n    count = 0\n    for i in items:\n        count += i\n    return count\n";

const hunks = [
  {
    id: "h1",
    oldStart: 2,
    oldLines: 1,
    newStart: 2,
    newLines: 1,
    lines: [
      { kind: " ", text: "def total(items):" },
      { kind: "-", text: "    x = 0" },
      { kind: "+", text: "    count = 0" },
    ],
  },
  {
    id: "h2",
    oldStart: 4,
    oldLines: 2,
    newStart: 4,
    newLines: 2,
    lines: [
      { kind: "-", text: "        x += i" },
      { kind: "-", text: "    return x" },
      { kind: "+", text: "        count += i" },
      { kind: "+", text: "    return count" },
    ],
  },
];

async function setup(page: Page) {
  const state = { edited: false, prompts: [] as AcpRequest["params"][], reviewed: [] as [string, unknown][] };
  await page.route("**/workspace/file**", (route) => {
    const content = state.edited ? after : before;
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ path: "main.py", content, size: content.length, mtime_ns: state.edited ? 2 : 1 }),
    });
  });
  await mockBridge(page, { layout: null }, (msg, reply) => {
    if (msg.method === "session/prompt") {
      state.prompts.push(msg.params);
      state.edited = true;
      reply({
        stopReason: "end_turn",
        _meta: {
          runId: "r1",
          agentForge: {
            receipt: {
              files: [{ path: "main.py", added: 3, removed: 3, edits: 1 }],
              commands: [],
              verification: { command: "pytest -q", passed: true, exit_code: 0, reason: "" },
              tokens: {},
              tool_calls: 1,
            },
          },
        },
      });
    } else if (msg.method === "_agentforge/checkpoints/diff") {
      reply({
        enabled: true,
        baseId: "b",
        turns: [{ turn: 1, prompt: "rename" }],
        files: state.edited ? [{ path: "main.py", status: "modified", binary: false, turn: 1, hunks }] : [],
      });
    } else if (msg.method === "_agentforge/hunks/accept" || msg.method === "_agentforge/hunks/reject") {
      state.reviewed.push([msg.method, msg.params?.hunks]);
      state.edited = msg.method === "_agentforge/hunks/accept";
      reply({ applied: msg.params?.hunks, stale: [] });
    } else {
      return false;
    }
    return true;
  });
  await connect(page);
  await page.getByRole("complementary", { name: "Workspace Explorer" }).getByText("main.py").click();
  const lines = page.locator(".monaco-editor .view-lines");
  await expect(lines).toContainText("return x");
  return { state, lines };
}

async function runInlineEdit(page: Page, lines: ReturnType<Page["locator"]>) {
  // Select lines 2-5 and open inline edit by keyboard.
  await lines.click();
  await page.keyboard.press("Control+Home");
  await page.keyboard.press("ArrowDown");
  for (let i = 0; i < 4; i += 1) await page.keyboard.press("Shift+ArrowDown");
  await page.keyboard.press("Control+i");
  const input = page.getByRole("textbox", { name: "Instruction for lines 2–5" });
  await expect(input).toBeFocused();
  await input.fill("rename x to count");
  await page.keyboard.press("Enter");
  const bar = page.getByRole("group", { name: "Inline edit result" });
  await expect(bar).toContainText("rename x to count");
  await expect(bar).toContainText("pytest -q passed");
  await expect(page.locator(".inline-added-line")).toHaveCount(3);
  await expect(page.locator(".inline-removed-line")).toHaveText(["    x = 0", "        x += i", "    return x"]);
  await expect(lines).toContainText("return count");
  return bar;
}

test("inline edit shows the result in place and accepts by keyboard", async ({ page }) => {
  const { state, lines } = await setup(page);
  const bar = await runInlineEdit(page, lines);
  await page.screenshot({ path: "test-results/inline-edit.png" });

  const blocks = state.prompts[0]?.prompt as Array<Record<string, unknown>>;
  expect(String(blocks[0].text)).toContain("Edit main.py, lines 2–5: rename x to count");
  expect(blocks[1]).toMatchObject({ type: "resource", resource: { uri: "file:///tmp/e2e-repo/main.py#L2-L5" } });

  await page.keyboard.press("Control+Enter");
  await expect(bar).toBeHidden();
  await expect(page.locator(".inline-removed-line")).toHaveCount(0);
  expect(state.reviewed).toEqual([["_agentforge/hunks/accept", ["h1", "h2"]]]);
});

test("inline edit rejects by keyboard", async ({ page }) => {
  const { state, lines } = await setup(page);
  const bar = await runInlineEdit(page, lines);
  await page.keyboard.press("Control+Backspace");
  await expect(bar).toBeHidden();
  expect(state.reviewed).toEqual([["_agentforge/hunks/reject", ["h1", "h2"]]]);
  await expect(lines).toContainText("return x");
});

test("selection actions ask, explain and cancel from the editor", async ({ page }) => {
  const { state, lines } = await setup(page);
  await lines.click();
  await page.keyboard.press("Control+Home");
  await page.keyboard.press("Shift+ArrowDown");
  await page.keyboard.press("Control+l");
  const chips = page.getByRole("list", { name: "Attached context" });
  await expect(chips).toContainText("Selection, main.py line 1");
  await expect(page.getByLabel("Agent prompt")).toBeFocused();

  // Select again from the keyboard and open the menu with Shift+F10, so a
  // mouse click cannot move the cursor out of the selection.
  await lines.click();
  await page.keyboard.press("Control+Home");
  await page.keyboard.press("Shift+End");
  await page.keyboard.press("Shift+F10");
  const explain = page.getByRole("menuitem", { name: "Agent: Explain this" });
  // Monaco's menu ignores clicks for a moment after it opens; click until it closes.
  await expect(async () => {
    await explain.click({ timeout: 1000 });
    await expect(explain).toBeHidden({ timeout: 500 });
  }).toPass();
  await expect.poll(() => state.prompts.length).toBe(1);
  const blocks = state.prompts[0]?.prompt as Array<Record<string, unknown>>;
  expect(String(blocks[0].text)).toContain("Explain what the attached code does");
});
