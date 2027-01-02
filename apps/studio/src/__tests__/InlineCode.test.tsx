import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { InlineCode } from "../components/InlineCode";

describe("InlineCode", () => {
  it("shows what stands between backticks as code, and leaves a lone backtick alone", () => {
    const { container, rerender } = render(<InlineCode text="Check passed: `npm test`" />);
    expect(container.querySelector("code")).toHaveTextContent("npm test");
    expect(container).toHaveTextContent("Check passed: npm test");
    rerender(<InlineCode text="a ` b" />);
    expect(container.querySelector("code")).toBeNull();
    expect(container).toHaveTextContent("a ` b");
  });
});
