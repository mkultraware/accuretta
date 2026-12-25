# SPDX-License-Identifier: AGPL-3.0-only
"""Whether the running model's chat template shows the reasoning of earlier turns.

Accuretta drops the reasoning of finished tasks from what it sends, to save
context. Where the template hides earlier reasoning itself (Qwen's renders it only
after the latest user message), dropping it changes nothing the model reads. Where
the template shows it (Muse Glimmer's renders every reasoning_content as to=self),
dropping it rewrites the start of the chat at the next message, so llama-server
reads the whole chat again: on a 4090 a "thank you" after a 17-round Glimmer task
re-read 36,888 tokens and its three screenshots (projector on the CPU), 111 s
for a 163-token reply. Asked once per model by rendering a short chat with the
server's own template (/apply-template).
"""
from __future__ import annotations

import threading
import urllib.error

from accuretta.runtime.llama_post import llama_post
from accuretta.runtime.llama_process import _llama

_PROBE = "earlier-reasoning-probe-7f3a"
_cache: dict[str, bool] = {}
_lock = threading.Lock()


def _probe_messages() -> list[dict]:
    return [
        {"role": "user", "content": "What is two plus two?"},
        {"role": "assistant", "content": "Four.", "reasoning_content": f"Simple sum. {_PROBE}"},
        {"role": "user", "content": "Thanks."},
    ]


def template_shows_earlier_reasoning() -> bool:
    """True when the loaded model's template puts an earlier turn's
    reasoning_content into the prompt. False when it hides it, when this build
    or template refuses the render, or when no model is running (then it is
    asked again next time)."""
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
    try:
        out = llama_post("/apply-template", {"messages": _probe_messages()}, timeout=10)
        shown = _PROBE in str((out or {}).get("prompt") or "")
    except urllib.error.HTTPError as e:
        if e.code == 503:       # still loading: ask again next time
            return False
        shown = False           # the server answered: this build or template refuses it
    except Exception:
        return False
    with _lock:
        _cache[key] = shown
    return shown
