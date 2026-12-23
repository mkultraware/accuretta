# SPDX-License-Identifier: AGPL-3.0-only
"""Reading chats.json, and which chat (and tool call) the code running right now
belongs to.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import contextvars
import copy
import threading
from accuretta.core.persistence import _CHATS_TX_LOCK
from accuretta.core.persistence import _ChatSnapshot
from accuretta.core.persistence import _chats_doc


_current_chat_id: contextvars.ContextVar[str] = contextvars.ContextVar("_current_chat_id", default="")


_current_rt_chat: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "_current_rt_chat", default=None)


_current_tool_name: contextvars.ContextVar[str] = contextvars.ContextVar(
    "_current_tool_name", default="")


_current_tool_call_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "_current_tool_call_id", default="")


def get_chats() -> dict:
    """Every chat, as a private copy to change and pass to save_json. To look at
    one chat, use read_chat: it copies that chat only."""
    with _CHATS_TX_LOCK:
        doc = _chats_doc()
        return _ChatSnapshot(copy.deepcopy(doc), baseline=doc)


def read_chat(chat_id: str) -> dict | None:
    """One chat as a private copy, or None. For looking: a change made to it is
    not saved."""
    with _CHATS_TX_LOCK:
        return copy.deepcopy((_chats_doc().get("chats") or {}).get(chat_id))


# Per-turn context: chat_id and similar state reachable deep inside tool
# implementations without threading it through every signature (e.g.
# _run_powershell tags cmd_history.jsonl entries with their chat).
#
# Both a threading.local (main-thread paths) and a contextvar: tools in the
# executor run via `contextvars.copy_context().run(invoke_tool, ...)`, and only
# a contextvar survives that hop.
_chat_ctx = threading.local()


_chat_cv: "contextvars.ContextVar[str]" = contextvars.ContextVar("accuretta_chat_id", default="")


def _get_current_chat() -> str:
    v = _chat_cv.get()
    if v:
        return v
    return getattr(_chat_ctx, "chat_id", "") or ""
