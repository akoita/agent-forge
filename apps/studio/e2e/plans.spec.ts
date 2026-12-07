import { expect, test } from "@playwright/test";
import { type AcpRequest, connect, mockBridge } from "./bridge";

const LAYOUT = { editorWidth: 50, explorerWidth: 240, explorerCollapsed: true, focus: "agent" };

const modeOption = (value: string) => ({
  id: "mode",
  name: "Mode",
  type: "select",
  currentValue: value,
  options: [
    { value: "code", name: "Code" },
    { value: "ask", name: "Ask / Read-Only" },
    { value: "plan", name: "Plan" },
  ],
});

interface Comment {
  id: string;
  text: string;
  at: string;
  delivered: boolean;
}

function planDoc(comments: Comment[], done = false) {
  const status = done ? "completed" : "pending";
  return {
    revision: comments.length ? 2 : 1,
    agentRevision: 1,
    nextId: 4,
    steps: [
      {
        id: "s1",
        title: "Add a greet() helper that returns the greeting",
        check: "pytest -q tests/test_greet.py",
        status,
        comments,
        ...(done ? { lastCheck: { result: "met", turn: 2, exitCode: 0 } } : {}),
      },
      {
        id: "s2",
        title: "Print the greeting from main.py and document it in the README so new contributors find it",
        check: "python main.py",
        status,
        comments: [],
        ...(done ? { lastCheck: { result: "failed", turn: 2, exitCode: 1 } } : {}),
      },
      { id: "s3", title: "Summarize the change", check: "", status, comments: [] },
    ],
  };
}

const planUpdate = (doc: unknown) => ({
  sessionId: "s1",
  update: { sessionUpdate: "plan", entries: [], _meta: { agentForge: { plan: doc } } },
});

test("Plan mode: comment on a step, then carry out the plan and see its checks", async ({ page }) => {
  const comments: AcpRequest["params"][] = [];
  const prompts: AcpRequest["params"][] = [];
  const modes: unknown[] = [];
  let stored: Comment[] = [];
  await mockBridge(page, { layout: LAYOUT }, (msg, reply, notify) => {
    const p = msg.params ?? {};
    if (msg.method === "session/new") {
      reply({ sessionId: "s1", configOptions: [modeOption("plan")] });
    } else if (msg.method === "session/set_config_option") {
      modes.push(p.value);
      reply({ configOptions: [modeOption(String(p.value))] });
    } else if (msg.method === "_agentforge/plan/comment") {
      comments.push(p);
      stored = [{ id: "c4", text: String(p.text), at: "2026-12-07T10:00:00+00:00", delivered: false }];
      reply({ sessionId: "s1", plan: planDoc(stored) });
    } else if (msg.method === "session/prompt") {
      prompts.push(p);
      if (prompts.length === 1) {
        notify("session/update", planUpdate(planDoc([])));
        reply({ stopReason: "end_turn" });
      } else {
        notify("session/update", planUpdate(planDoc(stored.map((c) => ({ ...c, delivered: true })), true)));
        reply({
          stopReason: "end_turn",
          _meta: {
            runId: "r2",
            agentForge: {
              receipt: {
                files: [{ path: "greet.py", added: 6, removed: 0, edits: 1 }],
                commands: [{ command: "pytest -q tests/test_greet.py", exit_code: 0, duration_ms: 700 }],
                verification: null,
                tokens: { prompt: 900, completion: 200, total: 1100 },
                cost_usd: 0.002,
                duration_seconds: 12,
                tool_calls: 6,
                state: "completed",
                plan: [
                  { id: "s1", title: "Add a greet() helper", check: "pytest -q tests/test_greet.py", status: "completed", result: "met", unproven: false },
                  { id: "s2", title: "Print the greeting", check: "python main.py", status: "completed", result: "failed", unproven: true },
                ],
              },
            },
          },
        });
      }
    } else return false;
    return true;
  });
  await connect(page);

  const panel = page.getByRole("region", { name: "Plan" });
  await expect(panel.getByText("Plan mode")).toBeVisible();
  await page.getByLabel("Agent prompt").fill("Add a greeting");
  await page.keyboard.press("Enter");
  await expect(panel.getByText("0 of 3 done")).toBeVisible();

  // A comment on step 1 waits for the agent; the bridge delivers it before the step runs.
  await panel.getByRole("button", { name: "Comment on step 1" }).click();
  await panel.getByRole("textbox", { name: "Your comment on step 1" }).fill("Write it to hello.txt");
  await page.keyboard.press("Control+Enter");
  await expect(panel.getByText("Waiting for the agent")).toBeVisible();
  expect(comments).toEqual([{ sessionId: "s1", stepId: "s1", text: "Write it to hello.txt" }]);

  await panel.getByRole("button", { name: "Carry out the plan" }).click();
  await expect(panel.getByText("3 of 3 done")).toBeVisible();
  expect(modes).toEqual(["code"]);
  expect(prompts.at(-1)?.prompt).toEqual([{ type: "text", text: "Carry out the plan, one step at a time." }]);
  await expect(panel.getByText("Read by the agent")).toBeVisible();
  await expect(panel.getByText("Marked done, but its check has not passed.")).toBeVisible();
  const checks = page.getByRole("list", { name: "Plan checks" });
  await expect(checks.getByRole("listitem")).toHaveCount(2);
  await expect(checks.getByText("Marked done without proof")).toBeVisible();
});

