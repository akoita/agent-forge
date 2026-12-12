import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { ToolCallEntry } from "../components/ToolCallCard";
import { RUN_CHECKS_PROMPT, VerificationPanel } from "../components/VerificationPanel";
import type { TimelineEntry } from "../hooks/useAcpSession";
import {
  findFailingTests,
  findFailureLocations,
  fixPrompt,
  latestVerificationRun,
  type VerificationRun,
} from "../utils/verification";

const PYTEST_LOG = `============================= FAILURES =============================
______________________________ test_add ______________________________

    def test_add():
>       assert add(2, 3) == 5
E       assert -1 == 5

/workspace/tests/test_calc.py:4: AssertionError
Traceback (most recent call last):
  File "/workspace/calc.py", line 2, in add
  File "/usr/lib/python3.12/site-packages/pluggy/_hooks.py", line 513, in __call__
=========================== short test summary info ============================
FAILED tests/test_calc.py::test_add - assert -1 == 5
1 failed in 0.02s
`;

function command(id: string, cmd: string, status: ToolCallEntry["status"], text: string, exit: number): ToolCallEntry {
  return {
    kind: "tool",
    id,
    toolCallId: id,
    title: "run_shell",
    toolKind: "execute",
    status,
    rawInput: { command: cmd },
    content: [{ type: "content", content: { type: "text", text } }],
    locations: [],
    rawOutput: { exit_code: exit, duration_ms: 900 },
  };
}

const failedRun: VerificationRun = {
  command: "pytest -q",
  output: PYTEST_LOG,
  exitCode: 1,
  durationMs: 900,
  running: false,
};

describe("verification log parsing", () => {
  it("finds the failing tests and the user's file locations", () => {
    expect(findFailingTests(PYTEST_LOG)).toEqual(["tests/test_calc.py::test_add"]);
    expect(findFailureLocations(PYTEST_LOG).map((l) => `${l.path}:${l.line}`)).toEqual([
      "tests/test_calc.py:4",
      "calc.py:2",
    ]);
  });

  it("reads unittest failures and ignores summary counts", () => {
    const log =
      "FAIL: test_add (test_calc.T.test_add)\nERROR: test_sub (test_calc.T)\n" +
      '  File "/workspace/test_calc.py", line 7, in test_add\nFAILED (failures=1)\n';
    expect(findFailingTests(log)).toEqual(["test_calc.T.test_add", "test_calc.T.test_sub"]);
    expect(findFailureLocations(log).map((l) => `${l.path}:${l.line}`)).toEqual(["test_calc.py:7"]);
  });

  it("reads JS stack frames and Vitest failures", () => {
    const log = " FAIL  src/calc.test.ts > adds\n × adds 3ms\n    at Object.<anonymous> (src/calc.test.ts:7:19)\n";
    expect(findFailureLocations(log).map((l) => `${l.path}:${l.line}`)).toEqual(["src/calc.test.ts:7"]);
    expect(findFailingTests(log)).toEqual(["src/calc.test.ts > adds", "adds"]);
  });

  it("picks the latest turn's failed command over a later passing one", () => {
    const timeline: TimelineEntry[] = [
      { kind: "user", id: "u1", text: "old" },
      command("old", "make old", "failed", "old failure", 2),
      { kind: "user", id: "u2", text: "fix" },
      command("a", "pytest -q", "failed", PYTEST_LOG, 1),
      command("b", "git status", "completed", "clean", 0),
    ];
    expect(latestVerificationRun(timeline)).toMatchObject({ command: "pytest -q", exitCode: 1, durationMs: 900 });
    expect(latestVerificationRun([{ kind: "user", id: "u", text: "hi" }])).toBeNull();
  });

  it("seeds a fix prompt with the end of the log", () => {
    const prompt = fixPrompt(failedRun);
    expect(prompt).toMatch(/^`pytest -q` failed with exit code 1:/);
    expect(prompt).toContain("FAILED tests/test_calc.py::test_add");
    expect(prompt).toContain("run `pytest -q` again to confirm");
  });
});

describe("verification panel", () => {
  it("shows the command, failures, locations and full log", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(<VerificationPanel run={failedRun} onClose={vi.fn()} onOpenLocation={onOpen} onAskFix={vi.fn()} />);
    const panel = screen.getByRole("region", { name: "Verification" });
    expect(panel).toHaveFocus();
    expect(panel).toHaveTextContent("$ pytest -q");
    expect(screen.getByRole("status")).toHaveTextContent("failed (exit 1) · 0.9s");
    expect(panel).toHaveTextContent("tests/test_calc.py::test_add");
    expect(screen.getByLabelText("Output of pytest -q")).toHaveTextContent("1 failed in 0.02s");
    await user.click(screen.getByRole("button", { name: "tests/test_calc.py:4" }));
    expect(onOpen).toHaveBeenCalledWith("tests/test_calc.py", 4);
  });

  it("reruns the command and shows the new result", async () => {
    const user = userEvent.setup();
    const onRerun = vi
      .fn()
      .mockResolvedValue({ command: "pytest -q", exitCode: 0, output: "1 passed in 0.01s\n", durationMs: 400 });
    render(
      <VerificationPanel run={failedRun} onClose={vi.fn()} onOpenLocation={vi.fn()} onRerun={onRerun} onAskFix={vi.fn()} />,
    );
    await user.click(screen.getByRole("button", { name: "Rerun" }));
    expect(onRerun).toHaveBeenCalledWith("pytest -q");
    expect(await screen.findByText("passed · 0.4s")).toBeInTheDocument();
    expect(screen.getByLabelText("Output of pytest -q")).toHaveTextContent("1 passed");
    expect(screen.queryByRole("button", { name: "Ask agent to fix" })).not.toBeInTheDocument();
  });

  it("shows why a rerun could not run", async () => {
    const user = userEvent.setup();
    const onRerun = vi.fn().mockRejectedValue(new Error("That agent sandbox is not running."));
    render(
      <VerificationPanel run={failedRun} onClose={vi.fn()} onOpenLocation={vi.fn()} onRerun={onRerun} onAskFix={vi.fn()} />,
    );
    await user.click(screen.getByRole("button", { name: "Rerun" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That agent sandbox is not running.");
  });

  it("asks the agent to fix a failure, and closes with Escape", async () => {
    const user = userEvent.setup();
    const onAskFix = vi.fn();
    const onClose = vi.fn();
    render(<VerificationPanel run={failedRun} onClose={onClose} onOpenLocation={vi.fn()} onAskFix={onAskFix} />);
    await user.click(screen.getByRole("button", { name: "Ask agent to fix" }));
    expect(onAskFix).toHaveBeenCalledWith(fixPrompt(failedRun));
    screen.getByRole("region", { name: "Verification" }).focus();
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });

  it("explains what shows here and offers to run the tests when no check ran", async () => {
    const user = userEvent.setup();
    const onAskFix = vi.fn();
    render(<VerificationPanel run={null} onClose={vi.fn()} onOpenLocation={vi.fn()} onAskFix={onAskFix} />);
    expect(screen.getByText(/No check has run yet/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Ask the agent to run the tests" }));
    expect(onAskFix).toHaveBeenCalledWith(RUN_CHECKS_PROMPT);
  });
});
