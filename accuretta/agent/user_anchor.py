# SPDX-License-Identifier: AGPL-3.0-only
"""The user-anchor note: the user's latest request, kept at the end of the context after
a fold so the model doesn't lose what it was asked.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

from accuretta.agent.steady_head import UPDATE as _HEAD_UPDATE
from accuretta.agent.steady_head import with_head_update


_USER_ANCHOR_PREFIX = ("[Your request, repeated: the turns around it are condensed in "
                       "the session summary above.]\n")


_USER_ANCHOR_MAX_CHARS = 6000


def _ensure_user_anchor(wire: list[dict], stored: list[dict], replay_from: int) -> list[dict]:
    """Keep a user message at the start of the non-system wire history.

    Qwen-family chat templates raise "No user query found in messages" when
    nothing after the system prompt is a user message, which happens once a fold
    swallows the request that started a long one-shot turn (llama-server answers
    HTTP 500). And Mistral/NemoChonk templates emit [AVAILABLE_TOOLS] before the
    first user message: dropping a post-fold anchor once the user sends a new
    message at the end shifts every message after the system prompt and moves
    the tool block to the end, forcing a full prompt re-read.

    Re-inserting the newest folded user request whenever the first non-system
    message is not a user message keeps the prefix byte-identical from the fold
    through every follow-up turn. Any folded `_head_update` notes ride on that
    same anchor so `prompt_head` stays untouched."""
    at = 1 if wire and wire[0].get("role") == "system" else 0
    if at < len(wire) and wire[at].get("role") == "user":
        return wire
    text = ""
    folded = stored[:max(0, replay_from)]
    for m in reversed(folded):
        if m.get("role") != "user" or m.get("_internal"):
            continue
        content = m.get("content", "")
        if isinstance(content, list):
            content = "\n".join(str(part.get("text") or "") for part in content
                                if isinstance(part, dict) and part.get("type") == "text")
        text = str(content or "").strip()
        if text:
            break
    if len(text) > _USER_ANCHOR_MAX_CHARS:
        text = text[:_USER_ANCHOR_MAX_CHARS] + "\n[...trimmed; the full request is in the session summary]"
    anchor = {"role": "user", "content": _USER_ANCHOR_PREFIX + (
        text or "Continue the task described in the session summary.")}
    # Carry folded head updates (device, date, project, rules, preferences) on
    # this deterministic anchor so mid-turn folds never mutate chat["prompt_head"].
    told: dict = {}
    for m in folded:
        if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get(_HEAD_UPDATE), dict):
            told.update(m[_HEAD_UPDATE])
    told.pop("recall", None)
    if told:
        anchor = with_head_update(anchor, told)
    return wire[:at] + [anchor] + wire[at:]
