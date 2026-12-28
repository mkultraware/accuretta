# SPDX-License-Identifier: AGPL-3.0-only
"""The chat list: the summary index, the retention limit on old chats, and a title made
from the first prompt.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import re
from accuretta.agent.rolling_summary import _log_compact
from accuretta.core.chat_events import _chat_emitters
from accuretta.core.chats import get_chats
from accuretta.security.approval_list import list_approvals


def get_chat_index() -> dict:
    snapshot = get_chats()
    # The rail sorts by recency, not creation: `order` tracks creation only, so a
    # session created days ago but updated minutes ago would sit mid-list. The
    # sort is stable, so ties keep their relative order.
    order = sorted(
        snapshot["order"],
        key=lambda cid: int((snapshot["chats"].get(cid) or {}).get("updated") or 0),
        reverse=True,
    )
    index: dict[str, dict] = {}
    for chat_id in order:
        record = snapshot["chats"].get(chat_id)
        if not isinstance(record, dict):
            continue
        summary = {key: value for key, value in record.items() if key != "messages"}
        summary["_summary"] = True
        summary["task_state"] = _chat_task_state(chat_id, record)
        # the phone's back arrow reuses an empty session instead of making another
        summary["message_count"] = len(record.get("messages") or [])
        preview = _chat_preview(record)
        if preview:
            summary["preview"] = preview
        index[chat_id] = summary
    return {"chats": index, "order": order}


_PREVIEW_CHARS = 140
_THINK_BLOCK = re.compile(r"<think>.*?(</think>|$)", re.S | re.I)
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_MD_LINE_MARK = re.compile(r"^[ \t]*(?:#{1,6}|[-*+>]|\d+\.)[ \t]+", re.M)
_MD_INLINE_MARK = re.compile(r"[*`~]+")


def _chat_preview(chat: dict) -> str:
    """The start of the latest answer, as one plain line: the phone's Now
    screen shows it under each recent session."""
    for message in reversed(chat.get("messages") or []):
        # a reply cut short by a steer (_internal) isn't the answer
        if message.get("role") != "assistant" or message.get("tool_calls") or message.get("_internal"):
            continue
        content = message.get("content")
        if not isinstance(content, str):
            continue
        text = _THINK_BLOCK.sub(" ", content)
        text = _MD_INLINE_MARK.sub("", _MD_LINE_MARK.sub("", _MD_LINK.sub(r"\1", text)))
        text = " ".join(text.split())
        if text:
            return text if len(text) <= _PREVIEW_CHARS else text[:_PREVIEW_CHARS - 1].rstrip() + "…"
    return ""


def _chat_task_state(chat_id: str, chat: dict) -> str:
    if any(a.get("chat_id") == chat_id and a.get("status") == "pending" for a in list_approvals()):
        return "needs-you"
    if chat_id in _chat_emitters:
        return "working"
    messages = chat.get("messages", [])
    latest = next((m for m in reversed(messages) if m.get("role") == "assistant" and not m.get("tool_calls")), {})
    recovery = chat.get("turn_recovery") or {}
    if recovery and recovery.get("recovered_at", 0) >= latest.get("t", 0):
        return "interrupted"
    if latest.get("_stopped"):
        return "stopped"
    if latest.get("_failed"):
        return "failed"
    return "finished" if latest else "ready"


# Disk-hygiene cap on messages kept per chat in chats.json (the request-time
# trimmer is what bounds the model's context). Retention is anchored on the
# first user message, the task statement.
CHAT_HISTORY_MAX = 1000


def _enforce_chat_retention(chat: dict) -> None:
    msgs = chat.get("messages") or []
    if len(msgs) <= CHAT_HISTORY_MAX:
        return
    # Retention may remove only history the rolling summary has already absorbed;
    # one autonomous turn can exceed this soft cap before its next fold, and
    # dropping unsummarized messages loses them for good.
    first_user_idx = next(
        (i for i, m in enumerate(msgs) if m.get("role") == "user"),
        None,
    )
    overflow = len(msgs) - CHAT_HISTORY_MAX
    through = max(0, min(int(chat.get("summary_through", 0) or 0), len(msgs)))
    if through <= 0:
        _log_compact(chat.get("id") or "",
                     f"retention deferred: n={len(msgs)} cap={CHAT_HISTORY_MAX} unsummarized=all")
        return

    eligible = [i for i in range(through) if i != first_user_idx]
    drop_n = min(overflow, len(eligible))
    if drop_n:
        drop_idx = set(eligible[:drop_n])
        chat["messages"] = [m for i, m in enumerate(msgs) if i not in drop_idx]
        chat["summary_through"] = max(0, through - drop_n)
    if len(chat["messages"]) > CHAT_HISTORY_MAX:
        _log_compact(chat.get("id") or "",
                     f"retention deferred: n={len(chat['messages'])} cap={CHAT_HISTORY_MAX} "
                     f"unsummarized={len(chat['messages']) - int(chat.get('summary_through', 0) or 0)}")


# ---- a chat's name: the first thing the person asked for, in their own words

_NAME_MAX = 64
# Openers that say nothing about the subject ("Hey man, can you please ...").
_NAME_OPENER = re.compile(r"""(?ix) ^ (?:
      (?:hey|hi|hello|yo) (?:\s+(?:there|man|buddy|pal|bro|dude|mate|guys|again))? \b
    | (?:ok|okay|alright|please|pls|btw|also|and|so) \b (?!\s+that\b)
    | (?:right|well|now|here|anyway) (?=\s*,|\s+(?:i|we)\b)
    | (?:can|could|would|will) \s+ (?:you|u|we) \b
    | (?:i['’]?d|we['’]?d|i\s+would|we\s+would) \s+ (?:like|love) (?:\s+you)? (?:\s+to)? \b
    | (?:i|we) \s+ (?:want|need) (?:\s+you)? (?:\s+to)? \b
    | help \s+ me (?:\s+(?:to|with))? \b
    | let['’]?s \b
    | (?:tell|show|give) \s+ me (?:\s+about)? \b
    | make \s+ it \s+ so (?:\s+that)? \b
    | (?:i['’]?m|i\s+am) \s+ (?=\w+ing\b)
    | this \s+ is \s+ (?=(?:my|a|an|the)\b)
    | authorized \b (?=\s+\w)
    ) [\s,.:!-]*""")
# "Build a small report ..." is named after the report.
_NAME_MAKE = re.compile(r"(?i)^(?:build|create|make|design|generate|code)\s+(?:me\s+|us\s+)?(?:a|an|some)\s+(?=\S+\s+\S)")
_NAME_ARTICLE = re.compile(r"(?i)^(?:a|an|the|my)\s+(?=\S+\s+\S)")
# Where a long sentence may end early: after a part of it, or further in, before "that ...".
_NAME_PART = re.compile(r"[,:;](?=\s)|\s+[-–—]\s")
_NAME_CLAUSE = re.compile(r"(?i)\s(?:that|which|where|because|and|so that)\s")
_NAME_LOOSE_END = re.compile(r"(?i)[\s,:;–—-]+(?:a|an|the|and|or|but|of|for|to|in|on|at|with|by|from|as|is|are|it|if|so|that|which|my|your|me|i|we)$")
_SMALL_TALK = set("""hey hi hello yo hej hallo hola sup whatsup wassup what whats what's how's hows things up man buddy pal bro dude mate
    guys there you u good great how are is it going doing today test testing ping ok okay cool nice thanks thank
    morning evening afternoon again""".split())


def _is_small_talk(text: str) -> bool:
    """"Hey man", "Yo", "Test": nothing yet that a chat could be named after."""
    words = re.findall(r"[\w'’]+", str(text or "").lower().replace("’", "'"))
    return len(words) <= 8 and all(w in _SMALL_TALK or w.isdigit() for w in words)


def _plain_words(text: str) -> str:
    """The message without code, without what the app attached to it, and with
    links and file paths down to the part people know them by."""
    text = str(text or "")[:6000]
    text = re.split(r"(?m)^\[(?:Files uploaded from|image \d+ )", text)[0]
    text = re.sub(r"```[\s\S]*?(?:```|$)", "\n", text)

    def link(m):
        where = re.split(r"[?#]", m.group(1))[0].rstrip("/.,;:!)")
        return where if len(where) <= 40 else where.split("/")[0]

    def path(m):
        return re.split(r"[\\/]", (m.group(1) or m.group(2)).rstrip("\\/.,;:!?)"))[-1]

    text = re.sub(r"(?i)\bhttps?://(?:www\.)?([^\s<>\"']+)", link, text)
    text = re.sub(r"[\"']([A-Za-z]:[\\/][^\"'\n]+)[\"']|\b([A-Za-z]:[\\/][^\s\"']+)", path, text)
    text = re.sub(r"(?m)^\s*(?:#+|>+|[-*•]|\d+[.)])\s+", "", text)
    text = re.sub(r"</?[A-Za-z][^<>\n]*>", " ", text)         # a name is text, never part of a page
    text = re.sub(r"\*\*|__|`", "", text)
    return re.sub(r"\s*\([^()\n]*\)", "", text)


def _short_name(sentence: str) -> str:
    """One sentence as a name: no opener, cut where a part of it ends."""
    name = said = re.sub(r"\s+,", ",", re.sub(r"\s+", " ", sentence)).strip()
    while True:
        shorter = _NAME_OPENER.sub("", name, count=1)
        if shorter == name:
            break
        name = shorter
    if name != said:
        name = name.rstrip("? ")                            # "Can you find it?" is no question
    name = re.sub(r"\s*\([^)]*$", "", name)
    name = _NAME_ARTICLE.sub("", _NAME_MAKE.sub("", name))
    if len(name) > _NAME_MAX + 8:                           # a word or two over is left whole
        head = name[:_NAME_MAX + 1]
        ends = [m.start() for m in _NAME_PART.finditer(head) if m.start() >= 20]
        ends += [m.start() for m in _NAME_CLAUSE.finditer(head) if m.start() >= 34]
        if ends:
            name = name[:max(ends)]
        else:
            whole = name[:_NAME_MAX + 1].rsplit(" ", 1)[0]
            name = whole if len(whole) <= _NAME_MAX else name[:_NAME_MAX]
            while _NAME_LOOSE_END.search(name):
                name = _NAME_LOOSE_END.sub("", name)
    name = name.strip(" ,:;.!-–—")
    return name if re.match(r"[a-z]+(?:[A-Z]|\.\w)", name) else name[:1].upper() + name[1:]     # iPhone, three.js


def _title_from_prompt(text: str) -> str:
    """A chat's name from a message: its first sentence that says something."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?…])(?<!\.\w\.)\s+|;\s+|\n+", _plain_words(text)) if re.search(r"\w", s)]
    names = [_short_name(s) for s in sentences[:12] if not _is_small_talk(s)]
    for name in names:
        if len(name.split()) > 1:
            return name
    one_word = next((n for n in names if n), "")
    if one_word:
        return one_word
    greeting = re.sub(r"\s+", " ", sentences[0]).strip(" .!,") if sentences else ""
    return greeting[:1].upper() + greeting[1:_NAME_MAX] if greeting else "new session"


def _name_for_next_message(chat: dict, text: str) -> str:
    """The name this message gives the chat, or "" when it keeps the one it has. A
    chat that began with "Hey man" is named by the first message that says something,
    unless the person renamed it."""
    earlier = [m.get("content") for m in chat.get("messages") or [] if m.get("role") == "user"]
    earlier = [t if isinstance(t, str) else "" for t in earlier]
    title = str(chat.get("title") or "").strip()
    unnamed = title.lower() in ("", "new session", "new conversation")
    if earlier and (_is_small_talk(text) or not all(map(_is_small_talk, earlier))
                    or not (unnamed or title in map(_title_from_prompt, earlier))):
        return ""
    if not earlier and not unnamed:
        return ""
    name = _title_from_prompt(text)
    return "" if name == title or name == "new session" else name
