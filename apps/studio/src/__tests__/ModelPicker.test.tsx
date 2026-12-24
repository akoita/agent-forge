import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { GroupedOptions, ModelPicker } from "../components/ModelPicker";
import type { SessionConfigOption, SessionConfigSelectOption } from "../types/acp";

function model(
  value: string,
  company: string,
  provider: string,
  price?: [number, number],
): SessionConfigSelectOption {
  return {
    value,
    name: `${value} · ${provider}`,
    _meta: {
      agentForge: { company, provider, ...(price ? { inputPerMillion: price[0], outputPerMillion: price[1] } : {}) },
    },
  };
}

const options = [
  model("gpt-6.2-sol", "OpenAI", "openai", [2.5, 15]),
  model("claude-opus-5-5", "Anthropic", "anthropic", [4, 20]),
  model("claude-haiku-5-5", "Anthropic", "anthropic", [0.1, 0.5]),
  model("gemini-4-hydrogen", "Google", "gemini"),
  model("anthropic/claude-sonnet-5-5", "Anthropic", "openrouter", [2, 10]),
];

function renderPicker(currentValue = "claude-haiku-5-5", keyless: string[] = [], disabled = false) {
  const onChange = vi.fn();
  const option: SessionConfigOption = { id: "model", name: "Model", type: "select", currentValue, options };
  render(
    <ModelPicker
      option={option}
      title="Model"
      keylessProviders={new Set(keyless)}
      disabled={disabled}
      onChange={onChange}
    />,
  );
  return { onChange, chip: screen.getByRole("button", { name: /^Model:/ }), user: userEvent.setup() };
}

const companies = () => screen.getAllByRole("group").map((group) => group.getAttribute("aria-label"));

describe("ModelPicker", () => {
  it("groups the models by company, cheapest first, and says when a gateway serves one", async () => {
    const { chip, user } = renderPicker();
    await user.click(chip);
    expect(companies()).toEqual(["Anthropic", "Google", "OpenAI"]);
    const rows = within(screen.getByRole("group", { name: "Anthropic" })).getAllByRole("option");
    expect(rows.map((row) => row.querySelector(".model-picker-name")?.textContent)).toEqual([
      "claude-haiku-5-5",
      "claude-sonnet-5-5",
      "claude-opus-5-5",
    ]);
    expect(rows[1]).toHaveTextContent("via OpenRouter");
    expect(rows[0]).toHaveTextContent("$0.10 / $0.50");
    expect(rows[0]).toHaveAttribute("aria-selected", "true");
  });

  it("puts companies that need a key last and marks a keyless gateway on its own row", async () => {
    const { chip, user } = renderPicker("claude-haiku-5-5", ["gemini", "openrouter"]);
    await user.click(chip);
    expect(companies()).toEqual(["Anthropic", "OpenAI", "Google"]);
    expect(screen.getByRole("group", { name: "Google" })).toHaveTextContent("Needs an API key");
    expect(screen.getByRole("option", { name: /gemini-4-hydrogen/ })).toHaveTextContent("No key");
    expect(screen.getByRole("option", { name: /via OpenRouter/ })).toHaveTextContent("No key");
    expect(screen.getByRole("option", { name: /claude-opus/ })).not.toHaveTextContent("No key");
  });

  it("filters by company and picks with the keyboard", async () => {
    const { chip, user, onChange } = renderPicker();
    await user.click(chip);
    expect(screen.getByRole("combobox", { name: "Filter models" })).toHaveFocus();
    await user.keyboard("anthropic");
    expect(companies()).toEqual(["Anthropic"]);
    await user.keyboard("{ArrowDown}{Enter}");
    expect(onChange).toHaveBeenCalledWith("anthropic/claude-sonnet-5-5");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(chip).toHaveFocus();
  });

  it("says when nothing matches, and Escape closes without a change", async () => {
    const { chip, user, onChange } = renderPicker();
    await user.click(chip);
    await user.keyboard("nothing-like-this{Enter}");
    expect(screen.getByText(/No model matches/)).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("names the route on the chip and stays shut while a turn runs", async () => {
    const { chip, user } = renderPicker("anthropic/claude-sonnet-5-5", [], true);
    expect(chip).toHaveAccessibleName("Model: claude-sonnet-5-5 via OpenRouter");
    await user.click(chip);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("groups a native select the same way", () => {
    render(
      <select aria-label="Retry">
        <GroupedOptions options={options} />
      </select>,
    );
    expect(within(screen.getByRole("group", { name: "Anthropic" })).getAllByRole("option")).toHaveLength(3);
  });
});
