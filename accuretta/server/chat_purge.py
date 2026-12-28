# SPDX-License-Identifier: AGPL-3.0-only
"""Deleting a chat deletes what the app kept about it in data/.

The DELETE handler takes the chat out of chats.json. This module removes the
rest: its commands and their output (cmd_history.jsonl), the file copies its
turns kept for undo, its lines in the fold and compaction logs, its crash
journal, approval requests left behind, its preview versions, its model
memory saved to disk (kv_disk), its task-state notes (state_notes), and the
pictures only it showed.

Kept on purpose: the action audit trail and the approval log. They hold hashes
and yes/no decisions, never the text, and an agent must not be able to erase
the record of what it did by deleting its own chat. Pictures, pages and reports
made for the user (renders, reports, research) stay too, like files in the
user's folders, and so do saved memories, which belong to no chat.

At startup the same cleanup runs for chats deleted before it existed (or whose
cleanup was cut short), but only when chats.json reads cleanly, and only for
ids shaped like the app's own chat ids.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Callable

from accuretta.agent.history_fold import _fold_events_lock
from accuretta.agent.rolling_summary import _COMPACT_DEBUG_FILE
from accuretta.agent.rolling_summary import _compact_debug_lock
from accuretta.agent.token_budget import _STATE_NOTES_DIR
from accuretta.agent.token_budget import _forget_state_notes
from accuretta.agent.turn_journal import _turn_journal_clear
from accuretta.core.cancels import _chat_cancels
from accuretta.core.cancels import _chat_cancels_lock
from accuretta.core.data_files import FOLD_EVENTS_FILE
from accuretta.core.paths import CHATS_FILE
from accuretta.core.persistence import _FILE_LOCK
from accuretta.core.storage import _cmd_history_lock
from accuretta.core.tool_stream import CMD_HISTORY_FILE
from accuretta.core.undo import _UNDO_DIR
from accuretta.core.versions import VERSIONS_DIR
from accuretta.redteam.mission_logs import _rt_log_sweep
from accuretta.runtime import kv_disk
from accuretta.security.approvals import PENDING_DIR
from accuretta.security.approvals import _approvals
from accuretta.security.approvals import _approvals_lock
from accuretta.security.approvals import decide_approval
from accuretta.tools.show_image import CHAT_MEDIA_DIR
from accuretta.tools.tool_images import TOOL_IMAGE_DIR
from accuretta.tools.tool_images import forget_retired


_APP_CHAT_ID = re.compile(r"[0-9a-f]{12}")
_DEBUG_TAG = re.compile(rb"^\d\d:\d\d:\d\d \[([^\]\r\n]*)\]")
_HEAD_CHAT_ID = re.compile(rb'"chat_id"\s*:\s*"([^"\\]*)"')
_CHAT_MEDIA_REF = re.compile(r"/api/chat-media/([0-9a-f]{24}\.(?:png|jpg|gif|webp))")
_TOOL_IMAGE_REF = re.compile(r"tool_images[\\/]+([0-9a-f]{24}\.png)")
_PICTURE_NAME = re.compile(r"[0-9a-f]{24}\.(?:png|jpg|gif|webp)")
_TURN_WAIT_S = 60.0


def _jsonl_chat_id(line: bytes) -> str:
    try:
        row = json.loads(line)
    except ValueError:
        return ""
    return str(row.get("chat_id") or "") if isinstance(row, dict) else ""


def _debug_chat_id(line: bytes) -> str:
    m = _DEBUG_TAG.match(line)
    return m.group(1).decode("utf-8", "replace") if m else ""


def _drop_lines(path: Path, lock, chat_id_of: Callable[[bytes], str],
                gone: Callable[[str], bool]) -> int:
    """Rewrite path without the lines of gone chats; how many went. Bytes in
    and out, so line endings and anything undecodable stay as they were."""
    with lock:
        try:
            data = path.read_bytes()
        except OSError:
            return 0
        lines = data.splitlines(keepends=True)
        kept = [ln for ln in lines if not gone(chat_id_of(ln))]
        if len(kept) == len(lines):
            return 0
        tmp = path.with_name(path.name + ".purge.tmp")
        tmp.write_bytes(b"".join(kept))
        os.replace(tmp, path)
        return len(lines) - len(kept)


def _file_chat_id(path: Path) -> str:
    """The chat_id a stored JSON file belongs to ('' when it has none)."""
    try:
        with open(path, "rb") as f:
            head = f.read(1024)
        m = _HEAD_CHAT_ID.search(head)
        if m:
            return m.group(1).decode("utf-8", "replace")
        row = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return ""
    return str(row.get("chat_id") or "") if isinstance(row, dict) else ""


def _json_files(folder: Path) -> list[Path]:
    try:
        return [p for p in folder.glob("*.json") if p.is_file() and not p.is_symlink()]
    except OSError:
        return []


def _drop_files(folder: Path, gone: Callable[[str], bool]) -> int:
    n = 0
    for p in _json_files(folder):
        if gone(_file_chat_id(p)):
            try:
                p.unlink()
                n += 1
            except OSError:
                pass
    return n


def _drop_approvals(gone: Callable[[str], bool]) -> int:
    """Refuse a gone chat's open approval requests (their waiters remove the
    files) and delete the requests a crash left behind."""
    with _approvals_lock:
        open_ids = [aid for aid, e in _approvals.items() if gone(str(e.get("chat_id") or ""))]
    for aid in open_ids:
        decide_approval(aid, "deny")
    n = len(open_ids)
    for p in _json_files(PENDING_DIR):
        if p.stem not in open_ids and gone(_file_chat_id(p)):
            try:
                p.unlink()
                n += 1
            except OSError:
                pass
    return n


def _drop_versions(gone: Callable[[str], bool]) -> int:
    n = 0
    try:
        folders = [d for d in VERSIONS_DIR.iterdir() if d.is_dir() and not d.is_symlink()]
    except OSError:
        return 0
    for d in folders:
        if gone(d.name):
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    return n


def _drop_leftovers(gone: Callable[[str], bool]) -> dict:
    return {
        "commands": _drop_lines(CMD_HISTORY_FILE, _cmd_history_lock, _jsonl_chat_id, gone),
        "fold_events": _drop_lines(FOLD_EVENTS_FILE, _fold_events_lock, _jsonl_chat_id, gone),
        "compaction_log": _drop_lines(_COMPACT_DEBUG_FILE, _compact_debug_lock, _debug_chat_id, gone),
        "undo": _drop_files(_UNDO_DIR, gone) + _drop_files(_UNDO_DIR / "reviews", gone),
        "approvals": _drop_approvals(gone),
        "versions": _drop_versions(gone),
        "state_notes": _drop_files(_STATE_NOTES_DIR, gone),
    }


def _chats_text() -> str | None:
    try:
        with _FILE_LOCK:        # open while a message is being saved, it would stop the save
            return CHATS_FILE.read_text(encoding="utf-8")
    except OSError:
        return None


def _drop_pictures(candidates: list[Path], chats_text: str | None) -> int:
    """Delete the stored pictures no chat in chats.json names any more."""
    if chats_text is None:
        return 0
    n = 0
    for p in candidates:
        if p.name in chats_text or not p.is_file() or p.is_symlink():
            continue
        try:
            p.unlink()
            n += 1
        except OSError:
            pass
    return n


def _wait_for_turn_end(chat_id: str, timeout_s: float = _TURN_WAIT_S) -> None:
    """A stopped turn needs a moment to unwind; what it writes on the way out
    is cleared with the rest."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with _chat_cancels_lock:
            if chat_id not in _chat_cancels:
                return
        time.sleep(0.2)


