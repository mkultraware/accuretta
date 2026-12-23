# SPDX-License-Identifier: AGPL-3.0-only
"""A result the model wrote just before its last tool calls stays with the reply.

Some models hand over the real answer, call one more tool (save a note, check a file)
and end with "Done.". The finished chat shows only the last step's words, so the answer
was gone from the page. This says which earlier step's text belongs above those words.
It is for the page only: the step itself is already in the history the model sees.
"""
from __future__ import annotations

import re

from accuretta.agent.visible_text import _visible_final_answer

# As long as this, or laid out, and a text is a reply of its own (the same limits as the
# one-line note in ui-work-note.js).
_REPLY_CHARS = 320
_LAID_OUT_RE = re.compile(r"(?m)^[ \t]*(#{1,6}\s|```|~~~|[-*+]\s|\d+[.)]\s|\||>\s)")
# A result has a heading, a table or a few points, or is a good stretch of prose.
_STRUCTURE_RE = re.compile(r"(?m)^[ \t]*(#{1,6}\s|\|.*\|.*$|(?:[-*+]|\d+[.)])\s)")
_RESULT_PROSE_CHARS = 700
_RESULT_MIN_CHARS = 120
# Words about what comes next: a plan, not a result.
_PLAN_START_RE = re.compile(
    r"(?i)^\W*(?:hmm|okay|ok|now|next|first|let me|let's|let us|i'll|i will|i'm going|i need|i should|we need|"
    r"to do this|here(?:'s| is) (?:my|the) plan|(?:my |the )?plan\b|step \d)")
_PLAN_WORDS_RE = re.compile(r"(?i)\b(?:let me|let's|i'll|i will|i need to|i should|need to|going to|then i|next step)\b")
_FENCE_RE = re.compile(r"(?s)```.*?(?:```|\Z)")
# How many tool rounds may follow a result before it is old news.
_ROUNDS_KEPT = 3


def _is_reply(text: str) -> bool:
    return len(text) > _REPLY_CHARS or bool(_LAID_OUT_RE.search(text))


def _is_result(text: str) -> bool:
    """Whether a step's visible text is something handed over, not a note or a plan."""
    words = _FENCE_RE.sub("", text).strip()   # code shown on the way to writing it is not a result
    if len(words) < _RESULT_MIN_CHARS or _PLAN_START_RE.match(words) or len(_PLAN_WORDS_RE.findall(words)) >= 3:
        return False
    return len(_STRUCTURE_RE.findall(words)) >= 2 or len(words) >= _RESULT_PROSE_CHARS


class KeptResult:
    """The latest result of a turn, while the steps after it only wrote notes."""

    def __init__(self) -> None:
        self.text = ""
        self._rounds = 0

    def step(self, content: str) -> str:
        """A step that ended in tool calls. Returns "this" when its text is a result now
        kept, "earlier" while an earlier one still is, else ""."""
        text = _visible_final_answer(content or "")
        if text and _is_result(text):
            self.text, self._rounds = text, 1
            return "this"
        self._rounds += 1
        if self.text and (self._rounds > _ROUNDS_KEPT or _is_reply(text)):
            self.text = ""
        return "earlier" if self.text else ""

    def clear(self) -> None:
        """The user sent an update: what follows answers that."""
        self.text = ""

    def above(self, final: str) -> str:
        """The result to show above the turn's last words, or "" when they are a reply."""
        last = _visible_final_answer(final or "")
        return "" if not self.text or _is_reply(last) or self.text in last else self.text


def result_above(steps: list, final: str) -> str:
    """The same for a turn that ended early, from the messages it left behind."""
    kept = KeptResult()
    for m in steps or []:
        if m.get("role") == "user" and m.get("_steering_id"):
            kept.clear()
        elif m.get("role") == "assistant" and m.get("tool_calls"):
            kept.step(str(m.get("content") or ""))
    return kept.above(final)
