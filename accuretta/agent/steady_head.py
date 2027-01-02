# SPDX-License-Identifier: AGPL-3.0-only
"""Holds the first lines of a chat's prompt steady.

llama-server reuses a chat only up to the first word that changed, and the
system prompt comes first. Some of its lines changed while the chat went on:
the date (a new day) and the device block (the same chat opened on the phone,
then on the PC). So did the project paragraph, which follows the folder the
agent works in, and an edited AGENTS.md. Any of them made the model read the whole chat again, and a
chat saved to disk no longer matched its file (kv_disk). On 2026-12-24 a
64,000-token Muse Glimmer chat begun on the phone and continued on the PC was
read from the start.

So a chat keeps the lines it started with (chat["prompt_head"]), and what changed since goes out once, at the end of the
message that brings the change (message["_head_update"], added by
_replay_wire_msg every time that message is replayed). Everything before that
message stays word for word the same.
"""
from __future__ import annotations

import threading
import time
import urllib.error

from accuretta.runtime.llama_post import llama_post
from accuretta.runtime.llama_process import _llama

HELD = "prompt_head"          # on the chat: the values its system prompt carries
UPDATE = "_head_update"       # on a user message: what changed with it
_NONE = "none"


def hold_prompt_head(chat: dict, device: str = "", project: str = "", rules: tuple = ("", ""),
                     memory: tuple = ("", ""), recall=None) -> dict:
    """The date, device block, project paragraph and project instructions for
    this chat's system prompt, and the note on its newest message when one of
    them differs from what the model was told last. `rules` is project_rules():
    the text and the id that tells whether the files changed. `memory` is
    memory_prompt(): the saved notes this chat starts with, and the preferences
    among them, which are told again when they change. `recall` gives the line on
    earlier chats for a first message (past_chats.recall_hint). Call it with the
    new message already in the chat, save after."""
    t = time.localtime()
    now = {"date": time.strftime("%A, %B %d, %Y", t), "iso": time.strftime("%Y-%m-%d", t),
           "device": str(device or ""), "project": str(project or ""),
           "rules": str(rules[0] or ""), "rules_id": str(rules[1] or ""),
           "memory": str(memory[0] or ""), "prefs": str(memory[1] or "")}
    msgs = chat.get("messages") or []
    last = msgs[-1] if msgs and isinstance(msgs[-1], dict) and msgs[-1].get("role") == "user" else None
    held = chat.get(HELD)
    if isinstance(held, dict):
        for k in ("memory", "prefs"):       # a chat from before 2026-12-27
            held.setdefault(k, now[k])
    if (len(msgs) < 2 or not isinstance(held, dict)
            or not all(isinstance(held.get(k), str) for k in now)):
        # A chat's first message, or one from before this: it starts here.
        chat[HELD] = now
        if last is not None:
            last.pop(UPDATE, None)
            hint = recall(last.get("content")) if recall and len(msgs) < 2 else ""
            if hint:
                last[UPDATE] = {"recall": hint}
        return dict(now)
    # What the model was told last, in the part of the chat it still reads.
    # When the unfolded tail does not start with a user message, _ensure_user_anchor
    # places a stand-in user message at wire[1] carrying all folded updates from
    # msgs[:start], so those updates remain active in the prompt.
    told = dict(held)
    start = int(chat.get("summary_through", 0) or 0)
    if start > 0 and (start >= len(msgs) or not isinstance(msgs[start], dict)
                      or msgs[start].get("role") != "user"):
        for m in msgs[:start]:
            if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get(UPDATE), dict):
                told.update(m[UPDATE])
        told.pop("recall", None)
    for m in msgs[start:]:
        if m is not last and isinstance(m, dict) and isinstance(m.get(UPDATE), dict):
            told.update(m[UPDATE])
    changed = {k: now[k] for k in ("date", "device") if now[k] and now[k] != told.get(k)}
    for k in ("project", "rules_id", "prefs"):
        value = now[k] or _NONE
        if value != (told.get(k) or _NONE):
            changed[k] = value
            if k == "rules_id" and now["rules"] and not _already_read(now["rules"], msgs[start:]):
                changed["rules"] = now["rules"]
    if last is not None:
        if changed:
            last[UPDATE] = changed
        else:
            last.pop(UPDATE, None)
    return dict(held)


