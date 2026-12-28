# SPDX-License-Identifier: AGPL-3.0-only
"""Searching earlier chats: what the user and the model really wrote, word for word.

Before 2026-12-27 a summary of every session went into the saved notes when the app
closed, so there was something to find later. Those summaries were 81 of 101 notes,
many about the same thing or about nothing. The chats themselves are on disk, so they
are searched instead: nothing extra is written, and a deleted chat is really gone.
"""
from __future__ import annotations

from collections import Counter
import json
import math
import re
import threading
import time

from accuretta.core.paths import DATA
from accuretta.core.persistence import _CHATS_TX_LOCK
from accuretta.core.persistence import _chats_doc
from memory_store import rank, words


SESSION_NOTES_FILE = DATA / "session_notes.jsonl"   # the summaries versions up to 2.0.9 wrote

_PIECE_CHARS = 900
_EXCERPT_CHARS = 500
_SAME_START = 0.55        # share of the shorter first message that the other one has too
_THINK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL)
_EMPTY_NOTE_RE = re.compile(r"no model summary|no (?:substantive )?work was|contained only a greeting|"
                            r"no conversation content|no actual work", re.IGNORECASE)

_pieces: dict[str, tuple] = {}          # chat id -> (revision, [(who, text, words, turn)])
_lock = threading.Lock()


def _split(text: str) -> list[str]:
    """Pieces of about _PIECE_CHARS, cut at a line end or a space."""
    out = []
    while len(text) > _PIECE_CHARS:
        cut = max(text.rfind("\n", 300, _PIECE_CHARS), text.rfind(" ", 600, _PIECE_CHARS))
        cut = cut if cut > 0 else _PIECE_CHARS
        out.append(text[:cut])
        text = text[cut:].lstrip()
    return [*out, text] if text.strip() else out


def _chat_pieces(chat: dict) -> list[tuple]:
    out, turn = [], 0
    for m in chat.get("messages") or []:
        # Only what was on screen: no tool output, no thinking, no working steps.
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant") or m.get("_internal"):
            continue
        text = m.get("content")
        if not isinstance(text, str):
            continue
        turn += m["role"] == "user"
        for piece in _split(_THINK_RE.sub("", text).strip()):
            out.append((m["role"], piece, words(piece), turn))
    return out


def _all_pieces() -> dict[str, tuple]:
    """Chat id -> (title, last used, pieces). Chats that didn't change are kept from last time."""
    with _CHATS_TX_LOCK:
        chats = dict(_chats_doc().get("chats") or {})
    found = {}
    with _lock:
        for cid in [c for c in _pieces if c not in chats]:
            del _pieces[cid]
        for cid, chat in chats.items():
            if not isinstance(chat, dict):
                continue
            rev = (chat.get("_rev"), chat.get("updated"), len(chat.get("messages") or []))
            if cid not in _pieces or _pieces[cid][0] != rev:
                _pieces[cid] = (rev, _chat_pieces(chat))
            found[cid] = (str(chat.get("title") or "Untitled"), int(chat.get("updated") or 0), _pieces[cid][1])
    return found


def _excerpt(text: str, asked: set) -> str:
    if len(text) <= _EXCERPT_CHARS:
        return text
    hits = [m.start() for m in re.finditer(r"[^\W_]+", text) if asked & set(words(m.group()))]
    start = max(0, min((hits[0] if hits else 0) - 120, len(text) - _EXCERPT_CHARS))
    return ("…" if start else "") + text[start:start + _EXCERPT_CHARS].strip() + (
        "…" if start + _EXCERPT_CHARS < len(text) else "")


def _day(stamp) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(int(stamp or 0)))


def session_notes() -> list[dict]:
    try:
        lines = SESSION_NOTES_FILE.read_text(encoding="utf-8").splitlines()
        return [note for note in (json.loads(line) for line in lines if line.strip()) if isinstance(note, dict)]
    except (OSError, ValueError):
        return []


