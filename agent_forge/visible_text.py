"""Text from an agent, made safe to show to a person who decides on it."""

from __future__ import annotations

import unicodedata

#: What Unicode calls default-ignorable: a screen shows nothing for these. Python has no
#: table of them. Source: ``DerivedCoreProperties.txt``, ``Default_Ignorable_Code_Point``.
_IGNORABLE: tuple[tuple[int, int], ...] = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)


def is_invisible(char: str) -> bool:
    """Whether a person sees nothing for *char*: a control, format or ignorable character."""
    if char.isascii():
        return not char.isprintable()
    code = ord(char)
    return unicodedata.category(char) in ("Cc", "Cf", "Cs") or any(
        first <= code <= last for first, last in _IGNORABLE
    )


def visible_text(text: str) -> str:
    """Show invisible and control characters, so text cannot hide or move other text.

    Line breaks and tabs stay. Half of a character pair standing alone, as in a
    file name that is not valid text, is shown too. Studio does the same in ``visibleText.ts``.
    """
    return "".join(
        char if char in "\n\t" or not is_invisible(char) else f"\\u{ord(char):04x}" for char in text
    )


def one_line(text: str) -> str:
    """:func:`visible_text` with line breaks shown too, for text inside a sentence."""
    return visible_text(text).replace("\n", "\\n")


def quoted_lines(text: str) -> list[str]:
    """Every line of *text* behind a bar, so none can pass for a question or an answer."""
    return [f"  | {line}" for line in visible_text(text).split("\n")]


__all__ = ["is_invisible", "one_line", "quoted_lines", "visible_text"]
