import { expect, test } from "@playwright/test";
import { type AcpRequest, connect, mockBridge } from "./bridge";

test("rewinding a turn's files sends its checkpoint and reports what was restored", async ({ page }) => {
  const rewinds: AcpRequest["params"][] = [];
  await mockBridge(page, { layout: null }, (msg, reply) => {
    if (msg.method === "session/prompt") {
      reply({ stopReason: "end_turn" });
    } else if (msg.method === "_agentforge/checkpoints/list") {
      reply({
        enabled: true,
        checkpoints: [
          { id: "cp-edit", sessionId: "s1", turn: 1, kind: "edit", createdAt: 2, toolCallId: "call-1", label: "", skipped: [] },
          { id: "cp-turn", sessionId: "s1", turn: 1, kind: "turn", createdAt: 1, toolCallId: "", label: "", skipped: [] },
        ],
      });
    } else if (msg.method === "_agentforge/rewind") {
      rewinds.push(msg.params);
      reply({ restored: ["main.py"], deleted: ["new.py"], undoCheckpointId: "cp-undo" });
    } else {
      return false;
    }
    return true;
  });
  await connect(page);

  await page.getByLabel("Agent prompt").fill("rename the helper");
  await page.keyboard.press("Enter");
  const userTurn = page.locator(".timeline-user").filter({ hasText: "rename the helper" });
  await expect(userTurn).toBeVisible();

  await userTurn.hover();
  await userTurn.getByRole("button", { name: "Rewind" }).click();
  const menu = page.getByRole("menu", { name: "Rewind turn 1" });
  await expect(menu.getByRole("menuitem")).toHaveCount(3);
  // The first choice takes focus, so the keyboard works straight away.
  await expect(menu.getByRole("menuitem").first()).toBeFocused();
  await menu.getByRole("menuitem", { name: /Rewind files only/ }).click();

  await expect(page.getByText("Rewound turn 1: 2 files restored")).toBeVisible();
  expect(rewinds).toEqual([{ sessionId: "s1", checkpointId: "cp-turn", scope: "code" }]);
  await expect(menu).toBeHidden();
});