def recall_hint(text: str, current: str = "") -> str:
    """For a chat's first message: the earlier chats that started with the same thing, or
    "". Titles only: models rarely think of searching, and this costs a line, not a chat.
    Compared with how each chat started, not all of it: long chats touch on everything."""
    with _CHATS_TX_LOCK:
        chats = dict(_chats_doc().get("chats") or {})
    asked = set(words(str(text or "")[:2000]))
    starts = {}
    for cid, chat in chats.items():
        first = next((m.get("content") for m in chat.get("messages") or [] if m.get("role") == "user"), "")
        if cid != current and isinstance(first, str):
            starts[cid] = set(words(f"{chat.get('title') or ''} {first[:2000]}"))
    has = Counter(w for s in starts.values() for w in s)

    def weight(group) -> float:
        return sum(math.log((len(starts) + 1) / (has[w] + 0.5)) for w in group)

    hits = []
    for cid, start in starts.items():
        shared = asked & start
        whole = min(weight(asked), weight(start))
        if len(shared) >= 3 and whole > 0 and weight(shared) >= _SAME_START * whole:
            hits.append((int(chats[cid].get("updated") or 0), cid))
    names = [f'"{str(chats[cid].get("title") or "Untitled")[:80]}" ({_day(stamp)}, chat_id {cid})'
             for stamp, cid in sorted(hits, reverse=True)[:2]]
    return ("Earlier chats that started with the same thing: " + "; ".join(names)
            + ". If this message builds on one, look up what you need with search_memories; "
              "otherwise ignore this.") if names else ""


def search_past_chats(query: str, *, current: str = "", chat_id: str = "", limit: int = 3) -> list[dict]:
    """The chats that match best, each with two passages: the one that matched, and the
    answer that followed it when that was the user's message. With chat_id, the best
    passages of that one chat."""
    asked = set(words(query))
    if not asked:
        return []
    chats = {cid: c for cid, c in _all_pieces().items() if cid != current and chat_id in ("", cid)}
    items = [(cid, piece) for cid, (_, _, pieces) in chats.items() for piece in pieces]
    scored = rank(query, [piece[2] + words(chats[cid][0]) for cid, piece in items])
    ranked = [items[i] for _, i in scored]
    best: dict[str, float] = {}
    if chat_id:
        return [{"from": who, "text": _excerpt(text, asked)} for _, (who, text, _, _) in ranked[:limit]]
    # A chat counts for its best passage and as a whole: what is asked for is often
    # spread over a chat, a word here and a word there.
    ids = list(chats)
    whole = rank(query, [words(chats[cid][0]) + [w for piece in chats[cid][2] for w in piece[2]] for cid in ids])
    score = {ids[i]: value / whole[0][0] for value, i in whole}
    for value, i in reversed(scored):
        best[items[i][0]] = value / scored[0][0]
    out = []
    for cid in sorted(best, key=lambda c: -(best[c] + score.get(c, 0)))[:limit]:
        title, stamp, pieces = chats[cid]
        mine = [piece for c, piece in ranked if c == cid]
        top, others = mine[0], mine[1:]
        if top[0] == "user":
            others = [p for p in others + pieces if p[0] == "assistant" and p[3] == top[3]] or others
        out.append({"chat_id": cid, "title": title, "date": _day(stamp),
                    "passages": [{"from": p[0], "text": _excerpt(p[1], asked)} for p in [top, *others[:1]]]})
    # A summary an earlier version wrote comes after the chats: it is second-hand.
    notes = [n for n in session_notes() if not _EMPTY_NOTE_RE.search(str(n.get("text")))]
    for _, i in rank(query, [words(n.get("text")) for n in notes])[:1]:
        out.append({"title": "Old session summary", "date": _day(notes[i].get("created")),
                    "passages": [{"from": "summary", "text": _excerpt(str(notes[i].get("text")), asked)}]})
    return out
