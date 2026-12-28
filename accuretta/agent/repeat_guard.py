# SPDX-License-Identifier: AGPL-3.0-only
"""Notices a reply that only repeats itself.

A reply has no fixed length limit: it may use all the room left in the chat. What a
limit was good for is stopping a stuck model, and that is what this does instead: it
looks at what is being written, not at how much of it there is.
"""
from __future__ import annotations

import re


# The same text over and over, word for word, for this many characters (at least
# four times over): far past any table or list a file really needs.
_SAME_TEXT_CHARS = 20_000
# Thinking is never kept, so a stuck thought is stopped sooner. Still far past a name
# that repeats itself, such as the web address of a project named like its owner.
THINKING_SAME_TEXT_CHARS = 4_000
# The same line again and again where only the numbers change ("Item 41", "Item 42").
# A table of real data looks like that too, so it takes far more than any table.
_COUNTING_CHARS = 250_000
_LONGEST_BLOCK = 8_000
_CHECK_EVERY = 2_000
_CHECK_COUNTING_EVERY = 20_000
_NUMBER_RE = re.compile(r"\d+")


def _block_length(text: str, need: int) -> int:
    """Length of the block the last `need` characters of `text` repeat, or 0."""
    if len(text) < need:
        return 0
    end = len(text)
    probe = text[-64:]
    at = end - 64
    for _ in range(40):
        at = text.rfind(probe, max(0, end - 64 - _LONGEST_BLOCK), at + 63)
        if at < 0:
            return 0
        block = end - 64 - at
        span = max(need, 4 * block)
        if span <= end and text[end - span + block:] == text[end - span:end - block]:
            return block
    return 0


class RepeatGuard:
    def __init__(self, same_text_chars: int = _SAME_TEXT_CHARS) -> None:
        self._same_text_chars = same_text_chars
        self._text = ""
        self._unchecked = 0
        self._uncounted = 0

    def feed(self, piece: str) -> bool:
        """Add the next piece of the reply. True once it only repeats itself."""
        self._text += piece
        self._unchecked += len(piece)
        if self._unchecked < _CHECK_EVERY:
            return False
        self._uncounted += self._unchecked
        self._unchecked = 0
        if _block_length(self._text, self._same_text_chars):
            return True
        if self._uncounted < _CHECK_COUNTING_EVERY:
            return False
        self._uncounted = 0
        self._text = self._text[-_COUNTING_CHARS:]
        return (len(self._text) == _COUNTING_CHARS
                and bool(_block_length(_NUMBER_RE.sub("0", self._text), _COUNTING_CHARS // 2)))


def without_repeats(text: str) -> str:
    """`text` with a repeating end cut down to its first two rounds."""
    block = _block_length(text, _SAME_TEXT_CHARS // 2)
    if not block:
        return text
    start = len(text) - block
    while start > 0 and text[start - 1] == text[start - 1 + block]:
        start -= 1
    # Whole rounds off the end, so the cut falls where the text itself ended.
    return text[:len(text) - (len(text) - start - 2 * block) // block * block]