def _already_read(rules: str, msgs: list) -> bool:
    """Whether a tool result in this chat already brought these instructions
    (rules_for_touched_folder): the project often follows the first file the
    agent writes there, after it has read them."""
    body = rules.split("\n", 1)[-1]
    return any(isinstance(m, dict) and m.get("role") == "tool" and body in str(m.get("content") or "")
               for m in msgs)


def carry_head_update(chat: dict, gone: list, start: int) -> None:
    """Messages `gone` leave the part the model reads (folded into the summary,
    or dropped as too old); the chat goes on from `start`. When `msgs[start]`
    is a user message, carry all folded head updates onto it. Otherwise
    _ensure_user_anchor places a stand-in user message before `msgs[start]` with
    the folded updates, leaving chat["prompt_head"] untouched so a mid-turn fold
    never diverges from the next turn's system prompt."""
    msgs = chat.get("messages") or []
    source = msgs[:start] if start > 0 else (gone or ())
    told: dict = {}
    for m in source:
        if isinstance(m, dict) and isinstance(m.get(UPDATE), dict):
            told.update(m[UPDATE])
    told.pop("recall", None)                # it was about the first message
    if not told:
        return
    if 0 <= start < len(msgs) and isinstance(msgs[start], dict) and msgs[start].get("role") == "user":
        msgs[start][UPDATE] = {**told, **(msgs[start].get(UPDATE) or {})}


def head_update_text(update: dict) -> str:
    """The note a message carries for `update` ("" when there is nothing)."""
    lines = []
    if update.get("date"):
        lines.append(f"Today is now {update['date']}.")
    if update.get("device"):
        lines.append("The user's device or target changed. This replaces the earlier block:\n"
                     + str(update["device"]))
    if update.get("project") == _NONE:
        lines.append("No project is selected any more. The workspace folders above apply.")
    elif update.get("project"):
        lines.append("The active project changed. This replaces the earlier one:\n" + str(update["project"]))
    if update.get("rules"):
        lines.append("These project instructions replace any earlier ones:\n" + str(update["rules"]))
    elif update.get("rules_id") == _NONE:
        lines.append("The earlier project instructions (AGENTS.md) no longer apply.")
    if update.get("prefs") == _NONE:
        lines.append("The user removed their standing preferences.")
    elif update.get("prefs"):
        lines.append("The user's standing preferences changed. These replace the earlier ones:\n" + str(update["prefs"]))
    if update.get("recall"):
        lines.append(str(update["recall"]))
    return ("\n\n[automatic update from the app, not written by the user]\n" + "\n".join(lines)) if lines else ""


def with_head_update(wire: dict, update) -> dict:
    """The wire copy of a user message with its note at the end."""
    note = head_update_text(update) if isinstance(update, dict) else ""
    if not note:
        return wire
    content = wire.get("content")
    if isinstance(content, list):
        parts = [dict(p) if isinstance(p, dict) else p for p in content]
        text = next((p for p in parts if isinstance(p, dict) and p.get("type") == "text"), None)
        if text is None:
            parts.insert(0, {"type": "text", "text": note.lstrip()})
        else:
            text["text"] = str(text.get("text") or "") + note
        return {**wire, "content": parts}
    return {**wire, "content": str(content or "") + note}


# ---- templates that write today's date themselves ---------------------------
# Muse Glimmer's template puts "Current date: 2026-12-24." above everything, so
# a new day changed the top of every chat. It takes the date as current_date.

_PROBE_DATE = "1999-01-02"
_cache: dict[str, bool] = {}
_lock = threading.Lock()


def template_takes_date() -> bool:
    """Whether the loaded model's template writes today's date into the prompt
    and uses current_date instead when it is given. Asked once per model."""
    try:
        if not _llama.is_running():
            return False
        key = str(_llama.loaded_model() or "")
    except Exception:
        return False
    if not key:
        return False
    with _lock:
        if key in _cache:
            return _cache[key]
    msgs = [{"role": "user", "content": "hi"}]
    try:
        today = time.strftime("%Y-%m-%d")
        plain = str((llama_post("/apply-template", {"messages": msgs}, timeout=10) or {}).get("prompt") or "")
        dated = str((llama_post("/apply-template", {
            "messages": msgs, "chat_template_kwargs": {"current_date": _PROBE_DATE}},
            timeout=10) or {}).get("prompt") or "")
        takes = today in plain and plain.replace(today, _PROBE_DATE) == dated
    except urllib.error.HTTPError as e:
        if e.code == 503:        # still loading: ask again next time
            return False
        takes = False
    except Exception:
        return False
    with _lock:
        _cache[key] = takes
    return takes