test("editing the plan sends the steps in their new order", async ({ page }) => {
  const edits: AcpRequest["params"][] = [];
  await mockBridge(page, { layout: LAYOUT }, (msg, reply, notify) => {
    const p = msg.params ?? {};
    if (msg.method === "session/new") {
      reply({ sessionId: "s1", configOptions: [modeOption("plan")] });
    } else if (msg.method === "session/prompt") {
      notify("session/update", planUpdate(planDoc([])));
      reply({ stopReason: "end_turn" });
    } else if (msg.method === "_agentforge/plan/edit") {
      edits.push(p);
      reply({ sessionId: "s1", plan: planDoc([]) });
    } else return false;
    return true;
  });
  await connect(page);
  await page.getByLabel("Agent prompt").fill("Add a greeting");
  await page.keyboard.press("Enter");
  const panel = page.getByRole("region", { name: "Plan" });
  await panel.getByRole("button", { name: "Edit steps" }).click();
  await panel.getByRole("button", { name: "Move step 2 up" }).click();
  await panel.getByRole("button", { name: "Delete step 3" }).click();
  await panel.getByLabel("Step 1 check command").fill("python main.py --name Ada");
  await panel.getByRole("button", { name: "Save plan" }).click();
  await expect(panel.getByRole("button", { name: "Save plan" })).toHaveCount(0);
  expect(edits).toEqual([
    {
      sessionId: "s1",
      steps: [
        {
          id: "s2",
          title: "Print the greeting from main.py and document it in the README so new contributors find it",
          check: "python main.py --name Ada",
        },
        { id: "s1", title: "Add a greet() helper that returns the greeting", check: "pytest -q tests/test_greet.py" },
      ],
    },
  ]);
});

for (const theme of ["dark", "light"] as const) {
  for (const width of [1280, 1920]) {
    test(`plan document with comments and checks (${theme}, ${width})`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await mockBridge(page, { layout: { ...LAYOUT, theme } }, (msg, reply, notify) => {
        if (msg.method === "session/new") {
          reply({ sessionId: "s1", configOptions: [modeOption("code")] });
        } else if (msg.method === "session/prompt") {
          const doc = planDoc([
            { id: "c4", text: "Use an f-string, not concatenation.", at: "2026-12-07T10:00:00+00:00", delivered: true },
          ]);
          doc.steps[0] = { ...doc.steps[0], status: "completed", lastCheck: { result: "met", turn: 1, exitCode: 0 } };
          doc.steps[1] = { ...doc.steps[1], status: "in_progress" };
          doc.steps[1].comments = [
            { id: "c5", text: "Keep the README change to one line.", at: "2026-12-07T10:01:00+00:00", delivered: false },
          ];
          notify("session/update", planUpdate(doc));
          reply({ stopReason: "end_turn" });
        } else return false;
        return true;
      });
      await connect(page);
      await page.getByLabel("Agent prompt").fill("Add a greeting");
      await page.keyboard.press("Enter");
      const panel = page.getByRole("region", { name: "Plan" });
      await expect(panel.getByText("1 of 3 done")).toBeVisible();
      await expect(panel).toHaveScreenshot(`plan-${theme}-${width}.png`, { animations: "disabled", caret: "hide" });
    });
  }
}
