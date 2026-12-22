import { expect, test, type Page, type Route } from "@playwright/test";
import { connect, mockBridge } from "./bridge";

const LAYOUT = { editorWidth: 40, explorerWidth: 240, explorerCollapsed: false, focus: "agent" };

const SWARM_ID = "swm-0123abcd99";
const A = "tkt-1111111111";
const B = "tkt-2222222222";

type SwarmState = "selecting" | "ready" | "integrated";

function swarm(state: SwarmState, chosen = "") {
  const memberStatus = (id: string) => (state === "integrated" ? (id === chosen ? "merged" : "cancelled") : "ready");
  return {
    id: SWARM_ID,
    title: "Add clamp",
    goal: "Add clamp(value, low, high) to mathx.py so test_mathx.py passes. Do not edit the tests.",
    pattern: "best_of_n",
    state,
    detail: state === "integrated" ? "Merged Attempt 2." : state === "ready" ? "Chose Attempt 2." : "2 of 2 members ready.",
    caps: { members: 2, max_cost_usd: 0.5, max_minutes: 10, max_tokens: null, stop_after_ready: null },
    usage: { tokens: 29_271, cost_usd: 0.001045, elapsed_seconds: 8.1 },
    members: [
      {
        title: "Attempt 1",
        role: "attempt",
        provider: "anthropic",
        model: "claude-haiku-5-5",
        thread_id: A,
        status: memberStatus(A),
        detail: "Independent check passed: `python -m pytest -q`",
        tokens: 14_633,
        cost_usd: 0.0005,
      },
      {
        title: "Attempt 2",
        role: "attempt",
        provider: "anthropic",
        model: "claude-haiku-5-5",
        thread_id: B,
        status: memberStatus(B),
        detail: "Independent check passed: `python -m pytest -q`",
        tokens: 14_638,
        cost_usd: 0.0005,
      },
    ],
    counts: { ready: 2 },
    selection: chosen ? { thread_id: chosen, title: "Attempt 2", by: "user", reason: "chosen in Studio" } : {},
    created_at: "2026-12-01T16:26:00Z",
    started_at: "2026-12-01T16:26:01Z",
    finished_at: state === "integrated" ? "2026-12-01T16:27:00Z" : "",
    live: false,
  };
}

function candidates(chosen = "") {
  return [
    {
      thread_id: A,
      title: "Attempt 1",
      provider: "anthropic",
      model: "claude-haiku-5-5",
      branch: `agent-forge/super/${A}-a1`,
      checked: true,
      check_summary: "Independent check passed: `python -m pytest -q`",
      diff: { files: 1, insertions: 6, deletions: 0 },
      note: "I added clamp(value, low, high) to mathx.py, and test_mathx.py now passes. I didn't touch the tests.",
      tokens: 14_633,
      cost_usd: 0.0005,
      chosen: chosen === A,
    },
    {
      thread_id: B,
      title: "Attempt 2",
      provider: "anthropic",
      model: "claude-haiku-5-5",
      branch: `agent-forge/super/${B}-a1`,
      checked: true,
      check_summary: "Independent check passed: `python -m pytest -q`",
      diff: { files: 1, insertions: 3, deletions: 0 },
      note: "Added clamp() as max(low, min(value, high)); both tests pass.",
      tokens: 14_638,
      cost_usd: 0.0005,
      chosen: chosen === B,
    },
  ];
}

const PATCHES: Record<string, string> = {
  [A]: [
    "--- a/mathx.py",
    "+++ b/mathx.py",
    "@@ -1,2 +1,8 @@",
    " def add(a, b):",
    "     return a + b",
    "+",
    "+def clamp(value, low, high):",
    '+    """Return value limited to the range [low, high]."""',
    "+    if value < low:",
    "+        return low",
    "+    return high if value > high else value",
  ].join("\n"),
  [B]: [
    "--- a/mathx.py",
    "+++ b/mathx.py",
    "@@ -1,2 +1,5 @@",
    " def add(a, b):",
    "     return a + b",
    "+",
    "+def clamp(value, low, high):",
    "+    return max(low, min(value, high))",
  ].join("\n"),
};

const json = (route: Route, body: unknown) =>
  route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });

