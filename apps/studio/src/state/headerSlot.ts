import { createContext, useContext } from "react";

/**
 * Place in the top bar that the open chat puts its header in, so Studio shows
 * one bar instead of two. Null outside the app shell: the header then stays in
 * the chat's own panel.
 */
export const HeaderSlotContext = createContext<HTMLElement | null>(null);

export function useHeaderSlot(): HTMLElement | null {
  return useContext(HeaderSlotContext);
}
