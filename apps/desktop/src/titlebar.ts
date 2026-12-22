/** Studio's top bar as the window's title bar, on Windows and Linux. */

export interface KeyInput {
  type: string;
  key: string;
  control: boolean;
  shift: boolean;
  meta: boolean;
}

/**
 * True when Alt is pressed and released alone, as Windows menus expect. Any
 * other key in between cancels it, and so does AltGr, which reports Control.
 * Pass null when the window loses focus.
 */
export function altTap(): (input: KeyInput | null) => boolean {
  let armed = false;
  return (input) => {
    if (input?.key === "Alt" && !input.control && !input.shift && !input.meta) {
      if (input.type === "keyUp") {
        const tapped = armed;
        armed = false;
        return tapped;
      }
      armed = true;
      return false;
    }
    armed = false;
    return false;
  };
}

/** Window button colours that read on `background`, given as #rgb or #rrggbb. */
export function overlayColors(background: string): { color: string; symbolColor: string } {
  const digits = background.replace("#", "");
  const hex = digits.length === 3 ? digits.replace(/./g, "$&$&") : digits;
  const [r = 0, g = 0, b = 0] = (hex.match(/../g) ?? []).map((part) => parseInt(part, 16));
  const light = 0.299 * r + 0.587 * g + 0.114 * b > 140;
  return { color: background, symbolColor: light ? "#1f2328" : "#e6e8eb" };
}
