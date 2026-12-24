/** The right-click menu, which Electron does not provide. The user picks each action, so it asks for no permission. */
import type { ContextMenuParams, MenuItemConstructorOptions } from "electron";

export function editMenuFor(
  { isEditable, selectionText, editFlags }: Pick<ContextMenuParams, "isEditable" | "selectionText"> & {
    editFlags: Pick<ContextMenuParams["editFlags"], "canCut" | "canCopy" | "canPaste" | "canSelectAll">;
  },
): MenuItemConstructorOptions[] {
  if (isEditable) {
    return [
      { role: "cut", enabled: editFlags.canCut },
      { role: "copy", enabled: editFlags.canCopy },
      { role: "paste", enabled: editFlags.canPaste },
      { type: "separator" },
      { role: "selectAll", enabled: editFlags.canSelectAll },
    ];
  }
  return selectionText.trim() && editFlags.canCopy ? [{ role: "copy" }] : [];
}
