# SPDX-License-Identifier: AGPL-3.0-only
"""The agent's memory tools: remember, forget, edit and search long-term memories.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import re

from accuretta.core.events import broadcast_event
from accuretta.core.chats import _get_current_chat
from accuretta.core.memories import _memory_store
from accuretta.core.past_chats import search_past_chats
from accuretta.security.web_guard import _web_copied


def _load_memories() -> list[dict]:
    return _memory_store.read()


def _save_memories(memories: list[dict]) -> None:
    _memory_store.save(memories)


# A note that tells what a chat was about. The chats themselves are searchable.
_DIARY_RE = re.compile(r"^(?:the |this |in this |our )?(?:session|conversation|chat)\b|"
                       r"^(?:the )?user (?:asked|requested|wanted me|greeted)\b|"
                       r"\bno (?:unresolved|open) (?:threads|requests)\b", re.IGNORECASE)


def _note_source(text) -> str:
    return "web" if _web_copied(str(text or ""), 20) else ""


def tool_remember(args: dict) -> dict:
    text = str(args.get("text") or "").strip()
    if _DIARY_RE.search(text):
        return {"saved": False, "reason": "about this chat",
                "next": "Nothing to save: chats are kept and search_memories finds them. Save only a lasting fact "
                        "or wish, worded so it makes sense on its own."}
    close = [] if args.get("separate") is True else _memory_store.similar(text)
    if close:
        return {"saved": False, "reason": "similar notes exist",
                "similar": [{"id": m.get("id"), "kind": m.get("kind", "fact"), "text": m.get("text")} for m in close],
                "next": "If one already says this, do nothing. If yours adds to it or corrects it, call "
                        "edit_memory with its id and one text that holds everything still true, and list any "
                        "others it covers in replaces. Only for a different subject, remember again with separate=true."}
    source = _note_source(text)
    if source and args.get("kind") == "preference":
        return {"saved": False, "reason": "from a web page",
                "next": "This wording comes from a page, not from the user, so it can't be a standing preference."}
    result = _memory_store.put(args, source=source)
    if result.get("saved"):
        broadcast_event({"type": "memories:update"})
    return result


def tool_forget(args: dict) -> dict:
    if not args.get("id"):
        return {"error": "Memory ID is required."}
    result = _memory_store.forget(args["id"])
    broadcast_event({"type": "memories:update"})
    return result


def tool_edit_memory(args: dict) -> dict:
    previous = next((m for m in _memory_store.read() if m.get("id") == args.get("id")), {})
    source = _note_source(args.get("text")) or previous.get("source", "")
    if source and args.get("kind", previous.get("kind")) == "preference":
        return {"error": "This wording comes from a web page, so it can't be a standing preference."}
    result = _memory_store.put(args, edit=True, source=source)
    if result.get("saved"):
        broadcast_event({"type": "memories:update"})
    return result


def tool_search_memories(args: dict) -> dict:
    query, chat_id, here = str(args.get("query") or ""), str(args.get("chat_id") or ""), _get_current_chat()
    if chat_id:
        if here == "discord":
            return {"error": "Earlier chats can't be read from Discord."}
        return {"past_chats": search_past_chats(query, current=here, chat_id=chat_id, limit=6),
                "note": "The passages of this chat that match. Use other words for other parts."}
    result = _memory_store.search(query, args.get("kind", "all"), args.get("limit", 5), args.get("offset", 0))
    if (query and not result.get("error") and not args.get("offset")
            and args.get("kind") != "preference" and here != "discord"):
        result["past_chats"] = search_past_chats(query, current=here)
    return result