/** A bridge with one finished best-of-N swarm that can be chosen and merged. */
async function mockSwarm(page: Page): Promise<{ calls: string[] }> {
  const calls: string[] = [];
  let state: SwarmState = "selecting";
  let chosen = "";
  await page.route("**/workspace/super/threads", (route) =>
    json(route, {
      threads: [],
      counts: {},
      settings: {
        verify_command: null,
        configured_verify_command: "",
        effective_verify_command: "",
        provider: "",
        model: "",
        auto_integrate: false,
      },
    }),
  );
  await page.route("**/workspace/super/swarms", (route) =>
    json(route, { enabled: true, swarms: [swarm(state, chosen)] }),
  );
  await page.route(`**/workspace/super/swarms/${SWARM_ID}`, (route) =>
    json(route, { swarm: swarm(state, chosen), candidates: state === "integrated" ? [] : candidates(chosen) }),
  );
  await page.route(`**/workspace/super/swarms/${SWARM_ID}/select`, (route) => {
    const body = route.request().postDataJSON() as { thread_id: string };
    calls.push(`select ${body.thread_id}`);
    chosen = body.thread_id;
    state = "ready";
    return json(route, { swarm: swarm(state, chosen), candidates: candidates(chosen) });
  });
  await page.route(`**/workspace/super/swarms/${SWARM_ID}/integrate`, (route) => {
    calls.push("integrate");
    state = "integrated";
    return json(route, { swarm: swarm(state, chosen), candidates: [] });
  });
  await page.route("**/workspace/super/ticket/*/diff", (route) => {
    const id = route.request().url().split("/ticket/")[1].split("/")[0];
    return json(route, { ticket_id: id, branch: "", verification_summary: "", files: [], patch: PATCHES[id] ?? "" });
  });
  return { calls };
}

test("compares a best-of-N swarm side by side, then merges the chosen member", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockBridge(page, { layout: { ...LAYOUT, theme: "dark" } });
  const { calls } = await mockSwarm(page);
  await connect(page);

  // Reachable from the command palette.
  await page.keyboard.press("Control+Shift+P");
  await page.keyboard.type("Show swarms");
  await page.keyboard.press("Enter");

  const view = page.getByLabel("Swarm Add clamp", { exact: true });
  await expect(view.getByRole("heading", { name: "Add clamp" })).toBeVisible();
  const first = view.getByRole("article", { name: "Candidate Attempt 1" });
  const second = view.getByRole("article", { name: "Candidate Attempt 2" });
  await expect(first.getByLabel("Change")).toContainText("def clamp");
  await expect(second.getByLabel("Change")).toContainText("max(low, min(value, high))");
  await expect(second).toContainText("1 file, +3 −0");
  await expect(page).toHaveScreenshot("swarm-compare-dark.png", { animations: "disabled", caret: "hide" });

  await second.getByRole("button", { name: "Choose Attempt 2" }).click();
  await expect(second.getByText("Chosen")).toBeVisible();
  await view.getByRole("button", { name: "Merge Attempt 2" }).click();
  await expect(view.getByText("Merged Attempt 2.")).toBeVisible();
  await expect(view.getByRole("button", { name: /Stop swarm/ })).toHaveCount(0);
  expect(calls).toEqual([`select ${B}`, "integrate"]);
});

for (const theme of ["light", "contrast"] as const) {
  test(`renders the swarm compare view in the ${theme} theme`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await mockBridge(page, { layout: { ...LAYOUT, theme } });
    await mockSwarm(page);
    await connect(page);
    await page.keyboard.press("Control+Shift+P");
    await page.keyboard.type("Show swarms");
    await page.keyboard.press("Enter");
    const view = page.getByLabel("Swarm Add clamp", { exact: true });
    await expect(view.getByRole("article", { name: "Candidate Attempt 2" }).getByLabel("Change")).toContainText("clamp");
    await expect(page).toHaveScreenshot(`swarm-compare-${theme}.png`, { animations: "disabled", caret: "hide" });
  });
}

test("the header's Swarms chip explains swarms and turns them on for the folder", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockBridge(page, { layout: { ...LAYOUT, theme: "dark" } });
  let enabled = false;
  const posted: unknown[] = [];
  await page.route("**/workspace/super/swarms", (route) => json(route, { enabled, swarms: [] }));
  await page.route("**/workspace/super/swarms/settings", (route) => {
    const body = route.request().postDataJSON() as { enabled: boolean };
    posted.push(body);
    enabled = body.enabled;
    return json(route, { enabled, swarms: [] });
  });
  await connect(page);
  await page.getByRole("button", { name: "Super-Agent" }).click();

  const panel = page.getByRole("complementary", { name: "Super-Agent" });
  const chip = page.getByRole("group", { name: "Super-Agent controls" }).getByRole("button", { name: /Swarms/ });
  await expect(chip).toContainText("Experimental");
  await expect(chip).toContainText("off");
  // The chip sits in the header: no bar is added until it is opened.
  await expect(panel.getByRole("region", { name: "Swarms" })).toHaveCount(0);

  await chip.click();
  const menu = panel.getByRole("region", { name: "Swarms" });
  await expect(menu).toContainText("Off for this folder");
  await menu.getByRole("button", { name: "Turn on swarms" }).click();
  await expect(menu).toContainText("On for this folder");
  await expect(menu.getByRole("list", { name: "Try asking" })).toContainText("Try this three ways");
  await expect(chip).not.toContainText("off");
  expect(posted).toEqual([{ enabled: true }]);
  if (process.env.SWARM_SHOTS) await page.screenshot({ path: `${process.env.SWARM_SHOTS}/swarms-menu-on.png` });
});
