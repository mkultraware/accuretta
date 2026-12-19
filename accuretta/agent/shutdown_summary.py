# SPDX-License-Identifier: AGPL-3.0-only
"""The session summary Save & Close keeps in memory.

The model is asked with its thinking off and a short wait; when it can't answer in
time, the summary is made from the chat itself, so closing never hangs on it. On
2026-12-18 Mistral 5 Nano (maya) was still reading the request after two minutes,
the old 120 s wait ran out, and the window only offered Retry or Close Without
Saving.
"""
from __future__ import annotations

from accuretta.runtime.reasoning_capability import _thinking_off_kwargs

SHUTDOWN_SUMMARY_TIMEOUT = 45   # seconds the model gets before the summary is made from the chat


def _one_line(text, limit: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


def chat_summary(messages: list) -> str:
    """A summary without the model: the first and the latest thing the user asked."""
    asked = [_one_line(m.get("content"), 160) for m in messages or []
             if isinstance(m, dict) and m.get("role") == "user" and _one_line(m.get("content"), 160)]
    if not asked:
        return ""
    if len(asked) == 1 or asked[-1] == asked[0]:
        return f'Session (no model summary: it did not answer in time): "{asked[0]}"'
    return (f'Session (no model summary: it did not answer in time): started with "{asked[0]}", '
            f'last asked "{asked[-1]}"')


def summarize_session(messages: list, settings: dict, post) -> tuple[str, list, bool]:
    """(summary, tags, from_model). `post` is llama_post(path, payload, timeout=...)."""
    text_history = []
    for m in messages or []:
        if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
            text_history.append(f"{m['role'].upper()}: {m.get('content')}")
    history_str = "\n\n".join(text_history)[-20000:]
    prompt = (
        "System: You are a summarizer. Summarize this session in 1-3 sentences. "
        "Focus on what was worked on, any decisions made, and unresolved threads. Be concise.\n\n"
        "Conversation:\n" + history_str + "\n\n"
        "Provide your response exactly in this format:\n"
        "SUMMARY: <your 1-3 sentence summary>\n"
        "TAGS: <tag1>, <tag2>, <tag3>\n"
    )
    payload = {
        "model": settings.get("model", ""),
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.3,
        "max_tokens": 1500,
        "stream": False,
        "chat_template_kwargs": _thinking_off_kwargs(),
    }
    try:
        res = post("/v1/chat/completions", payload, timeout=SHUTDOWN_SUMMARY_TIMEOUT)
        content = ((res or {}).get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
    except Exception as e:
        print("Shutdown summary: the model didn't answer, using the chat itself:", e)
        content = ""
    summary, tags = "", []
    for line in content.strip().split("\n"):
        if line.startswith("SUMMARY:"):
            summary = line.replace("SUMMARY:", "").strip()
        elif line.startswith("TAGS:"):
            tags = [t.strip() for t in line.replace("TAGS:", "").strip().split(",") if t.strip()]
    if not summary:
        summary = content.strip()
    if summary:
        return summary, tags, True
    return chat_summary(messages), ["session"], False
