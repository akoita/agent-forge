import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { PullRequestDialog } from "../components/PullRequestDialog";

const TEXT = { title: "Mask nested secrets", body: "**Check:** passed.\n\n## What changed\n\nLists too." };

afterEach(cleanup);

it("shows the whole text and posts what the user left in it", async () => {
  const onOpen = vi.fn();
  render(<PullRequestDialog text={TEXT} busy={false} onOpen={onOpen} onClose={vi.fn()} />);
  expect(screen.getByLabelText<HTMLTextAreaElement>("Description").value).toBe(TEXT.body);
  const title = screen.getByLabelText<HTMLInputElement>("Title");
  await userEvent.clear(title);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Open pull request" }).disabled).toBe(true);
  await userEvent.type(title, "Mask secrets in lists");
  expect(onOpen).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Open pull request" }));
  expect(onOpen).toHaveBeenCalledExactlyOnceWith({ title: "Mask secrets in lists", body: TEXT.body });
});

it("closes on Escape but not on a click beside it, which would lose the text", async () => {
  const onClose = vi.fn();
  render(<PullRequestDialog text={TEXT} busy={false} onOpen={vi.fn()} onClose={onClose} />);
  await userEvent.click(screen.getByRole("presentation"));
  expect(onClose).not.toHaveBeenCalled();
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledOnce();
});
