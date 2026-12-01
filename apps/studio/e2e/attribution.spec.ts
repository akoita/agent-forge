import { expect, test } from "@playwright/test";
import { type AcpRequest, connect, mockBridge } from "./bridge";

const content = Array.from({ length: 12 }, (_, n) => `line ${n + 1}`).join("\n") + "\n";

test("the gutter marks agent lines, links the receipt, and clears by command", async ({ page }) => {
  let ranges = [{ start: 2, end: 3, turn: 1, toolCallId: "c1" }];
  const asked: AcpRequest["params"][] = [];
  await page.route("**/workspace/file**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ path: "main.py", content, size: content.length, mtime_ns: 1 }),
    }),
  );
  await mockBridge(page, { layout: null }, (msg, reply) => {
    if (msg.method === "_agentforge/attribution") {
      asked.push(msg.params);
      reply({
        enabled: true,
        ranges,
        turns: [
          {
            turn: 1,
            prompt: "spell out the numbers",
            verification: { command: "pytest -q", passed: true, reason: "" },
          },
        ],
      });
    } else if (msg.method === "_agentforge/attribution/clear") {
      ranges = [];
      reply({ cleared: true });
    } else {
      return false;
    }
    return true;
  });
  await connect(page);

  await page.getByRole("complementary", { name: "Workspace Explorer" }).getByText("main.py").click();
  const marks = page.locator(".agent-line-glyph");
  await expect(marks).toHaveCount(2);
  expect(asked).toContainEqual({ sessionId: "s1", path: "main.py" });

  await marks.first().hover();
  const hover = page.locator(".monaco-hover").filter({ hasText: "Agent, turn 1" });
  await expect(hover).toBeVisible();
  await expect(hover).toContainText("spell out the numbers");
  await expect(hover).toContainText("Verified: pytest -q passed");
  await hover.getByRole("link", { name: "Show the turn's receipt" }).click();
  // No receipt is on screen in this mock, so Studio says where receipts come from.
  await expect(page.getByText("Turn 1's receipt is not in this view")).toBeVisible();

  await page.keyboard.press("Control+Shift+P");
  const palette = page.getByRole("dialog", { name: "Command palette" });
  await expect(palette).toBeVisible();
  await page.keyboard.type("Clear the agent's line marks");
  await page.keyboard.press("Enter");
  await expect(palette).toBeHidden();
  await expect(marks).toHaveCount(0);
  await expect(page.getByText("Cleared the agent's line marks")).toBeVisible();
});
