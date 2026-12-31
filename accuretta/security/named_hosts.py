# SPDX-License-Identifier: AGPL-3.0-only
"""The sites and addresses the user named in a chat's own messages.

Moved out of tools/casual_browser.py unchanged; the approval step needs them too.
"""
from __future__ import annotations

import json
import re
from accuretta.core.chats import _get_current_chat
from accuretta.core.chats import get_chats
from accuretta.core.state import STATE


def _host_is_named(host: str, named) -> bool:
    host = str(host or "").lower().strip("[]").removeprefix("www.")
    return bool(host) and any(host == n or host.endswith("." + n) for n in named)


_URL_HOST_RE = re.compile(r"\b(?:https?|wss?)://([^\s/?#:\"'<>]+)", re.IGNORECASE)


_BARE_HOST_RE = re.compile(
    r"(?<![\w@./\\-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}|localhost|"
    r"(?:\d{1,3}\.){3}\d{1,3})(?::\d{1,5})?(?![\w-])", re.IGNORECASE)


# Endings that are file types, not top-level domains ("bridge.py", "notes.md").
_NOT_TLDS = {
    "py", "js", "ts", "tsx", "jsx", "md", "txt", "json", "html", "htm", "css", "exe", "dll", "png",
    "jpg", "jpeg", "gif", "pdf", "zip", "log", "csv", "xml", "yml", "yaml", "ini", "cfg", "toml",
    "sh", "ps1", "bat", "cmd", "go", "rs", "java", "cpp", "hpp", "cs", "rb", "php", "sql", "db",
    "gguf", "bin", "iso", "msi", "jar", "lock", "env", "svg", "webp", "mp4", "mp3", "wav", "tar",
    "gz", "rar", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "apk", "img", "so", "kt", "swift",
    "vue", "scss", "less", "mjs", "cjs", "map", "wasm", "pyc", "whl", "dat", "tmp", "bak", "old",
}


def _hosts_in_text(text: str) -> set[str]:
    hosts = {m.group(1).lower().strip(".") for m in _URL_HOST_RE.finditer(text or "")}
    for m in _BARE_HOST_RE.finditer(text or ""):
        host = m.group(1).lower()
        tld = host.rsplit(".", 1)[-1]
        if host == "localhost" or tld.isdigit() or tld not in _NOT_TLDS:
            hosts.add(host)
    return {h.removeprefix("www.") for h in hosts if h}


def _user_named_hosts(chat_id: str = "") -> set[str]:
    """Sites the user named in this chat's own messages (never page or tool text)."""
    texts = [STATE.last_user_text or ""]
    try:
        chat = (get_chats().get("chats", {}) or {}).get(chat_id or _get_current_chat()) or {}
        for m in chat.get("messages") or []:
            if (m.get("role") == "user" and not m.get("_synthetic") and not m.get("_internal")
                    and not m.get("_thinking_note")):
                c = m.get("content")
                texts.append(c if isinstance(c, str) else json.dumps(c, ensure_ascii=False))
    except Exception:
        pass
    found: set[str] = set()
    for t in texts:
        found |= _hosts_in_text(t)
    return found
