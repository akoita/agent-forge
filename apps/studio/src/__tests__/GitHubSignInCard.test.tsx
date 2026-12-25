import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GitHubSignInCard } from "../components/GitHubSignInCard";
import { ThreadCard } from "../components/SuperAgentPanel";
import type { SuperThread, ThreadIntegration } from "../types/workspace";

const OFFER = {
  repo: "acme/app",
  token_url: "https://github.com/settings/personal-access-tokens/new?contents=write",
  token_help: "Choose acme as the resource owner.",
  gh: false,
};
const DETAIL = "Sign in to GitHub to open this pull request.";

afterEach(cleanup);

describe("GitHubSignInCard", () => {
  it("sends a pasted token once and clears it", async () => {
    const onSignIn = vi.fn(async () => undefined);
    render(<GitHubSignInCard detail={DETAIL} offer={OFFER} onSignIn={onSignIn} />);
    expect(screen.queryByRole("button", { name: "Use the GitHub CLI sign-in" })).toBeNull();
    expect(screen.getByRole("link").getAttribute("href")).toBe(OFFER.token_url);
    const field = screen.getByLabelText<HTMLInputElement>("GitHub token");
    expect(field.type).toBe("password");
    await userEvent.type(field, "tok-pasted");
    await userEvent.click(screen.getByRole("button", { name: "Sign in and open the pull request" }));
    expect(onSignIn).toHaveBeenCalledExactlyOnceWith({ source: "token", token: "tok-pasted" });
    expect(field.value).toBe("");
  });

  it("uses the GitHub CLI only when chosen, and shows why a sign-in failed", async () => {
    const onSignIn = vi.fn(async () => {
      throw new Error("This account cannot push to acme/app.");
    });
    render(<GitHubSignInCard detail={DETAIL} offer={{ ...OFFER, gh: true }} onSignIn={onSignIn} />);
    expect(onSignIn).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Use the GitHub CLI sign-in" }));
    expect(onSignIn).toHaveBeenCalledExactlyOnceWith({ source: "gh" });
    expect((await screen.findByRole("alert")).textContent).toContain("cannot push to acme/app");
  });

  it("takes the place of the error on the thread that needs it", () => {
    const thread = { id: "tkt-1", title: "Fix", status: "ready", branch: "b", detail: "" } as SuperThread;
    const integration: ThreadIntegration = { status: "sign_in", detail: DETAIL, files: [], sign_in: OFFER };
    render(
      <ThreadCard thread={thread} busy={false} integration={integration} onOpen={vi.fn()} onSignIn={vi.fn()} />,
    );
    expect(screen.getByRole("group", { name: "Sign in to GitHub" }).textContent).toContain(DETAIL);
    expect(screen.queryByText(/Did not go through/)).toBeNull();
  });
});
