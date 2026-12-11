import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { PromptComposer } from "../components/PromptComposer";
import type { SessionConfigOption } from "../types/acp";

const option = (id: string, currentValue: string, values: string[]): SessionConfigOption => ({
  id,
  name: id === "access" ? "Access" : id === "mode" ? "Mode" : "Model",
  type: "select",
  currentValue,
  options: values.map((value) => ({ value, name: value })),
});

function renderWith(access: string) {
  const onChangeConfig = vi.fn();
  render(
    <PromptComposer
      sessionId="s1"
      enabled
      promptRunning={false}
      availableCommands={[]}
      configOptions={[
        option("mode", "code", ["code", "ask"]),
        option("access", access, ["review", "boundary", "auto", "full"]),
        option("model", "claude-haiku-5-5", ["claude-haiku-5-5"]),
      ]}
      imageInputSupported={false}
      files={[]}
      history={[]}
      onChangeConfig={onChangeConfig}
      onSend={vi.fn()}
      onCancel={vi.fn()}
    />,
  );
  return onChangeConfig;
}

describe("access level chip", () => {
  it("sits next to the model, ahead of the mode", async () => {
    const onChangeConfig = renderWith("boundary");
    expect(screen.getByRole("combobox", { name: "Access" })).toBeInTheDocument();
    const names = screen.getAllByRole("combobox").map((el) => el.getAttribute("aria-label"));
    expect(names.indexOf("Access")).toBe(names.indexOf("Model") + 1);
    expect(names.indexOf("Mode")).toBeGreaterThan(names.indexOf("Access"));
    await userEvent.setup().selectOptions(screen.getByRole("combobox", { name: "Access" }), "auto");
    expect(onChangeConfig).toHaveBeenCalledWith("access", "auto");
  });

  it("draws Full access in the warning color", () => {
    renderWith("full");
    const chip = screen.getByRole("combobox", { name: "Access" }).closest("label");
    expect(chip).toHaveClass("is-warning");
  });
});
