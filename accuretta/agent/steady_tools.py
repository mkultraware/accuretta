# SPDX-License-Identifier: AGPL-3.0-only
"""Holds the tool list at the top of a chat's prompt steady.

The tools stand before every message, and llama-server reuses a chat only up to
the first word that changed. So loading a tool bundle in the middle of a chat
(list_more_tools, or a message that names the work) made the model read all of
it again. In two weeks of logs twelve such changes cost 1.2 million
tokens, about 100,000 and one to two minutes each (2026-12-28).

Now the list a chat was read with stays on top, and tools loaded later are
described once at the end, in the task-state note (chat_loop). The request still
carries every tool, so the engine accepts and checks calls to all of them by
their real names, and nothing after the engine knows the difference. Only what
the chat template prints is held: chat_template_kwargs go over the template's own
values in llama.cpp, `tools` too. Whether an engine does that is asked once
(engine_shows_given_tools); where it doesn't, the list changes on top as before.

And only for models measured to call such tools as surely as the ones on top
(_calls_late_tools in runtime/model_presets.py). Qwen4 is not one of them, and a
wrong call costs more than the reading saved.

The whole list goes on top again as soon as the chat is read again anyway: after
a fold, another model, a new system prompt. It also does when a tool is taken
away, because a tool that is shown but gone would mislead the model.
"""
from __future__ import annotations

import hashlib
import json
import threading
import urllib.error

from accuretta.runtime.llama_post import llama_post
from accuretta.runtime.llama_process import _llama
from accuretta.runtime.model_presets import _calls_late_tools

SAVED = "tools_shown"         # on the chat, for the next start of the app
NOTE_PREFIX = "=== MORE TOOLS"

# Below this many tokens of messages the list changes on top: reading so little
# again takes a few seconds, and the top is where models know their tools from.
_HOLD_FROM_TOKENS = 4000

# Per chat: the names shown on top, the ones loaded later in the order they
# came, and a digest of what stands around them (`top`).
_held: dict[str, dict] = {}
_lock = threading.Lock()


def _name(tool: dict) -> str:
    return str((tool.get("function") or {}).get("name") or "")


def _late_names(row: dict) -> list[str]:
    return [n for batch in row["late"] for n in batch]


def _note(tools: list[dict]) -> str:
    """The definitions in the shape chat templates print them, and a word on why the
    list on top lacks them. Without that word a model looks at the top, finds them
    missing there and says it can't call them."""
    return (NOTE_PREFIX + " (part of your tool list) ===\n"
            "These functions were added to your function schema after this chat began. The list at "
            "the top was printed before that and is not printed again, so they are missing there. "
            f"They are loaded, list_more_tools is not needed for them: a call to {_name(tools[0])} "
            "runs like a call to any other tool. "
            "Same call format, their own names:\n<tools>\n"
            + "\n".join(json.dumps({"type": "function", "function": t.get("function") or {}},
                                   ensure_ascii=False) for t in tools)
            + "\n</tools>")


def arrange(chat_id: str, tools: list[dict], system: str, tokens: float,
            hold: bool = True) -> tuple[list[dict], list[str]]:
    """The tools to show on top of this request, and a note section for each
    batch loaded since. `system` is the system prompt as it goes out, `tokens`
    the size of the messages after it. `hold=False` shows all of them on top."""
    if not chat_id:
        return tools, []
    try:
        model = str(_llama.loaded_model() or "")
    except Exception:
        model = ""
    top = hashlib.sha1(f"{model}\x00{system}".encode("utf-8", "replace")).hexdigest()[:16]
    names = [_name(t) for t in tools]
    with _lock:
        row = _held.get(chat_id)
    if row is not None and row["top"] == top:
        known = set(row["names"]) | set(_late_names(row))
        new = [n for n in names if n not in known]
        steady = known <= set(names)
        if steady and (new or row["late"]):
            steady = (hold and (bool(row["late"]) or tokens >= _HOLD_FROM_TOKENS)
                      and _calls_late_tools(model) and engine_shows_given_tools())
        if steady and new:
            row = {**row, "late": row["late"] + [new]}
    else:
        steady = False
    if not steady:
        row = {"top": top, "names": names, "late": []}
    with _lock:
        _held[chat_id] = row
    if not row["late"]:
        return tools, []
    by_name = {_name(t): t for t in tools}
    late = set(_late_names(row))
    return ([t for t in tools if _name(t) not in late],
            [_note([by_name[n] for n in batch]) for batch in row["late"]])


def on_top(chat_id: str | None, name: str) -> bool:
    """False for a tool this chat got only at the end of its prompt. The system
    prompt must not start to mention it either."""
    with _lock:
        row = _held.get(str(chat_id or ""))
    return row is None or name not in _late_names(row)


def save_to(chat_id: str, chat: dict) -> None:
    """Keep the shown list with the chat, so the next start of the app sends the
    same one (kv_disk loads a chat's memory only while the top is the same)."""
    with _lock:
        row = _held.get(chat_id)
    if row is not None:
        chat[SAVED] = {"top": row["top"], "names": list(row["names"]),
                       "late": [list(b) for b in row["late"]]}


def restore(chat_id: str, chat: dict) -> None:
    """Put back what save_to kept. A list held since the start of the app wins."""
    row = chat.get(SAVED)

    def words(value) -> bool:
        return isinstance(value, list) and all(isinstance(x, str) for x in value)
    if not (isinstance(row, dict) and isinstance(row.get("top"), str) and words(row.get("names"))
            and isinstance(row.get("late"), list) and all(words(b) for b in row["late"])):
        return
    with _lock:
        _held.setdefault(chat_id, {k: row[k] for k in ("top", "names", "late")})


def forget(chat_id: str) -> None:
    with _lock:
        _held.pop(chat_id, None)


# ---- does the engine print the list it is given? ----------------------------

_answers: dict[tuple, bool] = {}


def _probe_tool(name: str) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": "Looks something up.",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}}


def engine_shows_given_tools() -> bool:
    """Whether the running engine prints chat_template_kwargs.tools in place of
    the request's tools. Asked once per started model, with a short render."""
    try:
        if not _llama.is_running():
            return False
        key = (str(_llama.loaded_model() or ""), getattr(getattr(_llama, "_proc", None), "pid", None))
    except Exception:
        return False
    if not key[0]:
        return False
    with _lock:
        if key in _answers:
            return _answers[key]
    one, two = _probe_tool("first_probe_tool"), _probe_tool("second_probe_tool")

    def render(tools: list, **more) -> str:
        return str((llama_post("/apply-template", {
            "messages": [{"role": "user", "content": "hi"}], "tools": tools, **more},
            timeout=10) or {}).get("prompt") or "")
    try:
        alone = render([one])
        takes = ("first_probe_tool" in alone and "second_probe_tool" in render([one, two])
                 and render([one, two], chat_template_kwargs={"tools": [one]}) == alone)
    except urllib.error.HTTPError as e:
        if e.code == 503:        # still loading: ask again next time
            return False
        takes = False
    except Exception:
        return False
    with _lock:
        _answers[key] = takes
    return takes
