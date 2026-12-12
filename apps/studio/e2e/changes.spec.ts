import { expect, test } from "@playwright/test";
import { type AcpRequest, connect, mockBridge } from "./bridge";

const hunk = (id: string, start: number, before: string, after: string) => ({
  id,
  oldStart: start,
  oldLines: 1,
  newStart: start,
  newLines: 1,
  lines: [
    { kind: " ", text: `line ${start - 1}` },
    { kind: "-", text: before },
    { kind: "+", text: after },
    { kind: " ", text: `line ${start + 1}` },
  ],
});

test("rejecting one hunk keeps the others", async ({ page }) => {
  let hunks = [hunk("h1", 2, "line 2", "line two"), hunk("h2", 18, "line 18", "line eighteen")];
  const rejected: AcpRequest["params"][] = [];
  await mockBridge(page, { layout: null }, (msg, reply) => {
    if (msg.method === "_agentforge/checkpoints/diff") {
      reply({
        enabled: true,
        baseId: "base",
        turns: [{ turn: 1, prompt: "spell out the numbers" }],
        files: hunks.length ? [{ path: "main.py", status: "modified", binary: false, turn: 1, hunks }] : [],
      });
    } else if (msg.method === "_agentforge/hunks/reject") {
      rejected.push(msg.params);
      const ids = (msg.params?.hunks as string[]) ?? [];
      hunks = hunks.filter((h) => !ids.includes(h.id));
      reply({ applied: ids, stale: [] });
    } else {
      return false;
    }
    return true;
  });
  await connect(page);

  const changes = page.getByRole("button", { name: "Changes", exact: true });
  await expect(changes).toBeEnabled();
  await changes.click();
  const pane = page.getByRole("region", { name: "Changes to review" });
  await expect(pane.getByText("2 to review in 1 file")).toBeVisible();
  await expect(pane.getByText("spell out the numbers")).toBeVisible();

  // The Changes button is a toggle: a second click goes back to the files.
  await changes.click();
  await expect(pane).toBeHidden();
  await expect(changes).toHaveAttribute("aria-pressed", "false");
  await changes.click();
  await expect(pane.getByText("2 to review in 1 file")).toBeVisible();

  await pane.locator(".changes-hunk").filter({ hasText: "line two" }).getByRole("button", { name: "Reject" }).click();

  await expect(pane.getByText("1 to review in 1 file")).toBeVisible();
  await expect(pane.getByText("line two")).toHaveCount(0);
  await expect(pane.getByText("line eighteen")).toBeVisible();
  expect(rejected).toEqual([{ sessionId: "s1", hunks: ["h1"] }]);
  await expect(page.getByText("Rejected 1 change")).toBeVisible();
});

test("staged mode keeps changes out of the folder until accepted", async ({ page }) => {
  let staged = false;
  let hunks = [hunk("h1", 2, "line 2", "line two")];
  const calls: AcpRequest["params"][] = [];
  await mockBridge(page, { layout: null }, (msg, reply) => {
    if (msg.method === "_agentforge/checkpoints/diff") {
      reply({
        enabled: true,
        staged,
        workDir: staged ? "/home/me/.agent-forge/staging/abc" : "/tmp/e2e-repo",
        baseId: null,
        turns: [{ turn: 1, prompt: "spell out the numbers" }],
        files: staged && hunks.length ? [{ path: "main.py", status: "modified", binary: false, turn: 1, hunks }] : [],
      });
    } else if (msg.method === "_agentforge/staged") {
      calls.push(msg.params);
      staged = Boolean(msg.params?.enabled);
      if (!staged) hunks = [];
      reply({ staged, workDir: staged ? "/home/me/.agent-forge/staging/abc" : "/tmp/e2e-repo" });
    } else {
      return false;
    }
    return true;
  });
  await connect(page);

  await page.getByRole("button", { name: "Changes" }).click();
  const pane = page.getByRole("region", { name: "Changes to review" });
  await pane.getByRole("radio", { name: "Staged" }).click();
  await expect(pane.getByRole("radio", { name: "Staged" })).toHaveAttribute("aria-checked", "true");
  await expect(pane.getByText("/home/me/.agent-forge/staging/abc")).toBeVisible();
  await expect(page.getByRole("button", { name: /Staged · 1/ })).toBeVisible();

  // Going back to live with a change still staged asks first.
  await pane.getByRole("radio", { name: "Live" }).click();
  await expect(pane.getByRole("alert")).toContainText("1 staged change is not in your folder yet");
  await pane.getByRole("button", { name: "Discard and switch" }).click();
  await expect(pane.getByRole("radio", { name: "Live" })).toHaveAttribute("aria-checked", "true");
  expect(calls).toEqual([
    { sessionId: "s1", enabled: true, discard: false },
    { sessionId: "s1", enabled: false, discard: true },
  ]);
});