def purge_deleted_chat(chat_id: str, chat: dict | None = None) -> dict:
    """Remove what data/ still holds for a chat just taken out of chats.json.
    chat is its last record, for the pictures it showed."""
    cid = str(chat_id or "")
    if not cid:
        return {}
    _wait_for_turn_end(cid)
    out = _drop_leftovers(lambda c: c == cid)
    _turn_journal_clear(cid)
    forget_retired(cid)
    _forget_state_notes(cid)
    kv_disk.forget(cid)
    text = json.dumps(chat or {}, ensure_ascii=False)
    pictures = [CHAT_MEDIA_DIR / name for name in set(_CHAT_MEDIA_REF.findall(text))]
    pictures += [TOOL_IMAGE_DIR / name for name in set(_TOOL_IMAGE_REF.findall(text))]
    out["pictures"] = _drop_pictures(pictures, _chats_text())
    try:
        _rt_log_sweep()   # an engagement that kept no logs ends with its chat
    except Exception:
        pass
    return out


def sweep_deleted_chats() -> dict:
    """At startup: clear the leftovers of chats no longer in chats.json."""
    text = _chats_text()
    try:
        chats = json.loads(text)["chats"] if text is not None else None
    except (ValueError, KeyError, TypeError):
        chats = None
    if not isinstance(chats, dict):
        return {}
    live = set(chats)
    out = _drop_leftovers(lambda c: bool(_APP_CHAT_ID.fullmatch(c)) and c not in live)
    pictures = []
    for folder in (CHAT_MEDIA_DIR, TOOL_IMAGE_DIR):
        try:
            pictures += [p for p in folder.iterdir() if _PICTURE_NAME.fullmatch(p.name)]
        except OSError:
            pass
    out["pictures"] = _drop_pictures(pictures, text)
    out["saved_chat_memory"] = kv_disk.sweep(live)
    return out
