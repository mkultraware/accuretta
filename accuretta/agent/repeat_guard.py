# SPDX-License-Identifier: AGPL-3.0-only
"""Notices a reply that only repeats itself.

A reply has no fixed length limit: it may use all the room left in the chat. What a
limit was good for is stopping a stuck model, and that is what this does instead: it
looks at what is being written, not at how much of it there is.
"""
from __future__ import annotations

import re
from collections import Counter


# The same text over and over, word for word, for this many characters (at least
# four times over): far past any table or list a file really needs.
_SAME_TEXT_CHARS = 20_000
# Thinking is never kept, so a stuck thought is stopped sooner. Still far past a name
# that repeats itself, such as the web address of a project named like its owner.
THINKING_SAME_TEXT_CHARS = 4_000
# The same few sentences in any order ("Let me run. OK. Going. Let me write.") never
# match word for word: a model wrote 278,000 characters of that and did nothing
# (2026-12-29). In this many characters of thinking, at least this share must be
# different text. 607 real long thoughts never fell below 0.28; that one had 0.04.
_SHUFFLED_CHARS = 8_000
_SHUFFLED_SHARE = 0.12
# The same line again and again where only the numbers change ("Item 41", "Item 42").
# A table of real data looks like that too, so it takes far more than any table.
_COUNTING_CHARS = 250_000
_LONGEST_BLOCK = 8_000
_CHECK_EVERY = 2_000
_CHECK_COUNTING_EVERY = 20_000
_NUMBER_RE = re.compile(r"\d+")
_SENTENCE_RE = re.compile(r"\n+|(?<=[.!?;])\s+")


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


def _shuffles_sentences(text: str) -> bool:
    """The end of `text` is only a few sentences, over and over in any order."""
    if len(text) < _SHUFFLED_CHARS:
        return False
    parts = [" ".join(p.split()).lower() for p in _SENTENCE_RE.split(text[-_SHUFFLED_CHARS:])]
    return sum(map(len, set(parts))) < _SHUFFLED_SHARE * sum(map(len, parts))


class RepeatGuard:
    def __init__(self, same_text_chars: int = _SAME_TEXT_CHARS, *, thinking: bool = False) -> None:
        # Only a thought is judged on its sentences: a file or an answer may hold a long
        # table with the same few rows.
        self._thinking = thinking
        self._same_text_chars = THINKING_SAME_TEXT_CHARS if thinking else same_text_chars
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
        if self._thinking and _shuffles_sentences(self._text):
            return True
        if self._uncounted < _CHECK_COUNTING_EVERY:
            return False
        self._uncounted = 0
        self._text = self._text[-_COUNTING_CHARS:]
        return (len(self._text) == _COUNTING_CHARS
                and bool(_block_length(_NUMBER_RE.sub("0", self._text), _COUNTING_CHARS // 2)))


def before_the_loop(thinking: str) -> str:
    """`thinking` up to where it began to go round in the same few sentences."""
    parts = [(m.start(), " ".join(m[0].split()).lower())
             for m in re.finditer(r"[^\n]+?(?:[.!?;](?=\s)|(?=\n)|$)", thinking)]
    parts = [(at, p) for at, p in parts if p]
    often = {p for p, n in Counter(p for at, p in parts if at >= len(thinking) - _SHUFFLED_CHARS).items() if n >= 4}
    cut, other = len(thinking), 0
    for at, part in reversed(parts):
        if part in often:
            cut, other = at, 0
        else:
            other += len(part)
            if other > 200:      # a stray sentence belongs to the loop, a paragraph does not
                break
    # A sentence that returns now and then is no loop.
    return thinking[:cut].rstrip() if len(thinking) - cut >= 1000 else thinking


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
