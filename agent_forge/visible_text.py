"""Text from an agent, made safe to show to a person who decides on it."""

from __future__ import annotations

import unicodedata


def visible_text(text: str) -> str:
    """Show invisible and control characters, so text cannot hide or move other text.

    Line breaks and tabs stay. Half of a character pair standing alone, as in a
    file name that is not valid text, is shown too. Studio does the same in ``visibleText.ts``.
    """
    return "".join(
        char
        if char in "\n\t" or unicodedata.category(char) not in ("Cc", "Cf", "Cs")
        else f"\\u{ord(char):04x}"
        for char in text
    )


def one_line(text: str) -> str:
    """:func:`visible_text` with line breaks shown too, for text inside a sentence."""
    return visible_text(text).replace("\n", "\\n")


def quoted_lines(text: str) -> list[str]:
    """Every line of *text* behind a bar, so none can pass for a question or an answer."""
    return [f"  | {line}" for line in visible_text(text).split("\n")]


__all__ = ["one_line", "quoted_lines", "visible_text"]
