import { expect, test } from "@playwright/test";
import { launchApp } from "./launch.js";

type Shown = { menus: Electron.Menu[]; allowPaste: boolean };

test("copies and pastes with the keyboard and the right-click menu", async () => {
  const app = await launchApp();
  const page = await app.firstWindow();
  const file = page.getByText("hello.txt", { exact: true });
  await expect(file).toBeVisible({ timeout: 40_000 });

  // Native menus cannot be clicked from a test: record them, and answer the paste question.
  await app.evaluate(({ BrowserWindow, Menu }) => {
    const shown: Shown = { menus: [], allowPaste: false };
    Object.assign(globalThis, { shown });
    BrowserWindow.prototype.isFocused = () => true;
    Menu.prototype.popup = function (this: Electron.Menu, options?: Electron.PopupOptions) {
      shown.menus.push(this);
      if (options?.callback) {
        if (shown.allowPaste) this.items[0]!.click();
        options.callback();
      }
    };
  });
  const clipboard = (text?: string) =>
    app.evaluate(({ clipboard: system }, value) => {
      if (value !== undefined) system.writeText(value);
      return system.readText();
    }, text);
  /** Real input, unlike Playwright's own keys. */
  const press = (keyCode: string, ...modifiers: string[]) =>
    app.evaluate(({ BrowserWindow }, input) => {
      const { webContents } = BrowserWindow.getAllWindows()[0]!;
      for (const type of ["keyDown", "keyUp"] as const) {
        webContents.sendInputEvent({ type, ...input } as Electron.KeyboardInputEvent);
      }
    }, { keyCode, modifiers });
  const menuCount = () => app.evaluate(() => (globalThis as unknown as { shown: Shown }).shown.menus.length);
  const pick = (role: string) =>
    app.evaluate(({ BrowserWindow }, wanted) => {
      const window = BrowserWindow.getAllWindows()[0]!;
      const items = (globalThis as unknown as { shown: Shown }).shown.menus.at(-1)!.items;
      items.find((item) => item.role === wanted)!.click(undefined, window, window.webContents);
    }, role);

  // The prompt box.
  const prompt = page.locator("textarea").first();
  await prompt.click();
  await clipboard("one ");
  await press("V", "control");
  await expect(prompt).toHaveValue("one ");
  await clipboard("two");
  await prompt.click({ button: "right" });
  await expect.poll(menuCount).toBe(1);
  await pick("paste");
  await expect(prompt).toHaveValue("one two");

  // Text that is not a field, such as a reply: only Copy.
  await page.evaluate(() => getSelection()!.selectAllChildren(document.querySelector(".studio-shell, main, body")!));
  await file.click({ button: "right" });
  await expect.poll(menuCount).toBe(2);
  expect(
    await app.evaluate(() => (globalThis as unknown as { shown: Shown }).shown.menus.at(-1)!.items.map((item) => item.role)),
  ).toEqual(["copy"]);

  // The page cannot read the clipboard by itself: the user allows each paste.
  await page.evaluate(() => getSelection()!.removeAllRanges());
  const read = () => page.evaluate(() => navigator.clipboard.readText().catch(() => "refused"));
  expect(await read()).toBe("refused");
  await app.evaluate(() => void ((globalThis as unknown as { shown: Shown }).shown.allowPaste = true));
  await file.click();
  const code = page.locator(".monaco-editor .view-lines").first();
  await expect(code).toContainText("hi");
  await code.click();
  await clipboard("from the menu");
  await page.locator(".monaco-editor .view-line").first().click({ button: "right" });
  const editorPaste = page.locator(".monaco-menu").getByText("Paste", { exact: true });
  await editorPaste.waitFor();
  await page.waitForTimeout(300); // The editor's menu ignores clicks for its first 100 ms.
  await editorPaste.click();
  await expect(code).toContainText("from the menu");

  // The terminal, with Linux and then Windows keys.
  await page.getByRole("button", { name: "Terminal", exact: true }).first().click();
  const terminal = page.locator(".terminal-host");
  const rows = page.locator(".xterm-rows");
  await expect(rows).toContainText(/[$#%>]/, { timeout: 15_000 });
  await terminal.click();
  await clipboard("echo linux-keys");
  await press("V", "control", "shift");
  await expect(rows).toContainText("echo linux-keys");
  await press("C", "control"); // Nothing is selected, so it gives a new prompt.
  await expect(rows).toContainText("^C");

  await page.evaluate(() => Object.defineProperty(navigator, "platform", { value: "Win32" }));
  await clipboard("echo windows-keys");
  await press("V", "control");
  await expect(rows).toContainText("echo windows-keys");
  await press("Enter");
  // A long prompt can wrap the command over two rows. What it prints starts its own row.
  const printed = rows.locator(":scope > div").filter({ hasText: /^windows-keys\s*$/ }).last();
  await expect(printed).toBeVisible();
  const row = (await printed.boundingBox())!;
  await page.mouse.dblclick(row.x + 20, row.y + row.height / 2);
  await press("C", "control");
  await expect.poll(() => clipboard()).toContain("windows-keys");
  expect((await rows.innerText()).match(/\^C/g)).toHaveLength(1); // It copied, and did not interrupt.
  await press("C", "control");
  await expect.poll(async () => (await rows.innerText()).match(/\^C/g)?.length).toBe(2);

  await clipboard("echo right-click");
  const before = await menuCount();
  await terminal.click({ button: "right", position: { x: 200, y: 100 } });
  await expect.poll(menuCount).toBe(before + 1);
  await pick("paste");
  await expect(rows).toContainText("echo right-click");

  await app.evaluate(({ app: electronApp }) => electronApp.exit());
});
