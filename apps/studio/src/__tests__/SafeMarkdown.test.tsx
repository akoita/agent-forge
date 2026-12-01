import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { SafeMarkdown } from "../components/SafeMarkdown";

describe("SafeMarkdown agent messages", () => {
  it("renders GFM tables, nested lists and bold inside list items", () => {
    const text = [
      "## API",
      "",
      "| Method | Path | Purpose |",
      "| --- | --- | --- |",
      "| GET | `/api/pets` | List pets |",
      "| POST | `/api/pets` | Add a pet |",
      "",
      "- **`app.py`** holds the server",
      "  - `PetStore` keeps a **lock**",
      "  - `delete` returns 404",
      "- ~~old~~ new",
    ].join("\n");
    const { container } = render(<SafeMarkdown text={text} />);

    const table = screen.getByRole("table");
    expect(table).toHaveTextContent("Method");
    expect(screen.getAllByRole("row")).toHaveLength(3);
    expect(container.textContent).not.toContain("| GET |");

    const nested = container.querySelector("ul ul");
    expect(nested).not.toBeNull();
    expect(nested?.querySelectorAll("li")).toHaveLength(2);
    expect(screen.getByText("lock").tagName).toBe("STRONG");
    expect(container.querySelector("strong code")).toHaveTextContent("app.py");
    expect(container.querySelector("del")).toHaveTextContent("old");
  });

  it("drops raw HTML, blocks unsafe links and never fetches images", async () => {
    const onOpenFile = vi.fn();
    const { container } = render(
      <SafeMarkdown
        text={'<img src=x onerror="alert(1)"> [bad](javascript:alert(1)) [ok](https://example.com) [file](/workspace/app.py) ![logo](https://t.example/p.png)'}
        onOpenFile={onOpenFile}
      />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(screen.queryByRole("link", { name: "bad" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "ok" })).toHaveAttribute("href", "https://example.com");
    expect(screen.getByText("[image: logo]")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("link", { name: "file" }));
    expect(onOpenFile).toHaveBeenCalledWith("/workspace/app.py");
  });
});
