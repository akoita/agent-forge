import { expect, test } from "@playwright/test";
import { type AcpRequest, connect, mockBridge } from "./bridge";

const content = "def greet(name):\n    return f'hi {name}'\n\n\nprint(greet('you'))\n";

test("@ attaches a selection and a symbol without typing a path", async ({ page }) => {
  const prompts: AcpRequest["params"][] = [];
  await page.route("**/workspace/file**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ path: "main.py", content, size: content.length, mtime_ns: 1 }),
    }),
  );
  await page.route("**/workspace/symbols", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        symbols: [
          { name: "greet", kind: "function", path: "main.py", line: 1, parent: null, signature: "def greet(name)" },
        ],
        truncated: false,
      }),
    }),
  );
  await mockBridge(page, { layout: null }, (msg, reply) => {
    if (msg.method !== "session/prompt") return false;
    prompts.push(msg.params);
    reply({ stopReason: "end_turn" });
    return true;
  });
  await connect(page);

  // Select the function body in the editor.
  await page.getByRole("complementary", { name: "Workspace Explorer" }).getByText("main.py").click();
  const editor = page.locator(".monaco-editor .view-lines");
  await expect(editor).toContainText("greet");
  await editor.click();
  await page.keyboard.press("Control+Home");
  await page.keyboard.press("Shift+ArrowDown");
  await page.keyboard.press("Shift+ArrowDown");

  const box = page.getByLabel("Agent prompt");
  await box.click();
  await box.pressSequentially("Explain @");
  const menu = page.getByRole("listbox", { name: "Context to attach" });
  await expect(menu.getByRole("option").first()).toContainText("Selection, main.py lines 1–2");
  await page.screenshot({ path: "test-results/mentions-picker.png" });
  await page.keyboard.press("Enter");
  await box.pressSequentially("and @gre");
  await expect(menu.getByRole("option").first()).toContainText("greet");
  await page.keyboard.press("Enter");

  const chips = page.getByRole("list", { name: "Attached context" }).first();
  await expect(chips).toContainText("Selection, main.py lines 1–2");
  await expect(chips).toContainText("greet");
  await page.keyboard.press("Enter");

  await expect.poll(() => prompts.length).toBe(1);
  const blocks = prompts[0]?.prompt as Array<Record<string, unknown>>;
  expect(blocks[0]).toEqual({ type: "text", text: "Explain and @greet" });
  expect(blocks[1]).toEqual({
    type: "resource",
    resource: {
      uri: "file:///tmp/e2e-repo/main.py#L1-L2",
      mimeType: "text/plain",
      text: "def greet(name):\n    return f'hi {name}'\n",
    },
  });
  expect(blocks[2]).toEqual({
    type: "resource_link",
    uri: "file:///tmp/e2e-repo/main.py#L1",
    name: "greet",
    description: "def greet(name)",
  });
  // The sent message shows what it carried.
  const sent = page.locator(".timeline-user").last();
  await expect(sent.getByRole("list", { name: "Attached context" })).toContainText("greet");
});
