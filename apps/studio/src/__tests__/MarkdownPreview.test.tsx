import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { MarkdownPreview } from "../components/MarkdownPreview";
import { classifyMarkdownUrl, resolveWorkspacePath } from "../utils/markdownLinks";

const imageUrl = (p: string) => `/workspace/image?path=${encodeURIComponent(p)}`;

function renderPreview(source: string, onOpenFile = vi.fn()) {
  const view = render(
    <MarkdownPreview path="docs/guide.md" source={source} imageUrl={imageUrl} onOpenFile={onOpenFile} />,
  );
  return { ...view, onOpenFile, preview: screen.getByRole("document", { name: "Markdown preview" }) };
}

describe("markdownLinks", () => {
  it("resolves relative paths inside the workspace and refuses to leave it", () => {
    expect(resolveWorkspacePath("docs/guide.md", "img/a.png")).toBe("docs/img/a.png");
    expect(resolveWorkspacePath("docs/guide.md", "../README.md")).toBe("README.md");
    expect(resolveWorkspacePath("docs/guide.md", "/src/app.py")).toBe("src/app.py");
    expect(resolveWorkspacePath("docs/guide.md", "my%20file.md")).toBe("docs/my file.md");
    expect(resolveWorkspacePath("docs/guide.md", "../../etc/passwd")).toBeNull();
    expect(resolveWorkspacePath("README.md", "..")).toBeNull();
  });

  it("classifies anchors, workspace files, external and unsafe URLs", () => {
    expect(classifyMarkdownUrl("a.md", "#run-it")).toEqual({ kind: "anchor", fragment: "run-it" });
    expect(classifyMarkdownUrl("docs/a.md", "b.md?x=1#top")).toEqual({
      kind: "workspace",
      path: "docs/b.md",
      fragment: "top",
    });
    expect(classifyMarkdownUrl("a.md", "https://example.com/x")).toEqual({
      kind: "external",
      href: "https://example.com/x",
    });
    for (const bad of ["javascript:alert(1)", "JaVaScRiPt:x", "data:text/html,x", "vbscript:x", "//evil.test/x", "file:///etc/passwd", ""]) {
      expect(classifyMarkdownUrl("a.md", bad)).toEqual({ kind: "blocked" });
    }
  });
});

describe("MarkdownPreview", () => {
  it("renders GFM tables, code blocks, task lists and strikethrough", () => {
    const { preview } = renderPreview(
      [
        "# Pet store",
        "",
        "| Method | Path |",
        "|--------|------|",
        "| `GET` | `/api/pets` |",
        "",
        "```json",
        '{"id": 1}',
        "```",
        "",
        "- [x] done",
        "- [ ] todo",
        "",
        "~~old~~",
      ].join("\n"),
    );
    expect(within(preview).getByRole("heading", { level: 1, name: "Pet store" })).toHaveAttribute(
      "id",
      "user-content-pet-store",
    );
    const table = within(preview).getByRole("table");
    expect(within(table).getByRole("columnheader", { name: "Method" })).toBeInTheDocument();
    expect(within(table).getByRole("cell", { name: "/api/pets" })).toBeInTheDocument();
    expect(preview.querySelector("pre code.language-json")?.textContent).toBe('{"id": 1}\n');
    expect(within(preview).getAllByRole("checkbox")).toHaveLength(2);
    expect(preview.querySelector("del")?.textContent).toBe("old");
    expect(within(preview).getByRole("button", { name: "Copy code" })).toBeInTheDocument();
  });

  it("drops raw HTML and unsafe links instead of injecting them", () => {
    const { preview, container } = renderPreview(
      [
        "<script>window.pwned = 1</script>",
        '<img src="x" onerror="window.pwned = 2">',
        "<b>bold html</b>",
        "",
        "[click](javascript:alert(1)) and [data](data:text/html,hi)",
      ].join("\n"),
    );
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(within(preview).queryByRole("link")).toBeNull();
    expect(preview.textContent).toContain("click");
    expect(preview.innerHTML).not.toContain("javascript:");
  });

  it("opens workspace links in Studio, scrolls to anchors and opens web links in a new tab", () => {
    const { preview, onOpenFile } = renderPreview(
      [
        "See [the readme](../README.md#setup), [setup](#set-up) and [site](https://example.com).",
        "",
        "## Set up",
      ].join("\n"),
    );
    fireEvent.click(within(preview).getByRole("link", { name: "the readme" }));
    expect(onOpenFile).toHaveBeenCalledWith("README.md");

    const heading = within(preview).getByRole("heading", { name: "Set up" });
    heading.scrollIntoView = vi.fn();
    fireEvent.click(within(preview).getByRole("link", { name: "setup" }));
    expect(heading.scrollIntoView).toHaveBeenCalled();
    expect(onOpenFile).toHaveBeenCalledTimes(1);

    const external = within(preview).getByRole("link", { name: "site" });
    expect(external).toHaveAttribute("target", "_blank");
    expect(external).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("loads relative images through the bridge and never fetches remote ones", () => {
    const { preview } = renderPreview(
      "![diagram](img/flow.png) ![badge](https://img.shields.io/x.svg) ![out](../../secret.png)",
    );
    const images = within(preview).getAllByRole("img");
    expect(images).toHaveLength(1);
    expect(images[0]).toHaveAttribute("src", "/workspace/image?path=docs%2Fimg%2Fflow.png");
    expect(images[0]).toHaveAttribute("alt", "diagram");
    expect(within(preview).getByRole("link", { name: "[image: badge]" })).toHaveAttribute(
      "href",
      "https://img.shields.io/x.svg",
    );
    expect(preview.textContent).toContain("[image: out]");
  });

  it("numbers duplicate heading ids like GitHub", () => {
    const { preview } = renderPreview("## Notes\n\n## Notes");
    const ids = within(preview)
      .getAllByRole("heading", { name: "Notes" })
      .map((h) => h.id);
    expect(ids).toEqual(["user-content-notes", "user-content-notes-1"]);
  });
});
