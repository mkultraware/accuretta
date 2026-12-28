# SPDX-License-Identifier: AGPL-3.0-only
"""The model reads the instructions of a new chat before its first message.

Every request starts with the system prompt and the tools. An engine that read
them once goes on from there, but it has to read them again after a start of the
app, after another model was loaded, and when they changed: a new day, a new
saved note, another project. In two weeks of logs nearly every new chat began that
way, 2 to 12 seconds before the first word (2026-12-28), while the page had been
open for 50 seconds in the usual case.

So they are read in the background
- when the app starts, as soon as the model is loaded (behind the splash, which
  doesn't wait for it),
- when another model was loaded,
- when an empty session is opened or gets another project, unless the engine has
  just that text already.

The text is the one the first message sends (request_head builds both). A wrong
guess, such as a chat opened from the phone after a start, costs nothing: what
matches is used and the rest is read as before. Any message goes first
(read_ahead.stop). A chat in the engine's memory is only moved aside where the
user can go back to it without having it read again (kv_disk.can_set_aside).
"""
from __future__ import annotations

import os
import sys
import threading
import time

from accuretta.agent import request_head
from accuretta.agent.llama_request import _MODEL_LOAD_WAIT_S
from accuretta.agent.verification import _set_current_chat
from accuretta.core.cancels import _chat_cancels
from accuretta.core.chats import get_chats
from accuretta.core.endpoints import LLAMA
from accuretta.core.persistence import _normalize_composer_mode
from accuretta.core.settings import get_settings
from accuretta.runtime import kv_disk
from accuretta.runtime import read_ahead
from accuretta.runtime.llama_http import llama_ready
from accuretta.runtime.llama_process import _llama
from accuretta.runtime.llama_process import _rt_trailing_system_ok

_MIN_TOKENS = 512            # less is read faster than it is prepared


def this_pc() -> dict:
    """The client context of the app's own window."""
    name = "Windows" if os.name == "nt" else ("macOS" if sys.platform == "darwin" else "Linux")
    return {"os": name, "inference_os": name, "remote": False, "execution_target": "host"}


def _next_chat() -> dict:
    """The session the next first message most likely goes to: the newest one
    when nothing was written in it yet (the page opens on it), or a new one."""
    chats = get_chats()
    newest = chats["chats"].get(chats["order"][0]) if chats["order"] else None
    return newest if isinstance(newest, dict) and not newest.get("messages") else {}


def after_load() -> None:
    """A model was started for the app: read the start of the next new chat."""
    prepare("", this_pc())


def prepare(chat_id: str, client: dict, mode: str = "", effort=None) -> None:
    """Read the start of an empty session ("": of the next new one) in the background."""
    threading.Thread(target=_prepare, args=(chat_id, client, mode, effort), name="head-start", daemon=True).start()


def _prepare(chat_id: str, client: dict, mode: str, effort) -> None:
    try:
        pid = _wait_for_model()
        if not pid:
            return
        chat = get_chats()["chats"].get(chat_id) if chat_id else _next_chat()
        if chat is None or chat.get("messages"):
            return                       # deleted, or already written in
        settings = get_settings()
        # The tools of a session with nothing in it follow the mode saved for it and
        # this PC. For another mode or device the first message changes them, so
        # what could be read now would be the wrong text.
        saved = _normalize_composer_mode(chat.get("last_mode") or settings.get("composer_mode"))
        mode = _normalize_composer_mode(mode or saved)
        if mode != saved or client.get("execution_target") != "host":
            return
        if mode == "research":
            return                       # its prompt holds the question itself
        _set_current_chat(str(chat.get("id") or ""))
        request = request_head.first_request(
            chat, client, mode, effort or settings.get("reasoning_effort"))
        _read(request, request_head.head_key(request), pid)
    except Exception as e:
        # The first message reads it then, as it always did.
        _llama._append_log(f"[accuretta] could not read the instructions in advance: {e}")


def _wait_for_model() -> int:
    """The id of the engine process once it answers, 0 when there is none to ask."""
    until = time.monotonic() + _MODEL_LOAD_WAIT_S
    while _llama.is_running() and time.monotonic() < until:
        if llama_ready(timeout=2.0):
            return _llama.pid()
        time.sleep(0.5)
    return 0


def _read(request: dict, key: str, pid: int) -> None:
    maya = _llama.engine() == "maya"
    if _chat_cancels or read_ahead.known(key, pid):      # a turn is running, or nothing changed
        return
    before = read_ahead.in_memory(pid)
    if read_ahead.used(pid) and (maya or not kv_disk.can_set_aside()):
        return
    if not read_ahead.used(pid):
        # A turn asks this once per started model, with a small request that would
        # come between the start and the message it was read for.
        _rt_trailing_system_ok()
    reading = read_ahead.begin(key, pid)
    if reading is None:
        return
    begun, size, complete = time.monotonic(), "", False
    try:
        if _chat_cancels:
            return
        if maya:
            complete = read_ahead.read_as_chat(reading, LLAMA, request)
        else:
            tokens = read_ahead.start_tokens(LLAMA, request)
            if len(tokens) < _MIN_TOKENS:
                return
            have = read_ahead.shared(read_ahead.start_tokens(LLAMA, before), tokens) if before else 0
            size = f", {len(tokens) - have:,} tokens"
            complete = read_ahead.read_steps(reading, LLAMA, tokens, have)
    except OSError:
        if not reading.off.is_set():
            raise
    finally:
        read_ahead.done(reading, complete, request_head.head_of(request))
    _llama._append_log("[accuretta] instructions for the next new chat "
                       + (f"read in advance{size} in {time.monotonic() - begun:.1f} s" if complete
                          else "not read to the end, the model was needed"))
