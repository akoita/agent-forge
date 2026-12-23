import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { RunMeter, formatCost, formatTokens } from "../components/RunMeter";
import type { UsageReport } from "../types/acp";

function report(overrides: Partial<UsageReport["usage"]> = {}, cheaper = true): UsageReport {
  return {
    sessionId: "s",
    runId: "r",
    usage: {
      totalTokens: 2820,
      budgetTokens: 2820,
      promptTokens: 2700,
      completionTokens: 120,
      costUsd: 0.25,
      elapsedSeconds: 12,
      llmCalls: 2,
      contextTokens: 1500,
      contextWindow: 200_000,
      maxTokens: 100_000,
      maxCostUsd: 1,
      maxDurationSeconds: null,
      model: "claude-sonnet-5-6",
      ...overrides,
    },
    cheaperModels: cheaper ? [{ value: "claude-haiku-5-5", name: "claude-haiku-5-5 (fast)" }] : [],
  };
}

describe("run meter", () => {
  it("shows context fill, tokens, cost and time against their limits", () => {
    render(<RunMeter report={report()} running={false} onSwitchModel={vi.fn()} />);
    const meter = screen.getByLabelText("Turn usage");
    expect(meter).toHaveTextContent("context 1.5k / 200k");
    expect(meter).toHaveTextContent("tokens 2.8k / 100k");
    expect(meter).toHaveTextContent("cost $0.250 / $1.00");
    expect(meter).toHaveTextContent("time 12s");
    expect(screen.getByRole("meter", { name: "cost used" })).toHaveAttribute("aria-valuenow", "25");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("warns at 80 percent of a budget and offers a cheaper model", async () => {
    const user = userEvent.setup();
    const onSwitchModel = vi.fn();
    render(<RunMeter report={report({ costUsd: 0.82 })} running={false} onSwitchModel={onSwitchModel} />);
    expect(screen.getByRole("status")).toHaveTextContent(
      "This turn used 82% of its cost budget on claude-sonnet-5-6.",
    );
    await user.click(screen.getByRole("button", { name: "Use claude-haiku-5-5 (fast) next" }));
    expect(onSwitchModel).toHaveBeenCalledWith("claude-haiku-5-5");
  });

  it("warns without an offer when no cheaper model is configured", () => {
    render(
      <RunMeter report={report({ totalTokens: 95_000, budgetTokens: 95_000 }, false)} running={false} onSwitchModel={vi.fn()} />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("95% of its token budget");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("measures the token limit with cached tokens at their budget weight", () => {
    const { rerender } = render(
      <RunMeter
        report={report({ totalTokens: 95_000, budgetTokens: 14_000 })}
        running={false}
        onSwitchModel={vi.fn()}
      />,
    );
    expect(screen.getByLabelText("Turn usage")).toHaveTextContent("tokens 14k / 100k");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();

    // Without a limit, the meter shows every token of the turn.
    rerender(
      <RunMeter
        report={report({ totalTokens: 95_000, budgetTokens: 14_000, maxTokens: null })}
        running={false}
        onSwitchModel={vi.fn()}
      />,
    );
    expect(screen.getByLabelText("Turn usage")).toHaveTextContent("tokens 95k");
  });

  it("stays hidden until the agent reports usage", () => {
    const { container } = render(<RunMeter report={null} running onSwitchModel={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("formats counts compactly", () => {
    expect(formatTokens(950)).toBe("950");
    expect(formatTokens(12_345)).toBe("12k");
    expect(formatTokens(1_000_000)).toBe("1.0M");
    expect(formatCost(0.0042)).toBe("$0.0042");
    expect(formatCost(3.5)).toBe("$3.50");
  });
});
